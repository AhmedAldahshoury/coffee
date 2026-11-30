import csv
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from math import isfinite
from pathlib import Path
from typing import TextIO
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from coffee_backend.core.exceptions import ValidationError
from coffee_backend.db.locks import database_lock
from coffee_backend.db.models.bean import Bean
from coffee_backend.db.models.brew import Brew
from coffee_backend.db.models.brew_participation import BrewParticipation
from coffee_backend.db.models.enums import BrewStatus
from coffee_backend.db.models.equipment import Equipment
from coffee_backend.db.models.method_profile import MethodProfile
from coffee_backend.db.models.user import User
from coffee_backend.services.import_export_service import ImportExportService
from coffee_backend.services.method_profile_service import MethodProfileService
from coffee_backend.services.optimisation_feedback import feedback_fingerprint
from coffee_backend.services.profile_parameters import validate_profile_parameters
from coffee_backend.services.shared_brews import require_tasting_members

AEROPRESS_JOURNAL_SOURCE = "aeropress-journal"
GRINDER = "Timemore manual grinder"
PARAMETERS = {
    "coffee amount": "dose_g",
    "grinder setting": "grind_step",
    "temperature": "temp_c",
    "brewing time": "steep_s",
    "pressing time": "plunge_s",
}
REQUIRED_COLUMNS = {"date", "brand", "anti-static water", "comments", "failed", *PARAMETERS}


@dataclass
class JournalBrew:
    brand: str
    brewed_at: datetime
    parameters: dict[str, object]
    anti_static_water: float
    comments: str
    failed: bool
    scores: dict[str, float]
    import_hash: str


@dataclass
class JournalImport:
    brews: list[JournalBrew]
    tasters: list[str]
    placeholders: int


def _number(raw: str) -> float:
    number = float(raw)
    if not isfinite(number):
        raise ValueError("Expected a finite number")
    return number


def journal_columns(headers: list[str]) -> list[str]:
    if not REQUIRED_COLUMNS.issubset(headers) or len(headers) != len(set(headers)):
        raise ValueError("Expected the AeroPress journal columns and unique taster headers")
    tasters = [name for name in headers if name not in REQUIRED_COLUMNS]
    if any(not name.strip() or len(name) > 255 for name in tasters):
        raise ValueError("Taster columns need names up to 255 characters")
    return tasters


def inspect_journal(stream: TextIO) -> list[str]:
    try:
        return journal_columns(csv.DictReader(stream, strict=True).fieldnames or [])
    except csv.Error as exc:
        raise ValueError("CSV columns could not be read") from exc


def read_journal(
    stream: TextIO, host_id: UUID, score_fixes: dict[tuple[int, str], str]
) -> JournalImport:
    brews: list[JournalBrew] = []
    placeholders = 0
    fixes = score_fixes.copy()
    occurrences: Counter[str] = Counter()
    record_number = 1
    try:
        reader = csv.DictReader(stream, strict=True)
        tasters = journal_columns(reader.fieldnames or [])
        for record_number, row in enumerate(reader, start=2):
            if None in row or None in row.values():
                raise ValueError("Wrong number of columns")
            row = {key: value.strip() for key, value in row.items()}
            if not any(value for key, value in row.items() if key not in {"date", "brand"}):
                placeholders += 1
                continue
            brand = row["brand"]
            if not 1 <= len(brand) <= 255:
                raise ValueError("Expected a coffee name between 1 and 255 characters")
            failed = row["failed"].lower()
            if failed not in {"", "true", "false"}:
                raise ValueError("Failed must be true, false, or blank")

            scores = {}
            for name in tasters:
                score_text = fixes.pop((record_number, name), row[name])
                if score_text:
                    score = _number(score_text)
                    if not 0 <= score <= 10:
                        raise ValueError(f"Score for {name} must be between 0 and 10")
                    scores[name] = score

            params: dict[str, object] = {"water_g": 250}
            for column, key in PARAMETERS.items():
                value = _number(row[column])
                params[key] = int(value) if value.is_integer() else value
            # The original row and its occurrence identify the brew across reimports.
            raw_hash = feedback_fingerprint(AEROPRESS_JOURNAL_SOURCE, {"row": row})
            occurrences[raw_hash] += 1
            import_hash = feedback_fingerprint(
                AEROPRESS_JOURNAL_SOURCE,
                {"host": str(host_id), "row": raw_hash, "occurrence": occurrences[raw_hash]},
            )
            brews.append(
                JournalBrew(
                    brand=brand,
                    brewed_at=datetime.combine(
                        date.fromisoformat(row["date"]), time.min, timezone.utc
                    ),
                    parameters=params,
                    anti_static_water=_number(row["anti-static water"]),
                    comments=row["comments"],
                    failed=failed == "true",
                    scores=scores,
                    import_hash=import_hash,
                )
            )
        if fixes:
            raise ValueError(
                f"Score correction did not match a record and taster: {next(iter(fixes))}"
            )
    except (OSError, UnicodeError, csv.Error, ValueError) as exc:
        raise ValueError(f"CSV record {record_number}: {exc}") from exc
    return JournalImport(brews=brews, tasters=tasters, placeholders=placeholders)


def journal_observation_parameters(profile: MethodProfile, brew: Brew) -> dict[str, object]:
    historical = (
        profile.variant_id == "aeropress_inverted"
        and (brew.extra_data or {}).get("source") == AEROPRESS_JOURNAL_SOURCE
    )
    return validate_profile_parameters(
        profile,
        brew.parameters,
        allow_missing=frozenset({"stir_count"}) if historical else frozenset(),
    )


def _setup(db: Session, host_id: UUID) -> tuple[Equipment, dict[str, Bean]]:
    grinder = db.scalar(
        select(Equipment)
        .where(
            Equipment.user_id == host_id,
            Equipment.method == "aeropress",
            Equipment.grinder_model == GRINDER,
        )
        .order_by(Equipment.created_at, Equipment.id)
        .limit(1)
    )
    if grinder is None:
        grinder = Equipment(user_id=host_id, method="aeropress", grinder_model=GRINDER)
        db.add(grinder)
    beans = {}
    for bean in db.scalars(
        select(Bean).where(Bean.user_id == host_id).order_by(Bean.created_at, Bean.id)
    ):
        beans.setdefault(bean.name.casefold(), bean)
    return grinder, beans


def import_journal(
    db: Session,
    host_email: str,
    path: Path,
    mapping: dict[str, str],
    score_fixes: dict[tuple[int, str], str],
    *,
    apply: bool,
) -> tuple[JournalImport, int, int]:
    addresses = {host_email.casefold(), *(email.casefold() for email in mapping.values())}
    users = {
        user.email.casefold(): user.id
        for user in db.scalars(select(User).where(func.lower(User.email).in_(addresses)))
    }
    if addresses - users.keys():
        raise ValueError("Unknown account email: " + ", ".join(sorted(addresses - users.keys())))
    host_id = users[host_email.casefold()]
    members = {name: users[email.casefold()] for name, email in mapping.items()}
    if path.stat().st_size > ImportExportService.MAX_IMPORT_BYTES:
        raise ValueError("CSV exceeds the 16 MiB limit")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return import_journal_for_owner(db, host_id, stream, members, score_fixes, apply=apply)


def import_journal_for_owner(
    db: Session,
    host_id: UUID,
    stream: TextIO,
    members: dict[str, UUID],
    score_fixes: dict[tuple[int, str], str],
    *,
    apply: bool,
    actor_id: UUID | None = None,
) -> tuple[JournalImport, int, int]:
    if db.get(User, host_id) is None:
        raise ValueError("Choose an existing brew owner")
    if len(set(members.values())) != len(members):
        raise ValueError("Each mapped column needs a distinct account")
    require_tasting_members(
        db, host_id, list(members.values()), actor_id=actor_id, include_inactive=True
    )
    journal = read_journal(stream, host_id, score_fixes)
    if members.keys() - set(journal.tasters):
        raise ValueError(
            "Unknown taster column: " + ", ".join(sorted(members.keys() - set(journal.tasters)))
        )

    profile = MethodProfileService(db).get_profile("aeropress", "aeropress_inverted")
    eligible = 0
    for row in journal.brews:
        if row.failed or not row.scores:
            continue
        try:
            validate_profile_parameters(
                profile, row.parameters, allow_missing=frozenset({"stir_count"})
            )
        except ValidationError:
            continue
        eligible += 1
    if not apply or not journal.brews:
        return journal, eligible, 0

    db.rollback()
    with database_lock(db, "journal-import", str(host_id)):
        created = _save_journal(db, host_id, journal.brews, members, profile)
    return journal, eligible, created


def _save_journal(
    db: Session,
    host_id: UUID,
    rows: list[JournalBrew],
    members: dict[str, UUID],
    profile: MethodProfile,
) -> int:
    grinder, beans = _setup(db, host_id)
    created = 0
    for row in rows:
        brew = db.scalar(select(Brew).where(Brew.import_hash == row.import_hash))
        if brew is None:
            bean_key = row.brand.casefold()
            if bean_key not in beans:
                beans[bean_key] = Bean(user_id=host_id, name=row.brand)
                db.add(beans[bean_key])
            brew = Brew(
                user_id=host_id,
                bean=beans[bean_key],
                equipment=grinder,
                method=profile.method_id,
                variant_id=profile.variant_id,
                profile_version=profile.schema_version,
                parameters=row.parameters,
                extra_data={
                    "source": AEROPRESS_JOURNAL_SOURCE,
                    "anti_static_water": row.anti_static_water,
                },
                brewed_at=row.brewed_at,
                comments=row.comments or None,
                status=BrewStatus.FAILED if row.failed else BrewStatus.OK,
                import_hash=row.import_hash,
            )
            db.add(brew)
            created += 1

        source = dict(brew.extra_data or {})
        participants = {
            str(participant.user_id): participant for participant in brew.participations
        }
        assigned = {
            name: account
            for name, account in (source.get("taster_accounts") or {}).items()
            if account in participants
        }
        mapped = {name: str(member_id) for name, member_id in members.items() if name in row.scores}
        if any(name in assigned and assigned[name] != account for name, account in mapped.items()):
            raise ValueError("A taster was previously linked to a different account")
        assigned = assigned | mapped
        if len(set(assigned.values())) != len(assigned):
            raise ValueError("Two taster columns would link to the same account")
        source["taster_accounts"] = assigned
        brew.extra_data = source
        for name, account in assigned.items():
            score = row.scores[name]
            if account in participants:
                if participants[account].score != score:
                    raise ValueError(
                        "A linked score was previously imported with a different value"
                    )
            else:
                brew.participations.append(BrewParticipation(user_id=UUID(account), score=score))
        brew.taster_scores = {
            name: score for name, score in row.scores.items() if name not in assigned
        } or None
    db.commit()
    return created

import csv
import json
from collections.abc import Iterator
from io import StringIO

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload, sessionmaker

from coffee_backend.db.models.brew import Brew
from coffee_backend.db.models.brew_participation import BrewParticipation
from coffee_backend.db.models.user import User

PARAMETER_COLUMNS = (
    "dose_g",
    "water_g",
    "grind_step",
    "temp_c",
    "steep_s",
    "plunge_s",
    "stir_count",
    "ratio",
    "total_time_s",
    "bloom_ratio",
    "bloom_s",
    "pours",
)
BREW_HISTORY_COLUMNS = (
    "id",
    "brewed_at",
    "user_id",
    "brewer_email",
    "brewer_name",
    "method",
    "variant_id",
    "profile_version",
    "bean_id",
    "bean_name",
    "bean_roaster",
    "equipment_id",
    "equipment_name",
    "grinder_model",
    "filter_type",
    "kettle",
    "equipment_details",
    "recipe_id",
    "status",
    "score",
    *PARAMETER_COLUMNS,
    "parameters",
    "taster_scores",
    "member_scores",
    "comments",
    "tags",
    "extra_data",
)


def _spreadsheet_cell(value: object) -> object:
    if isinstance(value, str) and (
        value.startswith(("\t", "\r", "\n"))
        or value.lstrip().startswith(("=", "+", "-", "@", "\uff1d", "\uff0b", "\uff0d", "\uff20"))
    ):
        return "'" + value
    return value


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _brew_cells(brew: Brew) -> list[object]:
    owner, bean, equipment = brew.user, brew.bean, brew.equipment
    details = equipment.details if equipment else None
    accounts = {
        str(participant.user_id): {
            "name": participant.user.name if participant.user else None,
            "email": participant.user.email if participant.user else None,
            "score": participant.score,
        }
        for participant in brew.participations
    }
    row = {
        "id": brew.id,
        "brewed_at": brew.brewed_at.isoformat(),
        "user_id": brew.user_id,
        "brewer_email": owner.email if owner else None,
        "brewer_name": owner.name if owner else None,
        "method": brew.method,
        "variant_id": brew.variant_id,
        "profile_version": brew.profile_version,
        "bean_id": brew.bean_id,
        "bean_name": bean.name if bean else None,
        "bean_roaster": bean.roaster if bean else None,
        "equipment_id": brew.equipment_id,
        "equipment_name": details.get("name") if details else None,
        "grinder_model": equipment.grinder_model if equipment else None,
        "filter_type": equipment.filter_type if equipment else None,
        "kettle": equipment.kettle if equipment else None,
        "equipment_details": _json(details),
        "recipe_id": brew.recipe_id,
        "status": brew.status.value,
        "score": brew.score,
        **{name: brew.parameters.get(name) for name in PARAMETER_COLUMNS},
        "parameters": _json(brew.parameters),
        "taster_scores": _json(brew.taster_scores),
        "member_scores": _json(accounts),
        "comments": brew.comments,
        "tags": _json(brew.tags),
        "extra_data": _json(brew.extra_data),
    }
    return [_spreadsheet_cell(row[column]) for column in BREW_HISTORY_COLUMNS]


def stream_brew_history_csv(session_factory: sessionmaker[Session]) -> Iterator[str]:
    query = (
        select(Brew)
        .options(
            joinedload(Brew.user).load_only(User.email, User.name),
            joinedload(Brew.bean),
            joinedload(Brew.equipment),
            selectinload(Brew.participations)
            .joinedload(BrewParticipation.user)
            .load_only(User.email, User.name),
        )
        .order_by(Brew.brewed_at, Brew.id)
        .execution_options(yield_per=250)
    )
    # The streaming body owns its session so it stays open for the lifetime of the download.
    with session_factory() as db, StringIO(newline="") as buffer:
        writer = csv.writer(buffer)
        writer.writerow(BREW_HISTORY_COLUMNS)
        for batch in db.scalars(query).partitions():
            writer.writerows(_brew_cells(brew) for brew in batch)
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate()
        if buffer.tell():
            yield buffer.getvalue()

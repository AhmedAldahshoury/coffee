import csv
import hashlib
import json
from datetime import datetime, timezone
from math import isfinite
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from coffee_backend.core.exceptions import ValidationError
from coffee_backend.db.models.brew import Brew
from coffee_backend.db.models.enums import BrewStatus
from coffee_backend.schemas.import_export import (
    CSVExportResult,
    CSVImportError,
    CSVImportRequest,
    CSVImportResult,
)
from coffee_backend.schemas.parameter_registry import METHOD_PARAMETER_REGISTRY
from coffee_backend.services.parameter_validation import validate_method_parameters

LEGACY_IMPORT_ALIASES: dict[str, dict[str, str]] = {
    "aeropress": {
        "coffee amount": "coffee_g",
        "grinder setting": "grind_size",
        "temperature": "water_temp",
        "brewing time": "brew_time_sec",
    }
}

LEGACY_EXTRA_DATA_KEYS = {"aeropress": {"brand", "pressing time", "anti-static water"}}
LEGACY_VARIANTS = {
    "aeropress": ("aeropress_standard", "aeropress_inverted"),
    "pourover": ("pourover_default",),
}


class ImportExportService:
    BATCH_SIZE = 250
    MAX_IMPORT_BYTES = 16 * 1024 * 1024

    def __init__(self, db: Session):
        self.db = db

    @staticmethod
    def _hash_payload(payload: dict[str, object]) -> str:
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    @staticmethod
    def _parse_param_value(value: str) -> object:
        if value.isascii() and value.isdecimal() and len(value) <= 16:
            return int(value)
        if value.isascii() and value.replace(".", "", 1).isdecimal() and len(value) <= 16:
            return float(value)
        return value

    def _import_row(
        self,
        user_id: UUID,
        method: str,
        preferred_variant: str | None,
        row: dict[str, str | None],
    ) -> tuple[dict[str, object], str]:
        variants = LEGACY_VARIANTS[method]
        variant = row.get("variant_id") or preferred_variant or variants[0]
        if variant not in variants or (
            preferred_variant is not None and variant != preferred_variant
        ):
            raise ValidationError(
                "Variant does not match the import method or requested variant",
                code="invalid_csv_variant",
                fields={"variant_id": "invalid variant"},
            )
        if row.get("method") not in (None, "", method):
            raise ValidationError(
                "Row method does not match the import method", code="invalid_csv_method"
            )
        if None in row or any(value is None for value in row.values()):
            raise ValidationError("Row has the wrong number of columns", code="invalid_csv_row")

        date_value = row.get("date")
        if date_value and date_value.endswith("Z"):
            date_value = date_value.removesuffix("Z") + "+00:00"
        try:
            parsed_date = datetime.fromisoformat(date_value or "")
            brewed_at = parsed_date.replace(tzinfo=parsed_date.tzinfo or timezone.utc).astimezone(
                timezone.utc
            )
        except (OverflowError, ValueError) as exc:
            raise ValidationError(
                "Date must be an ISO date or timestamp", code="invalid_csv_date"
            ) from exc
        score_value = row.get("score")
        try:
            score = float(score_value) if score_value else None
        except ValueError as exc:
            raise ValidationError("Score must be a number", code="invalid_csv_score") from exc
        if score is not None and (not isfinite(score) or not 0 <= score <= 10):
            raise ValidationError("Score must be between 0 and 10", code="invalid_csv_score")
        failed = (row.get("failed") or "").lower()
        if failed not in {"", "true", "false"}:
            raise ValidationError("Failed must be true, false, or blank", code="invalid_csv_status")

        known = {"date", "score", "failed", "comments", "method", "variant_id"}
        aliases = LEGACY_IMPORT_ALIASES.get(method, {})
        extra_keys = LEGACY_EXTRA_DATA_KEYS.get(method, set())
        schema = METHOD_PARAMETER_REGISTRY[method]
        params: dict[str, object] = {}
        extra_data: dict[str, object] = {}
        for raw_key, value in row.items():
            if raw_key in known or not value:
                continue
            parsed = self._parse_param_value(value)
            key = aliases.get(raw_key, raw_key)
            if key in schema:
                if key in params and params[key] != parsed:
                    raise ValidationError(
                        "Conflicting values for a parameter",
                        code="conflicting_csv_parameter",
                        fields={key: "supplied more than once"},
                    )
                params[key] = parsed
            elif raw_key in extra_keys or (raw_key.isalpha() and raw_key[:1].isupper()):
                extra_data[raw_key] = parsed
            else:
                raise ValidationError(
                    "Unknown parameter keys",
                    code="unknown_parameter_keys",
                    fields={raw_key: "unknown parameter"},
                )

        validate_method_parameters(method, params)
        # Match journals imported before source water was separated from brewing water.
        old_params = params.copy()
        if method == "aeropress" and row.get("anti-static water"):
            old_params["water_g"] = extra_data["anti-static water"]
        old_hash = self._hash_payload(
            {
                "user_id": str(user_id),
                "brewed_at": parsed_date.isoformat(),
                "parameters": old_params,
                "score": score,
            }
        )
        new_hash = self._hash_payload(
            {
                "user_id": str(user_id),
                "method": method,
                "variant_id": variant,
                "brewed_at": brewed_at.isoformat(),
                "parameters": params,
                "extra_data": extra_data,
                "score": score,
            }
        )
        return {
            "user_id": user_id,
            "method": method,
            "variant_id": variant,
            "parameters": params,
            "extra_data": extra_data or None,
            "brewed_at": brewed_at,
            "score": score,
            "status": BrewStatus.FAILED if failed == "true" else BrewStatus.OK,
            "comments": row.get("comments"),
            "import_hash": new_hash,
        }, old_hash

    def _save_batch(self, rows: list[dict[str, object]]) -> int:
        insert = (
            postgresql_insert if self.db.get_bind().dialect.name == "postgresql" else sqlite_insert
        )
        statement = (
            insert(Brew.__table__)
            .values(rows)
            .on_conflict_do_nothing(index_elements=["import_hash"])
            .returning(Brew.id)
        )
        inserted = len(self.db.scalars(statement).all())
        self.db.commit()
        return inserted

    def import_csv(self, user_id: UUID, request: CSVImportRequest) -> CSVImportResult:
        data_path = Path(request.data_path)
        try:
            if not data_path.is_file():
                raise ValidationError("Data file not found", code="data_file_not_found")
            if data_path.stat().st_size > self.MAX_IMPORT_BYTES:
                raise ValidationError("CSV exceeds the 16 MiB limit", code="csv_file_too_large")
        except OSError as exc:
            raise ValidationError("Could not read data file", code="csv_read_failed") from exc

        method = (request.method or data_path.name.split(".")[0]).strip().lower()
        if method not in LEGACY_VARIANTS:
            raise ValidationError("Unsupported CSV import method", code="invalid_csv_method")
        if request.variant_id is not None and request.variant_id not in LEGACY_VARIANTS[method]:
            raise ValidationError("Unsupported variant for the method", code="invalid_csv_variant")

        inserted = processed = 0
        errors: list[CSVImportError] = []
        pending: list[dict[str, object]] = []
        try:
            with data_path.open("r", encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle, strict=True)
                fields = reader.fieldnames or []
                if not fields or len(fields) != len(set(fields)) or "date" not in fields:
                    raise ValidationError(
                        "CSV requires unique headers and a date column", code="invalid_csv_header"
                    )
                for row_index, row in enumerate(reader, start=2):
                    processed += 1
                    try:
                        brew, old_hash = self._import_row(user_id, method, request.variant_id, row)
                    except ValidationError as exc:
                        errors.append(
                            CSVImportError(
                                row=row_index, detail=exc.detail, code=exc.code, fields=exc.fields
                            )
                        )
                        continue

                    existing = self.db.scalar(
                        select(Brew.id).where(
                            Brew.import_hash == old_hash,
                            Brew.method == method,
                            Brew.variant_id == brew["variant_id"],
                        )
                    )
                    if existing is not None:
                        continue
                    pending.append(brew)
                    if len(pending) >= self.BATCH_SIZE:
                        inserted += self._save_batch(pending)
                        pending.clear()
        except (UnicodeError, csv.Error) as exc:
            raise ValidationError("CSV could not be parsed", code="invalid_csv_format") from exc
        except OSError as exc:
            raise ValidationError("Could not read data file", code="csv_read_failed") from exc

        if pending:
            inserted += self._save_batch(pending)
        return CSVImportResult(
            processed=processed,
            inserted=inserted,
            imported=inserted,
            skipped=processed - inserted,
            error_count=len(errors),
            errors=errors,
        )

    def export_csv(self, user_id: UUID, out_dir: str) -> CSVExportResult:
        output = Path(out_dir)
        output.mkdir(parents=True, exist_ok=True)
        brews = list(
            self.db.scalars(select(Brew).where(Brew.user_id == user_id).order_by(Brew.brewed_at))
        )
        path = output / "brews.export.csv"
        with path.open("w", encoding="utf-8", newline="") as handle:
            fieldnames = [
                "id",
                "method",
                "variant_id",
                "profile_version",
                "brewed_at",
                "score",
                "status",
                "comments",
                "parameters",
                "extra_data",
            ]
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            for brew in brews:
                writer.writerow(
                    {
                        "id": brew.id,
                        "method": brew.method,
                        "variant_id": brew.variant_id,
                        "profile_version": brew.profile_version,
                        "brewed_at": brew.brewed_at.isoformat(),
                        "score": brew.score,
                        "status": (
                            brew.status.value if hasattr(brew.status, "value") else brew.status
                        ),
                        "comments": brew.comments,
                        "parameters": json.dumps(brew.parameters),
                        "extra_data": json.dumps(brew.extra_data),
                    }
                )
        return CSVExportResult(output_files=[str(path)])

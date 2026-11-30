from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from coffee_backend.core.exceptions import ConflictError, NotFoundError, ValidationError
from coffee_backend.db.locks import database_lock
from coffee_backend.db.models.brew import Brew
from coffee_backend.db.models.brew_participation import BrewParticipation
from coffee_backend.db.models.enums import BrewStatus
from coffee_backend.db.models.method_profile import MethodProfile
from coffee_backend.schemas.admin import OptunaLimitsPreview, OptunaLimitsUpdate, SearchRange
from coffee_backend.services.aeropress_journal import journal_observation_parameters
from coffee_backend.services.method_profile_service import (
    PROFILE_RECIPE_VARIANTS,
    MethodProfileService,
)
from coffee_backend.services.profile_parameters import validate_profile_parameters


def _invalid_range(name: str, reason: str) -> ValidationError:
    return ValidationError(
        "Invalid search range", code="invalid_optuna_limits", fields={name: reason}
    )


def _edit_range(spec: dict[str, object], limits: SearchRange) -> dict[str, object]:
    name = str(spec["name"])
    minimum, maximum, step = (
        Decimal(str(value)) for value in (limits.min, limits.max, limits.step)
    )
    if min(minimum, maximum) < 0 or (minimum == 0 and name not in {"stir_count", "grind_step"}):
        raise _invalid_range(name, "Use a positive minimum for this parameter")
    if maximum < minimum or step <= 0:
        raise _invalid_range(name, "Maximum must be at least the minimum and step must be positive")
    if maximum > 1_000_000 or step > 1_000_000 or step < Decimal("0.000001"):
        raise _invalid_range(name, "Use magnitudes up to 1,000,000 and a step of at least 0.000001")
    if (maximum - minimum) % step:
        raise _invalid_range(name, "Maximum must land on an increment from the minimum")
    convert = int if spec["type"] == "int" else float
    if convert is int and any(value != int(value) for value in (minimum, maximum, step)):
        raise _invalid_range(name, "Use whole numbers for this parameter")

    default = Decimal(str(spec["default"]))
    nearest = minimum + round((default - minimum) / step) * step
    return {
        **spec,
        "min": convert(minimum),
        "max": convert(maximum),
        "step": convert(step),
        "default": convert(max(minimum, min(maximum, nearest))),
    }


def _fits(profile: MethodProfile, brew: Brew) -> bool:
    try:
        journal_observation_parameters(profile, brew)
    except ValidationError:
        return False
    return True


class OptunaSettingsService:
    def __init__(self, db: Session):
        self.db = db
        self.profiles = MethodProfileService(db)

    def _proposal(
        self, method: str, variant: str, payload: OptunaLimitsUpdate
    ) -> tuple[MethodProfile, MethodProfile]:
        if (method, variant) not in PROFILE_RECIPE_VARIANTS:
            raise NotFoundError("Method variant not found", code="unsupported_method_variant")
        current = self.profiles.get_profile(method, variant)
        if payload.expected_version != current.schema_version:
            raise ConflictError(
                "The search limits changed. Reload the current ranges and preview again.",
                code="optuna_limits_changed",
            )
        editable = {
            str(spec["name"]) for spec in current.parameters if spec["type"] in {"int", "float"}
        }
        unknown = payload.limits.keys() - editable
        if unknown:
            raise ValidationError(
                "This profile does not have some of the requested numeric parameters",
                code="invalid_optuna_limits",
                fields=dict.fromkeys(unknown, "unknown numeric parameter"),
            )
        parameters = []
        for spec in current.parameters:
            change = payload.limits.get(str(spec["name"]))
            parameters.append(_edit_range(spec, change) if change is not None else spec.copy())
        if parameters == current.parameters:
            return current, current

        proposed = MethodProfile(
            method_id=method,
            variant_id=variant,
            schema_version=current.schema_version + 1,
            base_version=current.schema_version,
            parameters=parameters,
        )
        possible = [
            {str(spec["name"]): spec.get(bound, spec["default"]) for spec in parameters}
            for bound in ("min", "max")
        ]
        minimum, maximum = possible
        if method == "v60":
            if maximum["bloom_ratio"] >= minimum["ratio"]:
                raise _invalid_range(
                    "bloom_ratio", "Maximum bloom ratio must be below minimum ratio"
                )
            if maximum["bloom_s"] + maximum["pours"] > minimum["total_time_s"]:
                raise _invalid_range(
                    "total_time_s", "Allow time to bloom and at least one second per pour"
                )
        for values in possible:
            validate_profile_parameters(proposed, values)
        return current, proposed

    def preview(
        self, method: str, variant: str, payload: OptunaLimitsUpdate
    ) -> OptunaLimitsPreview:
        current, proposed = self._proposal(method, variant, payload)
        versions = self.profiles.compatible_versions(proposed)
        brews = self.db.scalars(
            select(Brew).where(
                Brew.method == method,
                Brew.variant_id == variant,
                Brew.status == BrewStatus.OK,
                Brew.profile_version.in_(versions),
                or_(
                    Brew.score.is_not(None),
                    Brew.taster_scores.is_not(None),
                    Brew.participations.any(BrewParticipation.score.is_not(None)),
                ),
            )
        )
        total = current_compatible = proposed_compatible = 0
        for brew in brews:
            total += 1
            current_compatible += _fits(current, brew)
            proposed_compatible += _fits(proposed, brew)
        return OptunaLimitsPreview(
            current_version=current.schema_version,
            proposed_version=proposed.schema_version,
            scored_brews=total,
            current_compatible=current_compatible,
            proposed_compatible=proposed_compatible,
        )

    def publish(self, method: str, variant: str, payload: OptunaLimitsUpdate) -> MethodProfile:
        with database_lock(self.db, "optuna-settings", f"{method}/{variant}"):
            current, proposed = self._proposal(method, variant, payload)
            if proposed is not current:
                self.db.add(proposed)
                self.db.commit()
                self.db.refresh(proposed)
            return proposed

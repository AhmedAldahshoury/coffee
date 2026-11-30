from math import isclose, isfinite

from coffee_backend.core.exceptions import ValidationError
from coffee_backend.db.models.method_profile import MethodProfile


def _validate_param_against_spec(spec: dict[str, object], value: object) -> None:
    name = str(spec["name"])
    ptype = str(spec["type"])

    if ptype == "int":
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValidationError(
                f"Invalid value for '{name}': expected int",
                code="invalid_suggested_params",
                fields={name: "expected int"},
            )
        min_v = int(spec["min"])
        max_v = int(spec["max"])
        step = int(spec.get("step") or 1)
        if value < min_v or value > max_v or ((value - min_v) % step != 0):
            raise ValidationError(
                f"Invalid value for '{name}': must be between {min_v} and {max_v} with step {step}",
                code="invalid_suggested_params",
                fields={name: f"between {min_v}-{max_v} step {step}"},
            )
        return

    if ptype == "float":
        if not isinstance(value, (float, int)) or isinstance(value, bool):
            raise ValidationError(
                f"Invalid value for '{name}': expected number",
                code="invalid_suggested_params",
                fields={name: "expected number"},
            )
        if isinstance(value, float) and not isfinite(value):
            raise ValidationError(
                f"Invalid value for '{name}': expected finite number",
                code="invalid_suggested_params",
                fields={name: "expected finite number"},
            )
        min_v = float(spec["min"])
        max_v = float(spec["max"])
        if not min_v <= value <= max_v:
            raise ValidationError(
                f"Invalid value for '{name}': must be between {min_v} and {max_v}",
                code="invalid_suggested_params",
                fields={name: f"between {min_v}-{max_v}"},
            )
        step = spec.get("step")
        if step is not None:
            f_value = float(value)
            step_v = float(step)
            remainder = (f_value - min_v) / step_v
            if not isclose(remainder, round(remainder), abs_tol=1e-9):
                raise ValidationError(
                    (
                        f"Invalid value for '{name}': {f_value} must follow step {step_v} "
                        f"from {min_v}"
                    ),
                    code="invalid_suggested_params",
                    fields={name: f"step {step_v} from {min_v}"},
                )
        return

    if ptype == "bool":
        if not isinstance(value, bool):
            raise ValidationError(
                f"Invalid value for '{name}': expected bool",
                code="invalid_suggested_params",
                fields={name: "expected bool"},
            )
        return

    if ptype in {"enum", "categorical"}:
        choices = spec.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ValidationError(
                f"Parameter '{name}' enum/categorical requires non-empty choices",
                code="invalid_method_profile",
            )
        if value not in choices:
            raise ValidationError(
                f"Invalid value for '{name}': choose one of {choices}",
                code="invalid_suggested_params",
                fields={name: f"one of {choices}"},
            )
        return

    raise ValidationError(
        f"Unsupported parameter type '{ptype}' for '{name}'",
        code="invalid_method_profile",
    )


def _validate_hard_caps(profile: MethodProfile, params: dict[str, object]) -> None:
    if profile.method_id == "v60" and "total_time_s" in params:
        value = params["total_time_s"]
        if not isinstance(value, int):
            raise ValidationError(
                "Invalid value for 'total_time_s': expected int",
                code="invalid_suggested_params",
                fields={"total_time_s": "expected int"},
            )
        if not (120 <= value <= 300):
            raise ValidationError(
                "Invalid value for 'total_time_s': must be within hard cap 120-300 seconds",
                code="invalid_suggested_params",
                fields={"total_time_s": "hard cap 120-300"},
            )

    if profile.method_id == "aeropress" and profile.base_version is None and "plunge_s" in params:
        value = params["plunge_s"]
        if not isinstance(value, int):
            raise ValidationError(
                "Invalid value for 'plunge_s': expected int",
                code="invalid_suggested_params",
                fields={"plunge_s": "expected int"},
            )
        if value > 60:
            raise ValidationError(
                "Invalid value for 'plunge_s': must be <= 60 seconds hard cap",
                code="invalid_suggested_params",
                fields={"plunge_s": "hard cap <= 60"},
            )


def validate_profile_parameters(
    profile: MethodProfile,
    params: dict[str, object],
    *,
    fill_defaults: bool = False,
    allow_missing: frozenset[str] = frozenset(),
) -> dict[str, object]:
    """Validate parameters against the profile without modifying the inputs."""
    definitions = {str(spec["name"]): spec for spec in profile.parameters}
    unknown = sorted(key for key in params if key not in definitions)
    if unknown:
        raise ValidationError(
            "Unknown parameters for this method profile",
            code="invalid_suggested_params",
            fields=dict.fromkeys(unknown, "unknown parameter for profile"),
        )

    validated = params.copy()
    for key, spec in definitions.items():
        if key not in validated:
            if key in allow_missing:
                continue
            if not fill_defaults or "default" not in spec:
                raise ValidationError(
                    f"Missing parameter '{key}'",
                    code="invalid_suggested_params",
                    fields={key: "missing parameter"},
                )
            validated[key] = spec["default"]
        _validate_param_against_spec(spec, validated[key])

    _validate_hard_caps(profile, validated)
    return validated

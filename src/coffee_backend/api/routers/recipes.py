import json
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from coffee_backend.api.deps import get_current_user
from coffee_backend.core.exceptions import ValidationError
from coffee_backend.db.models.recipe import Recipe
from coffee_backend.db.models.user import User
from coffee_backend.db.session import get_db
from coffee_backend.schemas.recipe import (
    ProfileRecipeRenderResponse,
    RecipeCreate,
    RecipeRead,
    RecipeRenderResponse,
    RecipeStep,
)
from coffee_backend.services.method_profile_service import (
    PROFILE_RECIPE_VARIANTS,
    MethodProfileService,
)
from coffee_backend.services.profile_parameters import validate_profile_parameters

router = APIRouter(prefix="/recipes", tags=["recipes"])


@router.post("", response_model=RecipeRead)
def create_recipe(
    payload: RecipeCreate,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> Recipe:
    row = Recipe(user_id=user.id, **payload.model_dump())
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@router.get("", response_model=list[RecipeRead] | dict[str, object])
def list_recipes(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    page: Annotated[int | None, Query(ge=1)] = None,
    page_size: Annotated[int | None, Query(ge=1, le=100)] = None,
    include_total: bool = False,
) -> list[Recipe] | dict[str, object]:
    query = select(Recipe).where(Recipe.user_id == user.id)

    if (page is None) != (page_size is None):
        page = page or 1
        page_size = page_size or 20

    total = None
    if include_total:
        total = (
            db.scalar(select(func.count()).select_from(Recipe).where(Recipe.user_id == user.id))
            or 0
        )

    if page is not None and page_size is not None:
        query = query.offset((page - 1) * page_size).limit(page_size)
        items = list(db.scalars(query))
        return {"items": items, "page": page, "page_size": page_size, "total": total}

    return list(db.scalars(query))


def _parse_recipe_params(raw: str | None, query_params: list[str] | None) -> dict[str, object]:
    if raw:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValidationError("params must be valid JSON", code="invalid_params") from exc
        if not isinstance(parsed, dict):
            raise ValidationError("params must be a JSON object", code="invalid_params")
        return parsed

    values: dict[str, object] = {}
    for entry in query_params or []:
        if "=" not in entry:
            raise ValidationError("Each param entry must be key=value", code="invalid_params")
        key, value = entry.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            raise ValidationError("Param key cannot be empty", code="invalid_params")
        try:
            values[key] = int(value)
        except ValueError:
            try:
                values[key] = float(value)
            except ValueError:
                values[key] = value
    return values


def _render_v60(variant_id: str, params: dict[str, object]) -> RecipeRenderResponse:
    dose = Decimal(str(params["dose_g"]))
    ratio = Decimal(str(params["ratio"]))
    bloom_ratio = Decimal(str(params["bloom_ratio"]))
    bloom_s = int(params["bloom_s"])
    pours = int(params["pours"])
    total_time = int(params["total_time_s"])

    total_water = round(dose * ratio, 2)
    bloom_water = round(dose * bloom_ratio)
    remaining_water = total_water - bloom_water
    pulse_window = total_time - bloom_s

    steps: list[RecipeStep] = [
        RecipeStep(
            text=f"Bloom: pour {bloom_water}g water and wait {bloom_s}s.",
            timer_seconds=bloom_s,
        )
    ]
    previous_seconds = bloom_s
    for i in range(1, pours + 1):
        seconds = bloom_s + (pulse_window * i // pours)
        if i == pours:
            target = format(total_water.normalize(), "f")
        else:
            target = str(bloom_water + round(remaining_water * i / pours))
        steps.append(
            RecipeStep(
                text=f"Pour pulse {i}: add water to ~{target}g total by {seconds}s.",
                timer_seconds=seconds - previous_seconds,
            )
        )
        previous_seconds = seconds

    return RecipeRenderResponse(
        title=f"V60 ({variant_id})",
        equipment=["V60 dripper", "Filter", "Gooseneck kettle", "Scale", "Timer"],
        steps=steps,
    )


def _render_aeropress(variant_id: str, params: dict[str, object]) -> RecipeRenderResponse:
    water = int(params["water_g"])
    stir = int(params["stir_count"])
    steep = int(params["steep_s"])
    plunge = int(params["plunge_s"])

    steps: list[RecipeStep] = []
    inverted = variant_id == "aeropress_inverted"
    if inverted:
        steps.append(RecipeStep(text="Insert the plunger and stand the AeroPress upside down."))
    steps.extend(
        [
            RecipeStep(text=f"Add {water}g water to the chamber."),
            RecipeStep(text=f"Stir {stir} times to evenly saturate grounds."),
            RecipeStep(text=f"Steep for {steep}s.", timer_seconds=steep),
        ]
    )
    if inverted:
        steps.append(RecipeStep(text="Attach the filter cap and flip the AeroPress onto a mug."))
    steps.append(RecipeStep(text=f"Plunge gently for {plunge}s.", timer_seconds=plunge))
    return RecipeRenderResponse(
        title=f"Aeropress ({variant_id})",
        equipment=["Aeropress", "Filter", "Kettle", "Scale", "Stirrer", "Timer"],
        steps=steps,
    )


@router.get("/render", response_model=ProfileRecipeRenderResponse)
def render_recipe(
    method_id: Annotated[str, Query()],
    variant_id: Annotated[str, Query()],
    db: Annotated[Session, Depends(get_db)],
    params: Annotated[
        str | None,
        Query(
            description="JSON object string of recipe params",
            examples=[
                '{"dose_g":15,"ratio":16.5,"bloom_ratio":2.5,"bloom_s":30,"pours":3,"total_time_s":180}'
            ],
        ),
    ] = None,
    param: Annotated[
        list[str] | None,
        Query(description="Repeatable key=value params", examples=["water_g=220", "steep_s=75"]),
    ] = None,
    profile_version: Annotated[int | None, Query(ge=1)] = None,
) -> ProfileRecipeRenderResponse:
    parsed_params = _parse_recipe_params(params, param)
    method = method_id.strip().lower()

    if method not in {"aeropress", "v60"}:
        raise ValidationError("Unsupported method for recipe rendering", code="unsupported_method")
    if (method, variant_id) not in PROFILE_RECIPE_VARIANTS:
        raise ValidationError(
            "Unsupported variant for recipe rendering",
            code="unsupported_method_variant",
        )

    profile = MethodProfileService(db).get_profile(method, variant_id, profile_version)
    parameters = validate_profile_parameters(profile, parsed_params, fill_defaults=True)
    render = _render_v60 if method == "v60" else _render_aeropress
    recipe = render(variant_id, parameters)
    return ProfileRecipeRenderResponse(
        **recipe.model_dump(), profile_version=profile.schema_version, parameters=parameters
    )

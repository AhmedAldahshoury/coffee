from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from coffee_backend.api.deps import get_current_user
from coffee_backend.db.models.user import User
from coffee_backend.db.session import get_db
from coffee_backend.schemas.brew import BestRecipeResponse, TastingRecipes
from coffee_backend.schemas.tasting import TasterNames
from coffee_backend.services.analytics_service import AnalyticsService

router = APIRouter(prefix="/analytics", tags=["analytics"])


@router.get("/best")
def best(
    user: Annotated[User, Depends(get_current_user)], db: Annotated[Session, Depends(get_db)]
) -> dict[str, dict[str, float | str]]:
    return AnalyticsService(db).best_per_method(user.id)


@router.get("/trend")
def trend(
    user: Annotated[User, Depends(get_current_user)], db: Annotated[Session, Depends(get_db)]
) -> list[dict[str, float | str]]:
    return AnalyticsService(db).score_trend(user.id)


@router.get("/best-recipe")
def best_recipe(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    method_id: str,
    variant_id: str,
    bean_id: UUID | None = None,
    equipment_id: UUID | None = None,
) -> BestRecipeResponse:
    """Get the highest-rated saved recipe in one exact context."""
    return AnalyticsService(db).best_recipe(user.id, method_id, variant_id, bean_id, equipment_id)


@router.get("/tasting-recipes")
def tasting_recipes(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    method_id: str,
    variant_id: str,
    tasters: Annotated[TasterNames, Query(min_length=1)],
    bean_id: UUID | None = None,
    equipment_id: UUID | None = None,
) -> TastingRecipes:
    return AnalyticsService(db).tasting_recipes(
        user.id, method_id, variant_id, bean_id, equipment_id, tasters
    )


@router.get("/member-recipes")
def member_recipes(
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    method_id: str,
    variant_id: str,
    member_ids: Annotated[list[UUID], Query(min_length=1, max_length=12)],
    bean_id: UUID | None = None,
    equipment_id: UUID | None = None,
) -> TastingRecipes:
    return AnalyticsService(db).member_recipes(
        user.id, method_id, variant_id, bean_id, equipment_id, member_ids
    )

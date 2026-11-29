from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from coffee_backend.schemas.common import TimestampedSchema


class BrewCreate(BaseModel):
    bean_id: UUID | None = None
    recipe_id: UUID | None = None
    equipment_id: UUID | None = None
    method: str
    variant_id: str | None = None
    profile_version: int | None = Field(
        default=None, ge=1, strict=True, description="Schema version of the brew method profile."
    )
    parameters: dict[str, object] = Field(default_factory=dict)
    brewed_at: datetime
    score: float | None = None
    status: Literal["ok", "failed"] = "ok"
    comments: str | None = None
    tags: list[str] | None = None
    extra_data: dict[str, object] | None = None


class BrewRead(TimestampedSchema, BrewCreate):
    pass


class BrewListResponse(BaseModel):
    items: list[BrewRead]
    page: int
    page_size: int
    total: int | None = None


class BestRecipeResponse(BaseModel):
    brew: BrewRead | None
    repeat_count: int
    score_stddev: float | None

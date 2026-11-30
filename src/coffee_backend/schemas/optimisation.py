from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field

from coffee_backend.schemas.common import TimestampedSchema
from coffee_backend.schemas.tasting import TasterNames, TasterScores, TasteScore


class StudyRequest(BaseModel):
    method_id: str
    variant_id: str | None = None
    bean_id: UUID | None = None
    equipment_id: UUID | None = None
    profile_version: int | None = Field(default=None, ge=1, strict=True)
    tasters: TasterNames = Field(default_factory=list)
    member_ids: list[UUID] = Field(default_factory=list, max_length=12)


class StudyContextRead(BaseModel):
    study_key: str
    method_id: str
    variant_id: str
    bean_id: UUID | None = None
    equipment_id: UUID | None = None
    profile_version: int
    tasters: list[str] = Field(default_factory=list)
    member_ids: list[UUID] = Field(default_factory=list)


class SuggestionRead(TimestampedSchema):
    user_id: UUID
    brew_id: UUID | None = None
    study_key: str
    trial_number: int
    method_id: str
    variant_id: str
    bean_id: UUID | None = None
    equipment_id: UUID | None = None
    tasters: list[str] = Field(default_factory=list)
    member_ids: list[UUID] = Field(default_factory=list)
    profile_version: int | None = Field(
        default=None, ge=1, strict=True, description="Schema version of the suggested recipe."
    )
    suggested_params: dict[str, object]
    actual_params: dict[str, object] | None = None
    status: str
    feedback_status: Literal["pending", "scored", "ineligible"] | None = None
    credited_trial_number: int | None = None


class SuggestRequest(StudyRequest):
    locked_params: dict[str, object] = Field(default_factory=dict)
    repeat_brew_id: UUID | None = None


class ApplySuggestionRequest(BaseModel):
    brew_id: UUID
    score: float | None = None
    failed: bool = False


class SubmitSuggestionRequest(BaseModel):
    parameters: dict[str, object]
    brewed_at: AwareDatetime
    score: float | None = Field(default=None, ge=0, le=10, allow_inf_nan=False)
    failed: bool = False
    comments: str | None = None
    profile_version: int | None = Field(default=None, ge=1, strict=True)
    taster_scores: TasterScores = Field(default_factory=dict, max_length=12)
    member_scores: dict[UUID, TasteScore] = Field(default_factory=dict, max_length=12)


class OptimisationInsight(BaseModel):
    study_key: str
    trial_count: int
    parameter_importance: dict[str, float]
    generated_at: datetime


class WarmStartRequest(StudyRequest):
    limit: int | None = Field(
        default=None, ge=1, le=500, description="Newest brews to scan. Defaults to 100."
    )


class WarmStartSkip(BaseModel):
    brew_id: UUID
    reason: str


class WarmStartResponse(BaseModel):
    study_key: str
    scanned: int
    added: int
    skipped: int
    skip_reasons: list[WarmStartSkip] = Field(default_factory=list)

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from coffee_backend.schemas.common import TimestampedSchema
from coffee_backend.schemas.user import NewPassword, UserRead, UserRole


class AccountAccess(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: UserRole | None = None
    is_active: bool | None = None


class AdminUserRead(UserRead):
    is_active: bool


class AdminUserCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    name: str | None = Field(default=None, max_length=80)


class TemporaryPasswordIssued(BaseModel):
    user_id: UUID
    email: EmailStr
    temporary_password: str = Field(repr=False)
    expires_at: datetime


class AdminUserPage(BaseModel):
    items: list[AdminUserRead]
    total: int


class AccountInvitationCreate(BaseModel):
    email: EmailStr


class AccountInvitationRead(TimestampedSchema):
    email: EmailStr
    expires_at: datetime


class AccountInvitationIssued(AccountInvitationRead):
    token: str


class AccountInvitationAccept(BaseModel):
    token: str = Field(min_length=32, max_length=128)
    password: NewPassword
    name: str | None = Field(default=None, max_length=80)


RangeNumber = int | Annotated[float, Field(allow_inf_nan=False)]


class SearchRange(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    min: RangeNumber
    max: RangeNumber
    step: RangeNumber


class OptunaLimitsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1)
    limits: dict[str, SearchRange]


class OptunaLimitsPreview(BaseModel):
    current_version: int
    proposed_version: int
    scored_brews: int
    current_compatible: int
    proposed_compatible: int


class JournalScoreCorrection(BaseModel):
    record: int = Field(ge=2)
    column: str = Field(min_length=1, max_length=255)
    score: float = Field(ge=0, le=10, allow_inf_nan=False)


class AdminJournalRequest(BaseModel):
    owner_id: UUID
    mapping: dict[str, UUID] = Field(default_factory=dict, max_length=100)
    corrections: list[JournalScoreCorrection] = Field(default_factory=list, max_length=100)
    action: Literal["preview", "import"]


class AdminJournalResult(BaseModel):
    brews: int
    failed: int
    ratings: int
    unfinished: int
    compatible: int
    created: int | None = None

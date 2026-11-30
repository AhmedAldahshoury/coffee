from typing import Annotated, Literal

from pydantic import BaseModel, EmailStr, Field

from coffee_backend.schemas.common import TimestampedSchema

UserRole = Literal["member", "admin"]
NewPassword = Annotated[str, Field(min_length=8, max_length=128)]


class UserCreate(BaseModel):
    email: EmailStr
    password: str
    name: str | None = None


class UserLogin(BaseModel):
    email: EmailStr
    password: str


class UserRead(TimestampedSchema):
    email: EmailStr
    name: str | None = None
    role: UserRole


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class PasswordSetupResponse(BaseModel):
    password_setup_token: str = Field(repr=False)
    password_change_required: Literal[True] = True


class NewPasswordRequest(BaseModel):
    new_password: NewPassword


class PasswordChange(NewPasswordRequest):
    current_password: str

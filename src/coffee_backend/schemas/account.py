from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, EmailStr, StringConstraints

from coffee_backend.schemas.common import BaseSchema


class BrewTaster(BaseSchema):
    id: UUID
    email: EmailStr
    name: str | None


class ProfileRead(BrewTaster):
    has_photo: bool


class ProfileUpdate(BaseModel):
    name: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)] | None
    ) = None


class MemberInvite(BaseModel):
    email: EmailStr


class ConnectionRead(BaseModel):
    id: UUID
    member: ProfileRead


class ConnectionsRead(BaseModel):
    members: list[ConnectionRead]
    incoming: list[ConnectionRead]

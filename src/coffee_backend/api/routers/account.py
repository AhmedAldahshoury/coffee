from datetime import datetime, timezone
from io import BytesIO
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Response, UploadFile
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from coffee_backend.api.deps import get_current_user
from coffee_backend.core.exceptions import NotFoundError, ValidationError
from coffee_backend.db.models.member_connection import MemberConnection
from coffee_backend.db.models.user import User
from coffee_backend.db.session import get_db
from coffee_backend.schemas.account import (
    BrewTaster,
    ConnectionRead,
    ConnectionsRead,
    MemberInvite,
    ProfileRead,
    ProfileUpdate,
)
from coffee_backend.services.shared_brews import tasting_accounts

router = APIRouter(prefix="/account", tags=["account"])
CurrentUser = Annotated[User, Depends(get_current_user)]
Database = Annotated[Session, Depends(get_db)]
PHOTO_LIMIT = 48 * 1024


def _profile(user: User) -> ProfileRead:
    return ProfileRead(
        id=user.id, email=user.email, name=user.name, has_photo=user.profile_photo is not None
    )


@router.get("")
def get_profile(user: CurrentUser) -> ProfileRead:
    return _profile(user)


@router.patch("")
def update_profile(payload: ProfileUpdate, user: CurrentUser, db: Database) -> ProfileRead:
    if "name" in payload.model_fields_set:
        user.name = payload.name
        db.commit()
    return _profile(user)


@router.put("/photo")
def save_photo(user: CurrentUser, db: Database, file: Annotated[UploadFile, File()]) -> ProfileRead:
    raw = file.file.read(PHOTO_LIMIT + 1)
    if len(raw) > PHOTO_LIMIT:
        raise ValidationError("Photo must be no larger than 48 KB", code="photo_too_large")
    try:
        with Image.open(BytesIO(raw), formats=["JPEG", "PNG", "WEBP"]) as image:
            if max(image.size) > 2048:
                raise ValidationError("Photo dimensions are too large", code="invalid_photo")
            clean = ImageOps.exif_transpose(image).convert("RGB")
            clean.thumbnail((256, 256))
            output = BytesIO()
            clean.save(output, format="JPEG", quality=85)
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise ValidationError(
            "Choose a valid JPEG, PNG, or WebP photo", code="invalid_photo"
        ) from exc
    user.profile_photo = output.getvalue()
    db.commit()
    return _profile(user)


@router.delete("/photo")
def remove_photo(user: CurrentUser, db: Database) -> ProfileRead:
    user.profile_photo = None
    db.commit()
    return _profile(user)


def _photo(user: User) -> Response:
    if user.profile_photo is None:
        raise NotFoundError("Photo not found", code="photo_not_found")
    return Response(
        user.profile_photo,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/photo")
def get_photo(user: CurrentUser) -> Response:
    return _photo(user)


def _pair(db: Session, user_id: UUID, other_id: UUID) -> MemberConnection | None:
    member_a, member_b = sorted((user_id, other_id))
    return db.scalar(
        select(MemberConnection).where(
            MemberConnection.member_a_id == member_a, MemberConnection.member_b_id == member_b
        )
    )


@router.get("/members/{member_id}/photo")
def get_member_photo(member_id: UUID, user: CurrentUser, db: Database) -> Response:
    connection = _pair(db, user.id, member_id)
    member = db.get(User, member_id) if connection and connection.accepted_at else None
    if member is None or not member.is_active:
        raise NotFoundError("Photo not found", code="photo_not_found")
    return _photo(member)


@router.get("/connections")
def get_connections(user: CurrentUser, db: Database) -> ConnectionsRead:
    rows = db.scalars(
        select(MemberConnection)
        .where(
            or_(MemberConnection.member_a_id == user.id, MemberConnection.member_b_id == user.id)
        )
        .order_by(MemberConnection.created_at, MemberConnection.id)
    )
    response = ConnectionsRead(members=[], incoming=[])
    for connection in rows:
        if connection.accepted_at is None and connection.requested_by_id == user.id:
            continue
        other_id = (
            connection.member_b_id if connection.member_a_id == user.id else connection.member_a_id
        )
        member = db.get(User, other_id)
        if member is None or not member.is_active:
            continue
        profile = _profile(member)
        if connection.accepted_at is None:
            profile.has_photo = False
        entry = ConnectionRead(id=connection.id, member=profile)
        (response.members if connection.accepted_at else response.incoming).append(entry)
    return response


@router.get("/brew-tasters", response_model=list[BrewTaster])
def list_brew_tasters(user: CurrentUser, db: Database) -> list[User]:
    return list(db.scalars(tasting_accounts(db, user.id).order_by(User.email)))


@router.post("/invitations", status_code=204)
def invite_member(payload: MemberInvite, user: CurrentUser, db: Database) -> Response:
    member_id = db.scalar(
        select(User.id).where(User.email == payload.email, User.is_active.is_(True))
    )
    user_id = user.id
    if member_id is None or member_id == user_id or _pair(db, user_id, member_id):
        return Response(status_code=204)
    member_a, member_b = sorted((user_id, member_id))
    db.add(MemberConnection(member_a_id=member_a, member_b_id=member_b, requested_by_id=user_id))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if _pair(db, user_id, member_id) is None:
            raise
    return Response(status_code=204)


def _own_connection(db: Session, user: User, connection_id: UUID) -> MemberConnection:
    connection = db.get(MemberConnection, connection_id)
    if connection is None or user.id not in (connection.member_a_id, connection.member_b_id):
        raise NotFoundError("Connection not found", code="connection_not_found")
    return connection


@router.post("/connections/{connection_id}/accept", status_code=204)
def accept_invitation(connection_id: UUID, user: CurrentUser, db: Database) -> Response:
    connection = _own_connection(db, user, connection_id)
    if connection.requested_by_id == user.id:
        raise NotFoundError("Invitation not found", code="connection_not_found")
    if connection.accepted_at is None:
        connection.accepted_at = datetime.now(timezone.utc)
        db.commit()
    return Response(status_code=204)


@router.delete("/connections/{connection_id}", status_code=204)
def remove_connection(connection_id: UUID, user: CurrentUser, db: Database) -> Response:
    db.delete(_own_connection(db, user, connection_id))
    db.commit()
    return Response(status_code=204)

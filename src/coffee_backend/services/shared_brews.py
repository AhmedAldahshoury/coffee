from uuid import UUID

from sqlalchemy import Select, case, func, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.expression import ColumnElement

from coffee_backend.core.exceptions import ForbiddenError, NotFoundError
from coffee_backend.db.models.bean import Bean
from coffee_backend.db.models.brew import Brew
from coffee_backend.db.models.brew_participation import BrewParticipation
from coffee_backend.db.models.equipment import Equipment
from coffee_backend.db.models.member_connection import MemberConnection
from coffee_backend.db.models.user import User
from coffee_backend.schemas.brew import BrewRead


def tasting_accounts(
    db: Session,
    host_id: UUID,
    *,
    actor_id: UUID | None = None,
    include_inactive: bool = False,
) -> Select[tuple[User]]:
    actor = actor_id or host_id
    admin = db.scalar(
        select(User.id).where(
            User.id == actor,
            User.role == "admin",
            User.is_active.is_(True),
            User.temporary_password_expires_at.is_(None),
        )
    )
    accounts = select(User)
    if not include_inactive:
        accounts = accounts.where(User.is_active.is_(True))
    if admin is not None:
        return accounts
    if actor != host_id:
        raise ForbiddenError("Administrator access is required", code="admin_required")

    other = case(
        (
            MemberConnection.member_a_id == host_id,
            MemberConnection.member_b_id,
        ),
        else_=MemberConnection.member_a_id,
    )
    connected = select(other).where(
        or_(MemberConnection.member_a_id == host_id, MemberConnection.member_b_id == host_id),
        MemberConnection.accepted_at.is_not(None),
    )
    return accounts.where(or_(User.id == host_id, User.id.in_(connected)))


def require_tasting_members(
    db: Session,
    host_id: UUID,
    member_ids: list[UUID],
    *,
    actor_id: UUID | None = None,
    include_inactive: bool = False,
) -> None:
    requested = set(member_ids) - {host_id}
    if not requested and actor_id in (None, host_id):
        return
    accounts = tasting_accounts(db, host_id, actor_id=actor_id, include_inactive=include_inactive)
    allowed = accounts.with_only_columns(User.id).where(User.id.in_(requested))
    if set(db.scalars(allowed)) != requested:
        raise NotFoundError(
            "Some participants are unavailable or unconnected", code="member_not_connected"
        )


def visible_brew(viewer_id: UUID) -> ColumnElement[bool]:
    return or_(
        Brew.user_id == viewer_id,
        Brew.participations.any(BrewParticipation.user_id == viewer_id),
    )


def require_brew_reference(
    db: Session, model: type[Bean] | type[Equipment], viewer_id: UUID, reference_id: UUID | None
) -> None:
    if reference_id is None:
        return
    reference = Brew.bean_id if model is Bean else Brew.equipment_id
    shared = (
        select(Brew.id)
        .where(
            reference == reference_id,
            Brew.participations.any(BrewParticipation.user_id == viewer_id),
        )
        .exists()
    )
    found = db.scalar(
        select(model.id).where(model.id == reference_id, or_(model.user_id == viewer_id, shared))
    )
    if found is None:
        raise NotFoundError("Referenced resource not found", code="reference_not_found")


def personal_score(viewer_id: UUID):
    participation = (
        select(BrewParticipation.score)
        .where(BrewParticipation.brew_id == Brew.id, BrewParticipation.user_id == viewer_id)
        .correlate(Brew)
        .scalar_subquery()
    )
    return func.coalesce(participation, case((Brew.user_id == viewer_id, Brew.score)))


def brew_view(brew: Brew, viewer_id: UUID) -> BrewRead:
    view = BrewRead.model_validate(brew)
    is_host = brew.user_id == viewer_id
    participants = [row for row in brew.participations if is_host or row.user_id == viewer_id]
    if participants:
        view.member_scores = {row.user_id: row.score for row in participants}
        view.member_names = {row.user_id: row.user.name or row.user.email for row in participants}
        view.score = next((row.score for row in participants if row.user_id == viewer_id), None)
    if not is_host:
        view.comments = None
        view.tags = None
        view.extra_data = None
        view.taster_scores = None
        view.recipe_id = None
    return view

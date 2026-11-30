from datetime import datetime, timedelta, timezone
from hashlib import sha256
from secrets import token_urlsafe
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from coffee_backend.core.config import Settings
from coffee_backend.core.exceptions import ConflictError, ForbiddenError, NotFoundError
from coffee_backend.core.security import hash_password
from coffee_backend.db.locks import database_lock
from coffee_backend.db.models.user import User
from coffee_backend.db.models.user_invitation import UserInvitation
from coffee_backend.schemas.admin import AccountAccess, AccountInvitationAccept


class AccountAdminService:
    def __init__(self, db: Session):
        self.db = db

    def _pending_invitations(self):
        return select(UserInvitation).where(
            UserInvitation.used_at.is_(None),
            UserInvitation.revoked_at.is_(None),
            UserInvitation.expires_at > datetime.now(timezone.utc),
        )

    def list_invitations(self) -> list[UserInvitation]:
        return list(
            self.db.scalars(self._pending_invitations().order_by(UserInvitation.created_at.desc()))
        )

    def _require_current_admin(self, admin_id: UUID) -> None:
        user = self.db.get(User, admin_id, populate_existing=True)
        if user is None or not user.is_active or user.role != "admin":
            raise ForbiddenError("Administrator access is required", code="admin_required")

    def change_access(self, admin_id: UUID, target_id: UUID, access: AccountAccess) -> User:
        with database_lock(self.db, "account-admin", "users"):
            self._require_current_admin(admin_id)
            target = self.db.get(User, target_id, populate_existing=True)
            if target is None:
                raise NotFoundError("User not found", code="user_not_found")
            role = access.role or target.role
            active = target.is_active if access.is_active is None else access.is_active
            losing_admin = (
                target.role == "admin" and target.is_active and (role != "admin" or not active)
            )
            if losing_admin:
                remaining = self.db.scalar(
                    select(User.id)
                    .where(User.role == "admin", User.is_active.is_(True), User.id != target.id)
                    .limit(1)
                )
                if remaining is None:
                    raise ConflictError("Keep at least one active administrator", code="last_admin")
            if target.is_active and not active:
                target.session_version += 1
            target.role = role
            target.is_active = active
            self.db.commit()
            self.db.refresh(target)
            return target

    def promote(self, email: str) -> User:
        with database_lock(self.db, "account-admin", "users"):
            user = self.db.scalar(select(User).where(User.email == email))
            if user is None:
                raise NotFoundError(
                    "Register the account before promoting it", code="user_not_found"
                )
            user.role = "admin"
            user.is_active = True
            self.db.commit()
            self.db.refresh(user)
            return user

    def issue_invitation(self, admin_id: UUID, email: str) -> tuple[UserInvitation, str]:
        email = email.casefold()
        with database_lock(self.db, "account-admin", "users"):
            self._require_current_admin(admin_id)
            already_registered = self.db.scalar(
                select(User.id).where(func.lower(User.email) == email)
            )
            if already_registered is not None:
                raise ConflictError(
                    "An account already uses this email", code="email_already_registered"
                )
            token = token_urlsafe(32)
            now = datetime.now(timezone.utc)
            self.db.execute(
                update(UserInvitation)
                .where(
                    UserInvitation.email == email,
                    UserInvitation.used_at.is_(None),
                    UserInvitation.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            invitation = UserInvitation(
                email=email,
                token_digest=sha256(token.encode()).hexdigest(),
                expires_at=now + timedelta(days=7),
            )
            self.db.add(invitation)
            self.db.commit()
            self.db.refresh(invitation)
            return invitation, token

    def revoke_invitation(self, admin_id: UUID, invitation_id: UUID) -> None:
        with database_lock(self.db, "account-admin", "users"):
            self._require_current_admin(admin_id)
            invitation = self.db.scalar(
                self._pending_invitations().where(UserInvitation.id == invitation_id)
            )
            if invitation is None:
                raise NotFoundError("Invitation not found", code="invitation_not_found")
            invitation.revoked_at = datetime.now(timezone.utc)
            self.db.commit()

    def accept_invitation(self, payload: AccountInvitationAccept, settings: Settings) -> User:
        with database_lock(self.db, "account-admin", "users"):
            invitation = self.db.scalar(
                self._pending_invitations().where(
                    UserInvitation.token_digest == sha256(payload.token.encode()).hexdigest()
                )
            )
            if invitation is None:
                raise NotFoundError(
                    "This invitation is invalid or has expired", code="invitation_not_found"
                )
            if self.db.scalar(select(User.id).where(func.lower(User.email) == invitation.email)):
                raise ConflictError(
                    "An account already uses this email", code="email_already_registered"
                )
            user = User(
                email=invitation.email,
                name=payload.name,
                hashed_password=hash_password(payload.password, settings),
            )
            self.db.add(user)
            invitation.used_at = datetime.now(timezone.utc)
            try:
                self.db.commit()
            except IntegrityError as exc:
                self.db.rollback()
                raise ConflictError(
                    "An account already uses this email", code="email_already_registered"
                ) from exc
            self.db.refresh(user)
            return user

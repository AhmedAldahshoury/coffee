from datetime import datetime, timedelta, timezone
from secrets import token_urlsafe
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from coffee_backend.core.config import Settings
from coffee_backend.core.exceptions import ConflictError, ValidationError
from coffee_backend.core.security import hash_password, verify_password
from coffee_backend.db.locks import database_lock
from coffee_backend.db.models.user import User
from coffee_backend.schemas.user import UserCreate


def temporary_password_deadline(user: User) -> datetime | None:
    deadline = user.temporary_password_expires_at
    return deadline.replace(tzinfo=deadline.tzinfo or timezone.utc) if deadline else None


def assign_temporary_password(user: User, settings: Settings) -> tuple[str, datetime]:
    password = token_urlsafe(24)
    user.hashed_password = hash_password(password, settings)
    deadline = datetime.now(timezone.utc) + timedelta(hours=24)
    user.temporary_password_expires_at = deadline
    user.session_version = (user.session_version or 0) + 1
    return password, deadline


class UserService:
    def __init__(self, db: Session, settings: Settings | None = None):
        self.db = db
        self.settings = settings

    def create_user(self, payload: UserCreate) -> User:
        user = User(
            email=payload.email,
            hashed_password=hash_password(payload.password, self.settings),
            name=payload.name,
        )
        self.db.add(user)
        try:
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            raise ConflictError(
                "Email already registered",
                code="email_already_registered",
                fields={"email": "already exists"},
            ) from exc
        self.db.refresh(user)
        return user

    def authenticate(self, email: str, password: str) -> User | None:
        user = self.db.scalar(select(User).where(User.email == email))
        if user is None or not user.is_active:
            return None
        deadline = temporary_password_deadline(user)
        if deadline is not None and deadline <= datetime.now(timezone.utc):
            return None
        if not verify_password(password, user.hashed_password, self.settings):
            return None
        return user

    def change_password(
        self,
        user_id: UUID,
        session_version: int,
        new_password: str,
        *,
        current_password: str | None = None,
    ) -> int:
        # Observe the latest version after any in-flight reset or access change.
        self.db.rollback()
        with database_lock(self.db, "account-admin", "users"):
            user = self.db.get(User, user_id)
            if user is None or not user.is_active or user.session_version != session_version:
                raise ConflictError("Sign in again to change your password", code="session_changed")
            deadline = temporary_password_deadline(user)
            if current_password is None:
                if deadline is None or deadline <= datetime.now(timezone.utc):
                    raise ConflictError("The temporary password has expired", code="setup_expired")
                unchanged = verify_password(new_password, user.hashed_password, self.settings)
            else:
                if deadline is not None:
                    raise ConflictError(
                        "Sign in with the temporary password", code="setup_required"
                    )
                if not verify_password(current_password, user.hashed_password, self.settings):
                    raise ValidationError(
                        "Current password is incorrect", code="incorrect_current_password"
                    )
                unchanged = new_password == current_password
            if unchanged:
                raise ValidationError("Choose a different new password", code="password_unchanged")
            user.hashed_password = hash_password(new_password, self.settings)
            user.temporary_password_expires_at = None
            new_version = session_version + 1
            user.session_version = new_version
            self.db.commit()
            return new_version

    def list_users(self) -> list[User]:
        return list(self.db.scalars(select(User).order_by(User.created_at.desc())))

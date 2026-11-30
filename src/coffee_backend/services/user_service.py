from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from coffee_backend.core.config import Settings
from coffee_backend.core.exceptions import ConflictError
from coffee_backend.core.security import hash_password, verify_password
from coffee_backend.db.models.user import User
from coffee_backend.schemas.user import UserCreate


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
        if not verify_password(password, user.hashed_password, self.settings):
            return None
        return user

    def list_users(self) -> list[User]:
        return list(self.db.scalars(select(User).order_by(User.created_at.desc())))

from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, Integer, LargeBinary, String, true
from sqlalchemy.orm import Mapped, mapped_column, relationship

from coffee_backend.db.base import Base
from coffee_backend.db.models.common import TimestampMixin, UUIDMixin


class User(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IN ('admin', 'member')", name="ck_users_role"),)

    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    hashed_password: Mapped[str] = mapped_column(String(255))
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    role: Mapped[str] = mapped_column(String(10), server_default="member")
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=true())
    session_version: Mapped[int] = mapped_column(Integer, server_default="0")
    temporary_password_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    profile_photo: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)

    beans = relationship("Bean", back_populates="user", cascade="all, delete-orphan")
    equipment = relationship("Equipment", back_populates="user", cascade="all, delete-orphan")
    recipes = relationship("Recipe", back_populates="user", cascade="all, delete-orphan")
    brews = relationship("Brew", back_populates="user", cascade="all, delete-orphan")
    suggestions = relationship("Suggestion", back_populates="user", cascade="all, delete-orphan")
    study_contexts = relationship(
        "StudyContext", back_populates="user", cascade="all, delete-orphan"
    )

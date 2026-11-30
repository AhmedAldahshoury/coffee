from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import CheckConstraint, Float, ForeignKey, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from coffee_backend.db.base import Base

if TYPE_CHECKING:
    from coffee_backend.db.models.brew import Brew
    from coffee_backend.db.models.user import User


class BrewParticipation(Base):
    __tablename__ = "brew_participations"
    __table_args__ = (
        CheckConstraint("score >= 0 AND score <= 10", name="ck_brew_participation_score"),
    )

    brew_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("brews.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    score: Mapped[float | None] = mapped_column(Float)

    brew: Mapped["Brew"] = relationship(back_populates="participations")
    user: Mapped["User"] = relationship()

import uuid

from sqlalchemy import JSON, Float, ForeignKey, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from coffee_backend.db.base import Base
from coffee_backend.db.models.common import TimestampMixin, UUIDMixin


class StudyContext(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "study_contexts"
    __table_args__ = (UniqueConstraint("study_key", name="uq_study_context_study_key"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    method_id: Mapped[str] = mapped_column(String(50), index=True)
    variant_id: Mapped[str] = mapped_column(String(100), index=True)
    bean_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("beans.id"), nullable=True)
    equipment_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("equipment.id"), nullable=True
    )
    study_key: Mapped[str] = mapped_column(String(255), index=True)
    profile_version: Mapped[int] = mapped_column(default=1, server_default="1")
    tasters: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True))
    member_ids: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True))

    user = relationship("User", back_populates="study_contexts")
    suggestions = relationship("Suggestion", back_populates="study_context")


class Suggestion(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "suggestions"

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    study_context_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("study_contexts.id", ondelete="CASCADE"),
        index=True,
    )
    brew_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("brews.id"), nullable=True)
    study_key: Mapped[str] = mapped_column(String(255), index=True)
    trial_number: Mapped[int] = mapped_column()
    profile_version: Mapped[int | None] = mapped_column()
    suggested_params: Mapped[dict[str, object]] = mapped_column(JSON)
    actual_params: Mapped[dict[str, object] | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="issued", index=True)
    feedback_status: Mapped[str | None] = mapped_column(String(20))
    credited_trial_number: Mapped[int | None] = mapped_column()
    feedback_fingerprint: Mapped[str | None] = mapped_column(String(64))
    feedback_kind: Mapped[str | None] = mapped_column(String(20))
    feedback_objective: Mapped[float | None] = mapped_column(Float())
    feedback_values: Mapped[list[float] | None] = mapped_column(JSON())

    user = relationship("User", back_populates="suggestions")
    study_context = relationship("StudyContext", back_populates="suggestions")

    @property
    def method_id(self) -> str:
        return self.study_context.method_id

    @property
    def variant_id(self) -> str:
        return self.study_context.variant_id

    @property
    def bean_id(self) -> uuid.UUID | None:
        return self.study_context.bean_id

    @property
    def equipment_id(self) -> uuid.UUID | None:
        return self.study_context.equipment_id

    @property
    def tasters(self) -> list[str]:
        return self.study_context.tasters or []

    @property
    def member_ids(self) -> list[uuid.UUID]:
        return [uuid.UUID(value) for value in self.study_context.member_ids or []]

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from coffee_backend.db.base import Base
from coffee_backend.db.models.common import TimestampMixin, UUIDMixin


class MemberConnection(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "member_connections"
    __table_args__ = (
        UniqueConstraint("member_a_id", "member_b_id", name="uq_member_connection_pair"),
        CheckConstraint("member_a_id < member_b_id", name="ck_member_connection_pair_order"),
        CheckConstraint(
            "requested_by_id IN (member_a_id, member_b_id)", name="ck_member_connection_requester"
        ),
    )

    member_a_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    member_b_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    requested_by_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

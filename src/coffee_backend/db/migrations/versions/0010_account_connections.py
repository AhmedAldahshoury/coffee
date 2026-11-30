"""Add account photos and confirmed member connections."""

import sqlalchemy as sa
from alembic import op

revision = "0010_account_connections"
down_revision = "0009_individual_taster_scores"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("profile_photo", sa.LargeBinary(), nullable=True))
    op.create_table(
        "member_connections",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "member_a_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "member_b_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "requested_by_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("member_a_id", "member_b_id", name="uq_member_connection_pair"),
        sa.CheckConstraint("member_a_id < member_b_id", name="ck_member_connection_pair_order"),
        sa.CheckConstraint(
            "requested_by_id IN (member_a_id, member_b_id)", name="ck_member_connection_requester"
        ),
    )
    for column in ("member_a_id", "member_b_id"):
        op.create_index(op.f(f"ix_member_connections_{column}"), "member_connections", [column])


def downgrade() -> None:
    op.drop_table("member_connections")
    op.drop_column("users", "profile_photo")

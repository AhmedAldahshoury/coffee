"""Store shared brew participants and study member identities."""

import sqlalchemy as sa
from alembic import op

revision = "0011_shared_brews"
down_revision = "0010_account_connections"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("brews", sa.Column("entry_fingerprint", sa.String(64), nullable=True))
    op.add_column(
        "study_contexts", sa.Column("member_ids", sa.JSON(none_as_null=True), nullable=True)
    )
    op.create_table(
        "brew_participations",
        sa.Column("brew_id", sa.Uuid(), sa.ForeignKey("brews.id", ondelete="CASCADE")),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE")),
        sa.Column("score", sa.Float(), nullable=True),
        sa.PrimaryKeyConstraint("brew_id", "user_id"),
        sa.CheckConstraint("score >= 0 AND score <= 10", name="ck_brew_participation_score"),
    )
    op.create_index(op.f("ix_brew_participations_user_id"), "brew_participations", ["user_id"])


def downgrade() -> None:
    op.drop_table("brew_participations")
    op.drop_column("study_contexts", "member_ids")
    op.drop_column("brews", "entry_fingerprint")

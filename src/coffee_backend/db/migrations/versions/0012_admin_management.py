"""Add account roles, invitation links, and method profile lineage."""

import sqlalchemy as sa
from alembic import op

revision = "0012_admin_management"
down_revision = "0011_shared_brews"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "role",
            sa.String(10),
            sa.CheckConstraint("role IN ('admin', 'member')", name="ck_users_role"),
            nullable=False,
            server_default="member",
        ),
    )
    op.add_column(
        "users", sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true())
    )
    op.add_column(
        "users", sa.Column("session_version", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column("method_profiles", sa.Column("base_version", sa.Integer(), nullable=True))
    op.create_table(
        "user_invitations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("token_digest", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index(op.f("ix_user_invitations_email"), "user_invitations", ["email"])


def downgrade() -> None:
    op.drop_table("user_invitations")
    op.drop_column("method_profiles", "base_version")
    op.drop_column("users", "session_version")
    op.drop_column("users", "is_active")
    op.drop_column("users", "role")

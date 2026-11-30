"""Require password setup for accounts issued temporary credentials."""

import sqlalchemy as sa
from alembic import op

revision = "0013_temporary_passwords"
down_revision = "0012_admin_management"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("temporary_password_expires_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    # An older API would treat outstanding temporary passwords as permanent credentials.
    op.execute(
        "UPDATE users SET is_active = false, session_version = session_version + 1 "
        "WHERE temporary_password_expires_at IS NOT NULL"
    )
    op.drop_column("users", "temporary_password_expires_at")

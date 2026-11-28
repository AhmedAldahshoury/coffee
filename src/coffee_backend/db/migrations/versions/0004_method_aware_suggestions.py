"""add brew status and suggestion params snapshots

Revision ID: 0004_method_aware_suggestions
Revises: 0003_study_contexts
Create Date: 2026-02-18
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004_method_aware_suggestions"
down_revision = "0003_study_contexts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    status_type = _status_type()
    if isinstance(status_type, postgresql.ENUM):
        status_type.create(op.get_bind(), checkfirst=True)

    op.add_column("brews", sa.Column("status", status_type, nullable=True))
    brews = sa.table("brews", sa.column("failed", sa.Boolean), sa.column("status", status_type))
    op.execute(
        brews.update().values(
            status=sa.case(
                (brews.c.failed, sa.cast(sa.literal("FAILED"), status_type)),
                else_=sa.cast(sa.literal("OK"), status_type),
            )
        )
    )
    with op.batch_alter_table("brews") as batch:
        batch.alter_column("status", existing_type=status_type, nullable=False)
        batch.drop_column("failed")

    with op.batch_alter_table("suggestions") as batch:
        batch.alter_column("suggested_parameters", new_column_name="suggested_params")
        batch.add_column(sa.Column("actual_params", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("suggestions") as batch:
        batch.alter_column("suggested_params", new_column_name="suggested_parameters")
        batch.drop_column("actual_params")

    status_type = _status_type()
    op.add_column("brews", sa.Column("failed", sa.Boolean(), nullable=True))
    brews = sa.table("brews", sa.column("status", status_type), sa.column("failed", sa.Boolean))
    op.execute(brews.update().values(failed=brews.c.status == "FAILED"))
    with op.batch_alter_table("brews") as batch:
        batch.alter_column("failed", existing_type=sa.Boolean(), nullable=False)
        batch.drop_column("status")
    if isinstance(status_type, postgresql.ENUM):
        status_type.drop(op.get_bind(), checkfirst=True)


def _status_type() -> sa.Enum:
    if op.get_context().dialect.name == "postgresql":
        return postgresql.ENUM("OK", "FAILED", name="brewstatus", create_type=False)
    return sa.Enum("OK", "FAILED", name="brewstatus")

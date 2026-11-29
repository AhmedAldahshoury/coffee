"""Separate Optuna histories when a recipe profile version changes."""

import sqlalchemy as sa
from alembic import op

revision = "0008_study_profile_version"
down_revision = "0007_feedback_intents"
branch_labels = None
depends_on = None

SCOPE_COLUMNS = ["user_id", "method_id", "variant_id", "bean_id", "equipment_id"]
SCOPE_CONSTRAINT = "uq_study_context_scope"


def upgrade() -> None:
    with op.batch_alter_table("study_contexts") as batch:
        batch.add_column(
            sa.Column("profile_version", sa.Integer(), nullable=False, server_default=sa.text("1"))
        )
        batch.drop_constraint(SCOPE_CONSTRAINT, type_="unique")
        batch.create_unique_constraint(SCOPE_CONSTRAINT, [*SCOPE_COLUMNS, "profile_version"])


def downgrade() -> None:
    contexts = sa.table("study_contexts", sa.column("profile_version", sa.Integer()))
    newer_profile = op.get_bind().scalar(
        sa.select(contexts.c.profile_version).where(contexts.c.profile_version > 1).limit(1)
    )
    if newer_profile is not None:
        raise RuntimeError("Cannot downgrade while studies use a profile version newer than 1")
    with op.batch_alter_table("study_contexts") as batch:
        batch.drop_constraint(SCOPE_CONSTRAINT, type_="unique")
        batch.create_unique_constraint(SCOPE_CONSTRAINT, SCOPE_COLUMNS)
        batch.drop_column("profile_version")

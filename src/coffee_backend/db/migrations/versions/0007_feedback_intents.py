"""Persist suggestion feedback for retries.

Revision ID: 0007_feedback_intents
Revises: 0006_recipe_profile_versions
"""

import sqlalchemy as sa
from alembic import op

revision = "0007_feedback_intents"
down_revision = "0006_recipe_profile_versions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("suggestions", sa.Column("feedback_status", sa.String(length=20)))
    op.add_column("suggestions", sa.Column("credited_trial_number", sa.Integer()))
    op.add_column("suggestions", sa.Column("feedback_fingerprint", sa.String(length=64)))
    op.add_column("suggestions", sa.Column("feedback_kind", sa.String(length=20)))
    op.add_column("suggestions", sa.Column("feedback_objective", sa.Float()))


def downgrade() -> None:
    with op.batch_alter_table("suggestions") as batch:
        batch.drop_column("feedback_objective")
        batch.drop_column("feedback_kind")
        batch.drop_column("feedback_fingerprint")
        batch.drop_column("credited_trial_number")
        batch.drop_column("feedback_status")

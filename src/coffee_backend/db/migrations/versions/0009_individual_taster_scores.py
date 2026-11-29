"""Keep separate taster scores and their Optuna objective identities."""

import sqlalchemy as sa
from alembic import op

revision = "0009_individual_taster_scores"
down_revision = "0008_study_profile_version"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("study_contexts") as batch:
        batch.add_column(sa.Column("tasters", sa.JSON(none_as_null=True), nullable=True))
        batch.drop_constraint("uq_study_context_scope", type_="unique")
    op.add_column("brews", sa.Column("taster_scores", sa.JSON(none_as_null=True), nullable=True))
    op.add_column("suggestions", sa.Column("feedback_values", sa.JSON(), nullable=True))


def downgrade() -> None:
    contexts = sa.table("study_contexts", sa.column("tasters", sa.JSON()))
    if op.get_bind().scalar(
        sa.select(sa.literal(1)).where(contexts.c.tasters.is_not(None)).limit(1)
    ):
        raise RuntimeError("Back up the database before removing studies with individual tasters")
    op.drop_column("suggestions", "feedback_values")
    op.drop_column("brews", "taster_scores")
    with op.batch_alter_table("study_contexts") as batch:
        batch.drop_column("tasters")
        batch.create_unique_constraint(
            "uq_study_context_scope",
            ["user_id", "method_id", "variant_id", "bean_id", "equipment_id", "profile_version"],
        )

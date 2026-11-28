"""index brew variants

Revision ID: 0005_brew_variant_index
Revises: 0004_method_aware_suggestions
"""

from alembic import op

revision = "0005_brew_variant_index"
down_revision = "0004_method_aware_suggestions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(op.f("ix_brews_variant_id"), "brews", ["variant_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_brews_variant_id"), table_name="brews")

"""Store the method profile version on brews and suggestions."""

import sqlalchemy as sa
from alembic import op

revision = "0006_recipe_profile_versions"
down_revision = "0005_brew_variant_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("brews", sa.Column("profile_version", sa.Integer(), nullable=True))
    op.add_column("suggestions", sa.Column("profile_version", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("suggestions", "profile_version")
    op.drop_column("brews", "profile_version")

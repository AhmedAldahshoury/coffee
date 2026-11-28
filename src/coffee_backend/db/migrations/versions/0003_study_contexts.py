"""add study contexts and scoped suggestions

Revision ID: 0003_study_contexts
Revises: 0002_method_profiles
Create Date: 2026-02-18
"""

from uuid import UUID, uuid4

import sqlalchemy as sa
from alembic import op

revision = "0003_study_contexts"
down_revision = "0002_method_profiles"
branch_labels = None
depends_on = None


def _default_variant(method_id: str) -> str:
    if method_id == "aeropress":
        return "aeropress_standard"
    if method_id in {"pourover", "v60"}:
        return "v60_default"
    return f"{method_id}_default"


def _build_study_key(
    user_id: UUID,
    method_id: str,
    variant_id: str,
    bean_id: UUID | None,
    equipment_id: UUID | None,
) -> str:
    return (
        f"u:{user_id}|m:{method_id}|v:{variant_id}|"
        f"b:{bean_id or 'none'}|e:{equipment_id or 'none'}"
    )


def _study_key_fields(study_key: str) -> dict[str, str]:
    if "|" in study_key:
        return dict(field.split(":", 1) for field in study_key.split("|"))

    # Older releases stored alternating field names and values separated by colons.
    names_and_values = iter(study_key.split(":"))
    return dict(zip(names_and_values, names_and_values, strict=True))


def _optional_uuid(value: str | None) -> UUID | None:
    if value is None or value == "none":
        return None
    return UUID(value)


def upgrade() -> None:
    op.add_column("brews", sa.Column("variant_id", sa.String(length=100), nullable=True))

    op.create_table(
        "study_contexts",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("method_id", sa.String(length=50), nullable=False),
        sa.Column("variant_id", sa.String(length=100), nullable=False),
        sa.Column("bean_id", sa.Uuid(), nullable=True),
        sa.Column("equipment_id", sa.Uuid(), nullable=True),
        sa.Column("study_key", sa.String(length=255), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["bean_id"], ["beans.id"]),
        sa.ForeignKeyConstraint(["equipment_id"], ["equipment.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("study_key", name="uq_study_context_study_key"),
        sa.UniqueConstraint(
            "user_id",
            "method_id",
            "variant_id",
            "bean_id",
            "equipment_id",
            name="uq_study_context_scope",
        ),
    )
    op.create_index(op.f("ix_study_contexts_user_id"), "study_contexts", ["user_id"], unique=False)
    op.create_index(
        op.f("ix_study_contexts_method_id"), "study_contexts", ["method_id"], unique=False
    )
    op.create_index(
        op.f("ix_study_contexts_variant_id"), "study_contexts", ["variant_id"], unique=False
    )
    op.create_index(
        op.f("ix_study_contexts_study_key"), "study_contexts", ["study_key"], unique=False
    )

    op.add_column("suggestions", sa.Column("study_context_id", sa.Uuid(), nullable=True))

    connection = op.get_bind()
    brew_rows = sa.table(
        "brews",
        sa.column("id", sa.Uuid()),
        sa.column("method", sa.String()),
        sa.column("variant_id", sa.String()),
    )
    suggestion_rows = sa.table(
        "suggestions",
        sa.column("id", sa.Uuid()),
        sa.column("user_id", sa.Uuid()),
        sa.column("study_key", sa.String()),
        sa.column("study_context_id", sa.Uuid()),
    )
    context_rows = sa.table(
        "study_contexts",
        sa.column("id", sa.Uuid()),
        sa.column("user_id", sa.Uuid()),
        sa.column("method_id", sa.String()),
        sa.column("variant_id", sa.String()),
        sa.column("bean_id", sa.Uuid()),
        sa.column("equipment_id", sa.Uuid()),
        sa.column("study_key", sa.String()),
    )

    brews = connection.execute(sa.select(brew_rows.c.id, brew_rows.c.method)).all()
    for brew in brews:
        connection.execute(
            brew_rows.update()
            .where(brew_rows.c.id == brew.id)
            .values(variant_id=_default_variant(brew.method))
        )

    suggestions = connection.execute(
        sa.select(suggestion_rows.c.id, suggestion_rows.c.user_id, suggestion_rows.c.study_key)
    ).all()
    for suggestion in suggestions:
        fields = _study_key_fields(suggestion.study_key)
        method_id = fields["m"]
        variant_id = fields.get("v") or _default_variant(method_id)
        bean_id = _optional_uuid(fields.get("b"))
        equipment_id = _optional_uuid(fields.get("e"))
        study_key = _build_study_key(
            suggestion.user_id, method_id, variant_id, bean_id, equipment_id
        )

        context_id = connection.scalar(
            sa.select(context_rows.c.id).where(context_rows.c.study_key == study_key)
        )
        if context_id is None:
            context_id = uuid4()
            connection.execute(
                context_rows.insert().values(
                    id=context_id,
                    user_id=suggestion.user_id,
                    method_id=method_id,
                    variant_id=variant_id,
                    bean_id=bean_id,
                    equipment_id=equipment_id,
                    study_key=study_key,
                )
            )

        # The original key identifies the Optuna study that owns this trial number.
        connection.execute(
            suggestion_rows.update()
            .where(suggestion_rows.c.id == suggestion.id)
            .values(study_context_id=context_id)
        )

    with op.batch_alter_table("brews") as batch:
        batch.alter_column("variant_id", existing_type=sa.String(length=100), nullable=False)
    with op.batch_alter_table("suggestions") as batch:
        batch.alter_column("study_context_id", existing_type=sa.Uuid(), nullable=False)
        batch.create_foreign_key(
            "fk_suggestions_study_context_id",
            "study_contexts",
            ["study_context_id"],
            ["id"],
            ondelete="CASCADE",
        )
        batch.create_index(
            op.f("ix_suggestions_study_context_id"), ["study_context_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("suggestions") as batch:
        batch.drop_constraint("fk_suggestions_study_context_id", type_="foreignkey")
        batch.drop_index(op.f("ix_suggestions_study_context_id"))
        batch.drop_column("study_context_id")

    op.drop_index(op.f("ix_study_contexts_study_key"), table_name="study_contexts")
    op.drop_index(op.f("ix_study_contexts_variant_id"), table_name="study_contexts")
    op.drop_index(op.f("ix_study_contexts_method_id"), table_name="study_contexts")
    op.drop_index(op.f("ix_study_contexts_user_id"), table_name="study_contexts")
    op.drop_table("study_contexts")

    with op.batch_alter_table("brews") as batch:
        batch.drop_column("variant_id")

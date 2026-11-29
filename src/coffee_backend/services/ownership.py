from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from coffee_backend.core.exceptions import NotFoundError
from coffee_backend.db.models.bean import Bean
from coffee_backend.db.models.equipment import Equipment
from coffee_backend.db.models.recipe import Recipe


def require_owned_reference(
    db: Session,
    model: type[Bean] | type[Equipment] | type[Recipe],
    owner_id: UUID,
    reference_id: UUID | None,
) -> None:
    if reference_id is not None:
        found = db.scalar(
            select(model.id).where(model.id == reference_id, model.user_id == owner_id)
        )
        if found is None:
            raise NotFoundError("Referenced resource not found", code="reference_not_found")

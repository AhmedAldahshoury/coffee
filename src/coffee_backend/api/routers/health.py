from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from coffee_backend.core.exceptions import StorageUnavailableError
from coffee_backend.db.models.method_profile import MethodProfile
from coffee_backend.db.session import get_db

router = APIRouter(prefix="/health", tags=["health"])


def check_database(db: Session) -> None:
    try:
        db.execute(select(MethodProfile.method_id).limit(1))
    except SQLAlchemyError as exc:
        raise StorageUnavailableError(
            "Application database is temporarily unavailable", code="database_unavailable"
        ) from exc


@router.get("")
def health(db: Annotated[Session, Depends(get_db)]) -> dict[str, str]:
    check_database(db)
    return {"status": "ok", "db": "ok"}


@router.get("/ready", status_code=status.HTTP_200_OK)
def readiness(db: Annotated[Session, Depends(get_db)]) -> dict[str, str]:
    check_database(db)
    return {"status": "ready", "db": "ok"}

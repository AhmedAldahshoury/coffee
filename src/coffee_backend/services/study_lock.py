from contextlib import AbstractContextManager

from sqlalchemy.orm import Session

from coffee_backend.db.locks import database_lock


def lock_study(db: Session, study_key: str) -> AbstractContextManager[None]:
    return database_lock(db, "optimisation", study_key)

from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy.orm import Session

from coffee_backend.core.config import Settings, get_settings
from coffee_backend.db.session import create_engine_from_settings, create_sessionmaker


@contextmanager
def get_cli_db_session(settings: Settings | None = None) -> Generator[Session, None, None]:
    engine = create_engine_from_settings(settings or get_settings())
    session_factory = create_sessionmaker(engine)
    session = session_factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()

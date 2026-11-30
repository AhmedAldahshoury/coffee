import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool


@contextmanager
def database_lock(db: Session, namespace: str, key: str) -> Iterator[None]:
    """Serialize writes with a database-specific lock independent of the session."""
    bind = db.get_bind()
    engine = bind.engine if isinstance(bind, Connection) else bind

    if engine.dialect.name == "postgresql":
        digest = hashlib.sha256(f"coffee:{namespace}:{key}".encode()).digest()
        lock_key = int.from_bytes(digest[:8], "big", signed=True)
        # Waiting requests must leave the application session pool available to the lock holder.
        lock_engine = create_engine(engine.url, poolclass=NullPool)
        with lock_engine.begin() as connection:
            connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key})
            yield
        return

    if engine.dialect.name == "sqlite":
        import fcntl

        database = engine.url.database
        if not database or database == ":memory:":
            raise RuntimeError("Database locking requires a file-backed SQLite database")
        database_path = Path(database).resolve()
        lock_path = database_path.with_name(f"{database_path.name}.{namespace}.lock")
        with lock_path.open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
        return

    raise RuntimeError(f"Locking is unsupported for {engine.dialect.name}")

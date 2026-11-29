#!/usr/bin/env sh
set -e

if [ "${DATABASE_WAIT_TIMEOUT:-0}" != "0" ]; then
    python - <<'PY'
import os
import time

from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import NullPool

from coffee_backend.core.config import get_settings

deadline = time.monotonic() + int(os.environ["DATABASE_WAIT_TIMEOUT"])
engine = create_engine(
    get_settings().database_url,
    connect_args={"connect_timeout": 3},
    poolclass=NullPool,
)
try:
    while True:
        try:
            with engine.connect() as connection:
                connection.exec_driver_sql("SELECT 1")
            break
        except OperationalError:
            if time.monotonic() >= deadline:
                raise SystemExit("PostgreSQL did not become available before the startup timeout")
            time.sleep(1)
finally:
    engine.dispose()
PY
fi

alembic upgrade head
exec "$@"

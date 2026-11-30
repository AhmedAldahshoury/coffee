import importlib
import os
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, engine_from_config, pool, text
from sqlalchemy.exc import OperationalError

ROOT = Path(__file__).resolve().parents[4]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from coffee_backend.core.config import Settings
from coffee_backend.db.base import Base

for module in (
    "coffee_backend.db.models.bean",
    "coffee_backend.db.models.brew",
    "coffee_backend.db.models.brew_participation",
    "coffee_backend.db.models.equipment",
    "coffee_backend.db.models.member_connection",
    "coffee_backend.db.models.method_profile",
    "coffee_backend.db.models.optuna_study",
    "coffee_backend.db.models.recipe",
    "coffee_backend.db.models.user",
    "coffee_backend.db.models.user_invitation",
):
    importlib.import_module(module)

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

database_url = (
    os.getenv("DATABASE_URL") or config.get_main_option("sqlalchemy.url") or Settings().database_url
)
config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
version_table = config.get_main_option("version_table", "coffee_alembic_version")


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        version_table=version_table,
    )
    with context.begin_transaction():
        context.run_migrations()


def adopt_legacy_version_table(connection: Connection) -> None:
    if version_table == "alembic_version":
        return

    # Optuna owns alembic_version now. Move only revisions from this application's history.
    with connection.begin():
        application = MigrationContext.configure(connection, opts={"version_table": version_table})
        if application.get_current_heads():
            return
        legacy = MigrationContext.configure(connection).get_current_heads()
        if not legacy:
            return
        script = ScriptDirectory.from_config(config)
        application_revisions = {revision.revision for revision in script.walk_revisions()}
        if len(legacy) == 1 and legacy[0] in application_revisions:
            application.stamp(script, legacy[0])
            connection.execute(
                text("DELETE FROM alembic_version WHERE version_num = :revision"),
                {"revision": legacy[0]},
            )


def include_name(name: str | None, type_: str, parent_names: dict[str, str | None]) -> bool:
    # Optuna manages its own tables in the same database.
    return type_ != "table" or name in target_metadata.tables


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    try:
        with connectable.connect() as connection:
            adopt_legacy_version_table(connection)
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                version_table=version_table,
                include_name=include_name,
            )
            with context.begin_transaction():
                context.run_migrations()
    except OperationalError as exc:
        msg = (
            "Database connection failed. Check DATABASE_URL. "
            "If running locally without Docker, use sqlite:///./coffee.db or localhost Postgres."
        )
        raise RuntimeError(msg) from exc
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()

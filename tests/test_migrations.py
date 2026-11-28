import os
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import optuna
import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient

from coffee_backend.core.config import Settings
from coffee_backend.main import create_app

ROOT = Path(__file__).resolve().parents[1]


def reflect_tables(connection: sa.Connection, *tables: str) -> sa.MetaData:
    metadata = sa.MetaData()

    @sa.event.listens_for(metadata, "column_reflect")
    def reflect_uuid(inspector, table, column_info):
        column_type = column_info["type"]
        if isinstance(column_type, sa.CHAR) and column_type.length == 32:
            column_info["type"] = sa.Uuid()

    metadata.reflect(connection, only=tables)
    return metadata


@pytest.fixture(params=["sqlite", "postgresql"])
def migrated_url(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[str]:
    if request.param == "sqlite":
        yield f"sqlite:///{tmp_path / 'migrations.db'}"
        return

    test_url = os.getenv("COFFEE_TEST_POSTGRES_URL")
    if not test_url:
        pytest.skip("Set COFFEE_TEST_POSTGRES_URL to an isolated PostgreSQL test server.")

    admin_url = sa.make_url(test_url)
    database_name = f"coffee_test_{uuid4().hex}"
    admin = sa.create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as connection:
            connection.exec_driver_sql(f'CREATE DATABASE "{database_name}"')
        try:
            yield admin_url.set(database=database_name).render_as_string(hide_password=False)
        finally:
            with admin.connect() as connection:
                connection.exec_driver_sql(f'DROP DATABASE "{database_name}" WITH (FORCE)')
    finally:
        admin.dispose()


@pytest.fixture
def migration_config(migrated_url: str, monkeypatch: pytest.MonkeyPatch) -> Config:
    monkeypatch.setenv("DATABASE_URL", migrated_url)
    config = Config(ROOT / "alembic.ini")
    config.set_main_option("script_location", str(ROOT / "src/coffee_backend/db/migrations"))
    return config


def test_fresh_database_supports_feedback(migrated_url: str, migration_config: Config) -> None:
    command.upgrade(migration_config, "head")
    command.upgrade(migration_config, "head")
    settings = Settings(database_url=migrated_url, optuna_skip_compatibility_check=False)
    with TestClient(create_app(settings)) as client:
        assert client.get("/health/ready").json() == {"status": "ready", "db": "ok"}
        credentials = {"email": "migration@example.com", "password": "test-password"}
        assert client.post("/api/v1/auth/register", json=credentials).status_code == 201
        login = client.post("/api/v1/auth/login", json=credentials)
        assert login.status_code == 200, login.text
        auth = {"Authorization": f"Bearer {login.json()['access_token']}"}
        suggested = client.post(
            "/api/v1/optimisation/suggest",
            json={"method_id": "aeropress", "variant_id": "aeropress_standard"},
            headers=auth,
        )
        assert suggested.status_code == 200, suggested.text
        suggestion = suggested.json()
        assert suggestion["profile_version"] == 1
        brew = client.post(
            "/api/v1/brews",
            headers=auth,
            json={
                "method": "aeropress",
                "variant_id": "aeropress_standard",
                "parameters": suggestion["suggested_params"],
                "profile_version": suggestion["profile_version"],
                "brewed_at": datetime.now(timezone.utc).isoformat(),
                "score": 8.0,
            },
        )
        assert brew.status_code == 201, brew.text
        assert brew.json()["profile_version"] == suggestion["profile_version"]
        assert brew.json()["parameters"] == suggestion["suggested_params"]
        applied = client.post(
            f"/api/v1/optimisation/suggestions/{suggestion['id']}/apply",
            json={"brew_id": brew.json()["id"]},
            headers=auth,
        )
        assert applied.status_code == 200, applied.text

    storage = optuna.storages.RDBStorage(migrated_url)
    try:
        study = optuna.load_study(study_name=suggestion["study_key"], storage=storage)
        assert [(trial.state, trial.value) for trial in study.trials] == [
            (optuna.trial.TrialState.COMPLETE, 8.0)
        ]
    finally:
        storage.engine.dispose()

    command.check(migration_config)
    engine = sa.create_engine(migrated_url)
    try:
        with engine.connect() as connection:
            current = MigrationContext.configure(
                connection,
                opts={"version_table": migration_config.get_main_option("version_table")},
            ).get_current_revision()
            assert current == ScriptDirectory.from_config(migration_config).get_current_head()
            assert MigrationContext.configure(connection).get_current_revision() != current
            inspector = sa.inspect(connection)
            assert "ix_brews_variant_id" in {
                index["name"] for index in inspector.get_indexes("brews")
            }
            assert any(
                key["constrained_columns"] == ["study_context_id"]
                and key["referred_table"] == "study_contexts"
                and key["options"].get("ondelete") == "CASCADE"
                for key in inspector.get_foreign_keys("suggestions")
            )
    finally:
        engine.dispose()


@pytest.mark.parametrize("start_revision", ["0002_method_profiles", "0003_study_contexts"])
def test_upgrade_preserves_legacy_brews_and_trials(
    migrated_url: str, migration_config: Config, start_revision: str
) -> None:
    legacy_ledger = start_revision == "0002_method_profiles"
    if legacy_ledger:
        migration_config.set_main_option("version_table", "alembic_version")
    command.upgrade(migration_config, "0002_method_profiles")
    migration_config.set_main_option("version_table", "coffee_alembic_version")
    user_id, bean_id, equipment_id, brew_id, failed_id, suggestion_id = (uuid4() for _ in range(6))
    key = f"u:{user_id}:m:aeropress:b:{bean_id}:e:{equipment_id}"
    params = {"grind_size": 12}
    storage = optuna.storages.RDBStorage(migrated_url, skip_compatibility_check=legacy_ledger)
    try:
        study = optuna.create_study(study_name=key, storage=storage, direction="maximize")
        trial = study.ask()
        trial.suggest_int("grind_size", 1, 15)
        study.tell(trial, 8.2)
    finally:
        storage.engine.dispose()

    engine = sa.create_engine(migrated_url)
    try:
        with engine.begin() as connection:
            metadata = reflect_tables(
                connection, "users", "beans", "equipment", "brews", "suggestions"
            )
            connection.execute(
                metadata.tables["users"].insert(),
                {"id": user_id, "email": "legacy@example.com", "hashed_password": "test"},
            )
            connection.execute(
                metadata.tables["beans"].insert(),
                {"id": bean_id, "user_id": user_id, "name": "Legacy coffee"},
            )
            connection.execute(
                metadata.tables["equipment"].insert(),
                {"id": equipment_id, "user_id": user_id, "method": "aeropress"},
            )
            for row_id, failed in [(brew_id, False), (failed_id, True)]:
                connection.execute(
                    metadata.tables["brews"].insert(),
                    {
                        "id": row_id,
                        "user_id": user_id,
                        "bean_id": bean_id,
                        "equipment_id": equipment_id,
                        "method": "aeropress",
                        "brewed_at": datetime.now(timezone.utc),
                        "parameters": params,
                        "failed": failed,
                    },
                )
            connection.execute(
                metadata.tables["suggestions"].insert(),
                {
                    "id": suggestion_id,
                    "user_id": user_id,
                    "brew_id": brew_id,
                    "study_key": key,
                    "trial_number": trial.number,
                    "suggested_parameters": params,
                    "status": "applied",
                },
            )

        if start_revision == "0003_study_contexts":
            command.upgrade(migration_config, start_revision)
        command.upgrade(migration_config, "head")
        command.downgrade(migration_config, start_revision)
        command.upgrade(migration_config, "head")

        with engine.connect() as connection:
            metadata = reflect_tables(connection, "brews", "suggestions", "study_contexts")
            brews = metadata.tables["brews"]
            suggestions = metadata.tables["suggestions"]
            contexts = metadata.tables["study_contexts"]
            rows = connection.execute(sa.select(brews)).all()
            assert {row.id: row.status for row in rows} == {brew_id: "OK", failed_id: "FAILED"}
            assert all(
                row.variant_id == "aeropress_standard"
                and row.parameters == params
                and row.profile_version is None
                for row in rows
            )
            saved = connection.execute(sa.select(suggestions)).one()
            assert (saved.id, saved.brew_id, saved.suggested_params, saved.actual_params) == (
                suggestion_id,
                brew_id,
                params,
                None,
            )
            assert (saved.study_key, saved.trial_number) == (key, trial.number)
            assert saved.profile_version is None
            context = connection.execute(sa.select(contexts)).one()
            assert (
                saved.study_context_id,
                context.user_id,
                context.bean_id,
                context.equipment_id,
            ) == (
                context.id,
                user_id,
                bean_id,
                equipment_id,
            )
            if engine.dialect.name == "sqlite":
                assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []

        storage = optuna.storages.RDBStorage(migrated_url)
        try:
            persisted = optuna.load_study(study_name=saved.study_key, storage=storage)
            assert persisted.trials[saved.trial_number].value == 8.2
        finally:
            storage.engine.dispose()
    finally:
        engine.dispose()

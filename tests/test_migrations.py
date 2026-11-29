import json
import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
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


def test_fresh_database_supports_guided_brewing(
    migrated_url: str, migration_config: Config
) -> None:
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
        bean = client.post("/api/v1/beans", json={"name": "Test coffee"}, headers=auth)
        assert bean.status_code == 200, bean.text
        context = {
            "method_id": "aeropress",
            "variant_id": "aeropress_standard",
            "bean_id": bean.json()["id"],
        }
        suggestions = []
        submissions = []
        for edited, score in [(False, 8.0), (True, 8.5)]:
            suggested = client.post("/api/v1/optimisation/suggest", json=context, headers=auth)
            assert suggested.status_code == 200, suggested.text
            suggestion = suggested.json()
            assert suggestion["profile_version"] == 1
            rendered = client.get(
                "/api/v1/recipes/render",
                params={
                    "method_id": context["method_id"],
                    "variant_id": context["variant_id"],
                    "profile_version": suggestion["profile_version"],
                    "params": json.dumps(suggestion["suggested_params"]),
                },
            )
            assert rendered.status_code == 200, rendered.text
            assert rendered.json()["parameters"] == suggestion["suggested_params"]
            assert any(step["timer_seconds"] for step in rendered.json()["steps"])

            payload = {
                "parameters": suggestion["suggested_params"],
                "profile_version": suggestion["profile_version"],
                "brewed_at": datetime.now(timezone.utc).isoformat(),
                "score": score,
                "comments": "Brewed and rated",
            }
            if edited:
                # One valid step within the method's grind range.
                grind = suggestion["suggested_params"]["grind_step"]
                payload["parameters"] = {
                    **suggestion["suggested_params"],
                    "grind_step": grind - 1 if grind == 40 else grind + 1,
                }

            url = f"/api/v1/optimisation/suggestions/{suggestion['id']}/submit"
            with ThreadPoolExecutor(max_workers=2) as requests:
                pending = [
                    requests.submit(client.post, url, json=payload, headers=auth) for _ in range(2)
                ]
                submitted, replay = [future.result() for future in pending]
            for response in (submitted, replay):
                assert response.status_code == 200, response.text
            result = submitted.json()
            assert replay.json() == result
            assert result["feedback_status"] == "scored"
            assert result["brew_id"]
            assert result["actual_params"] == payload["parameters"]
            assert (result["credited_trial_number"] != suggestion["trial_number"]) == edited
            conflict = client.post(url, json={**payload, "score": 9.0}, headers=auth)
            assert conflict.status_code == 409, conflict.text
            suggestions.append(suggestion)
            submissions.append(result)

    unchanged, edited = suggestions
    original, revised = submissions
    assert unchanged["study_key"] == edited["study_key"]
    with TestClient(create_app(settings)) as client:
        recovered = client.get(
            f"/api/v1/optimisation/suggestions/{edited['id']}",
            headers=auth,
        )
        assert recovered.status_code == 200, recovered.text
        assert recovered.json() == revised
        best = client.get("/api/v1/analytics/best-recipe", params=context, headers=auth)
        assert best.status_code == 200, best.text
        assert best.json()["brew"]["id"] == revised["brew_id"]
        assert best.json()["brew"]["parameters"] == revised["actual_params"]
        history = client.get(
            "/api/v1/brews",
            params={
                "method": context["method_id"],
                "variant_id": context["variant_id"],
                "bean_id": context["bean_id"],
                "equipment_id": "none",
            },
            headers=auth,
        )
        assert history.status_code == 200, history.text
        assert {brew["id"] for brew in history.json()} == {original["brew_id"], revised["brew_id"]}
        next_response = client.post("/api/v1/optimisation/suggest", json=context, headers=auth)
        assert next_response.status_code == 200, next_response.text
        next_suggestion = next_response.json()
        assert next_suggestion["study_key"] == unchanged["study_key"]

    storage = optuna.storages.RDBStorage(migrated_url)
    try:
        study = optuna.load_study(study_name=unchanged["study_key"], storage=storage)
        trials = {trial.number: trial for trial in study.trials}
        assert len(trials) == 4
        assert {
            (trial.number, trial.value)
            for trial in trials.values()
            if trial.state == optuna.trial.TrialState.COMPLETE
        } == {(original["credited_trial_number"], 8.0), (revised["credited_trial_number"], 8.5)}
        assert trials[original["credited_trial_number"]].params == unchanged["suggested_params"]
        assert trials[revised["credited_trial_number"]].params == revised["actual_params"]
        assert trials[edited["trial_number"]].state == optuna.trial.TrialState.FAIL
        assert trials[edited["trial_number"]].value is None
        assert trials[next_suggestion["trial_number"]].state == optuna.trial.TrialState.RUNNING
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


def test_tasting_uses_individual_scores_for_groups_and_single_tasters(
    migrated_url: str, migration_config: Config
) -> None:
    command.upgrade(migration_config, "head")
    settings = Settings(database_url=migrated_url, optuna_skip_compatibility_check=False)
    with TestClient(create_app(settings)) as client:
        credentials = {"email": "tasting@example.com", "password": "test-password"}
        assert client.post("/api/v1/auth/register", json=credentials).status_code == 201
        login = client.post("/api/v1/auth/login", json=credentials)
        auth = {"Authorization": f"Bearer {login.json()['access_token']}"}
        bean = client.post("/api/v1/beans", json={"name": "Shared coffee"}, headers=auth).json()
        gear = client.post("/api/v1/equipment", json={"method": "aeropress"}, headers=auth).json()
        context = {
            "method_id": "aeropress",
            "variant_id": "aeropress_standard",
            "bean_id": bean["id"],
            "equipment_id": gear["id"],
        }

        def suggest(tasters, **options):
            response = client.post(
                "/api/v1/optimisation/suggest",
                headers=auth,
                json={**context, "tasters": tasters, **options},
            )
            assert response.status_code == 200, response.text
            return response.json()

        group = ["David", "Ahmed", "Raafat"]
        first = suggest(group)
        assert first["tasters"] == ["Ahmed", "David", "Raafat"]
        options = {
            "parameters": first["suggested_params"],
            "brewed_at": "2026-02-20T10:00:00Z",
        }
        first_url = f"/api/v1/optimisation/suggestions/{first['id']}/submit"
        scalar = client.post(first_url, json=options | {"score": 8}, headers=auth)
        assert scalar.status_code == 422
        incomplete = client.post(
            first_url, json=options | {"taster_scores": {"Ahmed": 9}}, headers=auth
        )
        assert incomplete.status_code == 422
        first_scores = {"Ahmed": 9, "Raafat": 8, "David": 5}
        recorded = client.post(
            first_url, json=options | {"taster_scores": first_scores}, headers=auth
        )
        assert recorded.status_code == 200, recorded.text
        first_brew = recorded.json()["brew_id"]
        assert recorded.json()["credited_trial_number"] == first["trial_number"]
        replayed = client.post(
            first_url,
            json=options | {"taster_scores": {"david": 5, "ahmed": 9, "raafat": 8}},
            headers=auth,
        )
        assert replayed.json() == recorded.json()
        brew = client.get(f"/api/v1/brews/{first_brew}", headers=auth).json()
        assert brew["taster_scores"] == first_scores
        assert brew["score"] is None

        second = suggest(["raafat", "DAVID", "ahmed"])
        assert second["study_key"] == first["study_key"]
        actual = second["suggested_params"].copy()
        actual["water_g"] = 245 if actual["water_g"] != 245 else 250
        second_scores = {"Ahmed": 5, "Raafat": 7, "David": 10}
        updated = client.post(
            f"/api/v1/optimisation/suggestions/{second['id']}/submit",
            json=options | {"parameters": actual, "taster_scores": second_scores},
            headers=auth,
        )
        assert updated.status_code == 200, updated.text
        second_brew = updated.json()["brew_id"]
        new_trial_number = updated.json()["credited_trial_number"]
        assert new_trial_number != second["trial_number"]

        results = client.get(
            "/api/v1/analytics/tasting-recipes", params={**context, "tasters": group}, headers=auth
        )
        assert results.status_code == 200, results.text
        favorites = {entry["name"]: entry["brew"]["id"] for entry in results.json()["favorites"]}
        assert favorites == {"Ahmed": first_brew, "David": second_brew, "Raafat": first_brew}
        assert {brew["id"] for brew in results.json()["candidates"]} == {first_brew, second_brew}

        ahmed = suggest(["ahmed"], repeat_brew_id=first_brew)
        assert ahmed["suggested_params"] == first["suggested_params"]
        subset = suggest(["David", "Ahmed"])
        assert len({first["study_key"], ahmed["study_key"], subset["study_key"]}) == 3

    storage = optuna.storages.RDBStorage(migrated_url)
    try:
        study = optuna.load_study(study_name=first["study_key"], storage=storage)
        assert study.metric_names == ["Ahmed", "David", "Raafat"]
        assert study.trials[first["trial_number"]].values == [9, 5, 8]
        assert study.trials[second["trial_number"]].state == optuna.trial.TrialState.FAIL
        assert study.trials[new_trial_number].values == [5, 10, 7]
        assert study.trials[new_trial_number].params == actual
        assert {trial.number for trial in study.best_trials} == {
            first["trial_number"],
            new_trial_number,
        }
        for suggestion, expected in [
            (ahmed, [(5.0,), (9.0,)]),
            (subset, [(5.0, 10.0), (9.0, 5.0)]),
        ]:
            seeded = optuna.load_study(study_name=suggestion["study_key"], storage=storage)
            assert (
                sorted(tuple(trial.values) for trial in seeded.trials if trial.values) == expected
            )
    finally:
        storage.engine.dispose()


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

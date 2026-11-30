import json
import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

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


def test_account_linked_brews_reuse_individual_scores_in_migrated_databases(
    migrated_url: str, migration_config: Config
) -> None:
    command.upgrade(migration_config, "head")
    settings = Settings(database_url=migrated_url, optuna_skip_compatibility_check=False)
    with TestClient(create_app(settings)) as client:

        def register(name: str) -> tuple[str, dict[str, str]]:
            credentials = {"email": f"{name}@example.com", "password": "test-password"}
            account = client.post("/api/v1/auth/register", json=credentials)
            assert account.status_code == 201, account.text
            login = client.post("/api/v1/auth/login", json=credentials)
            assert login.status_code == 200, login.text
            return account.json()["id"], {"Authorization": f"Bearer {login.json()['access_token']}"}

        owner_id, owner = register("host")
        guest_id, guest = register("guest")
        outsider_id, outsider = register("outsider")
        invited = client.post(
            "/api/v1/account/invitations", headers=owner, json={"email": "guest@example.com"}
        )
        assert invited.status_code == 204, invited.text
        invitation = client.get("/api/v1/account/connections", headers=guest)
        assert invitation.status_code == 200, invitation.text
        (incoming,) = invitation.json()["incoming"]
        assert incoming["member"]["id"] == owner_id
        accepted = client.post(
            f"/api/v1/account/connections/{incoming['id']}/accept", headers=guest
        )
        assert accepted.status_code == 204, accepted.text

        bean = client.post("/api/v1/beans", json={"name": "Shared coffee"}, headers=owner)
        assert bean.status_code == 200, bean.text
        equipment = client.post("/api/v1/equipment", json={"method": "aeropress"}, headers=owner)
        assert equipment.status_code == 200, equipment.text
        context = {
            "method_id": "aeropress",
            "variant_id": "aeropress_standard",
            "bean_id": bean.json()["id"],
            "equipment_id": equipment.json()["id"],
        }
        suggest_url = "/api/v1/optimisation/suggest"
        unavailable = client.post(
            suggest_url, headers=owner, json={**context, "member_ids": [owner_id, outsider_id]}
        )
        assert unavailable.status_code == 404, unavailable.text
        assert unavailable.json()["code"] == "member_not_connected"

        initial = client.post(
            suggest_url, headers=owner, json={**context, "member_ids": [owner_id, guest_id]}
        )
        assert initial.status_code == 200, initial.text
        group = initial.json()
        assert set(group["member_ids"]) == {owner_id, guest_id}
        guided_scores = {owner_id: 9, guest_id: 4}
        guided = {
            "parameters": group["suggested_params"],
            "profile_version": group["profile_version"],
            "brewed_at": "2026-02-20T10:00:00Z",
            "comments": "Private host notes",
            "member_scores": guided_scores,
        }
        submit_url = f"/api/v1/optimisation/suggestions/{group['id']}/submit"
        incomplete = client.post(
            submit_url, json={**guided, "member_scores": {owner_id: 9}}, headers=owner
        )
        assert incomplete.status_code == 422, incomplete.text
        submitted = client.post(submit_url, json=guided, headers=owner)
        assert submitted.status_code == 200, submitted.text
        feedback = submitted.json()
        assert feedback["feedback_status"] == "scored"
        replay = client.post(
            submit_url,
            headers=owner,
            json={**guided, "member_scores": {guest_id: 4, owner_id: 9}},
        )
        assert replay.status_code == 200, replay.text
        assert replay.json() == feedback
        guided_id = feedback["brew_id"]

        older_params = group["suggested_params"].copy()
        older_params["water_g"] = 245 if older_params["water_g"] != 245 else 250
        historical_at = "2024-06-01T09:30:00Z"
        manual_scores = {owner_id: 2.25, guest_id: 9.25}
        manual = {
            "method": context["method_id"],
            "variant_id": context["variant_id"],
            "bean_id": context["bean_id"],
            "equipment_id": context["equipment_id"],
            "profile_version": group["profile_version"],
            "parameters": older_params,
            "brewed_at": historical_at,
        }
        journal_headers = {**owner, "Idempotency-Key": str(uuid4())}
        historical_brew = {**manual, "member_scores": manual_scores}
        with ThreadPoolExecutor(max_workers=2) as executor:
            saved, concurrent_replay = executor.map(
                lambda _: client.post(
                    "/api/v1/brews", headers=journal_headers, json=historical_brew
                ),
                range(2),
            )
        assert saved.status_code == 201, saved.text
        assert concurrent_replay.status_code == 201, concurrent_replay.text
        assert concurrent_replay.json() == saved.json()
        brewed_at = datetime.fromisoformat(saved.json()["brewed_at"].replace("Z", "+00:00"))
        assert brewed_at.replace(tzinfo=timezone.utc) == datetime.fromisoformat(
            historical_at.replace("Z", "+00:00")
        )
        manual_id = saved.json()["id"]
        same = client.post("/api/v1/brews", headers=journal_headers, json=historical_brew)
        assert same.status_code == 201 and same.json()["id"] == manual_id
        conflict = client.post(
            "/api/v1/brews",
            headers=journal_headers,
            json={**historical_brew, "member_scores": {owner_id: 2.25, guest_id: 8}},
        )
        assert conflict.status_code == 409
        private = client.post("/api/v1/brews", headers=owner, json={**manual, "score": 10})
        assert private.status_code == 201, private.text
        private_id = private.json()["id"]

        for brew_id, scores in [(guided_id, guided_scores), (manual_id, manual_scores)]:
            brew_url = f"/api/v1/brews/{brew_id}"
            host_view = client.get(brew_url, headers=owner)
            guest_view = client.get(brew_url, headers=guest)
            assert host_view.status_code == guest_view.status_code == 200, guest_view.text
            assert host_view.json()["member_scores"] == scores
            assert guest_view.json()["member_scores"] == {guest_id: scores[guest_id]}
            assert guest_view.json()["score"] == scores[guest_id]
            assert guest_view.json()["comments"] is None
            assert client.get(brew_url, headers=outsider).status_code == 404
        assert client.get(f"/api/v1/brews/{guided_id}", headers=owner).json()["comments"] == (
            "Private host notes"
        )
        assert client.get(f"/api/v1/brews/{private_id}", headers=guest).status_code == 404

        for url in ["/api/v1/brews", "/api/v1/brews/shared"]:
            history = client.get(url, headers=guest)
            assert history.status_code == 200, history.text
            assert [brew["id"] for brew in history.json()] == [guided_id, manual_id]
            assert all(set(brew["member_scores"]) == {guest_id} for brew in history.json())
            outside = client.get(url, headers=outsider)
            assert outside.status_code == 200, outside.text
            assert outside.json() == []

        best = client.get("/api/v1/analytics/best-recipe", headers=guest, params=context)
        assert best.status_code == 200, best.text
        assert best.json()["brew"]["id"] == manual_id
        assert best.json()["brew"]["score"] == manual_scores[guest_id]

        renamed = client.patch("/api/v1/account", headers=guest, json={"name": "Renamed guest"})
        assert renamed.status_code == 200, renamed.text
        more = client.post(
            suggest_url, headers=owner, json={**context, "member_ids": [guest_id, owner_id]}
        )
        assert more.status_code == 200, more.text
        assert more.json()["study_key"] == group["study_key"]
        personal = client.post(suggest_url, headers=guest, json=context)
        assert personal.status_code == 200, personal.text
        assert personal.json()["study_key"] != group["study_key"]

    storage = optuna.storages.RDBStorage(migrated_url)
    try:
        group_study = optuna.load_study(study_name=group["study_key"], storage=storage)
        outcomes = group_study.get_trials(
            deepcopy=False, states=(optuna.trial.TrialState.COMPLETE,)
        )
        assert len(outcomes) == 2
        by_number = {trial.number: trial for trial in outcomes}
        original = by_number[feedback["credited_trial_number"]]
        manual_trial = next(trial for trial in outcomes if trial.number != original.number)
        assert original.params == group["suggested_params"]
        assert original.values == [guided_scores[member_id] for member_id in group["member_ids"]]
        assert manual_trial.params == older_params
        assert manual_trial.values == [
            manual_scores[member_id] for member_id in group["member_ids"]
        ]

        personal_study = optuna.load_study(study_name=personal.json()["study_key"], storage=storage)
        observed = {
            trial.value: trial.params
            for trial in personal_study.get_trials(
                deepcopy=False, states=(optuna.trial.TrialState.COMPLETE,)
            )
        }
        assert observed == {4: group["suggested_params"], 9.25: older_params}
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


def test_upgrade_adds_admin_rights_and_keeps_one_active_admin(
    migrated_url: str, migration_config: Config
) -> None:
    from jose import jwt

    from coffee_backend.cli.db import get_cli_db_session
    from coffee_backend.services.account_admin import AccountAdminService

    command.upgrade(migration_config, "0011_shared_brews")
    settings = Settings(database_url=migrated_url)
    engine = sa.create_engine(migrated_url)
    ids = [uuid4(), uuid4()]
    try:
        with engine.begin() as connection:
            users = reflect_tables(connection, "users").tables["users"]
            connection.execute(
                users.insert(),
                [
                    {"id": user_id, "email": f"user{index}@example.com", "hashed_password": "hash"}
                    for index, user_id in enumerate(ids)
                ],
            )
        command.upgrade(migration_config, "head")
    finally:
        engine.dispose()

    def legacy_headers(user_id):
        token = jwt.encode(
            {"sub": str(user_id), "exp": datetime(2099, 1, 1, tzinfo=timezone.utc)},
            settings.jwt_secret,
            algorithm=settings.jwt_algorithm,
        )
        return {"Authorization": f"Bearer {token}"}

    with TestClient(create_app(settings)) as client:
        headers = [legacy_headers(user_id) for user_id in ids]
        for header in headers:
            assert client.get("/api/v1/auth/me", headers=header).json()["role"] == "member"
            assert client.get("/api/v1/admin/users", headers=header).status_code == 403
        with get_cli_db_session(settings) as db:
            for index in range(len(ids)):
                AccountAdminService(db).promote(f"user{index}@example.com")

        def deactivate(index):
            return client.patch(
                f"/api/v1/admin/users/{ids[1-index]}",
                headers=headers[index],
                json={"is_active": False},
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            statuses = sorted(response.status_code for response in executor.map(deactivate, [0, 1]))
        # A request that passed initial sign-in is refused under the lock if its actor lost access.
        assert statuses in ([200, 401], [200, 403])
        remaining = [
            header for header in headers if client.get("/api/v1/auth/me", headers=header).is_success
        ]
        assert len(remaining) == 1
        accounts = client.get("/api/v1/admin/users", headers=remaining[0]).json()["items"]
        assert sum(user["role"] == "admin" and user["is_active"] for user in accounts) == 1


def test_existing_credentials_survive_temporary_password_upgrade(
    migrated_url: str, migration_config: Config
) -> None:
    from coffee_backend.core.security import create_access_token, hash_password

    command.upgrade(migration_config, "0012_admin_management")
    settings = Settings(database_url=migrated_url)
    engine = sa.create_engine(migrated_url)
    user_id = uuid4()
    user = {"email": "existing@example.com", "password": "existing-password"}
    try:
        with engine.begin() as connection:
            users = reflect_tables(connection, "users").tables["users"]
            connection.execute(
                users.insert().values(
                    id=user_id,
                    email=user["email"],
                    hashed_password=hash_password(user["password"], settings),
                    role="admin",
                )
            )
        command.upgrade(migration_config, "head")

        original = {"Authorization": f"Bearer {create_access_token(user_id, settings)}"}
        with TestClient(create_app(settings)) as client:
            assert client.get("/api/v1/auth/me", headers=original).status_code == 200
            login = client.post("/api/v1/auth/login", json=user)
            assert login.status_code == 200 and "access_token" in login.json()
            response = client.post(
                "/api/v1/admin/users", headers=original, json={"email": "new@example.com"}
            )
            assert response.status_code == 201, response.text
            created = response.json()
            temporary = client.post(
                "/api/v1/auth/login",
                json={"email": created["email"], "password": created["temporary_password"]},
            ).json()
            assert temporary["password_change_required"] is True
            pending_id = UUID(created["user_id"])

        command.downgrade(migration_config, "0012_admin_management")
        with engine.connect() as connection:
            users = reflect_tables(connection, "users").tables["users"]
            assert connection.scalar(sa.select(users.c.is_active).where(users.c.id == user_id))
            assert not connection.scalar(
                sa.select(users.c.is_active).where(users.c.id == pending_id)
            )
    finally:
        engine.dispose()

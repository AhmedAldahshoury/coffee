from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import optuna
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from coffee_backend.core.config import Settings
from coffee_backend.db.models.method_profile import MethodProfile
from coffee_backend.db.models.optuna_study import StudyContext, Suggestion
from coffee_backend.db.session import create_engine_from_settings

CONTEXT = {"method_id": "aeropress", "variant_id": "aeropress_standard"}
BASELINE = {
    "dose_g": 15.0,
    "water_g": 230,
    "grind_step": 18,
    "temp_c": 85,
    "steep_s": 60,
    "plunge_s": 25,
    "stir_count": 5,
}


def login(client: TestClient, email: str) -> dict[str, str]:
    credentials = {"email": email, "password": "profile-test-password"}
    assert client.post("/api/v1/auth/register", json=credentials).status_code == 201
    response = client.post("/api/v1/auth/login", json=credentials)
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def suggest(client: TestClient, auth: dict[str, str], **options: object) -> dict:
    response = client.post("/api/v1/optimisation/suggest", json=CONTEXT | options, headers=auth)
    assert response.status_code == 200, response.text
    return response.json()


def submit(client: TestClient, auth: dict[str, str], suggestion: dict, score: float) -> dict:
    response = client.post(
        f"/api/v1/optimisation/suggestions/{suggestion['id']}/submit",
        json={
            "parameters": suggestion["suggested_params"],
            "brewed_at": datetime.now(timezone.utc).isoformat(),
            "score": score,
        },
        headers=auth,
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_baseline_locks_repeat_and_sampler_history(
    client: TestClient, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = login(client, "starter@example.com")
    observations = []
    sample_independent = optuna.samplers.TPESampler.sample_independent

    def observe(sampler, study, trial, name, distribution):
        completed = study.get_trials(deepcopy=False, states=[optuna.trial.TrialState.COMPLETE])
        observations.append(
            (sampler._n_startup_trials, [observation.value for observation in completed])
        )
        return sample_independent(sampler, study, trial, name, distribution)

    monkeypatch.setattr(optuna.samplers.TPESampler, "sample_independent", observe)
    first = suggest(client, auth)
    assert first["suggested_params"] == BASELINE
    assert observations == []
    saved = submit(client, auth, first, 8.4)

    locked = suggest(client, auth, locked_params={"temp_c": 90})
    assert locked["suggested_params"]["temp_c"] == 90
    assert locked["study_key"] == first["study_key"]
    assert observations and all(item == (5, [8.4]) for item in observations)
    unknown_lock = client.post(
        "/api/v1/optimisation/suggest",
        json=CONTEXT | {"locked_params": {"temp_c": 120}},
        headers=auth,
    )
    assert unknown_lock.status_code == 422

    repeated = suggest(client, auth, repeat_brew_id=saved["brew_id"])
    assert repeated["suggested_params"] == first["suggested_params"]
    reused = submit(client, auth, repeated, 7.9)
    assert reused["brew_id"] != saved["brew_id"]

    study = optuna.load_study(study_name=first["study_key"], storage=test_settings.database_url)
    completed = study.get_trials(states=[optuna.trial.TrialState.COMPLETE])
    assert [item.value for item in completed] == [8.4, 7.9]
    assert all(item.params == BASELINE for item in completed)


def test_solo_suggestions_use_own_scored_canonical_brews_once(
    client: TestClient, test_settings: Settings
) -> None:
    auth = login(client, "journal@example.com")
    other = login(client, "other-journal@example.com")
    bean = client.post("/api/v1/beans", json={"name": "Another coffee"}, headers=auth).json()
    params = BASELINE | {"water_g": 245}
    manual = {
        "method": CONTEXT["method_id"],
        "variant_id": CONTEXT["variant_id"],
        "brewed_at": "2025-12-10T09:00:00Z",
        "profile_version": 1,
        "parameters": params,
        "score": 7.25,
    }
    matching = client.post("/api/v1/brews", json=manual, headers=auth)
    other_bean = client.post("/api/v1/brews", json=manual | {"bean_id": bean["id"]}, headers=auth)
    another_owner = client.post("/api/v1/brews", json=manual, headers=other)
    assert matching.status_code == other_bean.status_code == another_owner.status_code == 201

    proposal = suggest(client, auth)
    suggest(client, auth)
    warm = client.post("/api/v1/optimisation/warm_start", json=CONTEXT, headers=auth)
    assert warm.status_code == 200
    assert warm.json()["added"] == 0
    study = optuna.load_study(study_name=proposal["study_key"], storage=test_settings.database_url)
    (completed,) = study.get_trials(states=(optuna.trial.TrialState.COMPLETE,))
    assert completed.params == params
    assert completed.value == 7.25
    assert completed.user_attrs["coffee_brew_id"] == matching.json()["id"]


def test_profile_change_separates_studies_and_repeat_can_pin_old_version(
    client: TestClient, test_settings: Settings
) -> None:
    auth = login(client, "versions@example.com")
    other = login(client, "other-versions@example.com")
    bean = client.post("/api/v1/beans", json={"name": "Light roast"}, headers=auth).json()
    equipment = client.post("/api/v1/equipment", json={"method": "aeropress"}, headers=auth).json()
    scope = {"bean_id": bean["id"], "equipment_id": equipment["id"]}
    earlier = suggest(client, auth, **scope)
    earlier_result = submit(client, auth, earlier, 8.0)

    engine = create_engine_from_settings(test_settings)
    try:
        with Session(engine) as session:
            original = session.get(MethodProfile, ("aeropress", "aeropress_standard", 1))
            assert original is not None
            session.add(
                MethodProfile(
                    method_id=original.method_id,
                    variant_id=original.variant_id,
                    schema_version=2,
                    parameters=[
                        {**spec, "default": 220} if spec["name"] == "water_g" else spec
                        for spec in original.parameters
                    ],
                )
            )
            session.commit()
    finally:
        engine.dispose()

    current = suggest(client, auth, **scope)
    assert current["profile_version"] == 2
    assert current["study_key"] == earlier["study_key"] + "|p:2"
    assert current["suggested_params"]["water_g"] == 220
    repeated = suggest(client, auth, repeat_brew_id=earlier_result["brew_id"], **scope)
    assert repeated["profile_version"] == 1
    assert repeated["study_key"] == earlier["study_key"]
    assert repeated["suggested_params"] == earlier["suggested_params"]

    private_insights = client.get(
        "/api/v1/optimisation/insights",
        params={"study_key": earlier["study_key"]},
        headers=other,
    )
    assert private_insights.status_code == 404
    invalid_context = client.post(
        "/api/v1/optimisation/suggest", json=CONTEXT | scope, headers=other
    )
    assert invalid_context.status_code == 404


def test_concurrent_suggestions_share_one_new_context(client: TestClient, test_settings: Settings):
    auth = login(client, "parallel@example.com")
    with ThreadPoolExecutor(max_workers=4) as executor:
        suggestions = list(executor.map(lambda _: suggest(client, auth), range(4)))

    assert {item["trial_number"] for item in suggestions} == {0, 1, 2, 3}
    assert len({item["study_key"] for item in suggestions}) == 1
    assert (
        next(item["suggested_params"] for item in suggestions if item["trial_number"] == 0)
        == BASELINE
    )
    engine = create_engine_from_settings(test_settings)
    try:
        with Session(engine) as session:
            assert len(session.scalars(select(StudyContext)).all()) == 1
    finally:
        engine.dispose()


def test_failed_suggestion_save_resolves_orphan_and_retries_baseline(
    client: TestClient, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = login(client, "orphan@example.com")
    original_commit = Session.commit

    def fail_suggestion_save(session: Session):
        if any(isinstance(model, Suggestion) for model in session.new):
            raise RuntimeError("suggestion save failed")
        original_commit(session)

    with monkeypatch.context() as patch:
        patch.setattr(Session, "commit", fail_suggestion_save)
        with pytest.raises(RuntimeError, match="suggestion save failed"):
            suggest(client, auth)

    recovered = suggest(client, auth)
    assert recovered["suggested_params"] == BASELINE
    study = optuna.load_study(study_name=recovered["study_key"], storage=test_settings.database_url)
    assert [trial.state for trial in study.trials] == [
        optuna.trial.TrialState.FAIL,
        optuna.trial.TrialState.RUNNING,
    ]


def test_concurrent_warm_start_skips_legacy_and_prior_applied_brews(
    client: TestClient, test_settings: Settings
) -> None:
    auth = login(client, "warm@example.com")
    first = suggest(client, auth)
    prior = submit(client, auth, first, 8.1)
    common = {
        "method": CONTEXT["method_id"],
        "variant_id": CONTEXT["variant_id"],
        "brewed_at": datetime.now(timezone.utc).isoformat(),
    }
    history = client.post(
        "/api/v1/brews",
        json=common
        | {"profile_version": 1, "parameters": BASELINE | {"water_g": 235}, "score": 7.5},
        headers=auth,
    )
    legacy = client.post(
        "/api/v1/brews",
        json=common
        | {
            "parameters": {"grind_size": 10, "water_temp": 90.0, "brew_time_sec": 120},
            "score": 6.0,
        },
        headers=auth,
    )
    assert history.status_code == legacy.status_code == 201

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(
            executor.map(
                lambda _: client.post(
                    "/api/v1/optimisation/warm_start", json=CONTEXT, headers=auth
                ),
                range(2),
            )
        )
    assert all(response.status_code == 200 for response in responses)
    assert sorted(response.json()["added"] for response in responses) == [0, 1]
    for response in responses:
        payload = response.json()
        assert payload["scanned"] == 3
        reasons = {item["brew_id"]: item["reason"] for item in payload["skip_reasons"]}
        assert reasons[prior["brew_id"]] == "already_observed"
        assert reasons[legacy.json()["id"]] == "incompatible_profile"

    study = optuna.load_study(study_name=first["study_key"], storage=test_settings.database_url)
    assert [(trial.params["water_g"], trial.value) for trial in study.trials] == [
        (230, 8.1),
        (235, 7.5),
    ]


def test_warm_start_and_apply_overlap_credit_brew_once(
    client: TestClient, test_settings: Settings
) -> None:
    auth = login(client, "overlap@example.com")
    proposal = suggest(client, auth)
    logged = client.post(
        "/api/v1/brews",
        json={
            "method": CONTEXT["method_id"],
            "variant_id": CONTEXT["variant_id"],
            "profile_version": proposal["profile_version"],
            "brewed_at": datetime.now(timezone.utc).isoformat(),
            "parameters": proposal["suggested_params"],
            "score": 8.6,
        },
        headers=auth,
    )
    assert logged.status_code == 201
    with ThreadPoolExecutor(max_workers=2) as executor:
        warm = executor.submit(
            client.post, "/api/v1/optimisation/warm_start", json=CONTEXT, headers=auth
        )
        apply = executor.submit(
            client.post,
            f"/api/v1/optimisation/suggestions/{proposal['id']}/apply",
            json={"brew_id": logged.json()["id"]},
            headers=auth,
        )
    warm_result, apply_result = warm.result(), apply.result()
    assert warm_result.status_code == 200
    if warm_result.json()["added"]:
        assert apply_result.status_code == 409
        assert apply_result.json()["code"] == "brew_already_observed"
    else:
        assert apply_result.status_code == 200, apply_result.text

    study = optuna.load_study(study_name=proposal["study_key"], storage=test_settings.database_url)
    completed = study.get_trials(states=[optuna.trial.TrialState.COMPLETE])
    assert [(trial.params, trial.value) for trial in completed] == [(BASELINE, 8.6)]


def test_insights_count_completed_trials_without_guessing_from_tied_scores(
    client: TestClient, test_settings: Settings
) -> None:
    auth = login(client, "insights@example.com")
    proposal = suggest(client, auth)
    study = optuna.load_study(study_name=proposal["study_key"], storage=test_settings.database_url)
    distributions = study.trials[0].distributions
    for water in [220, 230, 240]:
        study.add_trial(
            optuna.trial.create_trial(
                params=BASELINE | {"water_g": water}, distributions=distributions, value=8.0
            )
        )

    pruned = study.ask()
    pruned.report(10, 0)
    study.tell(pruned, state=optuna.trial.TrialState.PRUNED)
    insight = client.get(
        "/api/v1/optimisation/insights", params={"study_key": proposal["study_key"]}, headers=auth
    )
    assert insight.status_code == 200
    assert insight.json()["trial_count"] == 3
    assert insight.json()["parameter_importance"] == {}

    study.add_trial(
        optuna.trial.create_trial(
            params=BASELINE | {"water_g": 250}, distributions=distributions, value=8.5
        )
    )
    insight = client.get(
        "/api/v1/optimisation/insights", params={"study_key": proposal["study_key"]}, headers=auth
    )
    assert insight.status_code == 200, insight.text
    assert insight.json()["trial_count"] == 4
    assert "water_g" in insight.json()["parameter_importance"]

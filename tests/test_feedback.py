import json

import optuna
import pytest
from fastapi.testclient import TestClient
from optuna.trial import TrialState
from sqlalchemy.orm import Session

from coffee_backend.core.config import Settings
from coffee_backend.db.models.method_profile import MethodProfile
from coffee_backend.db.session import create_engine_from_settings
from coffee_backend.main import create_app
from coffee_backend.services.method_profile_service import INITIAL_METHOD_PROFILES


def _token(client: TestClient, email: str = "feedback@example.com") -> dict[str, str]:
    credentials = {"email": email, "password": "pass123"}
    assert client.post("/api/v1/auth/register", json=credentials).status_code == 201
    login = client.post("/api/v1/auth/login", json=credentials)
    assert login.status_code == 200
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


def _suggest(
    client: TestClient,
    headers: dict[str, str],
    method: str = "aeropress",
    variant: str = "aeropress_standard",
) -> dict:
    response = client.post(
        "/api/v1/optimisation/suggest",
        headers=headers,
        json={"method_id": method, "variant_id": variant},
    )
    assert response.status_code == 200, response.json()
    return response.json()


def _payload(suggestion: dict, *, edited: bool = False) -> dict:
    parameters = suggestion["suggested_params"].copy()
    if edited:
        grind = parameters["grind_step"]
        parameters["grind_step"] = grind + 1 if grind < 40 else grind - 1
    return {
        "parameters": parameters,
        "brewed_at": "2026-03-10T12:30:00Z",
        "score": 8.7,
        "comments": "Balanced and sweet",
    }


def _study(suggestion: dict, settings: Settings) -> optuna.Study:
    return optuna.load_study(study_name=suggestion["study_key"], storage=settings.database_url)


@pytest.mark.parametrize(
    ("method", "variant"),
    [
        ("aeropress", "aeropress_standard"),
        ("aeropress", "aeropress_inverted"),
        ("v60", "v60_default"),
    ],
)
def test_unchanged_feedback_completes_original_trial(
    client: TestClient, test_settings: Settings, method: str, variant: str
) -> None:
    headers = _token(client)
    suggestion = _suggest(client, headers, method, variant)
    url = f"/api/v1/optimisation/suggestions/{suggestion['id']}/submit"
    payload = _payload(suggestion)
    invalid = client.post(url, headers=headers, json={**payload, "score": None})
    assert invalid.status_code == 422
    assert client.get("/api/v1/brews", headers=headers).json() == []
    assert _study(suggestion, test_settings).trials[0].state == TrialState.RUNNING

    response = client.post(url, headers=headers, json=payload)
    assert response.status_code == 200, response.json()
    result = response.json()
    assert result["feedback_status"] == "scored"
    assert result["credited_trial_number"] == suggestion["trial_number"]
    assert result["method_id"] == method
    assert result["variant_id"] == variant
    (trial,) = _study(suggestion, test_settings).trials
    assert trial.state == TrialState.COMPLETE
    assert trial.params == payload["parameters"]
    assert trial.value == payload["score"]

    replay = client.post(url, headers=headers, json=payload)
    assert replay.status_code == 200
    assert replay.json() == result
    conflicting = client.post(url, headers=headers, json={**payload, "score": 7.5})
    assert conflicting.status_code == 409
    assert conflicting.json()["code"] == "suggestion_feedback_conflict"
    (brew,) = client.get("/api/v1/brews", headers=headers).json()
    assert brew["id"] == result["brew_id"]
    assert brew["profile_version"] == suggestion["profile_version"]


def test_apply_deduplicates_the_same_brew_and_warm_start(
    client: TestClient, test_settings: Settings
) -> None:
    headers = _token(client)
    first = _suggest(client, headers)
    second = _suggest(client, headers)
    payload = _payload(first, edited=True)
    create = client.post(
        "/api/v1/brews",
        headers=headers,
        json={
            **payload,
            "method": "aeropress",
            "variant_id": "aeropress_standard",
            "profile_version": first["profile_version"],
        },
    )
    assert create.status_code == 201, create.json()
    brew_id = create.json()["id"]
    response = client.post(
        f"/api/v1/optimisation/suggestions/{first['id']}/apply",
        headers=headers,
        json={"brew_id": brew_id},
    )
    assert response.status_code == 200, response.json()
    result = response.json()
    assert result["feedback_status"] == "scored"
    trials = _study(first, test_settings).trials
    assert trials[first["trial_number"]].state == TrialState.FAIL
    assert trials[first["trial_number"]].value is None
    trial = trials[result["credited_trial_number"]]
    assert trial.params == payload["parameters"]
    assert trial.value == payload["score"]

    duplicate = client.post(
        f"/api/v1/optimisation/suggestions/{second['id']}/apply",
        headers=headers,
        json={"brew_id": brew_id},
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "brew_already_observed"
    warm_start = client.post(
        "/api/v1/optimisation/warm_start",
        headers=headers,
        json={"method_id": "aeropress", "variant_id": "aeropress_standard"},
    )
    assert warm_start.status_code == 200
    assert warm_start.json()["added"] == 0
    assert (
        sum(trial.state == TrialState.COMPLETE for trial in _study(first, test_settings).trials)
        == 1
    )

    journal_brew = client.post(
        "/api/v1/brews",
        headers=headers,
        json={
            **payload,
            "method": "aeropress",
            "variant_id": "aeropress_standard",
            "profile_version": first["profile_version"],
            "brewed_at": "2026-03-10T13:30:00Z",
        },
    )
    assert journal_brew.status_code == 201
    warm_start = client.post(
        "/api/v1/optimisation/warm_start",
        headers=headers,
        json={"method_id": "aeropress", "variant_id": "aeropress_standard"},
    )
    assert warm_start.status_code == 200
    assert warm_start.json()["added"] == 1
    duplicate = client.post(
        f"/api/v1/optimisation/suggestions/{second['id']}/apply",
        headers=headers,
        json={"brew_id": journal_brew.json()["id"]},
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "brew_already_observed"
    assert _study(first, test_settings).trials[second["trial_number"]].state == TrialState.RUNNING


def test_legacy_brew_is_saved_without_scoring_suggested_parameters(
    client: TestClient, test_settings: Settings
) -> None:
    headers = _token(client)
    suggestion = _suggest(client, headers)
    parameters = {"grind_size": 10, "water_temp": 90.0, "brew_time_sec": 120}
    created = client.post(
        "/api/v1/brews",
        headers=headers,
        json={
            "method": "aeropress",
            "variant_id": "aeropress_standard",
            "parameters": parameters,
            "brewed_at": "2026-03-10T12:30:00Z",
            "score": 8,
        },
    )
    assert created.status_code == 201
    brew_id = created.json()["id"]
    response = client.post(
        f"/api/v1/optimisation/suggestions/{suggestion['id']}/apply",
        headers=headers,
        json={"brew_id": brew_id},
    )
    assert response.status_code == 200
    assert response.json()["feedback_status"] == "ineligible"
    assert response.json()["credited_trial_number"] is None
    brew = client.get(f"/api/v1/brews/{brew_id}", headers=headers).json()
    assert brew["parameters"] == parameters
    assert brew["score"] == 8
    (trial,) = _study(suggestion, test_settings).trials
    assert trial.state == TrialState.FAIL
    assert trial.value is None


def test_nonfinite_feedback_scores_are_rejected(client: TestClient) -> None:
    headers = {**_token(client), "Content-Type": "application/json"}
    suggestion = _suggest(client, headers)
    endpoint = f"/api/v1/optimisation/suggestions/{suggestion['id']}/submit"
    for score in (float("nan"), float("inf"), float("-inf")):
        response = client.post(
            endpoint,
            headers=headers,
            content=json.dumps({**_payload(suggestion), "score": score}),
        )
        assert response.status_code == 422
        assert response.json()["detail"][0]["loc"] == ["body", "score"]
    assert client.get("/api/v1/brews", headers=headers).json() == []


def test_replay_accepts_equivalent_numeric_recipe_values(client: TestClient) -> None:
    headers = _token(client)
    suggestion = _suggest(client, headers)
    endpoint = f"/api/v1/optimisation/suggestions/{suggestion['id']}/submit"
    payload = _payload(suggestion)
    payload["parameters"]["dose_g"] = 15
    initial = client.post(endpoint, headers=headers, json=payload)
    assert initial.status_code == 200, initial.json()
    payload["parameters"]["dose_g"] = 15.0
    replay = client.post(endpoint, headers=headers, json=payload)
    assert replay.status_code == 200
    assert replay.json() == initial.json()


def test_other_profile_version_stays_in_journal(
    client: TestClient, test_settings: Settings
) -> None:
    headers = _token(client)
    suggestion = _suggest(client, headers)
    base = next(p for p in INITIAL_METHOD_PROFILES if p["variant_id"] == "aeropress_standard")
    specs = [
        {**spec, "max": 50} if spec["name"] == "grind_step" else spec for spec in base["parameters"]
    ]
    engine = create_engine_from_settings(test_settings)
    with Session(engine) as db:
        db.add(MethodProfile(**{**base, "schema_version": 2, "parameters": specs}))
        db.commit()
    engine.dispose()
    payload = _payload(suggestion)
    payload["parameters"]["grind_step"] = 50
    payload["profile_version"] = 2

    response = client.post(
        f"/api/v1/optimisation/suggestions/{suggestion['id']}/submit",
        headers=headers,
        json=payload,
    )
    assert response.status_code == 200, response.json()
    assert response.json()["feedback_status"] == "ineligible"
    assert response.json()["credited_trial_number"] is None
    brew = client.get(f"/api/v1/brews/{response.json()['brew_id']}", headers=headers).json()
    assert brew["profile_version"] == 2
    assert brew["parameters"] == payload["parameters"]
    assert brew["score"] == payload["score"]
    (trial,) = _study(suggestion, test_settings).trials
    assert trial.state == TrialState.FAIL
    assert trial.value is None


@pytest.mark.parametrize(
    ("edited", "operation", "write_first"),
    [
        (False, "tell", False),
        (False, "tell", True),
        (True, "tell", True),
        (True, "add_trial", True),
    ],
)
def test_feedback_retry_after_optuna_interruption(
    client: TestClient,
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    edited: bool,
    operation: str,
    write_first: bool,
) -> None:
    headers = _token(client)
    suggestion = _suggest(client, headers)
    payload = _payload(suggestion, edited=edited)
    endpoint = f"/api/v1/optimisation/suggestions/{suggestion['id']}"
    original = getattr(optuna.Study, operation)

    def interrupted(self, *args, **kwargs):
        if write_first:
            original(self, *args, **kwargs)
        raise RuntimeError("simulated lost connection")

    with monkeypatch.context() as patch:
        patch.setattr(optuna.Study, operation, interrupted)
        accepted = client.post(f"{endpoint}/submit", headers=headers, json=payload)
    assert accepted.status_code == 202, accepted.json()
    brew_id = accepted.json()["brew_id"]
    assert brew_id
    assert accepted.json()["feedback_status"] == "pending"
    assert accepted.json()["credited_trial_number"] is None

    with TestClient(create_app(test_settings)) as restarted:
        recovered = restarted.get(endpoint, headers=headers)
        assert recovered.status_code == 200
        assert recovered.json()["feedback_status"] == "pending"
        assert recovered.json()["brew_id"] == brew_id
        conflicting = restarted.post(
            f"{endpoint}/submit", headers=headers, json={**payload, "score": 3.0}
        )
        assert conflicting.status_code == 409
        response = restarted.post(f"{endpoint}/submit", headers=headers, json=payload)
        assert response.status_code == 200, response.json()
        assert response.json()["feedback_status"] == "scored"
        assert response.json()["brew_id"] == brew_id
        (brew,) = restarted.get("/api/v1/brews", headers=headers).json()
        assert brew["id"] == brew_id
    (completed,) = [
        trial
        for trial in _study(suggestion, test_settings).trials
        if trial.state == TrialState.COMPLETE
    ]
    assert completed.number == response.json()["credited_trial_number"]
    assert completed.value == payload["score"]
    assert completed.params == payload["parameters"]

import json

import pytest
from fastapi.testclient import TestClient

from coffee_backend.core.config import Settings
from coffee_backend.db.models.method_profile import MethodProfile
from coffee_backend.db.session import create_engine_from_settings, create_sessionmaker

METHOD = {"method_id": "aeropress", "variant_id": "aeropress_standard"}
BREWED_AT = "2026-02-20T10:00:00+00:00"
RECIPE = {
    "dose_g": 15.0,
    "water_g": 230,
    "grind_step": 18,
    "temp_c": 85,
    "steep_s": 60,
    "plunge_s": 25,
    "stir_count": 5,
}


@pytest.fixture
def headers(client: TestClient) -> dict[str, str]:
    credentials = {"email": "contract@example.com", "password": "test-password"}
    assert client.post("/api/v1/auth/register", json=credentials).status_code == 201
    login = client.post("/api/v1/auth/login", json=credentials)
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


@pytest.mark.parametrize(
    "context",
    [
        METHOD,
        {"method_id": "aeropress", "variant_id": "aeropress_inverted"},
        {"method_id": "v60", "variant_id": "v60_default"},
    ],
)
def test_suggested_recipe_renders_and_saves_unchanged(
    client: TestClient, headers: dict[str, str], context: dict[str, str]
) -> None:
    result = client.post("/api/v1/optimisation/suggest", json=context, headers=headers)
    assert result.status_code == 200, result.text
    suggestion = result.json()
    assert suggestion["profile_version"] == 1
    params = suggestion["suggested_params"]
    if context["method_id"] == "aeropress":
        assert params.keys() == RECIPE.keys()
    else:
        assert {"ratio", "bloom_ratio", "bloom_s", "pours", "total_time_s"} <= params.keys()

    rendered = client.get(
        "/api/v1/recipes/render", params={**context, "params": json.dumps(params)}
    )
    assert rendered.status_code == 200, rendered.text
    recipe = rendered.json()
    assert recipe["parameters"] == params
    assert recipe["profile_version"] == suggestion["profile_version"]
    timers = [step["timer_seconds"] for step in recipe["steps"] if step["timer_seconds"]]
    if context["method_id"] == "aeropress":
        assert timers == [params["steep_s"], params["plunge_s"]]
    else:
        assert sum(timers) == params["total_time_s"]

    logged = client.post(
        "/api/v1/brews",
        headers=headers,
        json={
            "method": context["method_id"],
            "variant_id": context["variant_id"],
            "brewed_at": BREWED_AT,
            "parameters": params,
        },
    )
    assert logged.status_code == 201, logged.text
    saved = client.get(f"/api/v1/brews/{logged.json()['id']}", headers=headers)
    assert saved.status_code == 200, saved.text
    assert saved.json()["parameters"] == params
    assert saved.json()["profile_version"] == suggestion["profile_version"]
    replayed = client.get(
        "/api/v1/recipes/render",
        params={
            **context,
            "profile_version": saved.json()["profile_version"],
            "params": json.dumps(saved.json()["parameters"]),
        },
    )
    assert replayed.status_code == 200, replayed.text
    assert replayed.json() == recipe


def test_pinned_profile_still_renders_and_validates_after_update(
    client: TestClient, test_settings: Settings, headers: dict[str, str]
) -> None:
    payload = {
        "method": METHOD["method_id"],
        "variant_id": METHOD["variant_id"],
        "profile_version": 1,
        "brewed_at": BREWED_AT,
        "parameters": RECIPE,
    }
    created = client.post("/api/v1/brews", headers=headers, json=payload)
    assert created.status_code == 201, created.text
    old_recipe = created.json()

    engine = create_engine_from_settings(test_settings)
    try:
        with create_sessionmaker(engine)() as db:
            original = db.get(MethodProfile, ("aeropress", "aeropress_standard", 1))
            assert original is not None
            db.add(
                MethodProfile(
                    **METHOD,
                    schema_version=2,
                    parameters=[
                        {**spec, "default": 14.0, "max": 14.0} if spec["name"] == "dose_g" else spec
                        for spec in original.parameters
                    ],
                )
            )
            db.commit()
    finally:
        engine.dispose()

    assert client.get(f"/api/v1/brews/{old_recipe['id']}", headers=headers).json() == old_recipe
    pinned = client.get(
        "/api/v1/recipes/render",
        params={
            **METHOD,
            "profile_version": old_recipe["profile_version"],
            "params": json.dumps(old_recipe["parameters"]),
        },
    )
    assert pinned.status_code == 200, pinned.text
    assert pinned.json()["parameters"] == old_recipe["parameters"]
    assert pinned.json()["profile_version"] == 1

    latest = client.get("/api/v1/recipes/render", params=METHOD)
    assert latest.status_code == 200, latest.text
    assert latest.json()["profile_version"] == 2
    assert latest.json()["parameters"]["dose_g"] == 14.0
    assert client.post("/api/v1/brews", headers=headers, json=payload).status_code == 201
    rejected = client.post("/api/v1/brews", headers=headers, json={**payload, "profile_version": 2})
    assert rejected.status_code == 422
    assert "dose_g" in rejected.json()["fields"]


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"grind_step": True}, "grind_step"),
        ({"temp_c": 96}, "temp_c"),
        ({"dose_g": 15.25}, "dose_g"),
        ({"water_g": 231}, "water_g"),
        ({"grind_size": 10}, "grind_size"),
    ],
)
def test_invalid_profile_parameters_agree_on_render_and_brew(
    client: TestClient, headers: dict[str, str], changes: dict[str, object], field: str
) -> None:
    parameters = {**RECIPE, **changes}
    rendered = client.get(
        "/api/v1/recipes/render", params={**METHOD, "params": json.dumps(parameters)}
    )
    logged = client.post(
        "/api/v1/brews",
        headers=headers,
        json={
            "method": "aeropress",
            "variant_id": "aeropress_standard",
            "profile_version": 1,
            "brewed_at": BREWED_AT,
            "parameters": parameters,
        },
    )
    assert rendered.status_code == logged.status_code == 422
    assert rendered.json() == logged.json()
    assert field in logged.json()["fields"]


def test_render_defaults_and_brew_requires_confirmed_inputs(
    client: TestClient, headers: dict[str, str]
) -> None:
    rendered = client.get("/api/v1/recipes/render", params=METHOD)
    assert rendered.status_code == 200, rendered.text
    assert rendered.json()["parameters"] == RECIPE
    response = client.post(
        "/api/v1/brews",
        headers=headers,
        json={
            "method": "aeropress",
            "variant_id": "aeropress_standard",
            "profile_version": 1,
            "brewed_at": BREWED_AT,
            "parameters": {key: value for key, value in RECIPE.items() if key != "steep_s"},
        },
    )
    assert response.status_code == 422
    assert response.json()["fields"] == {"steep_s": "missing parameter"}


@pytest.mark.parametrize("bad_params", ["{", "[]", '{"dose_g":NaN}', '{"dose_g":1e999}'])
def test_render_rejects_malformed_or_nonfinite_input(client: TestClient, bad_params: str) -> None:
    response = client.get("/api/v1/recipes/render", params={**METHOD, "params": bad_params})
    assert response.status_code == 422


def test_unsupported_variant_and_missing_version(
    client: TestClient, headers: dict[str, str]
) -> None:
    for changes, status, code in [
        ({"variant_id": "unknown"}, 422, "unsupported_method_variant"),
        ({"profile_version": 999}, 404, "method_profile_version_not_found"),
    ]:
        context = {**METHOD, "profile_version": 1, **changes}
        rendered = client.get("/api/v1/recipes/render", params=context)
        logged = client.post(
            "/api/v1/brews",
            headers=headers,
            json={
                "method": context["method_id"],
                "variant_id": context["variant_id"],
                "profile_version": context["profile_version"],
                "brewed_at": BREWED_AT,
                "parameters": RECIPE,
            },
        )
        assert rendered.status_code == logged.status_code == status
        assert rendered.json()["code"] == logged.json()["code"] == code


@pytest.mark.parametrize("variant_id", [None, "aeropress_standard"])
def test_legacy_brew_remains_readable_and_unchanged(
    client: TestClient, headers: dict[str, str], variant_id: str | None
) -> None:
    legacy = {"grind_size": 10, "water_temp": 90.0, "brew_time_sec": 120}
    logged = client.post(
        "/api/v1/brews",
        headers=headers,
        json={
            "method": "aeropress",
            "variant_id": variant_id,
            "brewed_at": BREWED_AT,
            "parameters": legacy,
        },
    )
    assert logged.status_code == 201, logged.text
    saved = client.get(f"/api/v1/brews/{logged.json()['id']}", headers=headers)
    assert saved.status_code == 200, saved.text
    assert saved.json()["parameters"] == legacy
    assert saved.json()["profile_version"] is None
    assert saved.json()["variant_id"] == (variant_id or "aeropress_inverted")


def test_legacy_pourover_stays_distinct_from_canonical_v60(
    client: TestClient, headers: dict[str, str]
) -> None:
    legacy = {
        "grind_size": 12,
        "water_temp": 94.0,
        "bloom_time_sec": 40,
        "total_time_sec": 210,
    }
    response = client.post(
        "/api/v1/brews",
        headers=headers,
        json={
            "method": "pourover",
            "variant_id": "v60_default",
            "brewed_at": BREWED_AT,
            "parameters": legacy,
        },
    )
    assert response.status_code == 201, response.text
    saved = response.json()
    assert saved["method"] == "pourover"
    assert saved["variant_id"] == "v60_default"
    assert saved["parameters"] == legacy
    assert saved["profile_version"] is None

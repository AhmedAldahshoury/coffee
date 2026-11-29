from fastapi.testclient import TestClient

AEROPRESS = {
    "method": "aeropress",
    "variant_id": "aeropress_standard",
    "profile_version": 1,
    "brewed_at": "2026-02-20T10:00:00Z",
    "parameters": {
        "dose_g": 15,
        "water_g": 230,
        "grind_step": 18,
        "temp_c": 85,
        "steep_s": 60,
        "plunge_s": 25,
        "stir_count": 5,
    },
}
CONTEXT = {"method_id": "aeropress", "variant_id": "aeropress_standard"}


def login(client: TestClient, name: str) -> tuple[str, dict[str, str]]:
    credentials = {"email": f"{name}@example.com", "password": "test-password"}
    registered = client.post("/api/v1/auth/register", json=credentials)
    assert registered.status_code == 201, registered.text
    login_response = client.post("/api/v1/auth/login", json=credentials)
    assert login_response.status_code == 200, login_response.text
    return registered.json()["id"], {
        "Authorization": f"Bearer {login_response.json()['access_token']}"
    }


def create(client: TestClient, path: str, headers: dict[str, str], data: dict) -> dict:
    response = client.post(f"/api/v1/{path}", json=data, headers=headers)
    assert response.status_code in {200, 201}, response.text
    return response.json()


def test_private_references_and_study_reads(client: TestClient) -> None:
    _, owner = login(client, "owner")
    other_id, other = login(client, "other")
    bean = create(client, "beans", owner, {"name": "Owner's coffee"})
    equipment = create(client, "equipment", owner, {"method": "aeropress"})
    recipe = create(client, "recipes", owner, {"method": "aeropress", "name": "Owner's recipe"})
    for property_name, resource in [
        ("bean_id", bean),
        ("equipment_id", equipment),
        ("recipe_id", recipe),
    ]:
        brew = client.post(
            "/api/v1/brews",
            headers=other,
            json={**AEROPRESS, property_name: resource["id"]},
        )
        assert brew.status_code == 404
        assert brew.json()["code"] == "reference_not_found"

    scoped = {**CONTEXT, "bean_id": bean["id"], "equipment_id": equipment["id"]}
    for params in [
        {**CONTEXT, "bean_id": bean["id"]},
        {**CONTEXT, "equipment_id": equipment["id"]},
    ]:
        assert (
            client.post("/api/v1/optimisation/suggest", headers=other, json=params).status_code
            == 404
        )
        assert (
            client.get("/api/v1/analytics/best-recipe", headers=other, params=params).status_code
            == 404
        )

    suggestion = create(client, "optimisation/suggest", owner, scoped)
    url = f"/api/v1/optimisation/suggestions/{suggestion['id']}"
    assert client.get(url, headers=other).status_code == 404
    recovered = client.get(url, headers=owner)
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["bean_id"] == bean["id"]
    assert recovered.json()["equipment_id"] == equipment["id"]
    assert (
        client.get(
            "/api/v1/optimisation/insights",
            headers=other,
            params={"study_key": suggestion["study_key"]},
        ).status_code
        == 404
    )

    assert (
        client.get("/api/v1/brews", headers=other, params={"bean_id": bean["id"]}).status_code
        == 404
    )
    assert [user["id"] for user in client.get("/api/v1/users", headers=other).json()] == [other_id]


def test_history_and_highest_rated_recipe_match_exact_context(client: TestClient) -> None:
    _, owner = login(client, "context")
    bean = create(client, "beans", owner, {"name": "Selected coffee"})
    equipment = create(client, "equipment", owner, {"method": "aeropress"})
    scoped = {**CONTEXT, "bean_id": bean["id"]}
    best_url = "/api/v1/analytics/best-recipe"
    assert client.get(best_url, headers=owner, params=scoped).json() == {
        "brew": None,
        "repeat_count": 0,
        "score_stddev": None,
    }

    brew = {**AEROPRESS, "bean_id": bean["id"]}
    for payload in [
        {**brew, "score": 6},
        {**brew, "score": 8},
        {**brew, "score": 10, "status": "failed"},
        {**brew, "score": None},
        {**brew, "score": 10, "equipment_id": equipment["id"]},
        {**brew, "score": 10, "bean_id": None},
        {**brew, "score": 10, "variant_id": "aeropress_inverted"},
        {
            **brew,
            "score": 10,
            "profile_version": None,
            "parameters": {"grind_size": 10, "water_temp": 90.0, "brew_time_sec": 120},
        },
    ]:
        create(client, "brews", owner, payload)
    newest = create(
        client, "brews", owner, {**brew, "score": 8, "brewed_at": "2026-02-21T10:00:00Z"}
    )
    result = client.get(best_url, headers=owner, params=scoped)
    assert result.status_code == 200, result.text
    assert result.json() == {
        "brew": newest,
        "repeat_count": 3,
        "score_stddev": 0.9428090415820634,
    }

    filtered = client.get(
        "/api/v1/brews",
        headers=owner,
        params={
            "method": "aeropress",
            "variant_id": "aeropress_standard",
            "bean_id": bean["id"],
            "equipment_id": "none",
            "page_size": 20,
            "include_total": True,
        },
    )
    assert filtered.status_code == 200, filtered.text
    assert filtered.json()["total"] == 6
    assert filtered.json()["items"][0]["id"] == newest["id"]

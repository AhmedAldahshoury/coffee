from io import BytesIO

from fastapi.testclient import TestClient
from PIL import Image


def login(client: TestClient, email: str) -> dict[str, str]:
    credentials = {"email": email, "password": "local-test-password"}
    response = client.post("/api/v1/auth/register", json=credentials)
    assert response.status_code == 201, response.text
    response = client.post("/api/v1/auth/login", json=credentials)
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_profile_name_and_photo_stay_with_account(client: TestClient) -> None:
    assert client.get("/api/v1/account").status_code == 401
    headers = login(client, "ahmed@example.com")
    before = client.get("/api/v1/account", headers=headers).json()
    updated = client.patch("/api/v1/account", headers=headers, json={"name": " Ahmed "})
    assert updated.status_code == 200, updated.text
    assert updated.json() == {**before, "name": "Ahmed"}

    image = BytesIO()
    Image.new("RGB", (512, 256), "green").save(image, format="PNG")
    saved = client.put(
        "/api/v1/account/photo",
        headers=headers,
        files={"file": ("photo.png", image.getvalue(), "image/png")},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["has_photo"] is True
    photo = client.get("/api/v1/account/photo", headers=headers)
    assert photo.headers["content-type"] == "image/jpeg"
    with Image.open(BytesIO(photo.content)) as result:
        assert result.size == (256, 128)

    for content in [b"not an image", b"x" * (48 * 1024 + 1)]:
        rejected = client.put(
            "/api/v1/account/photo",
            headers=headers,
            files={"file": ("photo.jpg", content, "image/jpeg")},
        )
        assert rejected.status_code == 422
    assert client.get("/api/v1/account/photo", headers=headers).content == photo.content
    removed = client.delete("/api/v1/account/photo", headers=headers)
    assert removed.json()["has_photo"] is False
    assert client.get("/api/v1/account/photo", headers=headers).status_code == 404


def test_only_invited_account_can_accept_and_see_connected_members(client: TestClient) -> None:
    ahmed = login(client, "ahmed@example.com")
    david = login(client, "david@example.com")
    third_party = login(client, "other@example.com")
    david_profile = client.patch("/api/v1/account", headers=david, json={"name": "David"}).json()
    image = BytesIO()
    Image.new("RGB", (32, 32), "blue").save(image, format="JPEG")
    response = client.put(
        "/api/v1/account/photo",
        headers=david,
        files={"file": ("photo.jpg", image.getvalue(), "image/jpeg")},
    )
    assert response.status_code == 200
    david_photo = f"/api/v1/account/members/{david_profile['id']}/photo"

    connections = "/api/v1/account/connections"
    for email in ["unknown@example.com", "david@example.com", "david@example.com"]:
        invited = client.post("/api/v1/account/invitations", headers=ahmed, json={"email": email})
        assert invited.status_code == 204
    assert client.get(connections, headers=ahmed).json() == {"members": [], "incoming": []}
    assert client.get(david_photo, headers=ahmed).status_code == 404
    incoming = client.get(connections, headers=david).json()["incoming"]
    assert len(incoming) == 1
    assert incoming[0]["member"]["email"] == "ahmed@example.com"
    invitation = f"{connections}/{incoming[0]['id']}"
    for stranger in [ahmed, third_party]:
        assert client.post(f"{invitation}/accept", headers=stranger).status_code == 404

    for _ in range(2):
        assert client.post(f"{invitation}/accept", headers=david).status_code == 204
    record = client.get(connections, headers=ahmed).json()["members"][0]["member"]
    assert record == {**david_profile, "has_photo": True}
    assert client.get(connections, headers=david).json()["incoming"] == []
    assert client.get(connections, headers=third_party).json()["members"] == []
    assert client.get(david_photo, headers=ahmed).status_code == 200
    assert client.get(david_photo, headers=third_party).status_code == 404

    assert client.delete(invitation, headers=david).status_code == 204
    assert client.get(connections, headers=ahmed).json()["members"] == []
    assert client.get(david_photo, headers=ahmed).status_code == 404

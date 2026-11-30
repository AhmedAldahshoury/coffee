import json
from datetime import datetime, timezone

import optuna
from fastapi.testclient import TestClient
from jose import jwt
from sqlalchemy import select

from coffee_backend.cli.db import get_cli_db_session
from coffee_backend.db.models.user_invitation import UserInvitation
from coffee_backend.main import create_app
from coffee_backend.services.account_admin import AccountAdminService

ADMIN = "/api/v1/admin"
AUTH = "/api/v1/auth"
PASSWORD = "test-password"
OPTUNA = "/api/v1/optimisation"
METHODS = "/api/v1/methods"
LIMITS = f"{ADMIN}/optuna/aeropress/aeropress_inverted"
JOURNAL = f"{ADMIN}/journal"
CSV = (
    "date,brand,coffee amount,grinder setting,anti-static water,temperature,brewing time,"
    "pressing time,comments,failed,Host,David,Guest\n"
    "2024-01-01,Test coffee,15,16,50,85,90,25,,false,5,9,\n"
    "2024-01-02,Test coffee,11,55,50,100,180,75,,false,8,6,86\n"
    "2024-01-03,Test coffee,15,16,50,85,90,25,,true,10,10,\n"
    "2024-01-04,Test coffee,,,,,,,,,,,\n"
)


def sign_in(client: TestClient, email: str) -> dict[str, str]:
    response = client.post(f"{AUTH}/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def register(client: TestClient, email: str) -> tuple[str, dict[str, str]]:
    result = client.post(
        f"{AUTH}/register", json={"email": email, "password": PASSWORD, "role": "admin"}
    )
    assert result.status_code == 201, result.text
    assert result.json()["role"] == "member"
    return result.json()["id"], sign_in(client, email)


def connect(client: TestClient, host: dict[str, str], guest: dict[str, str], email: str) -> None:
    response = client.post("/api/v1/account/invitations", json={"email": email}, headers=host)
    assert response.status_code == 204
    incoming = client.get("/api/v1/account/connections", headers=guest).json()["incoming"]
    path = "/api/v1/account/connections/" + incoming[0]["id"] + "/accept"
    assert client.post(path, headers=guest).status_code == 204


def test_admin_invites_and_revokes_account_access(client, test_settings):
    host_id, host = register(client, "host@example.com")
    guest_id, guest = register(client, "david@example.com")
    with get_cli_db_session(test_settings) as db:
        AccountAdminService(db).promote("host@example.com")
    assert client.get(f"{AUTH}/me", headers=host).json()["role"] == "admin"
    assert client.get(f"{ADMIN}/users").status_code == 401
    assert client.get(f"{ADMIN}/users", headers=guest).status_code == 403
    assert (
        client.post(
            f"{ADMIN}/invitations", headers=guest, json={"email": "third@example.com"}
        ).status_code
        == 403
    )
    assert (
        client.patch(
            f"{ADMIN}/users/{guest_id}", headers=guest, json={"role": "admin", "is_active": True}
        ).status_code
        == 403
    )

    listed = client.get(f"{ADMIN}/users?page_size=1", headers=host).json()
    assert listed["total"] == 2 and listed["items"][0]["email"] == "david@example.com"
    assert "hashed_password" not in listed["items"][0]
    for access in ({"role": "member", "is_active": True}, {"role": "admin", "is_active": False}):
        response = client.patch(f"{ADMIN}/users/{host_id}", json=access, headers=host)
        assert response.status_code == 409 and response.json()["code"] == "last_admin"

    invites = f"{ADMIN}/invitations"
    created = client.post(invites, headers=host, json={"email": "First@example.com"})
    assert created.status_code == 201, created.text
    original = created.json()
    replacement = client.post(invites, headers=host, json={"email": "first@example.com"}).json()
    (pending,) = client.get(invites, headers=host).json()
    assert pending["id"] == replacement["id"] and "token" not in pending
    with get_cli_db_session(test_settings) as db:
        stored = db.scalars(select(UserInvitation)).all()
        assert all(
            row.token_digest not in {original["token"], replacement["token"]} for row in stored
        )

    accept = f"{AUTH}/accept-invitation"
    removed = client.delete(f"{invites}/{replacement['id']}", headers=host)
    assert removed.status_code == 204
    for invitation in (original, replacement):
        assert (
            client.post(
                accept, json={"token": invitation["token"], "password": PASSWORD}
            ).status_code
            == 404
        )
    third = client.post(invites, headers=host, json={"email": "new@example.com"}).json()
    payload = {"token": third["token"], "password": PASSWORD, "role": "admin"}
    recovery_settings = test_settings.model_copy(update={"allow_public_registration": False})
    with TestClient(create_app(recovery_settings)) as invite_only:
        assert invite_only.get(f"{AUTH}/registration").json() == {"public": False}
        assert (
            invite_only.post(
                f"{AUTH}/register", json={"email": "blocked@example.com", "password": PASSWORD}
            ).status_code
            == 403
        )
        joined = invite_only.post(accept, json=payload)
        assert joined.status_code == 201 and joined.json()["role"] == "member"
        assert joined.json()["email"] == "new@example.com"
        assert invite_only.post(accept, json=payload).status_code == 404
        sign_in(invite_only, "new@example.com")

    connect(client, host, guest, "david@example.com")
    historical = {
        "method": "aeropress",
        "variant_id": "aeropress_inverted",
        "brewed_at": "2024-02-02T10:00:00Z",
        "parameters": {},
        "member_scores": {guest_id: 7.5},
    }
    rendered = client.get(
        "/api/v1/recipes/render",
        params={
            "method_id": historical["method"],
            "variant_id": historical["variant_id"],
        },
    )
    historical["parameters"] = rendered.json()["parameters"]
    brew = client.post("/api/v1/brews", headers=host, json=historical)
    assert brew.status_code == 201, brew.text
    brew_path = f"/api/v1/brews/{brew.json()['id']}"

    deactivated = client.patch(
        f"{ADMIN}/users/{guest_id}", headers=host, json={"role": "member", "is_active": False}
    )
    assert deactivated.status_code == 200 and not deactivated.json()["is_active"]
    assert client.get(f"{AUTH}/me", headers=guest).status_code == 401
    assert client.get(brew_path, headers=guest).status_code == 401
    assert client.get(brew_path, headers=host).json()["member_scores"] == {guest_id: 7.5}
    assert client.get("/api/v1/account/connections", headers=host).json()["members"] == []
    assert (
        client.post(
            f"{AUTH}/login", json={"email": "david@example.com", "password": PASSWORD}
        ).status_code
        == 401
    )
    activated = client.patch(
        f"{ADMIN}/users/{guest_id}", headers=host, json={"role": "admin", "is_active": True}
    )
    assert activated.status_code == 200 and activated.json()["role"] == "admin"
    old_token = jwt.encode(
        {"sub": guest_id, "exp": datetime(2099, 1, 1, tzinfo=timezone.utc)},
        test_settings.jwt_secret,
        algorithm=test_settings.jwt_algorithm,
    )
    assert client.get(f"{AUTH}/me", headers=guest).status_code == 401
    assert (
        client.get(f"{AUTH}/me", headers={"Authorization": f"Bearer {old_token}"}).status_code
        == 401
    )
    new_guest = sign_in(client, "david@example.com")
    assert client.get(f"{ADMIN}/users", headers=new_guest).status_code == 200
    assert client.get(brew_path, headers=new_guest).json()["score"] == 7.5


def test_admin_import_and_publish_reuses_individual_ratings(client, test_settings):
    host_id, host = register(client, "host@example.com")
    guest_id, guest = register(client, "david@example.com")
    with get_cli_db_session(test_settings) as db:
        AccountAdminService(db).promote("host@example.com")
    connect(client, host, guest, "david@example.com")

    files = {"file": ("aeropress.data.csv", CSV, "text/csv")}
    assert client.post(f"{JOURNAL}/columns", headers=guest, files=files).status_code == 403
    assert client.post(f"{JOURNAL}/columns", headers=host, files=files).json() == {
        "columns": ["Host", "David", "Guest"]
    }
    possible = client.get(f"{JOURNAL}/owners/{host_id}/tasters", headers=host).json()
    assert {user["id"] for user in possible} == {host_id, guest_id}

    options = {
        "owner_id": host_id,
        "mapping": {"Host": host_id, "David": guest_id},
        "action": "preview",
    }

    def upload(headers, settings):
        return client.post(
            JOURNAL, headers=headers, files=files, data={"options": json.dumps(settings)}
        )

    assert upload(guest, options).status_code == 403
    assert upload(host, options).status_code == 422
    options["corrections"] = [{"record": 3, "column": "Guest", "score": 8.6}]
    preview = upload(host, options)
    assert preview.status_code == 200, preview.text
    assert preview.json() == {
        "brews": 3,
        "failed": 1,
        "ratings": 7,
        "unfinished": 1,
        "compatible": 1,
        "created": None,
    }
    assert client.get("/api/v1/brews", headers=host).json() == []
    options["action"] = "import"
    assert upload(host, options).json()["created"] == 3
    assert upload(host, options).json()["created"] == 0
    rows = client.get("/api/v1/brews/shared", headers=guest).json()
    assert len(rows) == 3 and all(list(row["member_scores"]) == [guest_id] for row in rows)
    older = next(row for row in rows if row["parameters"]["plunge_s"] == 75)
    assert older["score"] == 6 and older["taster_scores"] is None

    context = {
        "method_id": older["method"],
        "variant_id": older["variant_id"],
        "bean_id": older["bean_id"],
        "equipment_id": older["equipment_id"],
        "member_ids": [host_id, guest_id],
    }
    original = client.post(f"{OPTUNA}/suggest", headers=host, json=context).json()
    assert original["profile_version"] == 1
    delays = {
        "dose_g": {"min": 10, "max": 20, "step": 0.5},
        "grind_step": {"min": 1, "max": 60, "step": 1},
        "temp_c": {"min": 75, "max": 100, "step": 1},
        "steep_s": {"min": 30, "max": 240, "step": 5},
        "plunge_s": {"min": 15, "max": 75, "step": 5},
    }
    payload = {"expected_version": 1, "limits": delays}
    assert client.put(LIMITS, headers=guest, json=payload).status_code == 403
    bad = {"expected_version": 1, "limits": {"plunge_s": {"min": 15, "max": 71, "step": 5}}}
    assert client.post(f"{LIMITS}/preview", headers=host, json=bad).status_code == 422
    preview = client.post(f"{LIMITS}/preview", headers=host, json=payload)
    assert preview.json() == {
        "current_version": 1,
        "proposed_version": 2,
        "scored_brews": 2,
        "current_compatible": 1,
        "proposed_compatible": 2,
    }
    method = f"{METHODS}/aeropress/aeropress_inverted"
    assert client.get(method).json()["schema_version"] == 1
    published = client.put(LIMITS, headers=host, json=payload)
    assert published.status_code == 200, published.text
    assert published.json()["schema_version"] == 2
    assert client.get(method, params={"profile_version": 1}).json()["schema_version"] == 1
    assert client.put(LIMITS, headers=host, json=payload).status_code == 409

    new = client.post(
        f"{OPTUNA}/suggest", headers=host, json=context | {"locked_params": {"plunge_s": 75}}
    )
    assert new.status_code == 200, new.text
    saved = new.json()
    assert saved["profile_version"] == 2 and saved["suggested_params"]["plunge_s"] == 75
    old_study = optuna.load_study(
        study_name=original["study_key"], storage=test_settings.database_url
    )
    new_study = optuna.load_study(study_name=saved["study_key"], storage=test_settings.database_url)
    assert old_study.study_name != new_study.study_name

    def expected(host_score, guest_score):
        return [host_score if user == host_id else guest_score for user in saved["member_ids"]]

    complete = (optuna.trial.TrialState.COMPLETE,)
    assert [trial.values for trial in old_study.get_trials(states=complete)] == [expected(5, 9)]
    learned = {trial.params["plunge_s"]: trial for trial in new_study.get_trials(states=complete)}
    assert learned[25].values == expected(5, 9)
    assert learned[75].values == expected(8, 6)
    assert "stir_count" not in learned[75].params
    submit = client.post(
        f"{OPTUNA}/suggestions/{original['id']}/submit",
        headers=host,
        json={
            "parameters": original["suggested_params"],
            "brewed_at": "2024-02-02T10:00:00Z",
            "member_scores": {host_id: 6, guest_id: 7},
        },
    )
    assert submit.status_code == 200, submit.text
    assert submit.json()["profile_version"] == 1

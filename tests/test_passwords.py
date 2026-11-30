from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi.testclient import TestClient

from coffee_backend.cli.db import get_cli_db_session
from coffee_backend.core.security import create_access_token, verify_password
from coffee_backend.db.models.user import User
from coffee_backend.services.account_admin import AccountAdminService

AUTH = "/api/v1/auth"
USERS = "/api/v1/admin/users"
OWNER = "owner@example.com"
MEMBER = "member@example.com"
PASSWORD = "disposable-original-password"
NEW_PASSWORD = "disposable-new-password"


def authenticate(client: TestClient, email: str, password: str = PASSWORD):
    return client.post(f"{AUTH}/login", json={"email": email, "password": password})


def authorization(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def register(client: TestClient, email: str) -> dict[str, str]:
    response = client.post(f"{AUTH}/register", json={"email": email, "password": PASSWORD})
    assert response.status_code == 201, response.text
    return authorization(authenticate(client, email).json()["access_token"])


def test_admin_creates_account_and_requires_setup(client, test_settings):
    admin = register(client, OWNER)
    outsider = register(client, "outsider@example.com")
    with get_cli_db_session(test_settings) as db:
        AccountAdminService(db).promote(OWNER)

    payload = {"email": MEMBER, "name": "New member"}
    assert client.post(USERS, json=payload, headers=outsider).status_code == 403
    invite = client.post("/api/v1/admin/invitations", json={"email": MEMBER}, headers=admin)
    assert invite.status_code == 201
    created = client.post(USERS, json=payload, headers=admin)
    assert created.status_code == 201, created.text
    assert created.headers["Cache-Control"] == "no-store"
    credentials = created.json()
    temporary = credentials["temporary_password"]
    expires = datetime.fromisoformat(credentials["expires_at"].replace("Z", "+00:00"))
    assert (
        timedelta(hours=23, minutes=59)
        < expires - datetime.now(timezone.utc)
        <= timedelta(hours=24)
    )
    duplicate = client.post(USERS, json={"email": MEMBER.upper()}, headers=admin)
    assert duplicate.status_code == 409
    result = client.post(
        f"{AUTH}/accept-invitation",
        json={
            "token": invite.json()["token"],
            "password": PASSWORD,
        },
    )
    assert result.status_code == 404

    with get_cli_db_session(test_settings) as db:
        member_id = UUID(credentials["user_id"])
        member = db.get(User, member_id)
        assert member.name == "New member" and member.role == "member"
        assert member.hashed_password != temporary
        assert verify_password(temporary, member.hashed_password, test_settings)
        normal = authorization(
            create_access_token(member_id, test_settings, session_version=member.session_version)
        )

    login = authenticate(client, MEMBER, temporary)
    assert login.status_code == 200, login.text
    assert login.json()["password_change_required"] is True
    assert "access_token" not in login.json()
    setup = authorization(login.json()["password_setup_token"])
    for header in (setup, normal):
        for path in (f"{AUTH}/me", "/api/v1/brews", USERS):
            assert client.get(path, headers=header).status_code == 401
    assert (
        client.post(
            f"{AUTH}/change-password",
            json={"current_password": temporary, "new_password": NEW_PASSWORD},
            headers=setup,
        ).status_code
        == 401
    )

    finish = f"{AUTH}/complete-password-setup"
    assert (
        client.post(finish, headers=normal, json={"new_password": NEW_PASSWORD}).status_code == 401
    )
    assert client.post(finish, headers=setup, json={"new_password": "short"}).status_code == 422
    assert client.post(finish, headers=setup, json={"new_password": temporary}).status_code == 422

    def complete(_):
        return client.post(finish, headers=setup, json={"new_password": NEW_PASSWORD})

    with ThreadPoolExecutor(max_workers=2) as executor:
        answers = list(executor.map(complete, range(2)))
    (successful,) = [answer for answer in answers if answer.is_success]
    (rejected,) = [answer for answer in answers if not answer.is_success]
    assert rejected.status_code in {401, 409}
    new = authorization(successful.json()["access_token"])
    assert client.get(f"{AUTH}/me", headers=new).json()["id"] == str(member_id)
    assert client.get("/api/v1/brews", headers=new).status_code == 200
    assert client.get(USERS, headers=new).status_code == 403
    assert (
        client.post(finish, headers=setup, json={"new_password": NEW_PASSWORD}).status_code == 401
    )
    assert authenticate(client, MEMBER, temporary).status_code == 401
    assert authenticate(client, MEMBER, NEW_PASSWORD).status_code == 200


def test_change_password_and_admin_reset_revoke_prior_sessions(client, test_settings):
    admin = register(client, OWNER)
    signed_in = register(client, MEMBER)
    with get_cli_db_session(test_settings) as db:
        AccountAdminService(db).promote(OWNER)
    member_id = client.get(f"{AUTH}/me", headers=signed_in).json()["id"]
    other_session = authorization(authenticate(client, MEMBER).json()["access_token"])

    change = f"{AUTH}/change-password"
    invalid = client.post(
        change,
        headers=signed_in,
        json={
            "current_password": "incorrect-password",
            "new_password": NEW_PASSWORD,
        },
    )
    assert invalid.status_code == 422 and invalid.json()["code"] == "incorrect_current_password"
    assert client.get(f"{AUTH}/me", headers=signed_in).status_code == 200
    changed = client.post(
        change,
        headers=signed_in,
        json={
            "current_password": PASSWORD,
            "new_password": NEW_PASSWORD,
        },
    )
    assert changed.status_code == 200, changed.text
    refreshed = authorization(changed.json()["access_token"])
    assert client.get(f"{AUTH}/me", headers=refreshed).status_code == 200
    assert client.get(f"{AUTH}/me", headers=signed_in).status_code == 401
    assert client.get(f"{AUTH}/me", headers=other_session).status_code == 401
    assert authenticate(client, MEMBER).status_code == 401
    assert authenticate(client, MEMBER, NEW_PASSWORD).status_code == 200

    reset = f"{USERS}/{member_id}/reset-password"
    assert client.post(reset, headers=refreshed).status_code == 403
    own_id = client.get(f"{AUTH}/me", headers=admin).json()["id"]
    assert client.post(f"{USERS}/{own_id}/reset-password", headers=admin).status_code == 403
    issued = client.post(reset, headers=admin)
    assert issued.status_code == 200, issued.text
    first = issued.json()["temporary_password"]
    setup = authenticate(client, MEMBER, first).json()["password_setup_token"]
    assert client.get(f"{AUTH}/me", headers=refreshed).status_code == 401
    assert authenticate(client, MEMBER, NEW_PASSWORD).status_code == 401

    replacement = client.post(reset, headers=admin).json()["temporary_password"]
    assert replacement != first and authenticate(client, MEMBER, first).status_code == 401
    assert (
        client.post(
            f"{AUTH}/complete-password-setup",
            headers=authorization(setup),
            json={
                "new_password": NEW_PASSWORD,
            },
        ).status_code
        == 401
    )
    updated_setup = authenticate(client, MEMBER, replacement).json()["password_setup_token"]
    with get_cli_db_session(test_settings) as db:
        member = db.get(User, UUID(member_id))
        member.temporary_password_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    assert authenticate(client, MEMBER, replacement).status_code == 401
    assert (
        client.post(
            f"{AUTH}/complete-password-setup",
            headers=authorization(updated_setup),
            json={
                "new_password": NEW_PASSWORD,
            },
        ).status_code
        == 401
    )

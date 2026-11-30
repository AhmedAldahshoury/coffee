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


def test_admin_tasters_include_new_accounts_without_a_connection(client, test_settings):
    host_id, admin = register(client, "host@example.com")
    owner_id, member = register(client, "owner@example.com")
    with get_cli_db_session(test_settings) as db:
        AccountAdminService(db).promote("host@example.com")
    created = client.post(
        f"{ADMIN}/users", headers=admin, json={"email": "new@example.com", "name": "New account"}
    )
    assert created.status_code == 201, created.text
    account = created.json()
    target_id = account["user_id"]

    def tasters(headers):
        response = client.get("/api/v1/account/brew-tasters", headers=headers)
        assert response.status_code == 200, response.text
        return {user["id"] for user in response.json()}

    assert tasters(admin) == {host_id, owner_id, target_id}
    assert tasters(member) == {owner_id}
    assert client.get("/api/v1/account/connections", headers=admin).json()["members"] == []

    # Admins can map a new account into someone else's historical journal.
    files = {"file": ("aeropress.data.csv", CSV, "text/csv")}
    picker = f"{JOURNAL}/owners/{owner_id}/tasters"
    assert client.get(picker, headers=member).status_code == 403
    assert {user["id"] for user in client.get(picker, headers=admin).json()} == {
        host_id,
        owner_id,
        target_id,
    }
    options = {
        "owner_id": owner_id,
        "mapping": {"Host": owner_id, "David": target_id},
        "action": "import",
        "corrections": [{"record": 3, "column": "Guest", "score": 8.6}],
    }
    history = client.post(
        JOURNAL,
        headers=admin,
        files=files,
        data={"options": json.dumps(options | {"mapping": {"Host": owner_id}})},
    )
    assert history.status_code == 200 and history.json()["created"] == 3, history.text
    linked = client.post(JOURNAL, headers=admin, files=files, data={"options": json.dumps(options)})
    assert linked.status_code == 200 and linked.json()["created"] == 0, linked.text
    imported = client.get("/api/v1/brews", headers=member).json()
    assert len(imported) == 3 and all(brew["user_id"] == owner_id for brew in imported)
    assert client.get("/api/v1/brews/" + imported[0]["id"], headers=admin).status_code == 404

    context = {
        "method_id": "aeropress",
        "variant_id": "aeropress_inverted",
        "member_ids": [target_id],
    }
    suggestion = f"{OPTUNA}/suggest"
    denied = client.post(suggestion, headers=member, json=context)
    assert denied.status_code == 404 and denied.json()["code"] == "member_not_connected"
    proposed = client.post(suggestion, headers=admin, json=context)
    assert proposed.status_code == 200, proposed.text
    assert proposed.json()["member_ids"] == [target_id]
    params = proposed.json()["suggested_params"]
    brew_payload = {
        "method": context["method_id"],
        "variant_id": context["variant_id"],
        "profile_version": proposed.json()["profile_version"],
        "parameters": params,
        "brewed_at": "2024-02-02T10:00:00Z",
        "member_scores": {target_id: 8.5},
    }
    assert client.post("/api/v1/brews", headers=member, json=brew_payload).status_code == 404
    logged = client.post("/api/v1/brews", headers=admin, json=brew_payload)
    assert logged.status_code == 201, logged.text
    submit = f"{OPTUNA}/suggestions/{proposed.json()['id']}/submit"
    result = client.post(
        submit,
        headers=admin,
        json={
            "parameters": params,
            "member_scores": {target_id: 9},
            "brewed_at": "2024-02-03T10:00:00Z",
        },
    )
    assert result.status_code == 200 and result.json()["feedback_status"] == "scored", result.text
    summaries = client.get("/api/v1/analytics/member-recipes", headers=admin, params=context)
    assert summaries.status_code == 200, summaries.text
    assert summaries.json()["favorites"][0]["score"] == 9

    login = client.post(
        f"{AUTH}/login",
        json={
            "email": account["email"],
            "password": account["temporary_password"],
        },
    ).json()
    setup = {"Authorization": "Bearer " + login["password_setup_token"]}
    completed = client.post(
        f"{AUTH}/complete-password-setup", headers=setup, json={"new_password": PASSWORD}
    )
    guest = {"Authorization": "Bearer " + completed.json()["access_token"]}
    received = client.get("/api/v1/brews/shared", headers=guest).json()
    assert len(received) == 5
    assert {brew["score"] for brew in received} >= {8.5, 9}
    assert tasters(guest) == {target_id}
    connect(client, member, guest, account["email"])
    assert tasters(member) == {owner_id, target_id}
    accepted = client.post(suggestion, headers=member, json=context)
    assert accepted.status_code == 200, accepted.text

    deactivated = client.patch(
        f"{ADMIN}/users/{target_id}", headers=admin, json={"is_active": False}
    )
    assert deactivated.status_code == 200
    assert tasters(admin) == {host_id, owner_id}
    assert tasters(member) == {owner_id}
    assert client.post(suggestion, headers=admin, json=context).status_code == 404


def test_admin_can_download_all_brews_and_individual_scores(client, test_settings):
    import csv
    from datetime import timedelta
    from io import StringIO
    from uuid import UUID

    from coffee_backend.db.models.bean import Bean
    from coffee_backend.db.models.brew import Brew
    from coffee_backend.db.models.brew_participation import BrewParticipation
    from coffee_backend.db.models.enums import BrewStatus
    from coffee_backend.db.models.equipment import Equipment

    owner_id, admin = register(client, "host@example.com")
    guest_id, guest = register(client, "david@example.com")
    url = f"{JOURNAL}/export"
    with get_cli_db_session(test_settings) as db:
        AccountAdminService(db).promote("host@example.com")

    assert client.get(url).status_code == 401
    assert client.get(url, headers=guest).status_code == 403
    empty = client.get(url, headers=admin)
    assert empty.status_code == 200, empty.text
    header_only = csv.DictReader(StringIO(empty.content.decode("utf-8-sig")))
    assert header_only.fieldnames and "member_scores" in header_only.fieldnames
    assert list(header_only) == []

    owner, taster = UUID(owner_id), UUID(guest_id)
    started = datetime(2024, 1, 1, 12, tzinfo=timezone.utc)
    original = {"dose_g": 11.5, "plunge_s": 75, "grind_step": 55, "legacy_extra": "✓"}
    comments = 'Röstung, "citrus"\nSecond line'
    with get_cli_db_session(test_settings) as db:
        bean = Bean(user_id=owner, name="=Fancy Coffee", roaster="Rösterei")
        equipment = Equipment(
            user_id=owner, method="aeropress", grinder_model="Timemore", details={"name": "Main"}
        )
        shared = Brew(
            user_id=owner,
            bean=bean,
            equipment=equipment,
            method="aeropress",
            variant_id="aeropress_inverted",
            profile_version=1,
            parameters=original,
            brewed_at=started,
            comments=comments,
            tags=["one", "two"],
            extra_data={"anti_static_water": 0.4},
            taster_scores={"Guest": 6.5},
            participations=[
                BrewParticipation(user_id=owner, score=8),
                BrewParticipation(user_id=taster, score=9),
            ],
        )
        own = Brew(
            user_id=taster,
            method="v60",
            variant_id="v60_default",
            brewed_at=started + timedelta(days=1),
            parameters={"ratio": 16},
            score=0,
        )
        failed = Brew(
            user_id=owner,
            method="aeropress",
            variant_id="aeropress_inverted",
            brewed_at=started + timedelta(days=2),
            parameters={},
            comments="  =unsafe()",
            status=BrewStatus.FAILED,
            participations=[BrewParticipation(user_id=taster, score=None)],
        )
        db.add_all([shared, own, failed])
        for index in range(260):
            db.add(
                Brew(
                    user_id=taster,
                    method="aeropress",
                    variant_id="aeropress_standard",
                    parameters={"grind_size": index + 1},
                    brewed_at=started + timedelta(days=index + 3),
                )
            )
        db.commit()
        expected_order = [str(brew.id) for brew in (shared, own, failed)]

    response = client.get(url, headers=admin)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["content-disposition"] == 'attachment; filename="brews.csv"'
    assert response.headers["cache-control"] == "no-store"
    rows = list(csv.DictReader(StringIO(response.content.decode("utf-8-sig"))))
    assert len(rows) == 263
    assert [row["id"] for row in rows[:3]] == expected_order
    shared_row, own_row, failed_row = rows[:3]
    assert shared_row["user_id"] == owner_id and shared_row["brewer_email"] == "host@example.com"
    assert shared_row["brewed_at"].startswith("2024-01-01T12:00")
    assert shared_row["bean_name"].startswith("'")
    assert shared_row["grinder_model"] == "Timemore" and shared_row["bean_roaster"] == "Rösterei"
    assert shared_row["dose_g"] == "11.5" and shared_row["plunge_s"] == "75"
    assert shared_row["comments"] == comments
    assert json.loads(shared_row["parameters"]) == original
    assert json.loads(shared_row["taster_scores"]) == {"Guest": 6.5}
    assert json.loads(shared_row["member_scores"]) == {
        owner_id: {"name": None, "email": "host@example.com", "score": 8},
        guest_id: {"name": None, "email": "david@example.com", "score": 9},
    }
    assert json.loads(shared_row["tags"]) == ["one", "two"]
    assert json.loads(shared_row["extra_data"]) == {"anti_static_water": 0.4}
    assert own_row["user_id"] == guest_id and float(own_row["score"]) == 0
    assert failed_row["status"] == "failed" and failed_row["score"] == ""
    assert failed_row["comments"].startswith("'")
    assert json.loads(failed_row["member_scores"])[guest_id]["score"] is None
    assert all(row["score"] == "" for row in rows[3:])
    assert json.loads(rows[-1]["parameters"]) == {"grind_size": 260}
    assert "hashed_password" not in response.text and "session_version" not in response.text

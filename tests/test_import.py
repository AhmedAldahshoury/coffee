from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from coffee_backend.core.config import Settings
from coffee_backend.db.session import create_engine_from_settings, create_sessionmaker
from coffee_backend.main import create_app
from coffee_backend.schemas.import_export import CSVImportRequest
from coffee_backend.services.account_admin import AccountAdminService
from coffee_backend.services.import_export_service import ImportExportService


def auth_token(client):
    client.post("/api/v1/auth/register", json={"email": "imp@example.com", "password": "pass123"})
    res = client.post(
        "/api/v1/auth/login", json={"email": "imp@example.com", "password": "pass123"}
    )
    return res.json()["access_token"]


@pytest.fixture
def csv_client(test_settings: Settings):
    settings = test_settings.model_copy(update={"enable_local_csv_api": True})
    with TestClient(create_app(settings)) as client:
        user = client.post(
            "/api/v1/auth/register", json={"email": "imp@example.com", "password": "pass123"}
        )
        assert user.status_code == 201
        engine = create_engine_from_settings(settings)
        try:
            with create_sessionmaker(engine)() as db:
                AccountAdminService(db).promote("imp@example.com")
        finally:
            engine.dispose()
        yield client


def test_import_csv(csv_client):
    token = auth_token(csv_client)
    path = str(Path("aeropress.data.csv").resolve())
    headers = {"Authorization": f"Bearer {token}"}
    payload = {"method": "aeropress", "data_path": path}
    response = csv_client.post("/api/v1/import/csv", headers=headers, json=payload)
    assert response.status_code == 200
    assert response.json()["imported"] >= 1
    retry = csv_client.post("/api/v1/import/csv", headers=headers, json=payload)
    assert retry.status_code == 200
    assert retry.json()["imported"] == 0
    assert retry.json()["skipped"] == response.json()["processed"]
    brews = csv_client.get("/api/v1/brews", headers=headers).json()
    assert len(brews) == response.json()["inserted"]
    assert {brew["variant_id"] for brew in brews} == {"aeropress_standard"}
    assert all(brew["profile_version"] is None for brew in brews)
    assert any(
        "anti-static water" in (brew["extra_data"] or {}) and "water_g" not in brew["parameters"]
        for brew in brews
    )


def test_import_csv_invalid_row_is_rejected_with_error(csv_client, tmp_path):
    token = auth_token(csv_client)
    csv_path = tmp_path / "bad_aeropress.csv"
    csv_path.write_text(
        "date,score,grind_size,water_temp,brew_time_sec,unknown_key\n"
        "2024-01-01T10:00:00+00:00,8,10,90,120,oops\n",
        encoding="utf-8",
    )

    response = csv_client.post(
        "/api/v1/import/csv",
        headers={"Authorization": f"Bearer {token}"},
        json={"method": "aeropress", "data_path": str(csv_path)},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["imported"] == 0
    assert body["skipped"] == 1
    assert body["errors"] == [
        {
            "row": 2,
            "detail": "Unknown parameter keys",
            "code": "unknown_parameter_keys",
            "fields": {"unknown_key": "unknown parameter"},
        }
    ]


def test_import_csv_batches_commits(client, test_settings, tmp_path, monkeypatch):
    csv_path = tmp_path / "batch.csv"
    csv_path.write_text(
        "date,score,grind_size,water_temp,brew_time_sec\n"
        "2024-01-01T10:00:00+00:00,8,10,90,120\n"
        "2024-01-02T10:00:00+00:00,7,10,90,120\n"
        "2024-01-03T10:00:00+00:00,9,10,90,120\n",
        encoding="utf-8",
    )

    token = auth_token(client)
    user = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    user_id = UUID(user.json()["id"])
    monkeypatch.setattr(ImportExportService, "BATCH_SIZE", 2)
    commits = []
    engine = create_engine_from_settings(test_settings)
    try:
        with create_sessionmaker(engine)() as db:
            event.listen(db, "after_commit", lambda session: commits.append(session))
            result = ImportExportService(db).import_csv(
                user_id,
                CSVImportRequest(
                    method="aeropress", variant_id="aeropress_inverted", data_path=str(csv_path)
                ),
            )
    finally:
        engine.dispose()

    assert result.processed == 3
    assert result.inserted == 3
    assert result.imported == 3
    assert result.skipped == 0
    assert len(commits) == 2


def test_csv_reports_date_and_legacy_grinder_errors_without_blocking_valid_rows(
    csv_client, tmp_path
):
    token = auth_token(csv_client)
    csv_path = tmp_path / "mixed.csv"
    csv_path.write_text(
        "date,score,grinder setting,temperature,brewing time,variant_id\n"
        "not-a-date,8,10,90,120,aeropress_inverted\n"
        "2024-01-02,7,48,90,120,aeropress_inverted\n"
        "2024-01-03T10:00:00Z,9,10,90,120,aeropress_inverted\n",
        encoding="utf-8",
    )
    auth = {"Authorization": f"Bearer {token}"}
    response = csv_client.post(
        "/api/v1/import/csv",
        headers=auth,
        json={"method": "aeropress", "data_path": str(csv_path)},
    )
    assert response.status_code == 200
    assert response.json()["inserted"] == 1
    assert [error["code"] for error in response.json()["errors"]] == [
        "invalid_csv_date",
        "parameter_out_of_range",
    ]
    brew = csv_client.get("/api/v1/brews", headers=auth).json()[0]
    assert brew["variant_id"] == "aeropress_inverted"
    assert brew["parameters"]["grind_size"] == 10


def test_default_csv_api_does_not_access_paths(client, tmp_path):
    token = auth_token(client)
    response = client.get(
        "/api/v1/export/csv",
        headers={"Authorization": f"Bearer {token}"},
        params={"out_dir": str(tmp_path / "new")},
    )
    assert response.status_code == 404
    assert response.json()["code"] == "csv_api_disabled"
    assert not (tmp_path / "new").exists()

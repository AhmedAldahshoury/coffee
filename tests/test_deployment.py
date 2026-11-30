from uuid import uuid4

import optuna
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from coffee_backend.core.config import Settings
from coffee_backend.core.security import decode_access_token
from coffee_backend.db.session import get_db
from coffee_backend.main import create_app

POSTGRES_URL = "postgresql+psycopg://coffee@localhost/coffee"


def test_compose_builds_url_from_matching_postgres_credentials() -> None:
    custom = {
        "compose_postgres_host": "postgres",
        "postgres_db": "brew-journal",
        "postgres_user": "brew-admin",
        "postgres_password": "test${variable}@:/%?#value",
    }
    settings = Settings(database_url="", **custom)
    url = make_url(settings.database_url)
    assert url.host == "postgres" and url.port == 5432
    assert url.database == custom["postgres_db"] and url.username == custom["postgres_user"]
    assert url.password == custom["postgres_password"]
    assert Settings(database_url=POSTGRES_URL, **custom).database_url == POSTGRES_URL


def test_production_requires_postgres_explicit_origins_and_strong_key() -> None:
    with pytest.raises(ValueError, match="JWT_SECRET"):
        Settings(app_env="production", database_url=POSTGRES_URL, jwt_secret="short")
    with pytest.raises(ValueError, match="DATABASE_URL"):
        Settings(app_env="production", database_url="sqlite://", jwt_secret="a" * 32)
    with pytest.raises(ValueError, match="CORS_ALLOWED_ORIGINS"):
        Settings(
            app_env="production",
            database_url=POSTGRES_URL,
            jwt_secret="a" * 32,
            cors_allowed_origins=["*"],
        )


def test_production_disables_server_path_csv_even_when_enabled() -> None:
    settings = Settings(
        app_env="production",
        database_url=POSTGRES_URL,
        jwt_secret="a" * 32,
        enable_local_csv_api=True,
    )
    client = TestClient(create_app(settings))
    export = client.get("/api/v1/export/csv", params={"out_dir": "trusted"})
    imported = client.post(
        "/api/v1/import/csv", json={"method": "aeropress", "data_path": "trusted.csv"}
    )
    assert export.status_code == imported.status_code == 404
    assert export.json()["code"] == imported.json()["code"] == "csv_api_disabled"


def test_authentication_uses_resolved_app_settings_and_explicit_origins(
    test_settings: Settings,
) -> None:
    settings = test_settings.model_copy(
        update={"jwt_secret": str(uuid4()), "cors_allowed_origins": ["https://coffee.example"]}
    )
    credentials = {"email": "app-secret@example.com", "password": "test-password"}
    with TestClient(create_app(settings)) as client:
        registration = client.post("/api/v1/auth/register", json=credentials)
        assert registration.status_code == 201
        response = client.post("/api/v1/auth/login", json=credentials)
        token = response.json()["access_token"]
        assert str(decode_access_token(token, settings)) == registration.json()["id"]
        authorization = {"Authorization": f"Bearer {token}"}
        assert client.get("/api/v1/auth/me", headers=authorization).status_code == 200
        for origin, status in [("https://coffee.example", 200), ("https://others.example", 400)]:
            preflight = client.options(
                "/api/v1/auth/me",
                headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
            )
            assert preflight.status_code == status

    other = settings.model_copy(update={"jwt_secret": str(uuid4())})
    with TestClient(create_app(other)) as client:
        invalid = client.get("/api/v1/auth/me", headers=authorization)
        assert invalid.status_code == 401
        assert invalid.headers["WWW-Authenticate"] == "Bearer"


def test_readiness_returns_service_unavailable_on_database_failure(
    test_settings: Settings,
) -> None:
    class UnavailableSession:
        def execute(self, statement):
            raise OperationalError(None, None, RuntimeError("database unavailable"))

    app = create_app(test_settings)
    app.dependency_overrides[get_db] = UnavailableSession
    with TestClient(app) as client:
        response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {
        "detail": "Application database is temporarily unavailable",
        "code": "database_unavailable",
        "fields": None,
    }


def test_optimisation_storage_failure_returns_retryable_error(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unavailable(*args, **kwargs):
        raise OperationalError(None, None, RuntimeError("storage unavailable"))

    credentials = {"email": "outage@example.com", "password": "test-password"}
    with TestClient(create_app(test_settings)) as client:
        assert client.post("/api/v1/auth/register", json=credentials).status_code == 201
        token = client.post("/api/v1/auth/login", json=credentials).json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        context = {"method_id": "aeropress", "variant_id": "aeropress_standard"}
        saved = client.post("/api/v1/optimisation/suggest", json=context, headers=headers)
        assert saved.status_code == 200

        monkeypatch.setattr(optuna.storages, "RDBStorage", unavailable)
        response = client.post("/api/v1/optimisation/suggest", json=context, headers=headers)
        recovered = client.get(
            "/api/v1/optimisation/suggestions/" + saved.json()["id"], headers=headers
        )
    assert response.status_code == 503
    assert response.json()["code"] == "optimisation_storage_unavailable"
    assert recovered.status_code == 200
    assert recovered.json() == saved.json()

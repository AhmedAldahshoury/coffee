from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from coffee_backend.core.config import Settings
from coffee_backend.db.base import Base
from coffee_backend.db.session import create_engine_from_settings
from coffee_backend.main import create_app


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    db_path = tmp_path / "test.db"
    return Settings(database_url=f"sqlite:///{db_path}", jwt_secret="test-secret")


@pytest.fixture(autouse=True)
def create_db(test_settings: Settings) -> None:
    engine = create_engine_from_settings(test_settings)
    Base.metadata.create_all(bind=engine)
    engine.dispose()


@pytest.fixture
def client(test_settings: Settings) -> Generator[TestClient, None, None]:
    app = create_app(test_settings)
    with TestClient(app) as c:
        yield c

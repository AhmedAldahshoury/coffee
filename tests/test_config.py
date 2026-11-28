import pytest

from coffee_backend.core.config import Settings


def test_production_requires_non_default_jwt_secret() -> None:
    with pytest.raises(ValueError, match="JWT_SECRET"):
        Settings(app_env="production", jwt_secret="dev-secret")


def test_cors_origins_parsing() -> None:
    settings = Settings(cors_allowed_origins="http://localhost:3000, https://coffee.example.com")
    assert settings.cors_allowed_origins == [
        "http://localhost:3000",
        "https://coffee.example.com",
    ]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("", []),
        (
            "https://example.com, https://example.org",
            ["https://example.com", "https://example.org"],
        ),
        ('["https://example.com"]', ["https://example.com"]),
    ],
)
def test_cors_origins_from_dotenv(tmp_path, monkeypatch, value, expected) -> None:
    monkeypatch.delenv("CORS_ALLOWED_ORIGINS", raising=False)
    dotenv = tmp_path / ".env"
    dotenv.write_text(f"CORS_ALLOWED_ORIGINS={value}\n")
    assert Settings(_env_file=dotenv).cors_allowed_origins == expected

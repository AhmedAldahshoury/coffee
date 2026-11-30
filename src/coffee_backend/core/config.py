import json
from functools import lru_cache
from typing import Annotated

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        hide_input_in_errors=True,
    )

    app_env: str = "local"
    database_url: str = "sqlite:///./coffee.db"
    compose_postgres_host: str | None = None
    postgres_db: str = "coffee"
    postgres_user: str = "coffee"
    postgres_password: SecretStr = SecretStr("coffee-dev-password")
    jwt_secret: str = "dev-secret"
    jwt_algorithm: str = "HS256"
    jwt_expiry_minutes: int = 60
    demo_mode: bool = False
    failed_brew_score: float = 0.0
    optuna_skip_compatibility_check: bool = True
    log_level: str = "INFO"
    cors_allowed_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    enable_request_id_middleware: bool = True
    enable_local_csv_api: bool = False
    allow_public_registration: bool = True
    hash_time_cost: int = 3
    hash_memory_cost: int = 65536
    hash_parallelism: int = 4

    @property
    def is_production(self) -> bool:
        return self.app_env.strip().lower() in {"prod", "production"}

    @field_validator("cors_allowed_origins", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: object) -> object:
        if isinstance(value, str):
            if not value.strip():
                return []
            if value.lstrip().startswith("["):
                return json.loads(value)
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @model_validator(mode="after")
    def validate_production_security(self) -> "Settings":
        if not self.database_url and self.compose_postgres_host:
            self.database_url = URL.create(
                "postgresql+psycopg",
                username=self.postgres_user,
                password=self.postgres_password.get_secret_value(),
                host=self.compose_postgres_host,
                port=5432,
                database=self.postgres_db,
            ).render_as_string(hide_password=False)
        if self.is_production:
            if len(self.jwt_secret.encode("utf-8")) < 32:
                raise ValueError("JWT_SECRET must be at least 32 bytes in production")
            try:
                database = make_url(self.database_url)
            except ArgumentError as exc:
                raise ValueError("DATABASE_URL must be a PostgreSQL URL in production") from exc
            if database.get_backend_name() != "postgresql":
                raise ValueError("DATABASE_URL must be a PostgreSQL URL in production")
            if "*" in self.cors_allowed_origins:
                raise ValueError("CORS_ALLOWED_ORIGINS must list explicit origins in production")

        if self.hash_time_cost < 2 or self.hash_memory_cost < 19456 or self.hash_parallelism < 1:
            raise ValueError("Password hash settings are too weak")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()

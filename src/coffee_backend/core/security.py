from datetime import datetime, timedelta, timezone
from functools import lru_cache
from uuid import UUID

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from jose import JWTError, jwt

from coffee_backend.core.config import Settings, get_settings

PASSWORD_SETUP_PURPOSE = "password-setup"


@lru_cache(maxsize=16)
def _password_hasher(time_cost: int, memory_cost: int, parallelism: int) -> PasswordHasher:
    return PasswordHasher(time_cost=time_cost, memory_cost=memory_cost, parallelism=parallelism)


def get_password_hasher(settings: Settings | None = None) -> PasswordHasher:
    settings = settings or get_settings()
    return _password_hasher(
        settings.hash_time_cost, settings.hash_memory_cost, settings.hash_parallelism
    )


def verify_password(
    plain_password: str, hashed_password: str, settings: Settings | None = None
) -> bool:
    password_hasher = get_password_hasher(settings)
    try:
        return password_hasher.verify(hashed_password, plain_password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def hash_password(password: str, settings: Settings | None = None) -> str:
    return get_password_hasher(settings).hash(password)


def create_access_token(
    user_id: UUID, settings: Settings | None = None, *, session_version: int = 0
) -> str:
    settings = settings or get_settings()
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.jwt_expiry_minutes)
    payload = {"sub": str(user_id), "exp": expire, "sv": session_version}
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str, settings: Settings | None = None) -> UUID:
    return decode_access_session(token, settings)[0]


def decode_access_session(token: str, settings: Settings | None = None) -> tuple[UUID, int]:
    return _decode_session(token, settings)


def create_password_setup_token(
    user_id: UUID, settings: Settings, *, session_version: int, deadline: datetime
) -> str:
    expires = min(deadline, datetime.now(timezone.utc) + timedelta(minutes=15))
    claims = {
        "sub": str(user_id),
        "exp": expires,
        "sv": session_version,
        "purpose": PASSWORD_SETUP_PURPOSE,
    }
    return jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_password_setup_session(token: str, settings: Settings | None = None) -> tuple[UUID, int]:
    return _decode_session(token, settings, purpose=PASSWORD_SETUP_PURPOSE)


def _decode_session(
    token: str, settings: Settings | None, *, purpose: str | None = None
) -> tuple[UUID, int]:
    settings = settings or get_settings()
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
        sub = payload.get("sub")
        version = payload.get("sv", 0)
        if (
            payload.get("purpose") != purpose
            or not isinstance(sub, str)
            or type(version) is not int
            or version < 0
        ):
            raise ValueError("Invalid token payload")
        return UUID(sub), version
    except (JWTError, ValueError) as exc:
        raise ValueError("Invalid authentication token") from exc

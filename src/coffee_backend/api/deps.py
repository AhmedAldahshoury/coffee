from datetime import datetime, timezone
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from coffee_backend.core.exceptions import ForbiddenError
from coffee_backend.core.security import decode_access_session, decode_password_setup_session
from coffee_backend.db.models.user import User
from coffee_backend.db.session import get_db
from coffee_backend.services.user_service import temporary_password_deadline

bearer_scheme = HTTPBearer(auto_error=False)
Database = Annotated[Session, Depends(get_db)]
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)]


def _get_session_user(
    request: Request,
    db: Session,
    credentials: HTTPAuthorizationCredentials | None,
    *,
    password_setup: bool,
) -> User:
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid authentication token",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None:
        raise unauthorized
    try:
        decode = decode_password_setup_session if password_setup else decode_access_session
        user_id, version = decode(credentials.credentials, request.app.state.settings)
    except ValueError as exc:
        raise unauthorized from exc
    user = db.scalar(select(User).where(User.id == user_id))
    if user is None or not user.is_active or user.session_version != version:
        raise unauthorized
    deadline = temporary_password_deadline(user)
    if password_setup:
        if deadline is None or deadline <= datetime.now(timezone.utc):
            raise unauthorized
    elif deadline is not None:
        raise unauthorized
    return user


def get_current_user(request: Request, db: Database, credentials: Credentials) -> User:
    return _get_session_user(request, db, credentials, password_setup=False)


def get_password_setup_user(request: Request, db: Database, credentials: Credentials) -> User:
    return _get_session_user(request, db, credentials, password_setup=True)


def require_admin(user: Annotated[User, Depends(get_current_user)]) -> User:
    if user.role != "admin":
        raise ForbiddenError("Administrator access is required", code="admin_required")
    return user

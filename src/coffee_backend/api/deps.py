from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from coffee_backend.core.exceptions import ForbiddenError
from coffee_backend.core.security import decode_access_session
from coffee_backend.db.models.user import User
from coffee_backend.db.session import get_db

bearer_scheme = HTTPBearer(auto_error=False)


def get_current_user(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> User:
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid authentication token",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None:
        raise unauthorized
    try:
        user_id, version = decode_access_session(
            credentials.credentials, request.app.state.settings
        )
    except ValueError as exc:
        raise unauthorized from exc
    user = db.scalar(select(User).where(User.id == user_id))
    if user is None or not user.is_active or user.session_version != version:
        raise unauthorized
    return user


def require_admin(user: Annotated[User, Depends(get_current_user)]) -> User:
    if user.role != "admin":
        raise ForbiddenError("Administrator access is required", code="admin_required")
    return user

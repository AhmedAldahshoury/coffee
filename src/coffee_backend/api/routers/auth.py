import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from coffee_backend.api.deps import get_current_user, get_password_setup_user
from coffee_backend.core.exceptions import ForbiddenError
from coffee_backend.core.security import create_access_token, create_password_setup_token
from coffee_backend.db.models.user import User
from coffee_backend.db.session import get_db
from coffee_backend.schemas.admin import AccountInvitationAccept
from coffee_backend.schemas.user import (
    NewPasswordRequest,
    PasswordChange,
    PasswordSetupResponse,
    TokenResponse,
    UserCreate,
    UserLogin,
    UserRead,
)
from coffee_backend.services.account_admin import AccountAdminService
from coffee_backend.services.user_service import UserService, temporary_password_deadline

router = APIRouter(prefix="/auth", tags=["auth"])
logger = logging.getLogger(__name__)


@router.post("/register", response_model=UserRead, status_code=status.HTTP_201_CREATED)
def register(
    payload: UserCreate, request: Request, db: Annotated[Session, Depends(get_db)]
) -> User:
    if not request.app.state.settings.allow_public_registration:
        raise ForbiddenError("Ask an administrator for an invitation", code="invitation_required")
    service = UserService(db, request.app.state.settings)
    user = service.create_user(payload)
    logger.info("auth.register.success", extra={"user_id": str(user.id)})
    return user


@router.post("/login", response_model=TokenResponse | PasswordSetupResponse)
def login(
    payload: UserLogin,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
) -> TokenResponse | PasswordSetupResponse:
    settings = request.app.state.settings
    service = UserService(db, settings)
    user = service.authenticate(payload.email, payload.password)
    if user is None:
        logger.warning("auth.login.failed")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
    logger.info("auth.login.success", extra={"user_id": str(user.id)})
    response.headers["Cache-Control"] = "no-store"
    deadline = temporary_password_deadline(user)
    if deadline is not None:
        return PasswordSetupResponse(
            password_setup_token=create_password_setup_token(
                user.id, settings, session_version=user.session_version, deadline=deadline
            )
        )
    return TokenResponse(
        access_token=create_access_token(user.id, settings, session_version=user.session_version)
    )


@router.post("/complete-password-setup")
def complete_password_setup(
    payload: NewPasswordRequest,
    request: Request,
    response: Response,
    user: Annotated[User, Depends(get_password_setup_user)],
    db: Annotated[Session, Depends(get_db)],
) -> TokenResponse:
    user_id = user.id
    settings = request.app.state.settings
    version = UserService(db, settings).change_password(
        user_id, user.session_version, payload.new_password
    )
    response.headers["Cache-Control"] = "no-store"
    return TokenResponse(
        access_token=create_access_token(user_id, settings, session_version=version)
    )


@router.post("/change-password")
def change_password(
    payload: PasswordChange,
    request: Request,
    response: Response,
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> TokenResponse:
    user_id = user.id
    settings = request.app.state.settings
    version = UserService(db, settings).change_password(
        user_id,
        user.session_version,
        payload.new_password,
        current_password=payload.current_password,
    )
    response.headers["Cache-Control"] = "no-store"
    return TokenResponse(
        access_token=create_access_token(user_id, settings, session_version=version)
    )


@router.get("/registration")
def registration(request: Request) -> dict[str, bool]:
    return {"public": request.app.state.settings.allow_public_registration}


@router.post("/accept-invitation", response_model=UserRead, status_code=status.HTTP_201_CREATED)
def accept_invitation(
    payload: AccountInvitationAccept, request: Request, db: Annotated[Session, Depends(get_db)]
) -> User:
    return AccountAdminService(db).accept_invitation(payload, request.app.state.settings)


@router.get("/me", response_model=UserRead)
def me(user: Annotated[User, Depends(get_current_user)]) -> User:
    return user

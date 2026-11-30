import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from coffee_backend.api.deps import get_current_user
from coffee_backend.core.exceptions import ForbiddenError
from coffee_backend.core.security import create_access_token
from coffee_backend.db.models.user import User
from coffee_backend.db.session import get_db
from coffee_backend.schemas.admin import AccountInvitationAccept
from coffee_backend.schemas.user import TokenResponse, UserCreate, UserLogin, UserRead
from coffee_backend.services.account_admin import AccountAdminService
from coffee_backend.services.user_service import UserService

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


@router.post("/login", response_model=TokenResponse)
def login(
    payload: UserLogin, request: Request, db: Annotated[Session, Depends(get_db)]
) -> TokenResponse:
    settings = request.app.state.settings
    service = UserService(db, settings)
    user = service.authenticate(payload.email, payload.password)
    if user is None:
        logger.warning("auth.login.failed")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
    logger.info("auth.login.success", extra={"user_id": str(user.id)})
    return TokenResponse(
        access_token=create_access_token(user.id, settings, session_version=user.session_version)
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

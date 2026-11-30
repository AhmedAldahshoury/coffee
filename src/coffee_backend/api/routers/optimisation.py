import logging
from collections.abc import Iterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, Request, Response, status
from sqlalchemy.orm import Session

from coffee_backend.api.deps import get_current_user
from coffee_backend.db.models.optuna_study import Suggestion
from coffee_backend.db.models.user import User
from coffee_backend.db.session import get_db
from coffee_backend.schemas.optimisation import (
    ApplySuggestionRequest,
    OptimisationInsight,
    StudyContextRead,
    StudyRequest,
    SubmitSuggestionRequest,
    SuggestionRead,
    SuggestRequest,
    WarmStartRequest,
    WarmStartResponse,
)
from coffee_backend.services.optimisation_service import OptimisationService

router = APIRouter(prefix="/optimisation", tags=["optimisation"])
logger = logging.getLogger(__name__)


def get_optimisation_service(
    request: Request, db: Annotated[Session, Depends(get_db)]
) -> Iterator[OptimisationService]:
    service = OptimisationService(db, settings=request.app.state.settings)
    try:
        yield service
    finally:
        service.close()


@router.post("/studies", response_model=StudyContextRead)
def create_study(
    payload: Annotated[
        StudyRequest,
        Body(
            examples=[
                {
                    "method_id": "v60",
                    "variant_id": "v60_default",
                    "bean_id": None,
                    "equipment_id": None,
                }
            ]
        ),
    ],
    user: Annotated[User, Depends(get_current_user)],
    service: Annotated[OptimisationService, Depends(get_optimisation_service)],
) -> StudyContextRead:
    study_context = service.ensure_study_context(user.id, payload)
    logger.info(
        "optimisation.study.requested",
        extra={"user_id": str(user.id), "study_key": study_context.study_key},
    )
    return StudyContextRead(
        study_key=study_context.study_key,
        method_id=study_context.method_id,
        variant_id=study_context.variant_id,
        bean_id=study_context.bean_id,
        equipment_id=study_context.equipment_id,
        profile_version=study_context.profile_version,
        tasters=study_context.tasters or [],
        member_ids=study_context.member_ids or [],
    )


@router.post("/warm_start", response_model=WarmStartResponse)
def warm_start(
    payload: Annotated[
        WarmStartRequest,
        Body(
            examples=[
                {
                    "method_id": "aeropress",
                    "variant_id": "aeropress_standard",
                    "bean_id": None,
                    "equipment_id": None,
                    "limit": 20,
                }
            ]
        ),
    ],
    user: Annotated[User, Depends(get_current_user)],
    service: Annotated[OptimisationService, Depends(get_optimisation_service)],
) -> WarmStartResponse:
    logger.info(
        "optimisation.warm_start.requested",
        extra={"user_id": str(user.id), "method_id": payload.method_id},
    )
    return service.warm_start(user.id, payload)


@router.post("/suggest", response_model=SuggestionRead)
def suggest(
    payload: Annotated[
        SuggestRequest,
        Body(examples=[{"method_id": "aeropress", "variant_id": "aeropress_standard"}]),
    ],
    user: Annotated[User, Depends(get_current_user)],
    service: Annotated[OptimisationService, Depends(get_optimisation_service)],
):
    logger.info(
        "optimisation.suggest.requested",
        extra={"user_id": str(user.id), "method_id": payload.method_id},
    )
    return service.suggest(user.id, payload)


@router.get("/suggestions/{suggestion_id}", response_model=SuggestionRead)
def get_suggestion(
    suggestion_id: UUID,
    user: Annotated[User, Depends(get_current_user)],
    service: Annotated[OptimisationService, Depends(get_optimisation_service)],
) -> SuggestionRead:
    return SuggestionRead.model_validate(service.get_suggestion(user.id, suggestion_id))


@router.post(
    "/suggestions/{suggestion_id}/apply",
    response_model=SuggestionRead,
    responses={202: {"description": "Brew saved. Feedback is pending.", "model": SuggestionRead}},
)
def apply_suggestion(
    suggestion_id: UUID,
    payload: ApplySuggestionRequest,
    response: Response,
    user: Annotated[User, Depends(get_current_user)],
    service: Annotated[OptimisationService, Depends(get_optimisation_service)],
):
    logger.info(
        "optimisation.apply.requested",
        extra={
            "user_id": str(user.id),
            "suggestion_id": str(suggestion_id),
            "brew_id": str(payload.brew_id),
        },
    )
    result = service.apply(
        user.id,
        suggestion_id,
        payload.brew_id,
        payload.score,
        payload.failed,
    )
    if result.feedback_status == "pending":
        response.status_code = status.HTTP_202_ACCEPTED
    return result


@router.post(
    "/suggestions/{suggestion_id}/submit",
    response_model=SuggestionRead,
    responses={202: {"description": "Brew saved. Feedback is pending.", "model": SuggestionRead}},
)
def submit_suggestion(
    suggestion_id: UUID,
    payload: SubmitSuggestionRequest,
    response: Response,
    user: Annotated[User, Depends(get_current_user)],
    service: Annotated[OptimisationService, Depends(get_optimisation_service)],
) -> Suggestion:
    result = service.submit(user.id, suggestion_id, payload)
    if result.feedback_status == "pending":
        response.status_code = status.HTTP_202_ACCEPTED
    return result


@router.get("/insights", response_model=OptimisationInsight)
def insights(
    study_key: Annotated[str, Query()],
    user: Annotated[User, Depends(get_current_user)],
    service: Annotated[OptimisationService, Depends(get_optimisation_service)],
) -> OptimisationInsight:
    return service.insights(user.id, study_key)

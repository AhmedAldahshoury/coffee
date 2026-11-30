from io import StringIO
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import ValidationError as SchemaError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from coffee_backend.api.deps import require_admin
from coffee_backend.core.exceptions import NotFoundError, ValidationError
from coffee_backend.db.models.user import User
from coffee_backend.db.session import get_db
from coffee_backend.schemas.admin import (
    AccountAccess,
    AccountInvitationCreate,
    AccountInvitationIssued,
    AccountInvitationRead,
    AdminJournalRequest,
    AdminJournalResult,
    AdminUserCreate,
    AdminUserPage,
    AdminUserRead,
    OptunaLimitsPreview,
    OptunaLimitsUpdate,
    TemporaryPasswordIssued,
)
from coffee_backend.schemas.method_profile import MethodProfileSchema
from coffee_backend.services.account_admin import AccountAdminService
from coffee_backend.services.aeropress_journal import import_journal_for_owner, inspect_journal
from coffee_backend.services.brew_history_export import stream_brew_history_csv
from coffee_backend.services.optuna_settings import OptunaSettingsService
from coffee_backend.services.shared_brews import tasting_accounts

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])
Admin = Annotated[User, Depends(require_admin)]
Database = Annotated[Session, Depends(get_db)]
CSV_LIMIT = 1024 * 1024


@router.get("/users")
def list_users(
    db: Database,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 50,
) -> AdminUserPage:
    users = db.scalars(
        select(User).order_by(User.email, User.id).offset((page - 1) * page_size).limit(page_size)
    )
    return AdminUserPage(
        items=[AdminUserRead.model_validate(user) for user in users],
        total=db.scalar(select(func.count()).select_from(User)) or 0,
    )


@router.post("/users", status_code=201)
def create_user(
    payload: AdminUserCreate, admin: Admin, db: Database, request: Request, response: Response
) -> TemporaryPasswordIssued:
    response.headers["Cache-Control"] = "no-store"
    return AccountAdminService(db).create_user(admin.id, payload, request.app.state.settings)


@router.post("/users/{user_id}/reset-password")
def reset_password(
    user_id: UUID, admin: Admin, db: Database, request: Request, response: Response
) -> TemporaryPasswordIssued:
    response.headers["Cache-Control"] = "no-store"
    return AccountAdminService(db).reset_password(admin.id, user_id, request.app.state.settings)


@router.patch("/users/{user_id}", response_model=AdminUserRead)
def change_user_access(user_id: UUID, payload: AccountAccess, admin: Admin, db: Database) -> User:
    return AccountAdminService(db).change_access(admin.id, user_id, payload)


@router.get("/invitations", response_model=list[AccountInvitationRead])
def list_pending_invitations(db: Database):
    return AccountAdminService(db).list_invitations()


@router.post("/invitations", status_code=201)
def issue_invitation(
    payload: AccountInvitationCreate, admin: Admin, db: Database, response: Response
) -> AccountInvitationIssued:
    invitation, token = AccountAdminService(db).issue_invitation(admin.id, payload.email)
    response.headers["Cache-Control"] = "no-store"
    return AccountInvitationIssued(
        **AccountInvitationRead.model_validate(invitation).model_dump(), token=token
    )


@router.delete("/invitations/{invitation_id}", status_code=204)
def revoke_invitation(invitation_id: UUID, admin: Admin, db: Database) -> Response:
    AccountAdminService(db).revoke_invitation(admin.id, invitation_id)
    return Response(status_code=204)


@router.post("/optuna/{method_id}/{variant_id}/preview")
def preview_optuna_limits(
    method_id: str, variant_id: str, payload: OptunaLimitsUpdate, db: Database
) -> OptunaLimitsPreview:
    return OptunaSettingsService(db).preview(method_id, variant_id, payload)


@router.put("/optuna/{method_id}/{variant_id}")
def publish_optuna_limits(
    method_id: str, variant_id: str, payload: OptunaLimitsUpdate, db: Database
) -> MethodProfileSchema:
    profile = OptunaSettingsService(db).publish(method_id, variant_id, payload)
    return MethodProfileSchema(
        method_id=profile.method_id,
        variant_id=profile.variant_id,
        schema_version=profile.schema_version,
        parameters=profile.parameters,
    )


def _csv_stream(file: UploadFile) -> StringIO:
    raw = file.file.read(CSV_LIMIT + 1)
    if len(raw) > CSV_LIMIT:
        raise ValidationError("Choose a CSV file up to 1 MiB", code="csv_file_too_large")
    return StringIO(raw.decode("utf-8-sig"), newline="")


@router.get("/journal/export", response_class=StreamingResponse)
def export_brew_history(request: Request) -> StreamingResponse:
    return StreamingResponse(
        stream_brew_history_csv(request.app.state.db_sessionmaker),
        media_type="text/csv",
        headers={
            "Content-Disposition": 'attachment; filename="brews.csv"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/journal/owners/{owner_id}/tasters", response_model=list[AdminUserRead])
def journal_tasters(owner_id: UUID, admin: Admin, db: Database) -> list[User]:
    if db.get(User, owner_id) is None:
        raise NotFoundError("Brew owner not found", code="user_not_found")
    return list(
        db.scalars(
            tasting_accounts(db, owner_id, actor_id=admin.id, include_inactive=True).order_by(
                User.email
            )
        )
    )


@router.post("/journal/columns")
def inspect_csv(file: Annotated[UploadFile, File()]) -> dict[str, list[str]]:
    try:
        with _csv_stream(file) as stream:
            return {"columns": inspect_journal(stream)}
    except ValueError as exc:
        raise ValidationError(str(exc), code="invalid_journal") from exc


@router.post("/journal")
def import_csv(
    admin: Admin, db: Database, file: Annotated[UploadFile, File()], options: Annotated[str, Form()]
) -> AdminJournalResult:
    try:
        settings = AdminJournalRequest.model_validate_json(options)
    except SchemaError as exc:
        error = exc.errors(include_input=False)[0]
        field = ".".join(str(part) for part in error["loc"])
        raise ValidationError(
            "Invalid import options", code="invalid_journal", fields={field: error["msg"]}
        ) from exc
    corrections = {(item.record, item.column): str(item.score) for item in settings.corrections}
    if len(corrections) != len(settings.corrections):
        raise ValidationError("Duplicate score corrections", code="invalid_journal")
    apply = settings.action == "import"
    try:
        with _csv_stream(file) as stream:
            journal, compatible, created = import_journal_for_owner(
                db,
                settings.owner_id,
                stream,
                settings.mapping,
                corrections,
                apply=apply,
                actor_id=admin.id,
            )
    except ValueError as exc:
        raise ValidationError(str(exc), code="invalid_journal") from exc
    return AdminJournalResult(
        brews=len(journal.brews),
        failed=sum(row.failed for row in journal.brews),
        ratings=sum(len(row.scores) for row in journal.brews),
        unfinished=journal.placeholders,
        compatible=compatible,
        created=created if apply else None,
    )

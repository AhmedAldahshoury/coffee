from datetime import datetime
from typing import Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from coffee_backend.core.exceptions import ConflictError, NotFoundError, ValidationError
from coffee_backend.db.models.bean import Bean
from coffee_backend.db.models.brew import Brew
from coffee_backend.db.models.brew_participation import BrewParticipation
from coffee_backend.db.models.enums import BrewStatus
from coffee_backend.db.models.equipment import Equipment
from coffee_backend.db.models.method_profile import MethodProfile
from coffee_backend.db.models.recipe import Recipe
from coffee_backend.schemas.brew import BrewCreate
from coffee_backend.schemas.parameter_registry import METHOD_PARAMETER_REGISTRY
from coffee_backend.services.method_profile_service import (
    PROFILE_RECIPE_VARIANTS,
    MethodProfileService,
)
from coffee_backend.services.optimisation_feedback import feedback_fingerprint
from coffee_backend.services.ownership import require_owned_reference
from coffee_backend.services.parameter_validation import validate_method_parameters
from coffee_backend.services.profile_parameters import validate_profile_parameters
from coffee_backend.services.shared_brews import (
    personal_score,
    require_brew_reference,
    require_connected_members,
    visible_brew,
)


class BrewService:
    def __init__(self, db: Session):
        self.db = db

    def _resolve_variant_id(self, method_id: str, variant_id: str | None) -> str:
        if variant_id is not None:
            return variant_id

        profiles = list(
            self.db.scalars(
                select(MethodProfile)
                .where(MethodProfile.method_id == method_id)
                .order_by(MethodProfile.variant_id.asc(), MethodProfile.schema_version.desc())
            )
        )
        if not profiles:
            return f"{method_id}_default"

        default_variant = next((p.variant_id for p in profiles if "default" in p.variant_id), None)
        return default_variant or profiles[0].variant_id

    def create_brew(
        self,
        user_id: UUID,
        payload: BrewCreate,
        import_hash: str | None = None,
        *,
        entry_key: UUID | None = None,
    ) -> Brew:
        entry_id, fingerprint = None, None
        if entry_key is not None:
            entry_id = uuid5(NAMESPACE_URL, f"brew-bench:journal:{user_id}:{entry_key}")
            try:
                fingerprint = feedback_fingerprint("journal_brew", payload.model_dump(mode="json"))
            except ValueError as exc:
                raise ValidationError(
                    "Brew data must use finite values", code="invalid_brew"
                ) from exc
            existing = self._replayed_entry(entry_id, fingerprint, user_id)
            if existing is not None:
                return existing

        require_brew_reference(self.db, Bean, user_id, payload.bean_id)
        require_brew_reference(self.db, Equipment, user_id, payload.equipment_id)
        require_owned_reference(self.db, Recipe, user_id, payload.recipe_id)
        if payload.score is not None and not 0.0 <= payload.score <= 10.0:
            raise ValidationError("Brew score must be between 0 and 10", code="invalid_brew_score")
        member_scores = payload.member_scores or {}
        if member_scores:
            require_connected_members(self.db, user_id, list(member_scores))
            failed = payload.status == "failed"
            if payload.score is not None or any(
                (score is None) != failed for score in member_scores.values()
            ):
                raise ValidationError(
                    "Enter an individual score for each member, or mark the brew failed",
                    code="invalid_member_scores",
                )
        brew_payload = payload.model_dump(exclude={"member_scores"})
        variant_id = self._resolve_variant_id(payload.method, payload.variant_id)
        is_profile_variant = (payload.method, variant_id) in PROFILE_RECIPE_VARIANTS
        if payload.profile_version is not None and not is_profile_variant:
            raise ValidationError(
                "Unsupported method variant for versioned brew logging",
                code="unsupported_method_variant",
            )
        profile_version = None
        if is_profile_variant:
            profile = MethodProfileService(self.db).get_profile(
                payload.method, variant_id, payload.profile_version
            )
            profile_fields = {str(spec["name"]) for spec in profile.parameters}
            legacy_fields = METHOD_PARAMETER_REGISTRY.get(payload.method)
            # Keep accepting legacy fields when callers already supply the variant ID.
            if (
                payload.profile_version is not None
                or legacy_fields is None
                or (profile_fields - legacy_fields.keys()) & payload.parameters.keys()
            ):
                brew_payload["parameters"] = validate_profile_parameters(
                    profile, payload.parameters
                )
                profile_version = profile.schema_version
        if profile_version is None:
            if member_scores:
                raise ValidationError(
                    "Shared brews require a versioned recipe", code="shared_recipe_required"
                )
            validate_method_parameters(payload.method, payload.parameters)
        brew_payload["profile_version"] = profile_version
        brew_payload["variant_id"] = variant_id
        brew_payload["status"] = BrewStatus(payload.status)
        brew = Brew(user_id=user_id, **brew_payload, import_hash=import_hash)
        if entry_id is not None:
            brew.id = entry_id
            brew.entry_fingerprint = fingerprint
        brew.participations = [
            BrewParticipation(user_id=member, score=score)
            for member, score in member_scores.items()
        ]
        self.db.add(brew)
        try:
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            if entry_id is not None and fingerprint is not None:
                existing = self._replayed_entry(entry_id, fingerprint, user_id)
                if existing is not None:
                    return existing
            raise
        self.db.refresh(brew)
        return brew

    def _replayed_entry(self, entry_id: UUID, fingerprint: str, user_id: UUID) -> Brew | None:
        saved = self.db.get(Brew, entry_id)
        if saved is not None and (
            saved.user_id != user_id or saved.entry_fingerprint != fingerprint
        ):
            raise ConflictError(
                "This entry was already saved with different values", code="brew_entry_conflict"
            )
        return saved

    def list_brews(
        self,
        user_id: UUID,
        page: int | None = None,
        page_size: int | None = None,
        include_total: bool = False,
        method: str | None = None,
        brewed_from: datetime | None = None,
        brewed_to: datetime | None = None,
        sort_by: str = "date",
        sort_order: str = "desc",
        variant_id: str | None = None,
        bean_id: UUID | Literal["none"] | None = None,
        equipment_id: UUID | Literal["none"] | None = None,
    ) -> tuple[list[Brew], int | None]:
        filters = [visible_brew(user_id)]
        if method is not None:
            filters.append(Brew.method == method)
        if variant_id is not None:
            filters.append(Brew.variant_id == variant_id)
        if bean_id is not None:
            value = None if bean_id == "none" else bean_id
            require_brew_reference(self.db, Bean, user_id, value)
            filters.append(Brew.bean_id == value)
        if equipment_id is not None:
            value = None if equipment_id == "none" else equipment_id
            require_brew_reference(self.db, Equipment, user_id, value)
            filters.append(Brew.equipment_id == value)
        if brewed_from is not None:
            filters.append(Brew.brewed_at >= brewed_from)
        if brewed_to is not None:
            filters.append(Brew.brewed_at <= brewed_to)

        sort_column = Brew.brewed_at if sort_by == "date" else personal_score(user_id)
        order_clause = sort_column.asc() if sort_order == "asc" else sort_column.desc()

        if sort_by == "score":
            order_clause = order_clause.nulls_last()
        query = (
            select(Brew)
            .where(*filters)
            .options(selectinload(Brew.participations).selectinload(BrewParticipation.user))
            .order_by(order_clause, Brew.created_at.desc(), Brew.id)
        )

        total: int | None = None
        if include_total:
            total = self.db.scalar(select(func.count()).select_from(Brew).where(*filters)) or 0

        if page is not None and page_size is not None:
            offset = (page - 1) * page_size
            query = query.offset(offset).limit(page_size)

        return list(self.db.scalars(query)), total

    def get_brew(self, user_id: UUID, brew_id: UUID) -> Brew:
        brew = self.db.scalar(select(Brew).where(Brew.id == brew_id, visible_brew(user_id)))
        if brew is None:
            raise NotFoundError("Brew not found", code="brew_not_found")
        return brew

    def list_received_brews(self, user_id: UUID, offset: int, limit: int) -> list[Brew]:
        return list(
            self.db.scalars(
                select(Brew)
                .where(
                    Brew.user_id != user_id,
                    Brew.participations.any(BrewParticipation.user_id == user_id),
                )
                .order_by(Brew.brewed_at.desc(), Brew.id)
                .offset(offset)
                .limit(limit)
            )
        )

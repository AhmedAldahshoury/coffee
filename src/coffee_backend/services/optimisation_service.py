import hashlib
import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import cached_property
from uuid import UUID, uuid4

import optuna
from optuna.exceptions import StorageInternalError
from optuna.importance import PedAnovaImportanceEvaluator, get_param_importances
from optuna.trial import TrialState, create_trial
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.sql import Select

from coffee_backend.core.config import Settings, get_settings
from coffee_backend.core.exceptions import (
    ConflictError,
    NotFoundError,
    StorageUnavailableError,
    ValidationError,
)
from coffee_backend.db.models.bean import Bean
from coffee_backend.db.models.brew import Brew
from coffee_backend.db.models.brew_participation import BrewParticipation
from coffee_backend.db.models.enums import BrewStatus
from coffee_backend.db.models.equipment import Equipment
from coffee_backend.db.models.method_profile import MethodProfile
from coffee_backend.db.models.optuna_study import StudyContext, Suggestion
from coffee_backend.schemas.optimisation import (
    OptimisationInsight,
    StudyRequest,
    SubmitSuggestionRequest,
    SuggestRequest,
    WarmStartRequest,
    WarmStartResponse,
    WarmStartSkip,
)
from coffee_backend.schemas.tasting import taster_key, tasting_values
from coffee_backend.services.aeropress_journal import journal_observation_parameters
from coffee_backend.services.method_profile_service import MethodProfileService
from coffee_backend.services.optimisation_feedback import (
    OBSERVATION_BREW_ATTR,
    brew_already_observed,
    feedback_fingerprint,
    observed_brew_keys,
    reconcile_feedback,
)
from coffee_backend.services.profile_parameters import validate_profile_parameters
from coffee_backend.services.shared_brews import (
    require_brew_reference,
    require_connected_members,
    visible_brew,
)
from coffee_backend.services.study_lock import lock_study


@dataclass(frozen=True)
class CanonicalStudyContext:
    user_id: UUID
    method_id: str
    variant_id: str
    bean_id: UUID | None
    equipment_id: UUID | None
    profile_version: int
    tasters: tuple[str, ...] = ()
    member_ids: tuple[UUID, ...] = ()


class OptimisationService:
    MIN_SCORE = 0.0
    MAX_SCORE = 10.0
    STARTUP_TRIALS = 5

    def __init__(self, db: Session, settings: Settings | None = None):
        self.db = db
        self.settings = settings or get_settings()
        self.logger = logging.getLogger(__name__)

    @cached_property
    def storage(self) -> optuna.storages.RDBStorage:
        # Optuna can create storage tables and stamp its schema on first use.
        self.db.rollback()
        try:
            with lock_study(self.db, "storage-schema"):
                return optuna.storages.RDBStorage(
                    url=self.settings.database_url,
                    skip_compatibility_check=self.settings.optuna_skip_compatibility_check,
                )
        except (OSError, RuntimeError, SQLAlchemyError, StorageInternalError) as exc:
            self.logger.warning(
                "optimisation.storage.unavailable", extra={"error": type(exc).__name__}
            )
            raise StorageUnavailableError() from exc

    def close(self) -> None:
        storage = self.__dict__.get("storage")
        if storage is not None:
            storage.remove_session()
            storage.engine.dispose()

    def _resolve_variant_id(self, method_id: str, variant_id: str | None) -> str:
        method = method_id.strip().lower()
        if variant_id is not None:
            profile = self.db.scalar(
                select(MethodProfile)
                .where(MethodProfile.method_id == method)
                .where(MethodProfile.variant_id == variant_id)
                .order_by(MethodProfile.schema_version.desc())
            )
            if profile is None:
                raise ValidationError(
                    f"Unsupported method variant '{method}/{variant_id}'",
                    code="unsupported_method_variant",
                )
            return variant_id

        profiles = list(
            self.db.scalars(
                select(MethodProfile)
                .where(MethodProfile.method_id == method)
                .order_by(MethodProfile.variant_id.asc(), MethodProfile.schema_version.desc())
            )
        )
        if not profiles:
            raise ValidationError("Unsupported method", code="unsupported_method")
        default_variant = next((p.variant_id for p in profiles if "default" in p.variant_id), None)
        return default_variant or profiles[0].variant_id

    def _get_method_profile(
        self, method_id: str, variant_id: str, profile_version: int | None = None
    ) -> MethodProfile:
        query = (
            select(MethodProfile)
            .where(MethodProfile.method_id == method_id)
            .where(MethodProfile.variant_id == variant_id)
            .order_by(MethodProfile.schema_version.desc())
        )
        if profile_version is not None:
            query = query.where(MethodProfile.schema_version == profile_version)
        profile = self.db.scalar(query)
        if profile is None:
            if profile_version is not None:
                raise NotFoundError(
                    f"Version {profile_version} of '{method_id}/{variant_id}' was not found",
                    code="method_profile_version_not_found",
                )
            raise ValidationError(
                f"Unsupported method variant '{method_id}/{variant_id}'",
                code="unsupported_method_variant",
            )
        return profile

    def canonicalise_context(self, user_id: UUID, req: StudyRequest) -> CanonicalStudyContext:
        method_id = req.method_id.strip().lower()
        variant_id = self._resolve_variant_id(method_id, req.variant_id)
        profile = self._get_method_profile(method_id, variant_id, req.profile_version)
        if req.member_ids and req.tasters:
            raise ValidationError(
                "Choose connected members or named guest tasters", code="mixed_taster_roster"
            )
        if len(set(req.member_ids)) != len(req.member_ids):
            raise ValidationError("Each member must be distinct", code="duplicate_member_ids")
        require_connected_members(self.db, user_id, req.member_ids)
        require_brew_reference(self.db, Bean, user_id, req.bean_id)
        require_brew_reference(self.db, Equipment, user_id, req.equipment_id)
        return CanonicalStudyContext(
            user_id=user_id,
            method_id=method_id,
            variant_id=variant_id,
            bean_id=req.bean_id,
            equipment_id=req.equipment_id,
            profile_version=profile.schema_version,
            tasters=tuple(sorted(req.tasters, key=taster_key)),
            member_ids=tuple(sorted(req.member_ids)),
        )

    def build_study_key(self, context: CanonicalStudyContext) -> str:
        key = (
            f"u:{context.user_id}|m:{context.method_id}|v:{context.variant_id}|"
            f"b:{context.bean_id or 'none'}|e:{context.equipment_id or 'none'}"
        )
        if context.profile_version != 1:
            key += f"|p:{context.profile_version}"
        if context.tasters:
            names = json.dumps([taster_key(name) for name in context.tasters])
            roster_key = hashlib.sha256(names.encode()).hexdigest()[:32]
            key += f"|t:{roster_key}"
        if context.member_ids:
            roster = json.dumps([str(member_id) for member_id in context.member_ids])
            roster_key = hashlib.sha256(roster.encode()).hexdigest()[:32]
            key += f"|a:{roster_key}"
        return key

    def _sampler(self) -> optuna.samplers.TPESampler:
        return optuna.samplers.TPESampler(n_startup_trials=self.STARTUP_TRIALS)

    def ensure_study_context(self, user_id: UUID, req: StudyRequest) -> StudyContext:
        return self._ensure_study_context(self.canonicalise_context(user_id, req))

    def _ensure_study_context(self, context: CanonicalStudyContext) -> StudyContext:
        study_key = self.build_study_key(context)
        storage = self.storage
        self.db.rollback()
        with lock_study(self.db, study_key):
            study_context = self.db.scalar(
                select(StudyContext).where(StudyContext.study_key == study_key)
            )
            if study_context is None:
                study_context = StudyContext(
                    user_id=context.user_id,
                    method_id=context.method_id,
                    variant_id=context.variant_id,
                    bean_id=context.bean_id,
                    equipment_id=context.equipment_id,
                    study_key=study_key,
                    profile_version=context.profile_version,
                    tasters=list(context.tasters) or None,
                    member_ids=[str(member_id) for member_id in context.member_ids] or None,
                )
                self.db.add(study_context)
                self.db.commit()
                self.db.refresh(study_context)

            study = optuna.create_study(
                study_name=study_key,
                storage=storage,
                directions=["maximize"] * max(1, len(context.tasters or context.member_ids)),
                load_if_exists=True,
                sampler=self._sampler(),
            )
            metrics = study_context.tasters or study_context.member_ids
            if metrics and study.metric_names is None:
                study.set_metric_names(metrics)
        self.logger.info("optimisation.study.ensured", extra={"study_key": study_key})
        return study_context

    def _distributions_for_profile(
        self, profile: MethodProfile
    ) -> dict[str, optuna.distributions.BaseDistribution]:
        distributions: dict[str, optuna.distributions.BaseDistribution] = {}
        for spec in profile.parameters:
            name = str(spec["name"])
            ptype = str(spec["type"])
            if ptype == "int":
                distributions[name] = optuna.distributions.IntDistribution(
                    low=int(spec["min"]), high=int(spec["max"]), step=int(spec.get("step") or 1)
                )
            elif ptype == "float":
                step = spec.get("step")
                distributions[name] = optuna.distributions.FloatDistribution(
                    low=float(spec["min"]),
                    high=float(spec["max"]),
                    step=float(step) if step is not None else None,
                )
            elif ptype == "bool":
                distributions[name] = optuna.distributions.CategoricalDistribution(
                    choices=[True, False]
                )
            elif ptype in {"enum", "categorical"}:
                choices = spec.get("choices")
                if not isinstance(choices, list) or not choices:
                    raise ValidationError(
                        f"Parameter '{name}' enum/categorical requires non-empty choices",
                        code="invalid_method_profile",
                    )
                distributions[name] = optuna.distributions.CategoricalDistribution(choices=choices)
            else:
                raise ValidationError(
                    f"Unsupported parameter type '{ptype}' for '{name}'",
                    code="invalid_method_profile",
                )
        return distributions

    def _history_query(self, context: CanonicalStudyContext) -> Select[tuple[Brew]]:
        query = (
            select(Brew)
            .options(selectinload(Brew.participations))
            .where(
                Brew.method == context.method_id,
                Brew.variant_id == context.variant_id,
                Brew.bean_id == context.bean_id,
                Brew.equipment_id == context.equipment_id,
                Brew.status == BrewStatus.OK,
            )
        )
        if context.tasters:
            return query.where(Brew.user_id == context.user_id, Brew.taster_scores.is_not(None))
        if context.member_ids:
            return query.where(
                visible_brew(context.user_id),
                or_(
                    Brew.participations.any(BrewParticipation.user_id.in_(context.member_ids)),
                    and_(Brew.user_id.in_(context.member_ids), Brew.score.is_not(None)),
                ),
            )

        own_participation_score = Brew.participations.any(
            and_(
                BrewParticipation.user_id == context.user_id,
                BrewParticipation.score.is_not(None),
            )
        )
        return query.where(
            or_(
                own_participation_score,
                and_(Brew.user_id == context.user_id, Brew.score.is_not(None)),
            )
        )

    def _history_values(self, brew: Brew, context: CanonicalStudyContext) -> list[float] | None:
        if context.tasters:
            values = tasting_values(brew.taster_scores, context.tasters)
            return None if values is None else [self._validate_score(value) for value in values]

        scores = {row.user_id: row.score for row in brew.participations}
        scores.setdefault(brew.user_id, brew.score)
        values = [scores.get(member_id) for member_id in context.member_ids or (context.user_id,)]
        if any(value is None for value in values):
            return None
        return [self._validate_score(value) for value in values]

    def warm_start(self, user_id: UUID, req: WarmStartRequest) -> WarmStartResponse:
        context = self.canonicalise_context(user_id, req)
        study_context = self._ensure_study_context(context)
        context_id, study_key = study_context.id, study_context.study_key
        profile = self._get_method_profile(
            context.method_id, context.variant_id, context.profile_version
        )
        distributions = self._distributions_for_profile(profile)
        self.db.rollback()
        compatible_versions = MethodProfileService(self.db).compatible_versions(profile)
        query = (
            self._history_query(context)
            .order_by(Brew.brewed_at.desc(), Brew.id)
            .limit(req.limit or 100)
        )
        skipped: list[WarmStartSkip] = []
        added = 0
        with lock_study(self.db, study_key):
            study = optuna.load_study(study_name=study_key, storage=self.storage)
            trials = study.get_trials(deepcopy=False)
            observed = observed_brew_keys(self.db, context_id, trials)
            brews = list(self.db.scalars(query))
            for brew in brews:
                if str(brew.id) in observed:
                    skipped.append(WarmStartSkip(brew_id=brew.id, reason="already_observed"))
                    continue
                if brew.profile_version not in compatible_versions:
                    skipped.append(WarmStartSkip(brew_id=brew.id, reason="incompatible_profile"))
                    continue
                try:
                    params = journal_observation_parameters(profile, brew)
                    values = self._history_values(brew, context)
                    if values is None:
                        reason = (
                            "missing_taster_scores" if context.tasters else "missing_member_scores"
                        )
                        skipped.append(WarmStartSkip(brew_id=brew.id, reason=reason))
                        continue
                except ValidationError as exc:
                    skipped.append(WarmStartSkip(brew_id=brew.id, reason=exc.code))
                    continue

                study.add_trial(
                    create_trial(
                        params=params,
                        distributions={name: distributions[name] for name in params},
                        values=values,
                        user_attrs={OBSERVATION_BREW_ATTR: str(brew.id), "warm_start": True},
                    )
                )
                added += 1

        self.logger.info(
            "optimisation.warm_start.completed",
            extra={"study_key": study_key, "scanned": len(brews), "added": added},
        )
        return WarmStartResponse(
            study_key=study_key,
            scanned=len(brews),
            added=added,
            skipped=len(skipped),
            skip_reasons=skipped,
        )

    def _has_recipe_history(self, study: optuna.Study) -> bool:
        nonfailed = study.get_trials(
            deepcopy=False,
            states=(TrialState.WAITING, TrialState.RUNNING, TrialState.COMPLETE, TrialState.PRUNED),
        )
        if nonfailed:
            return True
        issued = self.db.scalar(
            select(Suggestion.id).where(Suggestion.study_key == study.study_name).limit(1)
        )
        self.db.rollback()
        return issued is not None

    def _fail_unrecorded_trials(self, study: optuna.Study) -> None:
        running = study.get_trials(deepcopy=False, states=(TrialState.RUNNING,))
        if not running:
            return
        recorded = set(
            self.db.scalars(
                select(Suggestion.trial_number).where(
                    Suggestion.study_key == study.study_name,
                    Suggestion.trial_number.in_([trial.number for trial in running]),
                )
            )
        )
        self.db.rollback()
        for trial in running:
            if trial.number not in recorded:
                study.tell(trial.number, state=TrialState.FAIL, skip_if_finished=True)

    def _seed_history(
        self,
        context: CanonicalStudyContext,
        context_id: UUID,
        study: optuna.Study,
        profile: MethodProfile,
        distributions: dict[str, optuna.distributions.BaseDistribution],
    ) -> None:
        trials = study.get_trials(deepcopy=False, states=(TrialState.COMPLETE,))
        observed = observed_brew_keys(self.db, context_id, trials)
        compatible_versions = MethodProfileService(self.db).compatible_versions(profile)
        matching = self.db.scalars(
            self._history_query(context)
            .where(Brew.profile_version.in_(compatible_versions))
            .order_by(Brew.brewed_at, Brew.id)
        )
        for brew in matching:
            if str(brew.id) in observed:
                continue
            try:
                values = self._history_values(brew, context)
                params = journal_observation_parameters(profile, brew)
            except ValidationError:
                continue
            if values is None:
                continue
            study.add_trial(
                create_trial(
                    params=params,
                    distributions={name: distributions[name] for name in params},
                    values=values,
                    user_attrs={OBSERVATION_BREW_ATTR: str(brew.id)},
                )
            )
        self.db.rollback()

    def suggest(self, user_id: UUID, req: StudyRequest) -> Suggestion:
        request = SuggestRequest.model_validate(req.model_dump())
        if request.repeat_brew_id is not None and request.locked_params:
            raise ValidationError(
                "Choose recipe locks or a repeat brew", code="invalid_recipe_choice"
            )

        repeat = None
        if request.repeat_brew_id is not None:
            repeat = self.db.scalar(
                select(Brew).where(Brew.id == request.repeat_brew_id, visible_brew(user_id))
            )
            if repeat is None:
                raise NotFoundError("Brew not found", code="brew_not_found")
            if request.profile_version is None:
                request.profile_version = repeat.profile_version

        context = self.canonicalise_context(user_id, request)
        profile = self._get_method_profile(
            context.method_id, context.variant_id, context.profile_version
        )
        fixed_params: dict[str, object] = {}
        if repeat is not None:
            if (
                repeat.status != BrewStatus.OK
                or repeat.method != context.method_id
                or repeat.variant_id != context.variant_id
                or repeat.bean_id != context.bean_id
                or repeat.equipment_id != context.equipment_id
                or repeat.profile_version != context.profile_version
            ):
                raise ValidationError(
                    "The saved recipe does not match this study context",
                    code="repeat_context_mismatch",
                )
            fixed_params = validate_profile_parameters(profile, repeat.parameters)
        elif request.locked_params:
            candidate = validate_profile_parameters(
                profile, request.locked_params, fill_defaults=True
            )
            fixed_params = {name: candidate[name] for name in request.locked_params}

        study_context = self._ensure_study_context(context)
        context_id, study_key = study_context.id, study_context.study_key
        distributions = self._distributions_for_profile(profile)
        baseline = (
            validate_profile_parameters(profile, {}, fill_defaults=True)
            if (context.method_id, context.variant_id) == ("aeropress", "aeropress_standard")
            else {}
        )
        self.db.rollback()
        with lock_study(self.db, study_key):
            sampler = self._sampler()
            study = optuna.load_study(study_name=study_key, storage=self.storage, sampler=sampler)
            self._fail_unrecorded_trials(study)
            self._seed_history(context, context_id, study, profile, distributions)
            if baseline and repeat is None and not self._has_recipe_history(study):
                fixed_params = baseline | fixed_params
            if fixed_params:
                study.sampler = optuna.samplers.PartialFixedSampler(fixed_params, sampler)
            try:
                trial = study.ask(fixed_distributions=distributions)
                params = validate_profile_parameters(profile, trial.params)
                suggestion = Suggestion(
                    user_id=user_id,
                    study_context_id=context_id,
                    study_key=study_key,
                    trial_number=trial.number,
                    suggested_params=params,
                    profile_version=context.profile_version,
                    status="issued",
                )
                self.db.add(suggestion)
                self.db.commit()
                self.db.refresh(suggestion)
            except Exception:
                self.db.rollback()
                try:
                    self._fail_unrecorded_trials(study)
                except (SQLAlchemyError, StorageInternalError):
                    self.logger.exception(
                        "optimisation.suggestion.cleanup_pending", extra={"study_key": study_key}
                    )
                raise

        self.logger.info(
            "optimisation.suggestion.issued",
            extra={
                "study_key": study_key,
                "trial_number": suggestion.trial_number,
                "suggestion_id": str(suggestion.id),
            },
        )
        return suggestion

    def _validate_score(self, score: float | None) -> float:
        if score is None:
            raise ValidationError(
                "Score is required when applying a non-failed brew suggestion",
                code="suggestion_score_required",
            )
        if not (self.MIN_SCORE <= float(score) <= self.MAX_SCORE):
            raise ValidationError(
                f"Score must be between {self.MIN_SCORE} and {self.MAX_SCORE}",
                code="suggestion_score_out_of_range",
            )
        return float(score)

    def get_suggestion(self, user_id: UUID, suggestion_id: UUID) -> Suggestion:
        suggestion = self.db.scalar(
            select(Suggestion).where(Suggestion.id == suggestion_id, Suggestion.user_id == user_id)
        )
        if suggestion is None:
            raise NotFoundError("Suggestion not found", code="suggestion_not_found")
        return suggestion

    @contextmanager
    def _locked_suggestion(self, user_id: UUID, suggestion_id: UUID) -> Iterator[Suggestion]:
        study_key = self.get_suggestion(user_id, suggestion_id).study_key
        # Release the authentication/read connection while waiting for the study lock.
        self.db.rollback()
        # Storage initialisation uses its own lock, which shares the SQLite lock file.
        _ = self.storage
        with lock_study(self.db, study_key):
            yield self.get_suggestion(user_id, suggestion_id)

    def submit(
        self, user_id: UUID, suggestion_id: UUID, payload: SubmitSuggestionRequest
    ) -> Suggestion:
        with self._locked_suggestion(user_id, suggestion_id) as suggestion:
            profile = MethodProfileService(self.db).get_profile(
                suggestion.method_id,
                suggestion.variant_id,
                payload.profile_version
                or suggestion.profile_version
                or suggestion.study_context.profile_version,
            )
            parameters = validate_profile_parameters(profile, payload.parameters)
            brewed_at = payload.brewed_at.astimezone(timezone.utc)
            taster_scores = self._submission_scores(suggestion.tasters, payload)
            member_scores = self._submission_members(suggestion.member_ids, payload)
            fingerprint = feedback_fingerprint(
                "submit",
                {
                    "parameters": {
                        key: (
                            int(value) if isinstance(value, float) and value.is_integer() else value
                        )
                        for key, value in parameters.items()
                    },
                    "brewed_at": brewed_at.isoformat(),
                    "score": payload.score,
                    "failed": payload.failed,
                    "comments": payload.comments,
                    "profile_version": profile.schema_version,
                    **({"taster_scores": taster_scores} if taster_scores is not None else {}),
                    **(
                        {
                            "member_scores": {
                                str(member): score for member, score in member_scores.items()
                            }
                        }
                        if member_scores is not None
                        else {}
                    ),
                },
            )
            if suggestion.feedback_fingerprint is not None:
                return self._replay(suggestion, fingerprint)
            if suggestion.status == "applied":
                raise ConflictError(
                    "Suggestion was already applied",
                    code="suggestion_already_applied",
                )
            require_connected_members(self.db, user_id, suggestion.member_ids)

            brew = Brew(
                id=uuid4(),
                user_id=user_id,
                bean_id=suggestion.bean_id,
                equipment_id=suggestion.equipment_id,
                method=suggestion.method_id,
                variant_id=suggestion.variant_id,
                profile_version=profile.schema_version,
                parameters=parameters,
                brewed_at=brewed_at,
                comments=payload.comments,
                taster_scores=taster_scores,
                participations=[
                    BrewParticipation(user_id=member_id, score=score)
                    for member_id, score in (member_scores or {}).items()
                ],
            )
            return self._record_feedback(
                suggestion, brew, payload.score, payload.failed, fingerprint
            )

    @staticmethod
    def _submission_scores(
        tasters: list[str], payload: SubmitSuggestionRequest
    ) -> dict[str, float | None] | None:
        if not tasters:
            if payload.taster_scores:
                raise ValidationError(
                    "Choose the tasters before requesting a recipe", code="unexpected_tasters"
                )
            return None
        if payload.score is not None or (payload.failed and payload.taster_scores):
            raise ValidationError(
                "Submit individual scores for a tasted brew, or mark the brew failed",
                code="invalid_taster_scores",
            )
        if payload.failed:
            return dict.fromkeys(tasters)

        by_taster = {taster_key(name): score for name, score in payload.taster_scores.items()}
        if len(by_taster) != len(payload.taster_scores) or by_taster.keys() != {
            taster_key(name) for name in tasters
        }:
            raise ValidationError(
                "Enter one score for every taster on this suggestion", code="invalid_taster_scores"
            )
        return {name: by_taster[taster_key(name)] for name in tasters}

    @staticmethod
    def _submission_members(
        member_ids: list[UUID], payload: SubmitSuggestionRequest
    ) -> dict[UUID, float | None] | None:
        if not member_ids:
            if payload.member_scores:
                raise ValidationError(
                    "Choose the members before requesting a recipe", code="unexpected_members"
                )
            return None
        if payload.score is not None or (payload.failed and payload.member_scores):
            raise ValidationError(
                "Submit individual scores for a tasted brew, or mark the brew failed",
                code="invalid_member_scores",
            )
        if payload.failed:
            return dict.fromkeys(member_ids)
        if payload.member_scores.keys() != set(member_ids):
            raise ValidationError(
                "Enter one score for every member on this suggestion", code="invalid_member_scores"
            )
        return {member_id: payload.member_scores[member_id] for member_id in member_ids}

    def apply(
        self, user_id: UUID, suggestion_id: UUID, brew_id: UUID, score: float | None, failed: bool
    ) -> Suggestion:
        with self._locked_suggestion(user_id, suggestion_id) as suggestion:
            if suggestion.status == "applied":
                raise ConflictError(
                    "Suggestion was already applied and cannot be applied again",
                    code="suggestion_already_applied",
                )

            brew = self.db.scalar(select(Brew).where(Brew.id == brew_id, Brew.user_id == user_id))
            if brew is None:
                raise NotFoundError("Brew not found", code="brew_not_found")
            if (
                suggestion.tasters
                or suggestion.member_ids
                or brew.taster_scores
                or brew.participations
            ):
                raise ValidationError(
                    "Send individual ratings to the suggestion's submit endpoint",
                    code="individual_feedback_required",
                )

            brew_method = brew.method.value if hasattr(brew.method, "value") else str(brew.method)
            if (
                brew_method != suggestion.method_id
                or brew.variant_id != suggestion.variant_id
                or brew.bean_id != suggestion.bean_id
                or brew.equipment_id != suggestion.equipment_id
            ):
                raise ValidationError(
                    "Suggestion context does not match brew context. Ensure method, variant, "
                    "bean, and equipment are identical.",
                    code="suggestion_context_mismatch",
                )

            if score is not None:
                self._validate_score(score)
            fingerprint = feedback_fingerprint(
                "apply", {"brew_id": str(brew_id), "score": score, "failed": failed}
            )
            if suggestion.feedback_fingerprint is not None:
                return self._replay(suggestion, fingerprint)
            return self._record_feedback(suggestion, brew, score, failed, fingerprint)

    def _replay(self, suggestion: Suggestion, fingerprint: str) -> Suggestion:
        if suggestion.feedback_fingerprint != fingerprint:
            raise ConflictError(
                "Suggestion already has a different feedback submission",
                code="suggestion_feedback_conflict",
            )
        if suggestion.feedback_status == "pending":
            return self._finish_feedback(suggestion)
        return suggestion

    def _record_feedback(
        self,
        suggestion: Suggestion,
        brew: Brew,
        score: float | None,
        failed: bool,
        fingerprint: str,
    ) -> Suggestion:
        objective = None
        values = None
        if suggestion.tasters:
            values = tasting_values(brew.taster_scores, suggestion.tasters)
        elif suggestion.member_ids:
            scores = {row.user_id: row.score for row in brew.participations}
            member_values = [scores.get(member_id) for member_id in suggestion.member_ids]
            if all(value is not None for value in member_values):
                values = [value for value in member_values if value is not None]
        else:
            objective = self._validate_score(
                self.settings.failed_brew_score
                if failed
                else (brew.score if score is None else score)
            )
        pinned_version = suggestion.profile_version or suggestion.study_context.profile_version
        kind = "ineligible"
        if brew.profile_version == pinned_version and (objective is not None or values is not None):
            profile = MethodProfileService(self.db).get_profile(
                suggestion.method_id, suggestion.variant_id, pinned_version
            )
            validate_profile_parameters(profile, brew.parameters)
            kind = "original" if brew.parameters == suggestion.suggested_params else "edited"

        study = self._load_feedback_study(suggestion.study_key)
        trials = study.get_trials(deepcopy=False)
        original = next(
            (trial for trial in trials if trial.number == suggestion.trial_number), None
        )
        if original is None:
            raise NotFoundError("Suggestion trial not found", code="suggestion_trial_not_found")
        if original.state != TrialState.RUNNING:
            raise ConflictError("The original trial is already closed", code="trial_already_closed")
        if brew_already_observed(self.db, suggestion.study_context_id, brew.id, trials):
            raise ConflictError(
                "Brew already has feedback in this study",
                code="brew_already_observed",
            )

        brew.status = BrewStatus.FAILED if failed else BrewStatus.OK
        brew.score = None if failed else objective
        self.db.add(brew)
        self.db.flush()
        suggestion.brew_id = brew.id
        suggestion.actual_params = dict(brew.parameters)
        suggestion.feedback_status = "pending"
        suggestion.feedback_fingerprint = fingerprint
        suggestion.feedback_kind = kind
        suggestion.feedback_objective = objective
        suggestion.feedback_values = values
        self.db.commit()
        return self._finish_feedback(suggestion)

    def _load_feedback_study(self, study_key: str) -> optuna.Study:
        try:
            return optuna.load_study(study_name=study_key, storage=self.storage)
        except KeyError as exc:
            raise NotFoundError("Study not found", code="study_not_found") from exc
        except (StorageInternalError, SQLAlchemyError) as exc:
            raise StorageUnavailableError() from exc

    def _finish_feedback(self, suggestion: Suggestion) -> Suggestion:
        suggestion_id, user_id = suggestion.id, suggestion.user_id
        log_context = {
            "suggestion_id": str(suggestion_id),
            "brew_id": str(suggestion.brew_id),
            "original_trial_number": suggestion.trial_number,
        }
        try:
            study = self._load_feedback_study(suggestion.study_key)
            distributions = {}
            if suggestion.feedback_kind == "edited":
                profile = MethodProfileService(self.db).get_profile(
                    suggestion.method_id,
                    suggestion.variant_id,
                    suggestion.profile_version or suggestion.study_context.profile_version,
                )
                distributions = self._distributions_for_profile(profile)
            credited = reconcile_feedback(study, suggestion, distributions)
            suggestion.credited_trial_number = credited
            suggestion.feedback_status = "scored" if credited is not None else "ineligible"
            suggestion.status = "applied"
            self.db.commit()
        except Exception as exc:
            self.db.rollback()
            self.logger.warning(
                "optimisation.feedback.pending", extra={**log_context, "error": type(exc).__name__}
            )
            try:
                return self.get_suggestion(user_id, suggestion_id)
            except SQLAlchemyError as exc:
                raise StorageUnavailableError() from exc

        self.logger.info(
            "optimisation.feedback.resolved",
            extra={**log_context, "credited_trial_number": credited},
        )
        return suggestion

    def insights(self, user_id: UUID, study_key: str) -> OptimisationInsight:
        scope = self.db.scalar(
            select(StudyContext.id).where(
                StudyContext.study_key == study_key, StudyContext.user_id == user_id
            )
        )
        if scope is None:
            raise NotFoundError("Study not found", code="study_not_found")
        try:
            study = optuna.load_study(study_name=study_key, storage=self.storage)
        except KeyError as exc:
            raise NotFoundError("Study not found", code="study_not_found") from exc
        completed = study.get_trials(deepcopy=False, states=(TrialState.COMPLETE,))
        importance = {}
        diverse_scores = (
            len(study.directions) == 1 and len({trial.value for trial in completed}) > 1
        )
        if len(completed) >= 3 and diverse_scores:
            try:
                importance = get_param_importances(study, evaluator=PedAnovaImportanceEvaluator())
            except ValueError:
                self.logger.info("optimisation.insights.insufficient_data")
        return OptimisationInsight(
            study_key=study_key,
            trial_count=len(completed),
            parameter_importance=importance,
            generated_at=datetime.now(timezone.utc),
        )

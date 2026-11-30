import hashlib
import json
from collections.abc import Iterable, Iterator
from uuid import UUID

from optuna import Study
from optuna.distributions import BaseDistribution
from optuna.trial import FrozenTrial, TrialState, create_trial
from sqlalchemy import Select, and_, or_, select
from sqlalchemy.orm import Session

from coffee_backend.db.models.optuna_study import Suggestion

OBSERVATION_BREW_ATTR = "coffee_brew_id"
OBSERVATION_SUGGESTION_ATTR = "coffee_suggestion_id"


def feedback_fingerprint(source: str, payload: dict[str, object]) -> str:
    encoded = json.dumps([source, payload], sort_keys=True, allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def _claimed_brews(study_context_id: UUID) -> Select[tuple[UUID | None]]:
    # The application row also reserves an observation whose Optuna write is pending.
    return select(Suggestion.brew_id).where(
        Suggestion.study_context_id == study_context_id,
        Suggestion.brew_id.is_not(None),
        or_(
            Suggestion.feedback_status.in_(("pending", "scored")),
            and_(Suggestion.feedback_status.is_(None), Suggestion.status == "applied"),
        ),
    )


def _credited_brew_keys(trials: Iterable[FrozenTrial]) -> Iterator[str]:
    for trial in trials:
        if trial.state != TrialState.COMPLETE:
            continue
        for attr in (OBSERVATION_BREW_ATTR, "warm_start_brew_id"):
            brew_key = trial.user_attrs.get(attr)
            if isinstance(brew_key, str):
                yield brew_key
        legacy_key = trial.user_attrs.get("warm_start_key")
        if isinstance(legacy_key, str) and legacy_key.startswith("brew:"):
            yield legacy_key.removeprefix("brew:")


def observed_brew_keys(
    db: Session, study_context_id: UUID, trials: Iterable[FrozenTrial]
) -> set[str]:
    claimed = {str(brew_id) for brew_id in db.scalars(_claimed_brews(study_context_id))}
    return claimed.union(_credited_brew_keys(trials))


def brew_already_observed(
    db: Session, study_context_id: UUID, brew_id: UUID, trials: Iterable[FrozenTrial]
) -> bool:
    claim = _claimed_brews(study_context_id).where(Suggestion.brew_id == brew_id).limit(1)
    return db.scalar(claim) is not None or str(brew_id) in _credited_brew_keys(trials)


def reconcile_feedback(
    study: Study, suggestion: Suggestion, distributions: dict[str, BaseDistribution]
) -> int | None:
    """Converge on one result from a committed application intent under the study lock."""
    trials = study.get_trials(deepcopy=False)
    original = next(trial for trial in trials if trial.number == suggestion.trial_number)
    kind = suggestion.feedback_kind
    values = suggestion.feedback_values
    if values is None and suggestion.feedback_objective is not None:
        values = [suggestion.feedback_objective]
    if kind == "original":
        if original.state == TrialState.RUNNING:
            study.tell(original.number, values)
        elif original.state != TrialState.COMPLETE or original.values != values:
            raise RuntimeError("The original trial has a conflicting outcome")
        return original.number

    if original.state == TrialState.RUNNING:
        study.tell(original.number, state=TrialState.FAIL)
    elif original.state != TrialState.FAIL:
        raise RuntimeError("The original trial has a conflicting outcome")
    if kind == "ineligible":
        return None
    if kind != "edited":
        raise RuntimeError("Unrecognised feedback intent")

    suggestion_key = str(suggestion.id)
    existing = next(
        (
            trial
            for trial in trials
            if trial.user_attrs.get(OBSERVATION_SUGGESTION_ATTR) == suggestion_key
        ),
        None,
    )
    if existing is None:
        study.add_trial(
            create_trial(
                params=suggestion.actual_params,
                distributions=distributions,
                values=values,
                user_attrs={
                    OBSERVATION_BREW_ATTR: str(suggestion.brew_id),
                    OBSERVATION_SUGGESTION_ATTR: suggestion_key,
                },
            )
        )
        existing = next(
            trial
            for trial in study.get_trials(deepcopy=False)
            if trial.user_attrs.get(OBSERVATION_SUGGESTION_ATTR) == suggestion_key
        )
    if (
        existing.state != TrialState.COMPLETE
        or existing.params != suggestion.actual_params
        or existing.values != values
    ):
        raise RuntimeError("The replacement trial has a conflicting outcome")
    return existing.number

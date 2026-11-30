from statistics import pstdev
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from coffee_backend.core.exceptions import ValidationError
from coffee_backend.db.models.bean import Bean
from coffee_backend.db.models.brew import Brew
from coffee_backend.db.models.brew_participation import BrewParticipation
from coffee_backend.db.models.enums import BrewStatus
from coffee_backend.db.models.equipment import Equipment
from coffee_backend.db.models.user import User
from coffee_backend.schemas.brew import BestRecipeResponse, BrewRead, TasterFavorite, TastingRecipes
from coffee_backend.schemas.tasting import taster_key, tasting_values
from coffee_backend.services.shared_brews import (
    brew_view,
    personal_score,
    require_brew_reference,
    require_connected_members,
    visible_brew,
)


def _dominates(left: list[float], right: list[float]) -> bool:
    pairs = list(zip(left, right, strict=True))
    return all(a >= b for a, b in pairs) and any(a > b for a, b in pairs)


class AnalyticsService:
    def __init__(self, db: Session):
        self.db = db

    def best_per_method(self, user_id: UUID) -> dict[str, dict[str, float | str]]:
        rows = self.db.execute(
            select(Brew.method, func.max(personal_score(user_id)))
            .where(visible_brew(user_id))
            .group_by(Brew.method)
        ).all()
        return {method: {"best_score": score} for method, score in rows if score is not None}

    def best_recipe(
        self,
        user_id: UUID,
        method_id: str,
        variant_id: str,
        bean_id: UUID | None,
        equipment_id: UUID | None,
    ) -> BestRecipeResponse:
        require_brew_reference(self.db, Bean, user_id, bean_id)
        require_brew_reference(self.db, Equipment, user_id, equipment_id)
        score = personal_score(user_id)
        eligible = (
            visible_brew(user_id),
            Brew.method == method_id,
            Brew.variant_id == variant_id,
            Brew.bean_id == bean_id,
            Brew.equipment_id == equipment_id,
            Brew.profile_version.is_not(None),
            Brew.status == BrewStatus.OK,
            score.between(0.0, 10.0),
        )
        best = self.db.scalar(
            select(Brew)
            .where(*eligible)
            .order_by(score.desc(), Brew.brewed_at.desc(), Brew.id)
            .limit(1)
        )
        if best is None:
            return BestRecipeResponse(brew=None, repeat_count=0, score_stddev=None)

        observations = self.db.execute(
            select(Brew.parameters, score).where(
                *eligible, Brew.profile_version == best.profile_version
            )
        )
        scores = [
            score
            for parameters, score in observations
            if parameters == best.parameters and score is not None
        ]
        return BestRecipeResponse(
            brew=brew_view(best, user_id),
            repeat_count=len(scores),
            score_stddev=pstdev(scores) if len(scores) > 1 else None,
        )

    def score_trend(self, user_id: UUID) -> list[dict[str, float | str]]:
        score = personal_score(user_id)
        rows = self.db.execute(
            select(func.date(Brew.brewed_at), func.avg(score))
            .where(visible_brew(user_id), score.is_not(None))
            .group_by(func.date(Brew.brewed_at))
            .order_by(func.date(Brew.brewed_at))
        ).all()
        return [{"date": str(day), "avg_score": float(avg)} for day, avg in rows if day is not None]

    def tasting_recipes(
        self,
        user_id: UUID,
        method_id: str,
        variant_id: str,
        bean_id: UUID | None,
        equipment_id: UUID | None,
        tasters: list[str],
    ) -> TastingRecipes:
        require_brew_reference(self.db, Bean, user_id, bean_id)
        require_brew_reference(self.db, Equipment, user_id, equipment_id)
        observations = self.db.scalars(
            select(Brew)
            .where(
                Brew.user_id == user_id,
                Brew.method == method_id,
                Brew.variant_id == variant_id,
                Brew.bean_id == bean_id,
                Brew.equipment_id == equipment_id,
                Brew.profile_version.is_not(None),
                Brew.taster_scores.is_not(None),
            )
            .order_by(Brew.brewed_at.desc(), Brew.id)
        )
        requested = {taster_key(name) for name in tasters}
        favorites: dict[str, TasterFavorite] = {}
        front: list[tuple[Brew, list[float]]] = []
        recent: list[BrewRead] = []
        for brew in observations:
            keys = {taster_key(name) for name in (brew.taster_scores or {})}
            if len(recent) < 8 and requested.issubset(keys):
                recent.append(BrewRead.model_validate(brew))
            if brew.status != BrewStatus.OK:
                continue

            for name in tasters:
                value = tasting_values(brew.taster_scores, [name])
                if value and (name not in favorites or value[0] > favorites[name].score):
                    favorites[name] = TasterFavorite(
                        name=name, score=value[0], brew=BrewRead.model_validate(brew)
                    )
            values = tasting_values(brew.taster_scores, tasters)
            if values is not None and not any(_dominates(old, values) for _, old in front):
                front = [(row, old) for row, old in front if not _dominates(values, old)]
                front.append((brew, values))
        return TastingRecipes(
            favorites=[favorites[name] for name in tasters if name in favorites],
            candidates=[BrewRead.model_validate(brew) for brew, _ in front[:20]],
            recent=recent,
        )

    def member_recipes(
        self,
        viewer_id: UUID,
        method_id: str,
        variant_id: str,
        bean_id: UUID | None,
        equipment_id: UUID | None,
        member_ids: list[UUID],
    ) -> TastingRecipes:
        requested = set(member_ids)
        if len(requested) != len(member_ids):
            raise ValidationError("Select each member once", code="duplicate_members")
        require_connected_members(self.db, viewer_id, member_ids)
        require_brew_reference(self.db, Bean, viewer_id, bean_id)
        require_brew_reference(self.db, Equipment, viewer_id, equipment_id)
        names = {
            member.id: member.name or member.email
            for member in self.db.scalars(select(User).where(User.id.in_(member_ids)))
        }
        observations = self.db.scalars(
            select(Brew)
            .where(
                visible_brew(viewer_id),
                Brew.method == method_id,
                Brew.variant_id == variant_id,
                Brew.bean_id == bean_id,
                Brew.equipment_id == equipment_id,
                Brew.profile_version.is_not(None),
            )
            .options(selectinload(Brew.participations).selectinload(BrewParticipation.user))
            .order_by(Brew.brewed_at.desc(), Brew.id)
        )
        favorites: dict[UUID, TasterFavorite] = {}
        front: list[tuple[BrewRead, list[float]]] = []
        recent: list[BrewRead] = []
        for brew in observations:
            view = brew_view(brew, viewer_id)
            scores = view.member_scores or {}
            if not scores and brew.user_id == viewer_id and brew.score is not None:
                scores = {viewer_id: brew.score}
            if len(recent) < 8 and requested.issubset(scores):
                recent.append(view)
            if brew.status != BrewStatus.OK:
                continue
            valid = {member: value for member, value in scores.items() if value is not None}
            for member in requested.intersection(valid):
                value = valid[member]
                if member not in favorites or value > favorites[member].score:
                    favorites[member] = TasterFavorite(name=names[member], score=value, brew=view)
            if not requested.issubset(valid):
                continue
            values = [valid[member] for member in member_ids]
            if not any(_dominates(old, values) for _, old in front):
                front = [(row, old) for row, old in front if not _dominates(values, old)]
                front.append((view, values))
        return TastingRecipes(
            favorites=[favorites[member] for member in member_ids if member in favorites],
            candidates=[brew for brew, _ in front[:20]],
            recent=recent,
        )

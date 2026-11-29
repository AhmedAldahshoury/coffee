from statistics import pstdev
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from coffee_backend.db.models.bean import Bean
from coffee_backend.db.models.brew import Brew
from coffee_backend.db.models.enums import BrewStatus
from coffee_backend.db.models.equipment import Equipment
from coffee_backend.schemas.brew import BestRecipeResponse, BrewRead, TasterFavorite, TastingRecipes
from coffee_backend.schemas.tasting import taster_key, tasting_values
from coffee_backend.services.ownership import require_owned_reference


def _dominates(left: list[float], right: list[float]) -> bool:
    pairs = list(zip(left, right, strict=True))
    return all(a >= b for a, b in pairs) and any(a > b for a, b in pairs)


class AnalyticsService:
    def __init__(self, db: Session):
        self.db = db

    def best_per_method(self, user_id: UUID) -> dict[str, dict[str, float | str]]:
        rows = self.db.execute(
            select(Brew.method, func.max(Brew.score))
            .where(Brew.user_id == user_id)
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
        require_owned_reference(self.db, Bean, user_id, bean_id)
        require_owned_reference(self.db, Equipment, user_id, equipment_id)
        eligible = (
            Brew.user_id == user_id,
            Brew.method == method_id,
            Brew.variant_id == variant_id,
            Brew.bean_id == bean_id,
            Brew.equipment_id == equipment_id,
            Brew.profile_version.is_not(None),
            Brew.status == BrewStatus.OK,
            Brew.score.between(0.0, 10.0),
        )
        best = self.db.scalar(
            select(Brew)
            .where(*eligible)
            .order_by(Brew.score.desc(), Brew.brewed_at.desc(), Brew.id)
            .limit(1)
        )
        if best is None:
            return BestRecipeResponse(brew=None, repeat_count=0, score_stddev=None)

        observations = self.db.execute(
            select(Brew.parameters, Brew.score).where(
                *eligible, Brew.profile_version == best.profile_version
            )
        )
        scores = [
            score
            for parameters, score in observations
            if parameters == best.parameters and score is not None
        ]
        return BestRecipeResponse(
            brew=BrewRead.model_validate(best),
            repeat_count=len(scores),
            score_stddev=pstdev(scores) if len(scores) > 1 else None,
        )

    def score_trend(self, user_id: UUID) -> list[dict[str, float | str]]:
        rows = self.db.execute(
            select(func.date(Brew.brewed_at), func.avg(Brew.score))
            .where(Brew.user_id == user_id, Brew.score.is_not(None))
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
        require_owned_reference(self.db, Bean, user_id, bean_id)
        require_owned_reference(self.db, Equipment, user_id, equipment_id)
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

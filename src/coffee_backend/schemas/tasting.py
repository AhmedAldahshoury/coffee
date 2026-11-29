from typing import Annotated
from unicodedata import normalize

from pydantic import AfterValidator, Field, StringConstraints


def taster_key(name: str) -> str:
    return normalize("NFKC", name).casefold()


def _distinct_tasters(names: list[str]) -> list[str]:
    if len({taster_key(name) for name in names}) != len(names):
        raise ValueError("Each taster must have a distinct name")
    return names


TasterName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern="^[^,]+$")
]
TasterNames = Annotated[list[TasterName], Field(max_length=12), AfterValidator(_distinct_tasters)]
TasteScore = Annotated[float, Field(strict=True, ge=0, le=10, allow_inf_nan=False)]
TasterScores = dict[TasterName, TasteScore]


def tasting_values(
    scores: dict[str, float | None] | None, tasters: tuple[str, ...] | list[str]
) -> list[float] | None:
    by_taster = {taster_key(name): score for name, score in (scores or {}).items()}
    values = [by_taster.get(taster_key(name)) for name in tasters]
    if any(value is None for value in values):
        return None
    return [value for value in values if value is not None]

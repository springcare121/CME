"""Query description and result models for SMAS (spec 4.4 / 4.5).

Two-phase execution:
  Phase 1 - Candidate Generation: set operations over posting lists
            (include = AND, any_of = OR, exclude = NOT) plus hit
            statistics per event.
  Phase 2 - Filtering & Ranking: time window, lifecycle status and
            structured context filters over the candidate set, sorted
            by hit count (dimension overlap) and recency.

Ranking expresses *dimensional overlap* only; it is never a judgement of
causality or logical correctness (spec 4.5). Candidates produced by SMAS
never become confirmed relations on their own (spec 4.7).
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from cme.core.models.event import CognitiveEvent
from cme.core.models.utils import coerce_datetime
from cme.core.smas.dimensions import DimensionKey


class SmasQuery(BaseModel):
    """A multidimensional SMAS query.

    include : dimension keys the event MUST be indexed under (AND / intersection)
    any_of  : dimension keys of which AT LEAST ONE must hit (OR / union)
    exclude : dimension keys that disqualify the event (NOT / difference)

    Hit counting: an event's hit dimensions are the keys it matches in
    ``include`` plus ``any_of`` (exclude never counts as a hit).
    """

    model_config = ConfigDict(extra="forbid")

    include: list[DimensionKey] = Field(default_factory=list)
    any_of: list[DimensionKey] = Field(default_factory=list)
    exclude: list[DimensionKey] = Field(default_factory=list)

    occurred_after: Optional[datetime] = None
    occurred_before: Optional[datetime] = None
    lifecycle_status: Optional[str] = Field(
        default="active",
        description="Filter by lifecycle in phase 2; None disables the filter.",
    )
    context_filters: dict[str, str] = Field(
        default_factory=dict,
        description="Structured context equality filters applied in phase 2.",
    )
    min_hits: int = Field(default=0, ge=0)
    limit: Optional[int] = Field(default=50, ge=1)

    @field_validator("occurred_after", "occurred_before", mode="before")
    @classmethod
    def _coerce_time(cls, value: object) -> object:
        if value is None or isinstance(value, datetime):
            return value
        return coerce_datetime(value)

    @field_validator("include", "any_of", "exclude")
    @classmethod
    def _dedup_preserve_order(cls, keys: list[DimensionKey]) -> list[DimensionKey]:
        seen: set[DimensionKey] = set()
        unique: list[DimensionKey] = []
        for key in keys:
            if key not in seen:
                seen.add(key)
                unique.append(key)
        return unique

    def dimension_keys(self) -> list[DimensionKey]:
        """All dimension keys involved in the query (include + any_of)."""
        return self.include + self.any_of


class SmasHit(BaseModel):
    """One result event plus the dimensional evidence of why it matched."""

    event: CognitiveEvent
    hit_dimensions: list[DimensionKey]
    hit_count: int

    @property
    def event_id(self) -> str:
        return self.event.event_id


class SmasResult(BaseModel):
    """Full result of a SMAS query (phase 1 + phase 2)."""

    hits: list[SmasHit]
    candidates_total: int = Field(
        description="Candidate set size after phase 1, before phase 2 filtering.",
    )
    returned: int = 0
    truncated: bool = False

    def __bool__(self) -> bool:  # convenience: `if result:`
        return bool(self.hits)


class SmasExpansion(SmasResult):
    """Result of the candidate-association expansion (spec 4.4).

    seed_dimensions are the dimensions of the seed event used for matching;
    the hits are OTHER events ranked by how many dimensions they share
    with the seed. These are candidates only - creating an actual
    EventRelation always requires an explicit confirmation step.
    """

    seed_event_id: str = ""
    seed_dimensions: list[DimensionKey] = Field(default_factory=list)

"""Event Relation model (spec section 3.2.6).

Event relations are the authoritative store for global relations between
cognitive events ("事件之间的全局演进关系" in the single-source-of-truth
table). Every relation is directional: ``from_event_id`` points to the
relation's origin and ``to_event_id`` to its target.

For ``supersedes`` the fixed convention is: *the current event points to
the historical event it corrects or replaces*. These relation records are
created automatically by the event service from an event's
``supersedes_event_ids``; creating them by hand is rejected to keep a
single write path (see docs/data-model.md).

``causes`` must be backed by explicit evidence or an explicit
confirmation - mere temporal order never implies causation.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from cme.core.models.ids import IDPrefix, validate_id
from cme.core.models.utils import coerce_datetime, utc_now


class RelationType(str, Enum):
    """Relation types between cognitive events (spec 3.2.6)."""

    SUPERSEDES = "supersedes"
    SUPPORTS = "supports"
    CONTRADICTS = "contradicts"
    REFINES = "refines"
    RESPONDS_TO = "responds_to"
    CAUSES = "causes"
    RELATED_TO = "related_to"


class RelationSource(str, Enum):
    """Who or what created the relation record."""

    USER = "user"
    AGENT = "agent"
    SYSTEM = "system"


class ConfirmationStatus(str, Enum):
    """Confirmation state of a relation (candidate vs. confirmed)."""

    UNCONFIRMED = "unconfirmed"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


class EventRelation(BaseModel):
    """A directed relation between two cognitive events."""

    model_config = ConfigDict(extra="forbid")

    relation_id: str
    relation_type: RelationType
    from_event_id: str
    to_event_id: str
    source: RelationSource = RelationSource.USER
    confirmation_status: ConfirmationStatus = ConfirmationStatus.UNCONFIRMED
    evidence: list[str] = Field(default_factory=list)
    annotation: str | None = None
    #: Who actually confirmed this relation (a human, e.g. "user:kaiven
    #: via chat 2026-12-04"). An agent's own judgement must NEVER be
    #: recorded here - confirmation is a human-only step (spec 3.2.6).
    confirmed_by: str | None = None
    #: When the human confirmed it; set by RelationService.confirm().
    confirmed_at: datetime | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @field_validator("relation_id")
    @classmethod
    def _check_relation_id(cls, value: str) -> str:
        return validate_id(value, IDPrefix.EVENT_RELATION, "EventRelation")

    @field_validator("from_event_id", "to_event_id")
    @classmethod
    def _check_event_refs(cls, value: str) -> str:
        return validate_id(value, IDPrefix.EVENT, "event reference")

    @field_validator("evidence")
    @classmethod
    def _check_evidence(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("evidence entries must be unique")
        return value

    @field_validator("created_at", "updated_at", "confirmed_at", mode="before")
    @classmethod
    def _coerce_datetimes(cls, value: object) -> object:
        # confirmed_at is Optional: None means "not confirmed yet"
        if value is None:
            return None
        return coerce_datetime(value)

    @model_validator(mode="after")
    def _check_direction(self) -> "EventRelation":
        if self.from_event_id == self.to_event_id:
            raise ValueError("a relation must connect two different events")
        return self

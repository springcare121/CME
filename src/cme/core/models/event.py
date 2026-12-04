"""Cognitive Event model - the basic memory unit of CME (spec section 3.2).

A cognitive event is not a plain text snippet: it is a structured record
with a source, timestamps, a cognitive type, the original expression and
semantic references.

Key invariants:
- ``raw_content`` is the original expression; it must be preserved and
  must never be overwritten (the service layer rejects updates to it).
- ``supersedes_event_ids`` points from the *current* event to the
  historical events it corrects or replaces; the direction is fixed
  (spec 3.2.6). The mirrored ``supersedes`` relation records are stored
  once in the event relation store and reconstructed on read.
- Events do not belong to any logical path; one event may be referenced
  by many path nodes (spec 3.2.7).
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from cme.core.models.ids import IDPrefix, validate_id
from cme.core.models.utils import coerce_datetime, utc_now


class EventType(str, Enum):
    """Basic cognitive event types (spec 3.2.2).

    Unreliably classifiable content should use ``unknown`` rather than
    being forced into a wrong type.
    """

    OBSERVATION = "observation"
    QUESTION = "question"
    ASSUMPTION = "assumption"
    INSIGHT = "insight"
    JUDGMENT = "judgment"
    DECISION = "decision"
    ACTION = "action"
    FEEDBACK = "feedback"
    REFLECTION = "reflection"
    REVISION = "revision"
    EVIDENCE = "evidence"
    UNKNOWN = "unknown"


class LifecycleStatus(str, Enum):
    """Lifecycle of the event record itself (spec 3.2.5)."""

    ACTIVE = "active"
    SUPERSEDED = "superseded"
    RETRACTED = "retracted"


class ValidationStatus(str, Enum):
    """Verification state of judgments / assumptions (spec 3.2.5)."""

    UNVERIFIED = "unverified"
    SUPPORTED = "supported"
    REJECTED = "rejected"
    INCONCLUSIVE = "inconclusive"


class Stance(str, Enum):
    POSITIVE = "positive"
    NEGATIVE = "negative"
    NEUTRAL = "neutral"


#: Event types for which a ``validation_status`` is applicable (spec 3.2.5).
#: Others may leave it empty; for these types it defaults to ``unverified``.
VALIDATION_APPLICABLE_TYPES = frozenset({EventType.JUDGMENT, EventType.ASSUMPTION})


class SourceInfo(BaseModel):
    """Where a cognitive event came from, plus optional locating info."""

    model_config = ConfigDict(extra="forbid")

    source_type: str
    source_id: str | None = None
    source_reference: str | None = None

    @field_validator("source_type")
    @classmethod
    def _check_source_type(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("source_type must be a non-empty string")
        return value


class CognitiveEvent(BaseModel):
    """A structured record of a cognitive fact."""

    model_config = ConfigDict(extra="forbid")

    event_id: str
    event_type: EventType
    raw_content: str
    normalized_content: str | None = None
    source: SourceInfo = Field(
        default_factory=lambda: SourceInfo(source_type="user_input")
    )
    occurred_at: datetime = Field(default_factory=utc_now)
    recorded_at: datetime = Field(default_factory=utc_now)
    anchor_ids: list[str] = Field(default_factory=list)
    context: dict[str, Any] = Field(default_factory=dict)
    lifecycle_status: LifecycleStatus = LifecycleStatus.ACTIVE
    validation_status: ValidationStatus | None = None
    stance: Stance | None = None
    supersedes_event_ids: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @field_validator("event_id")
    @classmethod
    def _check_event_id(cls, value: str) -> str:
        return validate_id(value, IDPrefix.EVENT, "CognitiveEvent")

    @field_validator("raw_content")
    @classmethod
    def _check_raw_content(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("raw_content must be a non-empty string")
        return value

    @field_validator("anchor_ids")
    @classmethod
    def _check_anchor_ids(cls, value: list[str]) -> list[str]:
        for item in value:
            validate_id(item, IDPrefix.ANCHOR, "anchor reference")
        if len(value) != len(set(value)):
            raise ValueError("anchor_ids must be unique")
        return value

    @field_validator("supersedes_event_ids")
    @classmethod
    def _check_supersedes(cls, value: list[str]) -> list[str]:
        for item in value:
            validate_id(item, IDPrefix.EVENT, "superseded event reference")
        if len(value) != len(set(value)):
            raise ValueError("supersedes_event_ids must be unique")
        return value

    @field_validator(
        "occurred_at", "recorded_at", "created_at", "updated_at", mode="before"
    )
    @classmethod
    def _coerce_datetimes(cls, value: object) -> object:
        return coerce_datetime(value)

    @model_validator(mode="after")
    def _finalize(self) -> "CognitiveEvent":
        if self.event_id in self.supersedes_event_ids:
            raise ValueError("an event must not supersede itself")
        if self.event_type in VALIDATION_APPLICABLE_TYPES and self.validation_status is None:
            self.validation_status = ValidationStatus.UNVERIFIED
        return self

"""Cognitive Gap model (spec section 6).

A gap is a *structural* finding about the memory store produced by a
deterministic rule - it is NOT a fact about the world and NOT a fact
about the person the memory belongs to:

- GAP-001 detected on a decision without a recorded reason says "the
  memory lacks a traceable basis", never "the person had no reason";
- a contradiction gap says "a recorded conflict awaits processing",
  never "one of the two events is wrong";
- gap status is separate from fact status: opening, confirming or
  dismissing a gap never modifies the underlying events or relations.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator

from cme.core.models.event import EventType


class GapType(str, Enum):
    """The four MVP gap categories (spec 6.2)."""

    MISSING_LINK = "missing_link"
    UNRESOLVED_QUESTION = "unresolved_question"
    CONTRADICTION = "contradiction"
    UNVERIFIED_ASSUMPTION = "unverified_assumption"


class GapStatus(str, Enum):
    """Lifecycle of a gap record (spec 6.4 + review extensions).

    Spec 6.4 defines detected / suggested / confirmed / dismissed.
    P4 adds two lifecycle states requested in review:

    - ``deferred``: the user saw the gap and postponed handling;
    - ``resolved``: the trigger condition no longer holds - either the
      user resolved it explicitly (possibly linking resolution events)
      or a re-detection found the trigger cleared.
    """

    DETECTED = "detected"
    SUGGESTED = "suggested"
    CONFIRMED = "confirmed"
    DISMISSED = "dismissed"
    DEFERRED = "deferred"
    RESOLVED = "resolved"


#: Which statuses count as "still awaiting handling" (``total_open``).
#: Confirmed counts: confirming a gap is real does NOT solve it.
#: Deferred counts: postponing is not solving either - it stays a
#: pause state that can be re-activated at any time.
#: Dismissed / resolved are final within one rule version and never
#: count as open.
_OPEN_SEMANTICS = "see docs/data-model.md section 9 for the full table"


#: Statuses a re-detection may auto-resolve when the trigger clears.
#: Dismissed gaps are the user's final word - re-detection never
#: touches them; resolved gaps stay closed (same rule version).
ACTIVE_GAP_STATUSES = frozenset(
    {
        GapStatus.DETECTED,
        GapStatus.SUGGESTED,
        GapStatus.CONFIRMED,
        GapStatus.DEFERRED,
    }
)

#: Event types whose absence of a supporting record is itself a gap
#: (spec 6.2 GAP-001: Decision / Action without Reason / Judgment /
#: Assumption / Reflection support).
GAP001_TRIGGER_TYPES = frozenset({EventType.DECISION, EventType.ACTION})

#: Verification-relevant types (spec 6.2 GAP-004): assumptions and
#: judgments carry a validation_status that defaults to unverified.
GAP004_TRIGGER_TYPES = frozenset({EventType.ASSUMPTION, EventType.JUDGMENT})


class CognitiveGap(BaseModel):
    """A structural gap finding with rule provenance and evidence.

    Field semantics (spec 6.3):

    - ``rule_id`` / ``rule_version``: which rule produced this gap.
      Two results on the same data with different rule versions are
      different results - rule changes must never be silently merged
      with content changes.
    - ``trigger_signature``: deterministic dedupe key for the trigger
      condition within one rule version. Same store state + same rule
      version => same signature set => same detection result.
    - ``source_event_ids`` / ``source_path_id`` / ``source_path_version``
      / ``source_relation_id``: the memory objects the trigger is about.
    - ``evidence``: human-readable statements of WHY the rule fired -
      what was searched for and not found, never free interpretation.
    - ``confirmation_question``: the question an Agent may ask the user
      about this gap; generated deterministically from the evidence.
    - ``resolution_event_ids``: new cognitive events the user produced
      when working the gap (answers, reasons, verdicts) - linked for
      traceability; the gap never modifies them or their relations.
    """

    model_config = ConfigDict(extra="forbid")

    gap_id: str
    gap_type: GapType
    rule_id: str
    rule_version: str
    trigger_signature: str
    status: GapStatus = GapStatus.DETECTED

    source_event_ids: list[str] = Field(default_factory=list)
    source_path_id: str | None = None
    source_path_version: int | None = None
    source_relation_id: str | None = None

    missing_item: str | None = None
    evidence: list[str] = Field(default_factory=list)
    confirmation_question: str | None = None

    annotation: str | None = None
    resolution_event_ids: list[str] = Field(default_factory=list)
    resolution_note: str | None = None

    detected_at: datetime
    resolved_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @field_validator("source_event_ids", "evidence", "resolution_event_ids")
    @classmethod
    def _reject_duplicates(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("lists must not contain duplicate entries")
        return value

    @property
    def key(self) -> tuple[str, str, str]:
        """Dedupe identity: rule identity + trigger signature.

        Mirrors ``GapCandidate.key`` and the database UNIQUE index on
        (rule_id, rule_version, trigger_signature): one gap per trigger
        per rule version, ever - dismissed and resolved gaps included,
        so re-detection never resurrects a human decision.
        """
        return (self.rule_id, self.rule_version, self.trigger_signature)


class DetectionReport(BaseModel):
    """Result of one re-detection run (deterministic for a fixed store
    state, rule set and parameters).

    - ``created``: triggers that fired with no matching gap record
      (same rule version) yet - fresh findings;
    - ``still_present``: existing active gaps whose triggers still fire;
    - ``auto_resolved``: previously active gaps whose triggers no
      longer fire - marked resolved with an auto note;
    - suppressed gaps (dismissed / already resolved) never reappear
      within the same rule version.
    """

    model_config = ConfigDict(extra="forbid")

    rule_set: list[dict[str, str]] = Field(default_factory=list)
    created: list[CognitiveGap] = Field(default_factory=list)
    still_present: list[CognitiveGap] = Field(default_factory=list)
    auto_resolved: list[CognitiveGap] = Field(default_factory=list)

    @computed_field  # exposed in model_dump for CLI/HTTP/MCP serialization
    @property
    def total_open(self) -> int:
        open_statuses = {
            GapStatus.DETECTED,
            GapStatus.SUGGESTED,
            GapStatus.CONFIRMED,
            GapStatus.DEFERRED,
        }
        return len([g for g in self.still_present if g.status in open_statuses]) + len(
            [g for g in self.created if g.status in open_statuses]
        )

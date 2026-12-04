"""Detection rule registry (spec 6.6: rules must be documented data).

Every rule carries the metadata the spec requires:

- unique ``rule_id`` and ``rule_version``;
- trigger condition (deterministic, structural - never LLM judgement);
- input fields and output structure;
- positive and negative examples;
- boundary behaviour notes.

The detector (``detector.py``) EXECUTES rules; this module DESCRIBES
them. Rule changes bump ``rule_version`` - same store, different rule
version, different results, and the diff must stay attributable to the
rule change, not to the memory content.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from cme.core.models.gap import GapStatus, GapType


@dataclass(frozen=True)
class RuleInfo:
    """Metadata record for one detection rule (spec 6.6)."""

    rule_id: str
    rule_version: str
    gap_type: GapType
    trigger_condition: str
    inputs: list[str]
    outputs: list[str]
    positive_example: str
    negative_example: str
    boundary_notes: str
    initial_status: GapStatus = GapStatus.DETECTED
    confirmation_question: str = field(default="")


RULES: dict[str, RuleInfo] = {
    "GAP-001": RuleInfo(
        rule_id="GAP-001",
        rule_version="1.0",
        gap_type=GapType.MISSING_LINK,
        trigger_condition=(
            "A path version's structure contains a trunk node whose event "
            "is a decision or action, and the version provides no support "
            "record for it: no logical_support path edge ending at that "
            "node, and no confirmed supports/refines relation from an "
            "event also referenced by the same version."
        ),
        inputs=[
            "paths (current_version > 0)",
            "path_versions (current snapshot of each path)",
            "events (event_type, lifecycle_status)",
            "event_relations (supports / refines, confirmed)",
        ],
        outputs=[
            "source_path_id, source_path_version",
            "source_event_ids = [decision/action event]",
            "missing_item = 'reason_or_judgment'",
            "evidence = what was searched and not found",
        ],
        positive_example=(
            "Trunk [observation, decision]; no edges; no relations into "
            "the decision event -> missing_link fires for the decision node."
        ),
        negative_example=(
            "Same trunk but a confirmed supports relation from the "
            "observation event to the decision event -> rule does not fire."
        ),
        boundary_notes=(
            "Superseded decision events still in the version do not fire "
            "(superseded means revised, not unsupported). Support may come "
            "from supplementary nodes' edges, not only trunk-adjacent "
            "ones. The finding means the MEMORY lacks a traceable basis, "
            "never that the person had none (spec 6.2)."
        ),
        confirmation_question=(
            "This decision/action has no recorded reasoning in the chain "
            "- what was the main basis for it?"
        ),
    ),
    "GAP-002": RuleInfo(
        rule_id="GAP-002",
        rule_version="1.0",
        gap_type=GapType.UNRESOLVED_QUESTION,
        trigger_condition=(
            "An active question event has no confirmed responds_to "
            "relation from any later event and has not been superseded "
            "(closed/revised)."
        ),
        inputs=[
            "events (event_type=question, lifecycle_status)",
            "event_relations (responds_to, confirmed)",
        ],
        outputs=[
            "source_event_ids = [question event]",
            "missing_item = 'answer'",
            "evidence = absence statement with the searches performed",
        ],
        positive_example=(
            "Active question event; no relations at all -> unresolved_question "
            "fires for the question."
        ),
        negative_example=(
            "Same question with a confirmed responds_to relation from an "
            "insight event -> rule does not fire."
        ),
        boundary_notes=(
            "An unconfirmed responds_to relation does NOT close the gap - "
            "it is itself an unvalidated claim. A superseded question does "
            "not fire: revision replaces the question rather than leaving "
            "it unanswered. Answers not linked by relations are invisible "
            "to the rule by design - it reports missing STRUCTURE."
        ),
        confirmation_question=(
            "This question has no recorded response in the memory - how "
            "was (or would you) answer it?"
        ),
    ),
    "GAP-003": RuleInfo(
        rule_id="GAP-003",
        rule_version="1.0",
        gap_type=GapType.CONTRADICTION,
        trigger_condition=(
            "A contradicts relation exists between two events and both "
            "sides are still active. Confirmed relations surface as "
            "detected (clear structural signal); unconfirmed relations "
            "surface as suggested (candidate stance difference that "
            "needs verification first)."
        ),
        inputs=[
            "event_relations (contradicts, confirmation_status)",
            "events (lifecycle_status of both endpoints)",
        ],
        outputs=[
            "source_event_ids = [both events]",
            "source_relation_id",
            "missing_item = 'contradiction_resolution'",
            "evidence = relation status + endpoint lifecycle",
        ],
        positive_example=(
            "Confirmed contradicts relation between two active events -> "
            "contradiction gap detected."
        ),
        negative_example=(
            "Contradicts relation where one side is superseded -> the "
            "conflict was resolved through revision, rule does not fire."
        ),
        boundary_notes=(
            "Judging the same topic differently is NOT automatically a "
            "contradiction - object, time and conditions must be "
            "comparable (spec 6.2); that judgement stays with whoever "
            "records the contradicts relation. The gap means a recorded "
            "conflict awaits processing - it never says which side is "
            "wrong. Unconfirmed relations produce suggested gaps because "
            "the stance difference itself is not yet validated."
        ),
        confirmation_question=(
            "These two events are recorded as conflicting - is this a "
            "real contradiction to work through, or a difference of "
            "object/time/conditions?"
        ),
        initial_status=GapStatus.DETECTED,
    ),
    "GAP-004": RuleInfo(
        rule_id="GAP-004",
        rule_version="1.0",
        gap_type=GapType.UNVERIFIED_ASSUMPTION,
        trigger_condition=(
            "An active assumption or judgment event is still unverified "
            "(validation_status unverified/null) and older than the "
            "configurable verification window (recorded_at basis), and "
            "no confirmed supports/responds_to relation from a feedback "
            "event exists - i.e. no traceable verification record."
        ),
        inputs=[
            "events (event_type in assumption/judgment, lifecycle_status, "
            "validation_status, recorded_at)",
            "event_relations (supports / responds_to, confirmed, from "
            "feedback-type events)",
            "assumption_window_days (parameter, NOT hardcoded - spec 6.2)"
        ],
        outputs=[
            "source_event_ids = [assumption/judgment event]",
            "missing_item = 'verification'",
            "evidence = validation status + age in days + absence of "
            "feedback response",
        ],
        positive_example=(
            "Assumption recorded 60 days ago, validation_status=unverified, "
            "window 30 days, no feedback response -> unverified_assumption "
            "fires."
        ),
        negative_example=(
            "Same assumption recorded 5 days ago with window 30 days -> "
            "inside the grace window, rule does not fire. Or: "
            "validation_status=supported -> already verified."
        ),
        boundary_notes=(
            "The window is a detection parameter supplied by the caller "
            "(spec: must be configurable). Judgments and assumptions both "
            "carry validation_status by model design; other types are out "
            "of scope. The finding means the memory has no traceable "
            "verification record - not that the assumption is false."
        ),
        confirmation_question=(
            "This assumption/judgment has stayed unverified - what "
            "evidence or feedback could confirm or refute it?"
        ),
    ),
}


def rule_set_summary() -> list[dict[str, str]]:
    """Deterministic rule-set provenance stamped into every report."""
    return [
        {
            "rule_id": rule.rule_id,
            "rule_version": rule.rule_version,
            "gap_type": rule.gap_type.value,
        }
        for rule in RULES.values()
    ]

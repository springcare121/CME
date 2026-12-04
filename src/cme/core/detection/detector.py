"""Deterministic gap detection engine (spec 6.1: rules + evidence, no LLM).

The detector is a pure function of (store state, rule set, parameters):

    candidates(store, rules, window) -> sorted list of GapCandidate

No repository writes, no clock dependence beyond the explicitly passed
``now``. The same inputs always produce the same candidates in the same
order - repeatability is a spec requirement (6.6), not a side effect of
implementation. Persisting, diffing against previous runs and lifecycle
handling live in the gap service, not here: rules and results stay
separated (review concern #2).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from cme.core.models.event_relation import ConfirmationStatus, RelationType
from cme.core.models.event import EventType, LifecycleStatus, ValidationStatus
from cme.core.models.gap import (
    GAP001_TRIGGER_TYPES,
    GAP004_TRIGGER_TYPES,
    GapStatus,
    GapType,
)
from cme.core.models.utils import normalize_dt, parse_dt
from cme.core.detection.rules import RuleInfo, RULES

if TYPE_CHECKING:  # pragma: no cover - annotations only
    from cme.storage.repositories.event_relation_repository import (
        EventRelationRepository,
    )
    from cme.storage.repositories.event_repository import EventRepository
    from cme.storage.repositories.path_node_repository import PathNodeRepository
    from cme.storage.repositories.path_repository import PathRepository
    from cme.storage.repositories.path_version_repository import (
        PathVersionRepository,
    )


@dataclass(frozen=True)
class GapCandidate:
    """One rule firing - everything a persisted gap records, except id
    and timestamps. Frozen: detection output is immutable data."""

    gap_type: GapType
    rule_id: str
    rule_version: str
    trigger_signature: str
    initial_status: GapStatus
    source_event_ids: tuple[str, ...] = ()
    source_path_id: str | None = None
    source_path_version: int | None = None
    source_relation_id: str | None = None
    missing_item: str | None = None
    evidence: tuple[str, ...] = ()
    confirmation_question: str | None = None

    @property
    def key(self) -> tuple[str, str, str]:
        """Dedupe key: rule identity + trigger signature (no status)."""
        return (self.rule_id, self.rule_version, self.trigger_signature)


class GapDetector:
    """Execute the registered rules against the current store state."""

    def __init__(
        self,
        *,
        events: "EventRepository",
        relations: "EventRelationRepository",
        paths: "PathRepository",
        versions: "PathVersionRepository",
        nodes: "PathNodeRepository",
    ) -> None:
        self._events = events
        self._relations = relations
        self._paths = paths
        self._versions = versions
        self._nodes = nodes

    # ------------------------------------------------------------------
    # public API
    # ------------------------------------------------------------------
    def candidates(
        self,
        *,
        assumption_window_days: int,
        now: datetime,
    ) -> list[GapCandidate]:
        """All rule firings, deterministic order (by trigger signature).

        ``assumption_window_days`` is a caller-supplied parameter (spec
        6.2 GAP-004: the window must be configurable, never hardcoded);
        ``now`` is injected for reproducible tests and future scheduled
        runs.
        """
        if assumption_window_days <= 0:
            raise ValueError("assumption_window_days must be positive")
        scan = self._lifecycle_scan()
        found: list[GapCandidate] = []
        found += self._gap001_missing_links()
        found += self._gap002_unresolved_questions(scan)
        found += self._gap003_contradictions()
        found += self._gap004_unverified_assumptions(
            scan, window_days=assumption_window_days, now=now
        )
        found.sort(key=lambda c: (c.rule_id, c.trigger_signature))
        return found

    # ------------------------------------------------------------------
    # GAP-001: Missing Link
    # ------------------------------------------------------------------
    def _gap001_missing_links(self) -> list[GapCandidate]:
        rule: RuleInfo = RULES["GAP-001"]
        candidates: list[GapCandidate] = []
        support_targets = self._confirmed_support_targets()
        for path in self._paths.list_all():
            if path.current_version == 0:
                continue
            version = self._versions.get_or_fail(path.path_id, path.current_version)
            structure = list(version.node_ids) + list(version.additional_node_ids)
            structure_set = set(structure)
            node_by_id = {
                node.node_id: node
                for node in self._nodes.list_for_path(path.path_id)
                if node.node_id in structure_set
            }
            event_info = {
                event.event_id: (event.event_type, event.lifecycle_status)
                for event in self._events.get_by_ids(
                    node.event_id for node in node_by_id.values()
                )
            }
            # logical_support edges within THIS version, keyed by target node
            support_edges: set[str] = set()
            for edge in version.path_edges:
                if (
                    edge.relation_type.value == "logical_support"
                    and edge.from_node_id in structure_set
                    and edge.to_node_id in structure_set
                ):
                    support_edges.add(edge.to_node_id)
            structure_events = {node.event_id for node in node_by_id.values()}
            for node_id in version.node_ids:  # trunk only
                node = node_by_id.get(node_id)
                if node is None:
                    continue
                info = event_info.get(node.event_id)
                if info is None:
                    continue
                event_type, lifecycle = info
                if event_type not in GAP001_TRIGGER_TYPES:
                    continue
                # rule boundary (rules.py GAP-001): a superseded decision
                # has been revised elsewhere - that is a version-refresh
                # concern, not a missing-support gap
                if lifecycle != LifecycleStatus.ACTIVE:
                    continue
                has_edge_support = node_id in support_edges
                has_relation_support = any(
                    from_event in structure_events
                    and node.event_id in support_targets.get(from_event, set())
                    for from_event in structure_events
                )
                if has_edge_support or has_relation_support:
                    continue
                candidates.append(
                    GapCandidate(
                        gap_type=rule.gap_type,
                        rule_id=rule.rule_id,
                        rule_version=rule.rule_version,
                        trigger_signature=(
                            f"missing_link|{path.path_id}|{node_id}|no_supporting_record"
                        ),
                        initial_status=rule.initial_status,
                        source_event_ids=(node.event_id,),
                        source_path_id=path.path_id,
                        source_path_version=version.version,
                        missing_item="reason_or_judgment",
                        evidence=(
                            f"path {path.path_id} v{version.version}: trunk node "
                            f"{node_id} references {event_type.value} event "
                            f"{node.event_id}",
                            "no logical_support path edge ends at this node within "
                            "the version structure",
                            "no confirmed supports/refines relation from any event "
                            "referenced by the same version",
                        ),
                        confirmation_question=rule.confirmation_question,
                    )
                )
        return candidates

    # ------------------------------------------------------------------
    # GAP-002: Unresolved Question
    # ------------------------------------------------------------------
    def _gap002_unresolved_questions(self, scan: dict[str, tuple]) -> list[GapCandidate]:
        rule: RuleInfo = RULES["GAP-002"]
        responded = {
            relation.to_event_id
            for relation in self._relations.list(
                relation_type=RelationType.RESPONDS_TO.value,
                confirmation_status=ConfirmationStatus.CONFIRMED.value,
            )
        }
        candidates: list[GapCandidate] = []
        for event_id, event_type, lifecycle, _validation, _recorded in scan_rows(scan):
            if event_type != EventType.QUESTION.value:
                continue
            if lifecycle != LifecycleStatus.ACTIVE.value:
                continue
            if event_id in responded:
                continue
            candidates.append(
                GapCandidate(
                    gap_type=rule.gap_type,
                    rule_id=rule.rule_id,
                    rule_version=rule.rule_version,
                    trigger_signature=(
                        f"unresolved_question|{event_id}|no_confirmed_response"
                    ),
                    initial_status=rule.initial_status,
                    source_event_ids=(event_id,),
                    missing_item="answer",
                    evidence=(
                        f"event {event_id} is an active question",
                        "no confirmed responds_to relation targets this event",
                    ),
                    confirmation_question=rule.confirmation_question,
                )
            )
        return candidates

    # ------------------------------------------------------------------
    # GAP-003: Contradiction
    # ------------------------------------------------------------------
    def _gap003_contradictions(self) -> list[GapCandidate]:
        rule: RuleInfo = RULES["GAP-003"]
        lifecycles = {
            event_id: lifecycle
            for event_id, _t, lifecycle, _v, _r in scan_rows(self._lifecycle_scan())
        }
        candidates: list[GapCandidate] = []
        for relation in self._relations.list(relation_type=RelationType.CONTRADICTS.value):
            from_life = lifecycles.get(relation.from_event_id)
            to_life = lifecycles.get(relation.to_event_id)
            if from_life != LifecycleStatus.ACTIVE.value:
                continue
            if to_life != LifecycleStatus.ACTIVE.value:
                continue
            confirmed = relation.confirmation_status == ConfirmationStatus.CONFIRMED
            candidates.append(
                GapCandidate(
                    gap_type=rule.gap_type,
                    rule_id=rule.rule_id,
                    rule_version=rule.rule_version,
                    trigger_signature=(
                        f"contradiction|{relation.relation_id}|unprocessed"
                    ),
                    initial_status=GapStatus.DETECTED
                    if confirmed
                    else GapStatus.SUGGESTED,
                    source_event_ids=(relation.from_event_id, relation.to_event_id),
                    source_relation_id=relation.relation_id,
                    missing_item="contradiction_resolution",
                    evidence=(
                        f"relation {relation.relation_id} records contradicts "
                        f"({relation.confirmation_status.value}) between "
                        f"{relation.from_event_id} and {relation.to_event_id}",
                        "both endpoints are active - the conflict has not been "
                        "processed through revision or resolution",
                    ),
                    confirmation_question=rule.confirmation_question,
                )
            )
        return candidates

    # ------------------------------------------------------------------
    # GAP-004: Unverified Assumption
    # ------------------------------------------------------------------
    def _gap004_unverified_assumptions(
        self,
        scan: dict[str, tuple],
        *,
        window_days: int,
        now: datetime,
    ) -> list[GapCandidate]:
        rule: RuleInfo = RULES["GAP-004"]
        # Verification records: confirmed supports/responds_to relations
        # FROM feedback-type events (a traceable response to the assumption).
        feedback_verified: set[str] = set()
        event_types = {
            event_id: event_type for event_id, event_type, *_ in scan_rows(scan)
        }
        for rel_type in (RelationType.SUPPORTS.value, RelationType.RESPONDS_TO.value):
            for relation in self._relations.list(
                relation_type=rel_type,
                confirmation_status=ConfirmationStatus.CONFIRMED.value,
            ):
                if event_types.get(relation.from_event_id) == EventType.FEEDBACK.value:
                    feedback_verified.add(relation.to_event_id)
        now_ts = normalize_dt(now).timestamp()
        window_seconds = window_days * 86400
        candidates: list[GapCandidate] = []
        for event_id, event_type, lifecycle, validation, recorded_raw in scan_rows(scan):
            if event_type not in {t.value for t in GAP004_TRIGGER_TYPES}:
                continue
            if lifecycle != LifecycleStatus.ACTIVE.value:
                continue
            if validation not in (None, ValidationStatus.UNVERIFIED.value):
                continue
            if event_id in feedback_verified:
                continue
            age_days = (now_ts - normalize_dt(parse_dt(recorded_raw)).timestamp()) / 86400
            if age_days < window_days:
                continue
            candidates.append(
                GapCandidate(
                    gap_type=rule.gap_type,
                    rule_id=rule.rule_id,
                    rule_version=rule.rule_version,
                    trigger_signature=(
                        f"unverified_assumption|{event_id}|no_verification_record"
                    ),
                    initial_status=rule.initial_status,
                    source_event_ids=(event_id,),
                    missing_item="verification",
                    evidence=(
                        f"event {event_id} is an active {event_type} with "
                        f"validation_status={validation or 'unverified'}",
                        f"recorded {age_days:.0f} days ago, beyond the "
                        f"{window_days}-day verification window",
                        "no confirmed supports/responds_to relation from a "
                        "feedback event exists",
                    ),
                    confirmation_question=rule.confirmation_question,
                )
            )
        return candidates

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------
    def _confirmed_support_targets(self) -> dict[str, set[str]]:
        """from_event_id -> set of supported (to) event ids, confirmed only."""
        targets: dict[str, set[str]] = {}
        for rel_type in (RelationType.SUPPORTS.value, RelationType.REFINES.value):
            for relation in self._relations.list(
                relation_type=rel_type,
                confirmation_status=ConfirmationStatus.CONFIRMED.value,
            ):
                targets.setdefault(relation.from_event_id, set()).add(
                    relation.to_event_id
                )
        return targets

    def _lifecycle_scan(self) -> dict[str, tuple]:
        return {
            event_id: (event_id, event_type, lifecycle, validation, recorded)
            for event_id, event_type, lifecycle, validation, recorded
            in self._events.iter_lifecycle_scan()
        }


def scan_rows(scan: dict[str, tuple]):
    """Iterate a lifecycle scan dict in stable (event_id) order."""
    return [scan[key] for key in sorted(scan)]

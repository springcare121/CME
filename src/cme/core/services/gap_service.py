"""Gap lifecycle service: persistence, status transitions, re-detection.

Division of labour (review concerns):

- the DETECTOR executes rules and produces immutable candidates (pure);
- this SERVICE persists them, owns the gap lifecycle (confirm /
  dismiss / defer / resolve - all human actions, review concern #3)
  and orchestrates re-detection: create new, keep still-present,
  auto-resolve cleared triggers, never resurrect dismissed or resolved
  gaps within the same rule version (review concern #5).

A gap NEVER modifies the events or relations it points at. Working a
gap may produce NEW cognitive events (``resolve`` links them as
resolution evidence), but building relations or path versions from
those events stays an explicit, separate human/Agent decision
(review concern #4).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from cme.core.detection.detector import GapCandidate, GapDetector
from cme.core.detection.rules import rule_set_summary
from cme.core.exceptions import (
    CMEValidationError,
    ConstraintViolationError,
    DuplicateError,
    ReferenceIntegrityError,
)
from cme.core.models.gap import (
    ACTIVE_GAP_STATUSES,
    CognitiveGap,
    DetectionReport,
    GapStatus,
)
from cme.core.models.ids import IDPrefix, new_id, validate_id
from cme.core.models.utils import utc_now
from cme.core.services.common import build_model, enum_value
from cme.storage.repositories.event_repository import EventRepository
from cme.storage.repositories.gap_repository import GapRepository

# Human-driven status transitions (from -> {allowed target states}).
_TRANSITIONS: dict[GapStatus, frozenset[GapStatus]] = {
    GapStatus.DETECTED: frozenset(
        {GapStatus.CONFIRMED, GapStatus.DISMISSED, GapStatus.DEFERRED, GapStatus.RESOLVED}
    ),
    GapStatus.SUGGESTED: frozenset(
        {GapStatus.CONFIRMED, GapStatus.DISMISSED, GapStatus.DEFERRED, GapStatus.RESOLVED}
    ),
    GapStatus.CONFIRMED: frozenset(
        {GapStatus.DISMISSED, GapStatus.DEFERRED, GapStatus.RESOLVED}
    ),
    GapStatus.DEFERRED: frozenset(
        {GapStatus.CONFIRMED, GapStatus.DISMISSED, GapStatus.RESOLVED}
    ),
    # Final states: only a NEW rule version re-evaluates the same trigger.
    GapStatus.DISMISSED: frozenset(),
    GapStatus.RESOLVED: frozenset(),
}

_DEFAULT_WINDOW_DAYS = 30


class GapService:
    """Gap lifecycle and detection orchestration entry point."""

    def __init__(
        self,
        gaps: GapRepository,
        detector: GapDetector,
        events: EventRepository,
    ) -> None:
        self._gaps = gaps
        self._detector = detector
        self._events = events

    # ------------------------------------------------------------------
    # P5 import channel (spec 9.2): restore an exported gap record
    # as-is - rule version, processing status, source evidence and
    # resolution traceability are preserved, never recomputed.
    # ------------------------------------------------------------------
    def import_gap(self, gap: CognitiveGap) -> CognitiveGap:
        if self._gaps.get(gap.gap_id) is not None:
            raise DuplicateError(
                f"CognitiveGap {gap.gap_id} already exists; the importer must "
                "resolve ID conflicts before calling this method"
            )
        existing_keys = {g.key for g in self._gaps.list_all()}
        if gap.key in existing_keys:
            raise DuplicateError(
                f"a gap record for rule {gap.rule_id} v{gap.rule_version} with "
                f"trigger {gap.trigger_signature!r} already exists; one gap "
                "per trigger per rule version (dedupe contract)"
            )
        for field in ("source_event_ids", "resolution_event_ids"):
            for event_id in getattr(gap, field):
                if not self._events.exists(event_id):
                    raise ReferenceIntegrityError(
                        f"{field} references missing CognitiveEvent: {event_id}"
                    )
        self._gaps.insert(gap)
        return gap

    # ------------------------------------------------------------------
    # detection / re-detection
    # ------------------------------------------------------------------
    def recheck(
        self,
        *,
        assumption_window_days: int = _DEFAULT_WINDOW_DAYS,
        now: datetime | None = None,
    ) -> DetectionReport:
        """Run all rules and reconcile the result with stored gaps.

        Deterministic for a fixed store state, rule set and window:
        unchanged memory + second run => no created, no auto-resolved,
        the same still_present set. Dismissed and resolved gaps are
        never recreated within the same rule version.
        """
        now = now or utc_now()
        candidates = self._detector.candidates(
            assumption_window_days=assumption_window_days, now=now
        )
        # only gaps produced by the CURRENT rule versions participate in
        # this diff: a record from an older rule version must not be
        # auto-resolved by a run that never executed its rule
        # (review concern #2 - rule changes stay attributable)
        current_versions = {
            (rule["rule_id"], rule["rule_version"])
            for rule in rule_set_summary()
        }
        existing = {
            gap.key: gap
            for gap in self._gaps.list_all()
        }

        created: list[CognitiveGap] = []
        still_present: list[CognitiveGap] = []
        auto_resolved: list[CognitiveGap] = []
        firing_keys: set[tuple[str, str, str]] = set()
        for candidate in candidates:
            firing_keys.add(candidate.key)
            current = existing.get(candidate.key)
            if current is None:
                created.append(self._persist(candidate, now=now))
            elif current.status in ACTIVE_GAP_STATUSES:
                still_present.append(current)
            # dismissed / resolved with the same rule version: suppressed
        for gap in existing.values():
            if (
                gap.key not in firing_keys
                and gap.status in ACTIVE_GAP_STATUSES
                and (gap.rule_id, gap.rule_version) in current_versions
            ):
                auto_resolved.append(
                    self._transition(
                        gap,
                        GapStatus.RESOLVED,
                        now=now,
                        resolution_note=(
                            f"auto: trigger condition no longer present at "
                            f"recheck (rule {gap.rule_id} v{gap.rule_version})"
                        ),
                    )
                )

        return DetectionReport(
            rule_set=rule_set_summary(),
            created=created,
            still_present=still_present,
            auto_resolved=auto_resolved,
        )

    # ------------------------------------------------------------------
    # lifecycle operations (human actions)
    # ------------------------------------------------------------------
    def get_gap(self, gap_id: str) -> CognitiveGap:
        return self._gaps.get_or_fail(gap_id)

    def list_gaps(
        self,
        *,
        status: GapStatus | str | None = None,
        gap_type: Any | None = None,
    ) -> list[CognitiveGap]:
        return self._gaps.list(
            status=enum_value(status) if status is not None else None,
            gap_type=enum_value(gap_type) if gap_type is not None else None,
        )

    def confirm(self, gap_id: str, *, annotation: str | None = None) -> CognitiveGap:
        """User confirms the gap is real and worth working on."""
        updated = self._transition(self.get_gap(gap_id), GapStatus.CONFIRMED)
        if annotation is not None:
            updated = self._annotate(updated, annotation)
        return updated

    def dismiss(self, gap_id: str, *, annotation: str | None = None) -> CognitiveGap:
        """User judges the gap not to be a gap. Final within this rule
        version - re-detection will not resurrect it."""
        updated = self._transition(self.get_gap(gap_id), GapStatus.DISMISSED)
        if annotation is not None:
            updated = self._annotate(updated, annotation)
        return updated

    def defer(self, gap_id: str, *, annotation: str | None = None) -> CognitiveGap:
        """User postpones handling; re-detection keeps the gap open."""
        updated = self._transition(self.get_gap(gap_id), GapStatus.DEFERRED)
        if annotation is not None:
            updated = self._annotate(updated, annotation)
        return updated

    def resolve(
        self,
        gap_id: str,
        *,
        resolution_event_ids: list[str] | None = None,
        note: str | None = None,
    ) -> CognitiveGap:
        """Mark the gap worked: the user may link new cognitive events
        produced while handling it (answers, reasons, verdicts).

        The linkage is traceability only - building relations, updating
        path versions or modifying the source objects is NOT done here
        and stays an explicit separate decision (review concern #4).
        """
        ids = list(dict.fromkeys(resolution_event_ids or []))
        if ids:
            missing = [eid for eid in ids if not self._events.exists(eid)]
            if missing:
                raise ReferenceIntegrityError(
                    f"resolution_event_ids reference missing CognitiveEvents: {missing}"
                )
        gap = self.get_gap(gap_id)
        updated = self._transition(
            gap,
            GapStatus.RESOLVED,
            resolution_event_ids=ids or gap.resolution_event_ids,
            resolution_note=note or gap.resolution_note,
        )
        return updated

    def annotate(self, gap_id: str, annotation: str) -> CognitiveGap:
        """Attach a user note without changing status."""
        return self._annotate(self.get_gap(gap_id), annotation)

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------
    def _persist(self, candidate: GapCandidate, *, now: datetime) -> CognitiveGap:
        gap_id = new_id(IDPrefix.GAP)
        validate_id(gap_id, IDPrefix.GAP, "CognitiveGap")
        gap = build_model(
            CognitiveGap,
            {
                "gap_id": gap_id,
                "gap_type": candidate.gap_type.value,
                "rule_id": candidate.rule_id,
                "rule_version": candidate.rule_version,
                "trigger_signature": candidate.trigger_signature,
                "status": candidate.initial_status.value,
                "source_event_ids": list(candidate.source_event_ids),
                "source_path_id": candidate.source_path_id,
                "source_path_version": candidate.source_path_version,
                "source_relation_id": candidate.source_relation_id,
                "missing_item": candidate.missing_item,
                "evidence": list(candidate.evidence),
                "confirmation_question": candidate.confirmation_question,
                "detected_at": now,
                "created_at": now,
                "updated_at": now,
            },
        )
        self._gaps.insert(gap)
        return gap

    def _transition(
        self,
        gap: CognitiveGap,
        target: GapStatus,
        *,
        now: datetime | None = None,
        resolution_event_ids: list[str] | None = None,
        resolution_note: str | None = None,
    ) -> CognitiveGap:
        if gap.status == target:
            return gap
        allowed = _TRANSITIONS[GapStatus(gap.status)]
        if target not in allowed:
            raise ConstraintViolationError(
                f"gap status transition {gap.status.value} -> {target.value} "
                "is not allowed; dismissed and resolved gaps are final "
                "(within one rule version) and re-detection does not "
                "resurrect them"
            )
        now = now or utc_now()
        data = gap.model_dump()
        data["status"] = target.value
        data["updated_at"] = now
        if target == GapStatus.RESOLVED:
            data["resolved_at"] = now
            if resolution_event_ids is not None:
                data["resolution_event_ids"] = list(resolution_event_ids)
            if resolution_note is not None:
                data["resolution_note"] = resolution_note
        updated = build_model(CognitiveGap, data)
        self._gaps.update(updated)
        return updated

    def _annotate(self, gap: CognitiveGap, annotation: str) -> CognitiveGap:
        if not annotation.strip():
            raise CMEValidationError("annotation must be a non-empty string")
        data = gap.model_dump()
        existing = data.get("annotation")
        data["annotation"] = (
            f"{existing}\n{annotation}" if existing else annotation
        )
        data["updated_at"] = utc_now()
        updated = build_model(CognitiveGap, data)
        self._gaps.update(updated)
        return updated

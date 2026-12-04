"""Gap rule registry and gap model invariants (spec 6.6 + review P4).

Spec 6.6 requires every detection rule to be documented data: id,
version, trigger condition, inputs, outputs, positive example,
negative example and boundary behaviour. These tests hold the
registry to that bar and pin the dedupe identity shared by
candidates, persisted gaps and the database UNIQUE index.
"""

from __future__ import annotations

import pytest

from cme.core.detection.detector import GapCandidate
from cme.core.detection.rules import RULES, RuleInfo, rule_set_summary
from cme.core.models.gap import (
    ACTIVE_GAP_STATUSES,
    CognitiveGap,
    DetectionReport,
    GapStatus,
    GapType,
)


# --- registry metadata (spec 6.6) ---------------------------------------


def test_registry_contains_exactly_the_four_mvp_rules():
    assert set(RULES) == {"GAP-001", "GAP-002", "GAP-003", "GAP-004"}
    for rule_id, rule in RULES.items():
        assert isinstance(rule, RuleInfo)
        assert rule.rule_id == rule_id
        assert rule.rule_version, f"{rule_id} must carry a version"
        assert rule.initial_status in (GapStatus.DETECTED, GapStatus.SUGGESTED)


def test_rule_gap_type_mapping():
    assert RULES["GAP-001"].gap_type is GapType.MISSING_LINK
    assert RULES["GAP-002"].gap_type is GapType.UNRESOLVED_QUESTION
    assert RULES["GAP-003"].gap_type is GapType.CONTRADICTION
    assert RULES["GAP-004"].gap_type is GapType.UNVERIFIED_ASSUMPTION


def test_every_rule_documents_the_full_contract():
    """Trigger condition, inputs, outputs, examples, boundary, question."""
    for rule_id, rule in RULES.items():
        assert rule.trigger_condition, f"{rule_id}: trigger condition missing"
        assert rule.inputs, f"{rule_id}: inputs missing"
        assert rule.outputs, f"{rule_id}: outputs missing"
        assert rule.positive_example, f"{rule_id}: positive example missing"
        assert rule.negative_example, f"{rule_id}: negative example missing"
        assert rule.boundary_notes, f"{rule_id}: boundary notes missing"
        assert rule.confirmation_question, f"{rule_id}: confirmation question missing"


def test_rule_set_summary_is_stable_provenance():
    summary = rule_set_summary()
    again = rule_set_summary()
    assert summary == again
    assert [entry["rule_id"] for entry in summary] == [
        "GAP-001",
        "GAP-002",
        "GAP-003",
        "GAP-004",
    ]
    for entry in summary:
        assert set(entry) == {"rule_id", "rule_version", "gap_type"}


# --- dedupe identity -----------------------------------------------------


def _candidate(**overrides):
    base = dict(
        gap_type=GapType.MISSING_LINK,
        rule_id="GAP-001",
        rule_version="1.0",
        trigger_signature="missing_link|pth_x|nd_y|no_supporting_record",
        initial_status=GapStatus.DETECTED,
    )
    base.update(overrides)
    return GapCandidate(**base)


def test_candidate_key_is_rule_identity_plus_signature():
    candidate = _candidate()
    assert candidate.key == (
        "GAP-001",
        "1.0",
        "missing_link|pth_x|nd_y|no_supporting_record",
    )


def test_same_trigger_different_rule_version_is_a_different_key():
    """Review concern #2: rule upgrades must not collide with old results."""
    old = _candidate(rule_version="1.0")
    new = _candidate(rule_version="1.1")
    assert old.key != new.key


def test_candidate_is_immutable():
    candidate = _candidate()
    with pytest.raises(AttributeError):
        candidate.rule_id = "GAP-999"


# --- model invariants ----------------------------------------------------


def _gap(**overrides):
    base = dict(
        gap_id="gap_probe",
        gap_type="missing_link",
        rule_id="GAP-001",
        rule_version="1.0",
        trigger_signature="sig",
        status="detected",
        detected_at="2026-12-04T00:00:00Z",
        created_at="2026-12-04T00:00:00Z",
        updated_at="2026-12-04T00:00:00Z",
    )
    base.update(overrides)
    return CognitiveGap.model_validate(base)


def test_gap_key_mirrors_candidate_and_db_unique_index():
    gap = _gap()
    assert gap.key == ("GAP-001", "1.0", "sig")
    assert gap.key == _candidate(trigger_signature="sig").key


def test_gap_rejects_duplicate_list_entries():
    with pytest.raises(ValueError):
        _gap(evidence=["a", "a"])
    with pytest.raises(ValueError):
        _gap(source_event_ids=["evt_1", "evt_1"])
    with pytest.raises(ValueError):
        _gap(resolution_event_ids=["evt_1", "evt_1"])


def test_gap_rejects_unknown_fields():
    with pytest.raises(ValueError):
        _gap(llm_comment="the model thinks this matters")


def test_active_gap_statuses_exclude_final_states():
    """Dismissed and resolved are the user's (or the rechecker's) final
    word; re-detection never touches them within one rule version."""
    assert GapStatus.DISMISSED not in ACTIVE_GAP_STATUSES
    assert GapStatus.RESOLVED not in ACTIVE_GAP_STATUSES
    assert ACTIVE_GAP_STATUSES == frozenset(
        {GapStatus.DETECTED, GapStatus.SUGGESTED, GapStatus.CONFIRMED,
         GapStatus.DEFERRED}
    )


def test_detection_report_total_open_counts_only_active():
    def g(status, i):
        return _gap(
            gap_id=f"gap_{i}", status=status,
            rule_id="GAP-00%d" % (i % 4 + 1),
        )

    report = DetectionReport(
        created=[g("detected", 1)],
        still_present=[g("confirmed", 2), g("deferred", 3), g("dismissed", 4)],
        auto_resolved=[g("resolved", 5)],
    )
    # dismissed (final) and auto-resolved entries do not count as open
    assert report.total_open == 3

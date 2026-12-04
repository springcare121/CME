"""GapDetector rule behaviour: positive / negative / boundary per rule
(spec 6.2) plus determinism (spec 6.6: same store + same rule version +
same parameters => same result).

The detector is pure: it reads the store, never writes, and takes
``now`` as an injected parameter. Every rule fires with evidence lines
describing what was searched and not found - never free interpretation
(review concern #1: a gap must carry its source evidence).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from cme.core.detection.detector import GapCandidate, GapDetector
from cme.core.models.gap import GapType

from cme import CognitiveMemoryEngine


NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone.utc)
DAYS_60 = NOW - timedelta(days=60)
DAYS_5 = NOW - timedelta(days=5)


@pytest.fixture
def detector(engine):
    # the exact detector instance the gap service orchestrates
    return engine.gaps._detector


def _candidates(detector, *, window=30, now=NOW):
    return detector.candidates(assumption_window_days=window, now=now)


def _of_rule(candidates, rule_id):
    return [c for c in candidates if c.rule_id == rule_id]


# --- shared seeding helpers ----------------------------------------------


def _mk(engine, event_type, content, **kwargs):
    return engine.events.create_event(
        event_type=event_type, raw_content=content, **kwargs
    )


def _chain(engine, *events):
    return engine.paths.create_path_from_events(
        name="chain",
        event_ids=[e.event_id for e in events],
    )


# --- GAP-001: Missing Link ----------------------------------------------


class TestGap001MissingLink:
    def test_positive_decision_without_any_support_fires(self, engine, detector):
        obs = _mk(engine, "observation", "Saw the sector default rate double")
        dec = _mk(engine, "decision", "Cap single-sector exposure at 20%")
        path = _chain(engine, obs, dec)

        found = _of_rule(_candidates(detector), "GAP-001")
        assert len(found) == 1
        candidate = found[0]
        assert candidate.gap_type is GapType.MISSING_LINK
        assert list(candidate.source_event_ids) == [dec.event_id]
        assert candidate.source_path_id == path.path_id
        assert candidate.source_path_version == 1
        assert candidate.missing_item == "reason_or_judgment"
        assert path.path_id in found[0].trigger_signature
        # evidence must name the object and the absence (review concern #1)
        assert any(dec.event_id in line for line in candidate.evidence)
        assert any("no logical_support" in line for line in candidate.evidence)
        assert candidate.confirmation_question

    def test_negative_confirmed_supports_relation_silences(self, engine, detector):
        obs = _mk(engine, "observation", "Saw the sector default rate double")
        dec = _mk(engine, "decision", "Cap single-sector exposure at 20%")
        _chain(engine, obs, dec)
        rel = engine.relations.create_relation(
            relation_type="supports", from_event_id=obs.event_id,
            to_event_id=dec.event_id, confirmation_status="confirmed",
        )
        assert rel.confirmation_status.value == "confirmed"

        assert _of_rule(_candidates(detector), "GAP-001") == []

    def test_negative_unconfirmed_relation_does_not_count(self, engine, detector):
        obs = _mk(engine, "observation", "Saw the sector default rate double")
        dec = _mk(engine, "decision", "Cap single-sector exposure at 20%")
        _chain(engine, obs, dec)
        engine.relations.create_relation(
            relation_type="supports", from_event_id=obs.event_id,
            to_event_id=dec.event_id, confirmation_status="unconfirmed",
        )
        # an unconfirmed relation is itself an unvalidated claim - the
        # recorded reasoning basis is still missing
        assert len(_of_rule(_candidates(detector), "GAP-001")) == 1

    def test_negative_logical_support_path_edge_silences(
        self, engine, detector
    ):
        obs = _mk(engine, "observation", "Saw the sector default rate double")
        dec = _mk(engine, "decision", "Cap single-sector exposure at 20%")
        path = _chain(engine, obs, dec)
        # supplementary node referencing the observation, then a
        # logical_support edge from it to the decision node (edges
        # between adjacent trunk nodes are rejected by the model -
        # trunk order lives in node_ids only)
        version = engine.paths.add_supplement_events(
            path.path_id,
            event_ids=[obs.event_id],
            annotations=["the reading behind the cap"],
        )
        dec_node = engine.paths.get_current_version(path.path_id).node_ids[1]
        engine.paths.add_path_edges(
            path.path_id,
            edges=[{
                "from_node_id": version.additional_node_ids[0],
                "to_node_id": dec_node,
                "relation_type": "logical_support",
                "annotation": "the cap follows from the observation",
            }],
        )
        assert _of_rule(_candidates(detector), "GAP-001") == []

    def test_boundary_superseded_decision_does_not_fire(self, engine, detector):
        obs = _mk(engine, "observation", "Saw the sector default rate double")
        dec = _mk(engine, "decision", "Cap single-sector exposure at 20%")
        _chain(engine, obs, dec)
        # revision supersedes the decision - revised, not unsupported
        _mk(engine, "revision", "Cap raised to 25%",
            supersedes_event_ids=[dec.event_id])

        assert _of_rule(_candidates(detector), "GAP-001") == []

    def test_boundary_observation_only_trunk_has_no_trigger_type(
        self, engine, detector
    ):
        obs_a = _mk(engine, "observation", "first reading")
        obs_b = _mk(engine, "observation", "second reading")
        _chain(engine, obs_a, obs_b)
        assert _of_rule(_candidates(detector), "GAP-001") == []


# --- GAP-002: Unresolved Question ---------------------------------------


class TestGap002UnresolvedQuestion:
    def test_positive_active_question_without_response_fires(
        self, engine, detector
    ):
        q = _mk(engine, "question", "Which cap actually fits our book?")
        found = _of_rule(_candidates(detector), "GAP-002")
        assert len(found) == 1
        candidate = found[0]
        assert candidate.gap_type is GapType.UNRESOLVED_QUESTION
        assert list(candidate.source_event_ids) == [q.event_id]
        assert candidate.missing_item == "answer"
        assert q.event_id in candidate.trigger_signature
        assert any("no confirmed responds_to" in line
                   for line in candidate.evidence)

    def test_negative_confirmed_response_closes(self, engine, detector):
        q = _mk(engine, "question", "Which cap actually fits our book?")
        a = _mk(engine, "insight", "Backtest says 20% holds")
        engine.relations.create_relation(
            relation_type="responds_to", from_event_id=a.event_id,
            to_event_id=q.event_id, confirmation_status="confirmed",
        )
        assert _of_rule(_candidates(detector), "GAP-002") == []

    def test_boundary_unconfirmed_response_keeps_gap_open(
        self, engine, detector
    ):
        q = _mk(engine, "question", "Which cap actually fits our book?")
        a = _mk(engine, "insight", "Backtest says 20% holds")
        engine.relations.create_relation(
            relation_type="responds_to", from_event_id=a.event_id,
            to_event_id=q.event_id, confirmation_status="unconfirmed",
        )
        assert len(_of_rule(_candidates(detector), "GAP-002")) == 1

    def test_boundary_superseded_question_does_not_fire(self, engine, detector):
        q = _mk(engine, "question", "Which cap actually fits our book?")
        _mk(engine, "revision", "Question narrowed to retail book",
            supersedes_event_ids=[q.event_id])
        assert _of_rule(_candidates(detector), "GAP-002") == []


# --- GAP-003: Contradiction ---------------------------------------------


class TestGap003Contradiction:
    def _conflict(self, engine, status):
        j1 = _mk(engine, "judgment", "The 20% cap is enough")
        j2 = _mk(engine, "judgment", "The 20% cap is NOT enough")
        return j1, j2, engine.relations.create_relation(
            relation_type="contradicts", from_event_id=j1.event_id,
            to_event_id=j2.event_id, confirmation_status=status,
        )

    def test_positive_confirmed_conflict_is_detected(self, engine, detector):
        j1, j2, rel = self._conflict(engine, "confirmed")
        found = _of_rule(_candidates(detector), "GAP-003")
        assert len(found) == 1
        candidate = found[0]
        assert candidate.gap_type is GapType.CONTRADICTION
        assert candidate.initial_status.value == "detected"
        assert list(candidate.source_event_ids) == [j1.event_id, j2.event_id]
        assert candidate.source_relation_id == rel.relation_id
        assert candidate.missing_item == "contradiction_resolution"
        assert rel.relation_id in candidate.trigger_signature

    def test_unconfirmed_conflict_is_only_suggested(self, engine, detector):
        _j1, _j2, _rel = self._conflict(engine, "unconfirmed")
        found = _of_rule(_candidates(detector), "GAP-003")
        assert len(found) == 1
        assert found[0].initial_status.value == "suggested"

    def test_negative_one_side_superseded_does_not_fire(self, engine, detector):
        j1, j2, _rel = self._conflict(engine, "confirmed")
        _mk(engine, "revision", "First judgment withdrawn",
            supersedes_event_ids=[j1.event_id])
        assert _of_rule(_candidates(detector), "GAP-003") == []


# --- GAP-004: Unverified Assumption --------------------------------------


class TestGap004UnverifiedAssumption:
    def test_positive_aged_unverified_judgment_fires(self, engine, detector):
        j = _mk(engine, "judgment", "Retail defaults follow sector defaults",
                recorded_at=DAYS_60)
        found = _of_rule(_candidates(detector), "GAP-004")
        assert len(found) == 1
        candidate = found[0]
        assert candidate.gap_type is GapType.UNVERIFIED_ASSUMPTION
        assert list(candidate.source_event_ids) == [j.event_id]
        assert candidate.missing_item == "verification"
        assert any("60 days" in line for line in candidate.evidence)
        assert any("feedback" in line for line in candidate.evidence)

    def test_negative_young_assumption_inside_window(self, engine, detector):
        _mk(engine, "assumption", "Retail defaults follow sector defaults",
            recorded_at=DAYS_5)
        assert _of_rule(_candidates(detector), "GAP-004") == []

    def test_negative_already_validated_does_not_fire(self, engine, detector):
        _mk(engine, "assumption", "Retail defaults follow sector defaults",
            recorded_at=DAYS_60, validation_status="supported")
        assert _of_rule(_candidates(detector), "GAP-004") == []

    def test_negative_confirmed_feedback_response_silences(
        self, engine, detector
    ):
        j = _mk(engine, "assumption", "Retail defaults follow sector defaults",
                recorded_at=DAYS_60)
        fb = _mk(engine, "feedback", "Q3 data confirmed the correlation")
        engine.relations.create_relation(
            relation_type="supports", from_event_id=fb.event_id,
            to_event_id=j.event_id, confirmation_status="confirmed",
        )
        assert _of_rule(_candidates(detector), "GAP-004") == []

    def test_boundary_window_is_a_parameter_not_a_constant(
        self, engine, detector
    ):
        # same store state, same 'now': only the window changes the result
        _mk(engine, "assumption", "Retail defaults follow sector defaults",
            recorded_at=DAYS_60)
        narrow = _candidates(detector, window=30)
        wide = _candidates(detector, window=90)
        assert len(_of_rule(narrow, "GAP-004")) == 1
        assert _of_rule(wide, "GAP-004") == []

    def test_boundary_non_cognitive_trigger_types_out_of_scope(
        self, engine, detector
    ):
        _mk(engine, "observation", "Saw something", recorded_at=DAYS_60)
        _mk(engine, "action", "Opened the position", recorded_at=DAYS_60)
        assert _of_rule(_candidates(detector), "GAP-004") == []

    def test_non_positive_window_rejected(self, engine, detector):
        with pytest.raises(ValueError):
            _candidates(detector, window=0)


# --- determinism (spec 6.6) ---------------------------------------------


class TestDeterminism:
    def _seed_mixed_store(self, engine):
        obs = _mk(engine, "observation", "Saw the default rate double",
                  recorded_at=DAYS_60)
        dec = _mk(engine, "decision", "Cap exposure at 20%",
                  recorded_at=DAYS_60)
        _chain(engine, obs, dec)
        _mk(engine, "question", "Which cap fits?")
        j1 = _mk(engine, "judgment", "20% is enough", recorded_at=DAYS_60)
        j2 = _mk(engine, "judgment", "20% is not enough",
                 recorded_at=DAYS_60)
        engine.relations.create_relation(
            relation_type="contradicts", from_event_id=j1.event_id,
            to_event_id=j2.event_id, confirmation_status="unconfirmed",
        )

    def test_same_state_same_now_same_result(self, engine, detector):
        self._seed_mixed_store(engine)
        first = _candidates(detector)
        second = _candidates(detector)
        assert [c.trigger_signature for c in first] == [
            c.trigger_signature for c in second
        ]
        assert first == second

    def test_result_sorted_by_rule_then_signature(self, engine, detector):
        self._seed_mixed_store(engine)
        sigs = [(c.rule_id, c.trigger_signature)
                for c in _candidates(detector)]
        assert sigs == sorted(sigs)

    def test_mixed_store_fires_all_four_rules(self, engine, detector):
        self._seed_mixed_store(engine)
        found = _candidates(detector)
        assert {c.rule_id for c in found} == {
            "GAP-001", "GAP-002", "GAP-003", "GAP-004",
        }
        # every candidate carries provenance + evidence + question
        for candidate in found:
            assert isinstance(candidate, GapCandidate)
            assert candidate.rule_version == "1.0"
            assert candidate.evidence
            assert candidate.confirmation_question

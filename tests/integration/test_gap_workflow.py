"""End-to-end gap workflow: the review scenario for concern #4.

    The system detects an Unresolved Question. The Agent asks the user
    the confirmation question. The user thinks and produces a new
    judgment. That answer is stored as a NEW Cognitive Event. Then the
    user (or Agent) EXPLICITLY decides to relate it, update the path
    and re-run detection. The Gap Detector is a mechanism in the
    continuous evolution of the memory - not merely a checker.

This test walks the full loop with all four MVP gap types in one
small, coherent scenario, and holds every boundary the review set:

1. gaps carry rule provenance and evidence (concern #1);
2. gap actions NEVER modify the events / relations / paths they point
   at (concern #3) - the memory only changes through explicit user or
   Agent decisions;
3. re-running detection after those decisions produces the exact
   created / still_present / auto_resolved partition (concern #5);
4. a gap resolved by judgment (not by memory change) is not reopened
   even though its trigger keeps firing.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from cme import CognitiveMemoryEngine
from cme.core.models.gap import GapStatus

NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone.utc)
AGED = NOW - timedelta(days=60)


@pytest.fixture
def scenario(engine):
    """A risk officer's memory with three structural gaps and one more
    question that will be worked without any memory change.

    Returns the engine plus the seeded objects.
    """
    obs = engine.events.create_event(
        event_type="observation",
        raw_content="The sector default rate doubled this quarter",
        occurred_at=AGED,
    )
    dec = engine.events.create_event(
        event_type="decision",
        raw_content="Cap single-sector exposure at 20%",
        occurred_at=AGED,
    )
    question = engine.events.create_event(
        event_type="question",
        raw_content="Which cap actually fits our book?",
    )
    judgment = engine.events.create_event(
        event_type="judgment",
        raw_content="A 20% cap is sufficient for the retail book",
        occurred_at=AGED,
        recorded_at=AGED,
    )
    side_question = engine.events.create_event(
        event_type="question",
        raw_content="Should the cap differ for retail vs corporate?",
    )
    path = engine.paths.create_path_from_events(
        name="exposure-policy",
        event_ids=[obs.event_id, dec.event_id],
        annotations=["what changed", "the policy call"],
    )
    return {
        "engine": engine,
        "obs": obs,
        "dec": dec,
        "question": question,
        "judgment": judgment,
        "side_question": side_question,
        "path": path,
    }


def _by_type(gaps, gap_type):
    return next(g for g in gaps if g.gap_type.value == gap_type)


# --- phase 1: detection with provenance and evidence ---------------------


class TestDetectionFindsTheStructuralGaps:
    def test_recheck_reports_every_gap_with_rule_provenance(self, scenario):
        report = scenario["engine"].gaps.recheck(
            assumption_window_days=30, now=NOW
        )
        # GAP-001 decision without support, GAP-002 main question,
        # GAP-002 side question, GAP-004 aged unverified judgment
        assert sorted(g.gap_type.value for g in report.created) == [
            "missing_link",
            "unresolved_question",
            "unresolved_question",
            "unverified_assumption",
        ]
        assert report.total_open == 4
        for gap in report.created:
            assert gap.rule_id in {"GAP-001", "GAP-002", "GAP-004"}
            assert gap.rule_version == "1.0"
            assert gap.evidence, "evidence is mandatory (review concern #1)"
            assert gap.confirmation_question
            assert gap.status in (GapStatus.DETECTED, GapStatus.SUGGESTED)
        # the rule set provenance is stamped into the report
        assert {
            (entry["rule_id"], entry["rule_version"])
            for entry in report.rule_set
        } == {("GAP-001", "1.0"), ("GAP-002", "1.0"),
              ("GAP-003", "1.0"), ("GAP-004", "1.0")}

    def test_gap_evidence_names_sources_and_absence(self, scenario):
        engine = scenario["engine"]
        report = engine.gaps.recheck(assumption_window_days=30, now=NOW)
        missing = _by_type(report.created, "missing_link")
        assert missing.source_event_ids == [scenario["dec"].event_id]
        assert missing.source_path_id == scenario["path"].path_id
        assert missing.source_path_version == 1
        joined = "\n".join(missing.evidence)
        assert scenario["dec"].event_id in joined
        assert "no logical_support" in joined
        assert "no confirmed supports/refines relation" in joined


# --- phase 2: the user works the gaps (explicit decisions only) ----------


class TestWorkingGapsProducesNewCognition:
    def test_gap_actions_never_modify_the_memory_they_point_at(self, scenario):
        engine = scenario["engine"]
        report = engine.gaps.recheck(assumption_window_days=30, now=NOW)
        question_gap = [
            g for g in report.created
            if g.gap_type.value == "unresolved_question"
            and g.source_event_ids == [scenario["question"].event_id]
        ][0]

        # a full round of lifecycle actions on the gap ...
        engine.gaps.confirm(question_gap.gap_id, annotation="will ask user")
        engine.gaps.annotate(question_gap.gap_id, "asked on review call")

        # ... changes nothing in the memory it points at
        assert engine.relations.list_relations() == []
        question = engine.events.get_event(scenario["question"].event_id)
        assert question.lifecycle_status.value == "active"
        assert question.validation_status is None
        version = engine.paths.get_current_version(scenario["path"].path_id)
        assert version.version == 1
        return question_gap

    def test_full_loop_detect_ask_answer_relate_recheck(self, scenario):
        engine = scenario["engine"]
        report = engine.gaps.recheck(assumption_window_days=30, now=NOW)
        gaps = report.created
        missing = _by_type(gaps, "missing_link")
        question_gap = [
            g for g in gaps
            if g.gap_type.value == "unresolved_question"
            and g.source_event_ids == [scenario["question"].event_id]
        ][0]
        assumption_gap = _by_type(gaps, "unverified_assumption")
        side_gap = [
            g for g in gaps
            if g.source_event_ids == [scenario["side_question"].event_id]
        ][0]

        # user acknowledges the missing link and defers the assumption
        engine.gaps.confirm(missing.gap_id)
        engine.gaps.defer(assumption_gap.gap_id)

        # ---- the user works each gap; every memory change is an
        # ---- EXPLICIT decision, never a side effect of the gap
        # (a) the agent asks the confirmation question; the user thinks
        #     and produces a NEW cognitive event:
        answer = engine.events.create_event(
            event_type="insight",
            raw_content="Backtest over 8 quarters: 20% holds with 95% CI",
        )
        # ... and only an EXPLICIT relation decision links it:
        engine.relations.create_relation(
            relation_type="responds_to",
            from_event_id=answer.event_id,
            to_event_id=scenario["question"].event_id,
            confirmation_status="confirmed",
        )

        # (b) the user records the reasoning behind the decision and
        #     EXPLICITLY re-organizes the path: the reasoning enters the
        #     version as a SUPPLEMENTARY node (supporting material, not a
        #     narrative step) and a logical_support edge grounds the
        #     decision - two new versions, both explicit decisions
        reason = engine.events.create_event(
            event_type="judgment",
            raw_content="The cap follows from the doubled default rate",
        )
        v2 = engine.paths.add_supplement_events(
            scenario["path"].path_id, event_ids=[reason.event_id],
            annotations=["the reasoning behind the cap"],
        )
        dec_node = v2.node_ids[1]
        reason_node = v2.additional_node_ids[0]
        v3 = engine.paths.add_path_edges(
            scenario["path"].path_id,
            edges=[{
                "from_node_id": reason_node,
                "to_node_id": dec_node,
                "relation_type": "logical_support",
                "annotation": "decision grounded in recorded judgment",
            }],
        )
        assert v3.version == 3

        # (c) feedback arrives for the aged judgment; explicit confirmed
        #     supports relation from a feedback event:
        feedback = engine.events.create_event(
            event_type="feedback",
            raw_content="Q3 numbers confirm the cap worked",
        )
        engine.relations.create_relation(
            relation_type="supports",
            from_event_id=feedback.event_id,
            to_event_id=scenario["judgment"].event_id,
            confirmation_status="confirmed",
        )

        # (d) the side question is worked WITHOUT changing the memory:
        #     the user answers verbally and resolves by judgment, linking
        #     the (new) event produced while working it.
        side_answer = engine.events.create_event(
            event_type="insight",
            raw_content="Same cap covers both for now",
        )
        engine.gaps.resolve(
            side_gap.gap_id,
            resolution_event_ids=[side_answer.event_id],
            note="answered on the call; no relation for now",
        )

        # ---- re-detection: the diff is exactly attributable
        report = engine.gaps.recheck(assumption_window_days=30, now=NOW)
        assert report.created == []
        assert report.still_present == []
        # the three memory-changed gaps auto-resolve...
        assert sorted(
            g.gap_type.value for g in report.auto_resolved
        ) == ["missing_link", "unresolved_question", "unverified_assumption"]
        for auto in report.auto_resolved:
            assert auto.status == GapStatus.RESOLVED
            assert auto.resolved_at is not None
            assert auto.resolution_note.startswith("auto:")
        assert report.total_open == 0

        # ... while the judgment-resolved gap stays resolved even though
        # its trigger STILL fires (no memory change happened for it)
        kept = engine.gaps.get_gap(side_gap.gap_id)
        assert kept.status == GapStatus.RESOLVED
        assert kept.resolution_event_ids == [side_answer.event_id]
        side_question = engine.events.get_event(scenario["side_question"].event_id)
        assert side_question.lifecycle_status.value == "active"

        # the working of gaps left real cognitive material behind:
        # three new events, three explicit relations, a path at v3
        stored = engine.events.search_events(query="", limit=100)
        assert len(stored) == 9
        assert len(engine.relations.list_relations()) == 2
        version = engine.paths.get_current_version(scenario["path"].path_id)
        assert version.version == 3
        assert version.path_edges[0].to_node_id == dec_node

"""Gap lifecycle service: status machine, resolve linkage, recheck
diffing and the database-level integrity of the gaps table.

Review concerns covered here:

- #2 rules/results separation: rule_version is part of the gap key -
  a rule upgrade re-evaluates triggers without touching old records;
- #3 gap status is not fact status: working a gap never modifies the
  events or relations it points at;
- #5 repeatable detection: same store + same rule version => the same
  created / still_present / auto_resolved partition, and dismissed or
  resolved gaps are never resurrected while the rule version is
  unchanged.
"""

from __future__ import annotations

import sqlite3

import pytest

from cme.core.exceptions import (
    CMEValidationError,
    ConstraintViolationError,
    NotFoundError,
    ReferenceIntegrityError,
)
from cme.core.models.gap import GapStatus

T = "2026-12-04T00:00:00Z"


@pytest.fixture
def question_gap(engine):
    """One active unresolved-question gap: the minimal lifecycle probe."""
    engine.events.create_event(
        event_type="question", raw_content="Which cap fits our book?"
    )
    report = engine.gaps.recheck()
    assert len(report.created) == 1
    return report.created[0]


# --- status machine ------------------------------------------------------


class TestStatusMachine:
    def test_detected_through_confirmed_deferred_to_resolved(
        self, engine, question_gap
    ):
        gap = engine.gaps.confirm(question_gap.gap_id)
        assert gap.status == GapStatus.CONFIRMED
        gap = engine.gaps.defer(gap.gap_id)
        assert gap.status == GapStatus.DEFERRED
        gap = engine.gaps.resolve(gap.gap_id)
        assert gap.status == GapStatus.RESOLVED
        assert gap.resolved_at is not None

    def test_suggested_may_go_straight_to_dismissed(self, engine):
        a = engine.events.create_event(
            event_type="judgment", raw_content="the cap is enough"
        )
        b = engine.events.create_event(
            event_type="judgment", raw_content="the cap is not enough"
        )
        rel = engine.relations.create_relation(
            relation_type="contradicts",
            from_event_id=a.event_id,
            to_event_id=b.event_id,
            confirmation_status="unconfirmed",
        )
        report = engine.gaps.recheck()
        gap = next(
            g for g in report.created if g.source_relation_id == rel.relation_id
        )
        assert gap.status == GapStatus.SUGGESTED
        dismissed = engine.gaps.dismiss(gap.gap_id)
        assert dismissed.status == GapStatus.DISMISSED

    def test_dismissed_is_final(self, engine, question_gap):
        gap = engine.gaps.dismiss(question_gap.gap_id)
        for action in (
            lambda: engine.gaps.confirm(gap.gap_id),
            lambda: engine.gaps.defer(gap.gap_id),
            lambda: engine.gaps.resolve(gap.gap_id),
        ):
            with pytest.raises(ConstraintViolationError):
                action()

    def test_resolved_is_final(self, engine, question_gap):
        gap = engine.gaps.resolve(question_gap.gap_id)
        with pytest.raises(ConstraintViolationError):
            engine.gaps.confirm(gap.gap_id)
        with pytest.raises(ConstraintViolationError):
            engine.gaps.defer(gap.gap_id)

    def test_transition_error_does_not_mention_llm_but_the_contract(
        self, engine, question_gap
    ):
        engine.gaps.dismiss(question_gap.gap_id)
        with pytest.raises(ConstraintViolationError, match="final"):
            engine.gaps.confirm(question_gap.gap_id)

    def test_actions_accept_optional_annotation(self, engine, question_gap):
        gap = engine.gaps.confirm(
            question_gap.gap_id, annotation="will ask at next review"
        )
        assert "will ask at next review" in gap.annotation

    def test_annotate_appends_and_rejects_empty(self, engine, question_gap):
        gap = engine.gaps.annotate(question_gap.gap_id, "first note")
        gap = engine.gaps.annotate(gap.gap_id, "second note")
        assert "first note" in gap.annotation
        assert "second note" in gap.annotation
        with pytest.raises(CMEValidationError):
            engine.gaps.annotate(gap.gap_id, "   ")

    def test_unknown_gap_id_raises_not_found(self, engine):
        with pytest.raises(NotFoundError):
            engine.gaps.get_gap("gap_ghost")
        with pytest.raises(NotFoundError):
            engine.gaps.confirm("gap_ghost")


# --- resolve: linking new cognitive events (review concern #4) ----------


class TestResolveLinksResolutionEvents:
    def test_resolve_links_events_for_traceability(self, engine, question_gap):
        answer = engine.events.create_event(
            event_type="insight", raw_content="backtest says 20%"
        )
        gap = engine.gaps.resolve(
            question_gap.gap_id,
            resolution_event_ids=[answer.event_id],
            note="user answered after review",
        )
        assert gap.resolution_event_ids == [answer.event_id]
        assert gap.resolution_note == "user answered after review"

    def test_resolve_deduplicates_event_ids(self, engine, question_gap):
        answer = engine.events.create_event(
            event_type="insight", raw_content="backtest says 20%"
        )
        gap = engine.gaps.resolve(
            question_gap.gap_id,
            resolution_event_ids=[answer.event_id, answer.event_id],
        )
        assert gap.resolution_event_ids == [answer.event_id]

    def test_resolve_rejects_missing_events(self, engine, question_gap):
        with pytest.raises(ReferenceIntegrityError, match="evt_ghost"):
            engine.gaps.resolve(
                question_gap.gap_id, resolution_event_ids=["evt_ghost"]
            )

    def test_resolving_does_not_touch_the_source_event(self, engine,
                                                       question_gap):
        """Gap status != fact status (review concern #3): resolving the
        gap must not answer the question, supersede it, or link it."""
        question_id = question_gap.source_event_ids[0]
        answer = engine.events.create_event(
            event_type="insight", raw_content="backtest says 20%"
        )
        engine.gaps.resolve(
            question_gap.gap_id, resolution_event_ids=[answer.event_id]
        )
        question = engine.events.get_event(question_id)
        assert question.lifecycle_status.value == "active"
        relations = engine.relations.list_relations_for_event(question_id)
        assert relations == []


# --- recheck: repeatable detection and diffing (review concern #5) -------


class TestRecheckDiffing:
    def _question(self, engine, content="Which cap fits our book?"):
        return engine.events.create_event(
            event_type="question", raw_content=content
        )

    def test_second_identical_run_is_a_noop(self, engine):
        self._question(engine)
        first = engine.gaps.recheck()
        assert len(first.created) == 1
        second = engine.gaps.recheck()
        assert second.created == []
        assert len(second.still_present) == 1
        assert second.auto_resolved == []
        assert second.total_open == 1
        # still_present is the very same record, unchanged
        assert (
            second.still_present[0].gap_id == first.created[0].gap_id
        )

    def test_new_trigger_appears_as_created(self, engine):
        self._question(engine, "first question")
        engine.gaps.recheck()
        self._question(engine, "second question")
        report = engine.gaps.recheck()
        assert len(report.created) == 1
        assert "second question" not in report.created[0].evidence[0]
        assert report.total_open == 2

    def test_cleared_trigger_auto_resolves_active_gap(self, engine):
        question = self._question(engine)
        engine.gaps.recheck()
        # the user works the gap: an answer event + an explicit confirmed
        # responds_to relation (their own decision, never the gap's)
        answer = engine.events.create_event(
            event_type="insight", raw_content="backtest says 20%"
        )
        engine.relations.create_relation(
            relation_type="responds_to",
            from_event_id=answer.event_id,
            to_event_id=question.event_id,
            confirmation_status="confirmed",
        )
        report = engine.gaps.recheck()
        assert report.created == []
        assert report.still_present == []
        assert len(report.auto_resolved) == 1
        auto = report.auto_resolved[0]
        assert auto.status == GapStatus.RESOLVED
        assert auto.resolved_at is not None
        assert auto.resolution_note is not None
        assert auto.resolution_note.startswith("auto:")
        assert report.total_open == 0

    def test_dismissed_gap_not_resurrected_while_trigger_still_fires(
        self, engine
    ):
        self._question(engine)
        report = engine.gaps.recheck()
        gap_id = report.created[0].gap_id
        engine.gaps.dismiss(gap_id, annotation="not worth pursuing")
        # trigger unchanged - the human decision wins over the rule
        report = engine.gaps.recheck()
        assert report.created == []
        assert report.still_present == []
        assert report.auto_resolved == []
        assert engine.gaps.get_gap(gap_id).status == GapStatus.DISMISSED

    def test_dismissed_gap_stays_dismissed_even_after_trigger_clears(
        self, engine
    ):
        question = self._question(engine)
        report = engine.gaps.recheck()
        gap_id = report.created[0].gap_id
        engine.gaps.dismiss(gap_id)
        answer = engine.events.create_event(
            event_type="insight", raw_content="answered anyway"
        )
        engine.relations.create_relation(
            relation_type="responds_to",
            from_event_id=answer.event_id,
            to_event_id=question.event_id,
            confirmation_status="confirmed",
        )
        report = engine.gaps.recheck()
        assert report.auto_resolved == []
        assert engine.gaps.get_gap(gap_id).status == GapStatus.DISMISSED

    def test_resolved_by_user_stays_resolved_when_trigger_still_fires(
        self, engine
    ):
        """Working a gap without changing the memory: the user judged
        the finding handled - recheck must not reopen it."""
        self._question(engine)
        report = engine.gaps.recheck()
        gap_id = report.created[0].gap_id
        engine.gaps.resolve(gap_id, note="answered verbally, not stored")
        report = engine.gaps.recheck()
        assert report.created == []
        assert report.still_present == []
        assert report.auto_resolved == []
        assert engine.gaps.get_gap(gap_id).status == GapStatus.RESOLVED

    def test_deferred_gap_survives_recheck_as_open(self, engine):
        self._question(engine)
        report = engine.gaps.recheck()
        gap_id = report.created[0].gap_id
        engine.gaps.defer(gap_id)
        report = engine.gaps.recheck()
        assert len(report.still_present) == 1
        assert report.still_present[0].status == GapStatus.DEFERRED
        assert report.total_open == 1


# --- rule version separation (review concern #2) ------------------------


class TestRuleVersionSeparation:
    def test_rule_upgrade_creates_new_key_and_keeps_old_records(
        self, engine
    ):
        engine.events.create_event(
            event_type="question", raw_content="Which cap fits our book?"
        )
        report = engine.gaps.recheck()
        assert len(report.created) == 1
        v1_gap = report.created[0]

        # simulate a rule upgrade: same rule, same trigger, new version
        upgraded = dict(v1_gap.model_dump(mode="json"))
        upgraded.update(
            {
                "gap_id": "gap_upgraded_probe",
                "rule_version": "1.1",
                "status": "detected",
                "resolution_event_ids": [],
                "resolution_note": None,
                "annotation": None,
                "resolved_at": None,
            }
        )
        from cme.core.models.gap import CognitiveGap
        from cme.core.services.common import build_model

        engine.gaps._gaps.insert(build_model(CognitiveGap, upgraded))

        # v1.1 record is untouched by a v1.0 recheck; the v1.0 gap is
        # the same record (still_present), not a duplicate
        report = engine.gaps.recheck()
        assert report.created == []
        assert len(report.still_present) == 1
        assert report.still_present[0].gap_id == v1_gap.gap_id
        old = engine.gaps._gaps.get("gap_upgraded_probe")
        assert old is not None and old.rule_version == "1.1"
        assert old.status == GapStatus.DETECTED


# --- list / query --------------------------------------------------------


class TestListing:
    def test_list_gaps_by_status_and_type(self, engine):
        engine.events.create_event(
            event_type="question", raw_content="Which cap fits?"
        )
        a = engine.events.create_event(
            event_type="judgment", raw_content="enough"
        )
        b = engine.events.create_event(
            event_type="judgment", raw_content="not enough"
        )
        engine.relations.create_relation(
            relation_type="contradicts",
            from_event_id=a.event_id,
            to_event_id=b.event_id,
            confirmation_status="confirmed",
        )
        engine.gaps.recheck()
        open_gaps = engine.gaps.list_gaps()
        assert len(open_gaps) == 2
        by_type = engine.gaps.list_gaps(gap_type="unresolved_question")
        assert len(by_type) == 1
        engine.gaps.dismiss(by_type[0].gap_id)
        dismissed = engine.gaps.list_gaps(status="dismissed")
        assert [g.gap_id for g in dismissed] == [by_type[0].gap_id]
        assert all(g.status == GapStatus.DISMISSED for g in dismissed)


# --- database-level integrity --------------------------------------------


class TestGapTableIntegrity:
    """The UNIQUE index is the backstop for the dedupe contract: one
    gap per trigger per rule version, EVER - so re-detection can never
    resurrect a dismissed or resolved human decision."""

    def _row(self, **overrides):
        base = {
            "gap_id": "gap_probe",
            "gap_type": "unresolved_question",
            "rule_id": "GAP-002",
            "rule_version": "1.0",
            "trigger_signature": "unresolved_question|evt_x|no_confirmed_response",
            "status": "detected",
            "source_event_ids": "[]",
            "source_path_id": None,
            "source_path_version": None,
            "source_relation_id": None,
            "missing_item": "answer",
            "evidence": "[]",
            "confirmation_question": None,
            "annotation": None,
            "resolution_event_ids": "[]",
            "resolution_note": None,
            "detected_at": T,
            "resolved_at": None,
            "created_at": T,
            "updated_at": T,
        }
        base.update(overrides)
        return tuple(base.values())

    _COLUMNS = (
        "gap_id, gap_type, rule_id, rule_version, trigger_signature, status, "
        "source_event_ids, source_path_id, source_path_version, "
        "source_relation_id, missing_item, evidence, confirmation_question, "
        "annotation, resolution_event_ids, resolution_note, detected_at, "
        "resolved_at, created_at, updated_at"
    )

    def _insert(self, engine, **overrides):
        engine.database.execute(
            f"INSERT INTO gaps ({self._COLUMNS}) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            self._row(**overrides),
        )

    def test_unique_trigger_per_rule_version(self, engine):
        self._insert(engine)
        # same (rule, version, signature) - new id
        with pytest.raises(sqlite3.IntegrityError):
            self._insert(engine, gap_id="gap_probe2")
        # same trigger, different rule version -> allowed
        self._insert(
            engine, gap_id="gap_probe3", rule_version="1.1"
        )
        # same trigger, different rule -> allowed
        self._insert(
            engine,
            gap_id="gap_probe4",
            rule_id="GAP-004",
            gap_type="unverified_assumption",
        )

    def test_status_check_constraint(self, engine):
        with pytest.raises(sqlite3.IntegrityError):
            self._insert(engine, status="maybe")

    def test_resolved_requires_resolved_at(self, engine):
        with pytest.raises(sqlite3.IntegrityError):
            self._insert(engine, status="resolved", resolved_at=None)

    def test_gap_type_check_constraint(self, engine):
        with pytest.raises(sqlite3.IntegrityError):
            self._insert(engine, gap_type="vague_bad_feeling")

    def test_source_path_fk(self, engine):
        with pytest.raises(sqlite3.IntegrityError):
            self._insert(
                engine,
                gap_type="missing_link",
                rule_id="GAP-001",
                trigger_signature="missing_link|pth_ghost|nd_x|no_support",
                source_path_id="pth_ghost",
            )

    def test_gap_id_pk(self, engine):
        self._insert(engine)
        with pytest.raises(sqlite3.IntegrityError):
            self._insert(
                engine,
                gap_type="missing_link",
                rule_id="GAP-001",
                trigger_signature="other_signature",
            )

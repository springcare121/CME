"""Integration tests for SMAS multidimensional queries (spec 4.4 / 4.5).

Covers the P2 acceptance criterion "multidimensional set queries are
correct" plus phase-2 filtering (time window, lifecycle, structured
context) and result traceability.
"""

from datetime import datetime, timezone

import pydantic
import pytest

from cme import CognitiveMemoryEngine, SmasQuery


@pytest.fixture
def space(engine):
    """A small multidimensional space:

    anchors: two topics (ta, tb), one domain (fin), one role (risk),
    one scenario (compl)

    events:
      a  judgment  [ta, fin, risk, compl]           occurred 2026-11-01
      b  judgment  [tb, fin, risk, compl]           occurred 2026-11-05
      n1 observation [fin]                         occurred 2026-11-10
      n2 observation [ta]                          occurred 2026-11-15
      n3 question  [tb]                            occurred 2026-12-01 (superseded by n4)
      n4 question  [tb, fin]                       occurred 2026-12-02
    """
    mk = engine.anchors.create_anchor
    ta = mk(anchor_type="topic", name="risk-assessment")
    tb = mk(anchor_type="topic", name="database-design")
    fin = mk(anchor_type="domain", name="finance")
    risk = mk(anchor_type="role", name="risk-officer")
    compl = mk(anchor_type="scenario", name="compliance-review")

    ce = engine.events.create_event

    a = ce(
        event_type="judgment",
        raw_content="A: model risk concentrated in credit spreads",
        anchor_ids=[ta.anchor_id, fin.anchor_id, risk.anchor_id, compl.anchor_id],
        occurred_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
        context={"project_id": "proj-alpha"},
    )
    b = ce(
        event_type="judgment",
        raw_content="B: exposure table needs partition pruning",
        anchor_ids=[tb.anchor_id, fin.anchor_id, risk.anchor_id, compl.anchor_id],
        occurred_at=datetime(2026, 11, 5, tzinfo=timezone.utc),
        context={"project_id": "proj-beta"},
    )
    n1 = ce(
        event_type="observation",
        raw_content="N1: quarterly earnings call notes",
        anchor_ids=[fin.anchor_id],
        occurred_at=datetime(2026, 11, 10, tzinfo=timezone.utc),
    )
    n2 = ce(
        event_type="observation",
        raw_content="N2: old risk memo",
        anchor_ids=[ta.anchor_id],
        occurred_at=datetime(2026, 11, 15, tzinfo=timezone.utc),
    )
    n3 = ce(
        event_type="question",
        raw_content="N3: is the schema stable?",
        anchor_ids=[tb.anchor_id],
        occurred_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
    )
    n4 = ce(
        event_type="question",
        raw_content="N4 (revised): is the schema stable after audit?",
        anchor_ids=[tb.anchor_id, fin.anchor_id],
        occurred_at=datetime(2026, 12, 2, tzinfo=timezone.utc),
        supersedes_event_ids=[n3.event_id],
    )
    return {
        "engine": engine,
        "anchors": {"ta": ta, "tb": tb, "fin": fin, "risk": risk, "compl": compl},
        "events": {"a": a, "b": b, "n1": n1, "n2": n2, "n3": n3, "n4": n4},
    }


def _ids(result):
    return [hit.event.event_id for hit in result.hits]


def _set(result):
    return set(_ids(result))


def test_and_intersection(space):
    engine = space["engine"]
    ta, fin = space["anchors"]["ta"], space["anchors"]["fin"]
    res = engine.smas.query(
        SmasQuery(include=[("anchor:topic", ta.anchor_id), ("anchor:domain", fin.anchor_id)])
    )
    # only a carries BOTH ta and fin (b has tb+fin, n2 has only ta, n1 only fin)
    assert _set(res) == {space["events"]["a"].event_id}


def test_or_union(space):
    engine = space["engine"]
    ta, tb = space["anchors"]["ta"], space["anchors"]["tb"]
    res = engine.smas.query(
        SmasQuery(any_of=[("anchor:topic", ta.anchor_id), ("anchor:topic", tb.anchor_id)])
    )
    expected = {
        space["events"]["a"].event_id,
        space["events"]["b"].event_id,
        space["events"]["n2"].event_id,
        space["events"]["n4"].event_id,  # n3 is superseded
    }
    assert _set(res) == expected


def test_not_exclusion(space):
    engine = space["engine"]
    fin, ta = space["anchors"]["fin"], space["anchors"]["ta"]
    res = engine.smas.query(
        SmasQuery(
            any_of=[("anchor:domain", fin.anchor_id), ("anchor:topic", ta.anchor_id)],
            exclude=[("event_type", "judgment")],
        )
    )
    # domain/topic events minus judgments -> n1 (fin), n2 (ta), n4 (tb+fin question)
    assert _set(res) == {
        space["events"]["n1"].event_id,
        space["events"]["n2"].event_id,
        space["events"]["n4"].event_id,
    }


def test_include_any_of_intersection(space):
    engine = space["engine"]
    fin, risk = space["anchors"]["fin"], space["anchors"]["risk"]
    # must be in domain:fin AND (role:risk OR event_type:question)
    res = engine.smas.query(
        SmasQuery(
            include=[("anchor:domain", fin.anchor_id)],
            any_of=[("anchor:role", risk.anchor_id), ("event_type", "question")],
        )
    )
    assert _set(res) == {
        space["events"]["a"].event_id,
        space["events"]["b"].event_id,
        space["events"]["n4"].event_id,
    }


def test_hit_dimensions_and_count(space):
    engine = space["engine"]
    ta, fin, risk, compl = (
        space["anchors"]["ta"],
        space["anchors"]["fin"],
        space["anchors"]["risk"],
        space["anchors"]["compl"],
    )
    query = SmasQuery(
        include=[
            ("anchor:topic", ta.anchor_id),
            ("anchor:domain", fin.anchor_id),
            ("anchor:role", risk.anchor_id),
        ],
        any_of=[
            ("anchor:scenario", compl.anchor_id),
            ("event_type", "observation"),
        ],
    )
    res = engine.smas.query(query)
    # only event a matches all three includes
    assert _set(res) == {space["events"]["a"].event_id}
    hit = res.hits[0]
    assert ("anchor:topic", ta.anchor_id) in hit.hit_dimensions
    assert ("anchor:scenario", compl.anchor_id) in hit.hit_dimensions  # any_of counts
    assert hit.hit_count == len(hit.hit_dimensions) == 4


def test_min_hits_filters_by_dimension_overlap(space):
    engine = space["engine"]
    fin = space["anchors"]["fin"]
    res = engine.smas.query(
        SmasQuery(
            any_of=[("anchor:domain", fin.anchor_id), ("event_type", "judgment")],
            min_hits=3,
        )
    )
    # b: fin+judgment+scenario? -> any_of keys are fin|judgment only, so hits
    # count fin+judgment=2 at most; min_hits=3 -> empty
    assert res.hits == []


def test_min_hits_positive_case(space):
    engine = space["engine"]
    fin = space["anchors"]["fin"]
    res = engine.smas.query(
        SmasQuery(
            any_of=[("anchor:domain", fin.anchor_id), ("event_type", "judgment")],
            min_hits=2,
        )
    )
    assert _set(res) == {
        space["events"]["a"].event_id,
        space["events"]["b"].event_id,
    }


def test_time_window_filtering(space):
    engine = space["engine"]
    fin = space["anchors"]["fin"]
    res = engine.smas.query(
        SmasQuery(
            include=[("anchor:domain", fin.anchor_id)],
            occurred_after=datetime(2026, 11, 2, tzinfo=timezone.utc),
            occurred_before=datetime(2026, 12, 1, tzinfo=timezone.utc),
        )
    )
    # fin events: a (11-01, out), b (11-05, in), n1 (11-10, in), n4 (12-02, out)
    assert _set(res) == {space["events"]["b"].event_id, space["events"]["n1"].event_id}


def test_no_time_dimension_in_index(space):
    """P2 acceptance: time conditions never become high-cardinality hash keys."""
    engine = space["engine"]
    stats = engine.smas.stats()
    assert all("time" not in dim and "occurred" not in dim for dim in stats["dimensions"])
    # every posting key is a semantic dimension:... / event_type / source_type
    for dim, _value in [key for key, _ in engine.smas._index.iter_postings()]:
        assert dim.startswith("anchor:") or dim in ("event_type", "source_type") or dim.startswith("context:")


def test_lifecycle_default_hides_superseded(space):
    engine = space["engine"]
    tb = space["anchors"]["tb"]
    res = engine.smas.query(SmasQuery(include=[("anchor:topic", tb.anchor_id)]))
    ids = _set(res)
    assert space["events"]["n3"].event_id not in ids  # superseded
    assert space["events"]["n4"].event_id in ids


def test_lifecycle_filter_can_be_disabled(space):
    engine = space["engine"]
    tb = space["anchors"]["tb"]
    res = engine.smas.query(
        SmasQuery(include=[("anchor:topic", tb.anchor_id)], lifecycle_status=None)
    )
    assert space["events"]["n3"].event_id in _set(res)


def test_context_filters_in_phase2(space):
    engine = space["engine"]
    res = engine.smas.query(SmasQuery(context_filters={"project_id": "proj-beta"}))
    assert _set(res) == {space["events"]["b"].event_id}


def test_context_dimension_queries_directly(space):
    engine = space["engine"]
    res = engine.smas.query(
        SmasQuery(include=[("context:project_id", "proj-alpha")])
    )
    assert _set(res) == {space["events"]["a"].event_id}


def test_limit_and_truncation(space):
    engine = space["engine"]
    fin = space["anchors"]["fin"]
    full = engine.smas.query(SmasQuery(include=[("anchor:domain", fin.anchor_id)]))
    assert full.candidates_total >= 3
    assert full.truncated is False

    head = engine.smas.query(
        SmasQuery(include=[("anchor:domain", fin.anchor_id)], limit=2)
    )
    assert head.returned == 2
    assert head.truncated is True
    assert head.candidates_total == full.candidates_total
    assert _ids(head) == _ids(full)[:2]  # same ranking


def test_results_are_traceable_to_events(space):
    engine = space["engine"]
    res = engine.smas.query(SmasQuery(any_of=[("event_type", "judgment")]))
    for hit in res.hits:
        fetched = engine.events.get_event(hit.event.event_id)
        assert fetched.event_id == hit.event.event_id
        assert fetched.raw_content == hit.event.raw_content
        assert fetched.anchor_ids == hit.event.anchor_ids


def test_unknown_include_dimension_yields_empty(space):
    engine = space["engine"]
    res = engine.smas.query(
        SmasQuery(include=[("anchor:topic", "anc_does_not_exist")])
    )
    assert res.hits == []
    assert res.candidates_total == 0


def test_unconstrained_query_covers_all(space):
    engine = space["engine"]
    stats = engine.smas.stats()
    res = engine.smas.query(SmasQuery(lifecycle_status=None))
    assert res.candidates_total == stats["indexed_events"]


def test_query_rejects_malformed_dimension_key(space):
    engine = space["engine"]
    with pytest.raises(pydantic.ValidationError):
        SmasQuery(include=[("only-one-part",)])


def test_query_rejects_unknown_field():
    with pytest.raises(pydantic.ValidationError):
        SmasQuery(bogus="x")

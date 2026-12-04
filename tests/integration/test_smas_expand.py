"""Integration tests: SMAS candidate expansion and cross-dimensional
association discovery (spec 4.4 / 4.7).

This is the core value test of P2: two events that share NO topic anchor
can still be discovered through overlapping domain / role / scenario /
event-type dimensions - something a single-dimension topic lookup cannot
find. And the discovery NEVER auto-writes a confirmed relation.
"""

from datetime import datetime, timezone

import pytest

from cme import SmasQuery
from cme.core.exceptions import NotFoundError


@pytest.fixture
def discovery(engine):
    """Space from the acceptance example:

    a  judgment   [risk-topic, finance-domain, risk-role, compl-scenario]
    b  judgment   [dbdesign-topic, finance-domain, risk-role, compl-scenario]
    n1 observation [finance-domain]                        (1 shared dim w/ a)
    n2 observation [risk-topic]                           (1 shared dim w/ a)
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
        raw_content="A: model risk is concentrated in credit spreads",
        anchor_ids=[ta.anchor_id, fin.anchor_id, risk.anchor_id, compl.anchor_id],
        occurred_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
    )
    b = ce(
        event_type="judgment",
        raw_content="B: the exposure table needs partition pruning",
        anchor_ids=[tb.anchor_id, fin.anchor_id, risk.anchor_id, compl.anchor_id],
        occurred_at=datetime(2026, 11, 5, tzinfo=timezone.utc),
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
    return {
        "engine": engine,
        "anchors": {"ta": ta, "tb": tb, "fin": fin, "risk": risk, "compl": compl},
        "events": {"a": a, "b": b, "n1": n1, "n2": n2},
    }


def _relation_count(engine):
    row = engine.database.query_one("SELECT COUNT(*) FROM event_relations")
    return row[0]


def test_single_topic_lookup_cannot_find_b(discovery):
    engine = discovery["engine"]
    ta = discovery["anchors"]["ta"]
    hits = engine.smas.query(SmasQuery(include=[("anchor:topic", ta.anchor_id)]))
    ids = {hit.event.event_id for hit in hits.hits}
    assert discovery["events"]["b"].event_id not in ids  # invisible to topic lookup
    assert discovery["events"]["n2"].event_id in ids


def test_expand_finds_cross_dimensional_association(discovery):
    """The P2 core value claim: b shares NO topic with a, yet expand(a)
    ranks b first because of domain + role + scenario + event_type
    (+source_type) overlap."""
    engine = discovery["engine"]
    exp = engine.smas.expand(discovery["events"]["a"].event_id)
    ids = [hit.event.event_id for hit in exp.hits]
    assert ids[0] == discovery["events"]["b"].event_id
    top = exp.hits[0]
    dims = {(d, v) for d, v in top.hit_dimensions}
    assert ("anchor:domain", discovery["anchors"]["fin"].anchor_id) in dims
    assert ("anchor:role", discovery["anchors"]["risk"].anchor_id) in dims
    assert ("anchor:scenario", discovery["anchors"]["compl"].anchor_id) in dims
    assert top.hit_count == 5  # domain+role+scenario+event_type+source_type

    # single-overlap noise ranks strictly below b
    others = [hit.hit_count for hit in exp.hits[1:]]
    assert all(o < top.hit_count for o in others)


def test_expand_ranks_multi_dimension_overlap_above_topic_overlap(discovery):
    """b (4 semantic overlaps, 0 topic overlap) outranks n2 (1 topic
    overlap) - dimensional overlap, not tag equality, drives ranking."""
    engine = discovery["engine"]
    exp = engine.smas.expand(discovery["events"]["a"].event_id)
    ids = [hit.event.event_id for hit in exp.hits]
    assert ids.index(discovery["events"]["b"].event_id) < ids.index(
        discovery["events"]["n2"].event_id
    )


def test_expand_excludes_seed(discovery):
    engine = discovery["engine"]
    exp = engine.smas.expand(discovery["events"]["a"].event_id)
    assert discovery["events"]["a"].event_id not in [h.event.event_id for h in exp.hits]


def test_expand_never_creates_relations(discovery):
    """P2 acceptance: candidates never auto-become confirmed relations
    (spec 4.7). SMAS is a discovery mechanism, confirmation is a
    separate explicit step."""
    engine = discovery["engine"]
    before = _relation_count(engine)
    engine.smas.expand(discovery["events"]["a"].event_id)
    engine.smas.query(SmasQuery(any_of=[("event_type", "judgment")]))
    after = _relation_count(engine)
    assert before == after == 0


def test_expansion_reports_seed_dimensions(discovery):
    engine = discovery["engine"]
    exp = engine.smas.expand(discovery["events"]["a"].event_id)
    assert exp.seed_event_id == discovery["events"]["a"].event_id
    seed_dims = {(d, v) for d, v in exp.seed_dimensions}
    assert ("anchor:topic", discovery["anchors"]["ta"].anchor_id) in seed_dims
    assert ("event_type", "judgment") in seed_dims


def test_expand_limit_and_truncation(discovery):
    engine = discovery["engine"]
    exp = engine.smas.expand(discovery["events"]["a"].event_id, limit=1)
    assert exp.returned == 1
    assert exp.truncated is True
    assert exp.candidates_total == 3  # b + n1 + n2


def test_expand_respects_time_window(discovery):
    engine = discovery["engine"]
    exp = engine.smas.expand(
        discovery["events"]["a"].event_id,
        occurred_before=datetime(2026, 11, 7, tzinfo=timezone.utc),
    )
    ids = [hit.event.event_id for hit in exp.hits]
    assert ids == [discovery["events"]["b"].event_id]  # only b falls in window


def test_expand_respects_context_filter(discovery):
    engine = discovery["engine"]
    engine.events.update_event(
        discovery["events"]["b"].event_id, context={"project_id": "proj-beta"}
    )
    exp = engine.smas.expand(
        discovery["events"]["a"].event_id,
        context_filters={"project_id": "proj-beta"},
    )
    ids = [hit.event.event_id for hit in exp.hits]
    assert ids == [discovery["events"]["b"].event_id]


def test_expand_unknown_seed_raises(discovery):
    engine = discovery["engine"]
    with pytest.raises(NotFoundError):
        engine.smas.expand("evt_missing")


def test_cross_dimensional_query_finds_b_via_shared_dimensions(discovery):
    """Direct multidimensional addressability: an explicit query for the
    domain+role+scenario combination finds both a and b - no topic
    knowledge involved."""
    engine = discovery["engine"]
    fin, risk, compl = (
        discovery["anchors"]["fin"],
        discovery["anchors"]["risk"],
        discovery["anchors"]["compl"],
    )
    res = engine.smas.query(
        SmasQuery(
            include=[
                ("anchor:domain", fin.anchor_id),
                ("anchor:role", risk.anchor_id),
                ("anchor:scenario", compl.anchor_id),
            ]
        )
    )
    assert {hit.event.event_id for hit in res.hits} == {
        discovery["events"]["a"].event_id,
        discovery["events"]["b"].event_id,
    }
    assert all(hit.hit_count >= 3 for hit in res.hits)

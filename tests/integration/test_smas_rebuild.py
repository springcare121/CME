"""Integration tests: the runtime index is always rebuildable from SQLite (spec 4.6).

P2 acceptance criterion: "the runtime index can be rebuilt from SQLite".
Covers incremental-consistency equivalence, restart behaviour and the
fact that rebuild is repeatable.
"""

import pytest

from cme import CognitiveMemoryEngine, SmasQuery


def _snapshot(engine):
    return engine.smas._index.snapshot()


def test_incremental_index_equals_rebuild(engine):
    a1 = engine.anchors.create_anchor(anchor_type="topic", name="t1")
    a2 = engine.anchors.create_anchor(anchor_type="role", name="r1")
    e1 = engine.events.create_event(
        event_type="insight", raw_content="one", anchor_ids=[a1.anchor_id, a2.anchor_id]
    )
    e2 = engine.events.create_event(
        event_type="observation",
        raw_content="two",
        anchor_ids=[a1.anchor_id],
        context={"project_id": "proj-x"},
    )

    before = _snapshot(engine)
    count = engine.smas.rebuild()
    assert count == 2
    assert before == _snapshot(engine)

    # mutate mutable dimension inputs and re-check equivalence
    engine.events.update_event(e2.event_id, anchor_ids=[a2.anchor_id])
    before = _snapshot(engine)
    engine.smas.rebuild()
    assert before == _snapshot(engine)

    engine.events.update_event(e2.event_id, context={"project_id": "proj-y", "notes": "free text"})
    before = _snapshot(engine)
    engine.smas.rebuild()
    assert before == _snapshot(engine)
    # free text never becomes a dimension even after rebuild
    assert all(
        key != ("context:notes", "free text") for key in _snapshot(engine)
    )


def test_rebuild_is_repeatable(engine):
    a1 = engine.anchors.create_anchor(anchor_type="topic", name="t1")
    engine.events.create_event(
        event_type="insight", raw_content="one", anchor_ids=[a1.anchor_id]
    )
    first = None
    for _ in range(3):
        engine.smas.rebuild()
        snap = _snapshot(engine)
        if first is None:
            first = snap
        assert snap == first


def test_reopen_rebuilds_from_sqlite(tmp_path):
    """A freshly opened engine rebuilds its runtime index from the store."""
    db = tmp_path / "cme.db"
    a1 = None
    with CognitiveMemoryEngine(db) as engine:
        a1 = engine.anchors.create_anchor(anchor_type="topic", name="t1")
        engine.events.create_event(
            event_type="insight",
            raw_content="one",
            anchor_ids=[a1.anchor_id],
            context={"project_id": "proj-x"},
        )
        snapshot_at_close = _snapshot(engine)

    with CognitiveMemoryEngine(db) as engine2:
        assert _snapshot(engine2) == snapshot_at_close
        res = engine2.smas.query(SmasQuery(include=[("anchor:topic", a1.anchor_id)]))
        assert res.returned == 1
        res2 = engine2.smas.query(SmasQuery(include=[("context:project_id", "proj-x")]))
        assert res2.returned == 1


def test_superseded_events_rebuild_consistently(engine):
    a1 = engine.anchors.create_anchor(anchor_type="topic", name="t1")
    e1 = engine.events.create_event(
        event_type="question", raw_content="v1", anchor_ids=[a1.anchor_id]
    )
    e2 = engine.events.create_event(
        event_type="question",
        raw_content="v2",
        anchor_ids=[a1.anchor_id],
        supersedes_event_ids=[e1.event_id],
    )
    before = _snapshot(engine)
    engine.smas.rebuild()
    assert before == _snapshot(engine)

    # superseded events stay indexed (filterable in phase 2), lifecycle flips only
    res = engine.smas.query(SmasQuery(include=[("anchor:topic", a1.anchor_id)]))
    assert {hit.event.event_id for hit in res.hits} == {e2.event_id}
    res_all = engine.smas.query(
        SmasQuery(include=[("anchor:topic", a1.anchor_id)], lifecycle_status=None)
    )
    assert {hit.event.event_id for hit in res_all.hits} == {e1.event_id, e2.event_id}


def test_stats_shape(engine):
    a1 = engine.anchors.create_anchor(anchor_type="topic", name="t1")
    engine.events.create_event(
        event_type="insight", raw_content="one", anchor_ids=[a1.anchor_id]
    )
    stats = engine.smas.stats()
    assert stats["indexed_events"] == 1
    assert "anchor:topic" in stats["dimensions"]
    assert "event_type" in stats["dimensions"]
    assert stats["dimension_values"] >= 3  # topic + event_type + source_type

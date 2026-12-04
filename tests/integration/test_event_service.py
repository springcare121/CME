"""Integration tests: event service (spec 3.2)."""

import pytest

from cme.core.exceptions import (
    CMEValidationError,
    ImmutableError,
    NotFoundError,
    ReferenceIntegrityError,
)
from cme.core.models import (
    ConfirmationStatus,
    LifecycleStatus,
    RelationSource,
    RelationType,
    Stance,
    ValidationStatus,
)


def test_create_and_get_roundtrip_preserves_anchor_order(seeded):
    engine, anchor, (e1, e2, e3) = seeded
    second = engine.anchors.create_anchor(anchor_type="role", name="agent")
    event = engine.events.create_event(
        event_type="observation",
        raw_content="ordered anchors",
        anchor_ids=[second.anchor_id, anchor.anchor_id],
    )
    fetched = engine.events.get_event(event.event_id)
    assert fetched.anchor_ids == [second.anchor_id, anchor.anchor_id]


def test_get_missing_event_raises(engine):
    with pytest.raises(NotFoundError):
        engine.events.get_event("evt_missing")


def test_create_rejects_missing_anchor(engine):
    with pytest.raises(ReferenceIntegrityError):
        engine.events.create_event(
            event_type="observation",
            raw_content="x",
            anchor_ids=["anc_ghost"],
        )


def test_create_rejects_missing_supersede_target(engine):
    with pytest.raises(ReferenceIntegrityError):
        engine.events.create_event(
            event_type="revision",
            raw_content="x",
            supersedes_event_ids=["evt_ghost"],
        )


def test_supersede_updates_lifecycle_and_mirrors_relation(seeded):
    engine, anchor, (e1, e2, e3) = seeded
    assert engine.events.get_event(e1.event_id).lifecycle_status == LifecycleStatus.ACTIVE
    revision = engine.events.create_event(
        event_type="revision",
        raw_content="corrected statement",
        supersedes_event_ids=[e1.event_id],
    )
    superseded = engine.events.get_event(e1.event_id)
    assert superseded.lifecycle_status == LifecycleStatus.SUPERSEDED
    rels = engine.events.get_relations(revision.event_id, direction="outgoing")
    supersedes = [r for r in rels if r.relation_type == RelationType.SUPERSEDES]
    assert len(supersedes) == 1
    assert supersedes[0].to_event_id == e1.event_id
    assert supersedes[0].source == RelationSource.SYSTEM
    assert supersedes[0].confirmation_status == ConfirmationStatus.CONFIRMED
    # the mirrored relation is readable from both events
    incoming = engine.events.get_relations(e1.event_id, direction="incoming")
    assert supersedes[0].relation_id in {r.relation_id for r in incoming}


def test_update_mutable_fields(seeded):
    engine, anchor, (e1, e2, e3) = seeded
    updated = engine.events.update_event(
        e1.event_id,
        normalized_content="cme stores cognitive events",
        context={"project": "CME"},
        stance="positive",
    )
    fetched = engine.events.get_event(e1.event_id)
    assert fetched.normalized_content == "cme stores cognitive events"
    assert fetched.context == {"project": "CME"}
    assert fetched.stance == Stance.POSITIVE
    assert updated.raw_content == fetched.raw_content == e1.raw_content


def test_update_rejects_identity_fields(seeded):
    engine, anchor, (e1, e2, e3) = seeded
    with pytest.raises(ImmutableError):
        engine.events.update_event(e1.event_id, raw_content="changed")
    with pytest.raises(ImmutableError):
        engine.events.update_event(e1.event_id, event_type="insight")
    with pytest.raises(ImmutableError):
        engine.events.update_event(e1.event_id, supersedes_event_ids=[])
    with pytest.raises(CMEValidationError):
        engine.events.update_event(e1.event_id, no_such_field=1)


def test_update_rejects_unknown_anchors(seeded):
    engine, anchor, (e1, e2, e3) = seeded
    with pytest.raises(ReferenceIntegrityError):
        engine.events.update_event(e1.event_id, anchor_ids=["anc_ghost"])


def test_judgment_events_default_to_unverified(engine):
    judgment = engine.events.create_event(
        event_type="judgment", raw_content="X is better than Y"
    )
    assert judgment.validation_status == ValidationStatus.UNVERIFIED


def test_search_by_anchor_type_and_query(seeded):
    engine, anchor, (e1, e2, e3) = seeded
    by_anchor = engine.events.search_events(anchor_id=anchor.anchor_id)
    assert {e.event_id for e in by_anchor} == {e1.event_id, e2.event_id, e3.event_id}
    observations = engine.events.search_events(
        anchor_id=anchor.anchor_id, event_type="observation"
    )
    assert [e.event_id for e in observations] == [e1.event_id]
    by_text = engine.events.search_events(query="organize")
    assert [e.event_id for e in by_text] == [e2.event_id]
    limited = engine.events.search_events(limit=1)
    assert len(limited) == 1

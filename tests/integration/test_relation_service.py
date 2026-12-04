"""Integration tests: relation service (spec 3.2.6, 2.3)."""

import pytest

from cme.core.exceptions import (
    CMEValidationError,
    ConstraintViolationError,
    DuplicateError,
    ImmutableError,
    ReferenceIntegrityError,
)
from cme.core.models import ConfirmationStatus, RelationType


def test_create_get_update_roundtrip(seeded):
    engine, anchor, (e1, e2, e3) = seeded
    relation = engine.relations.create_relation(
        relation_type="supports",
        from_event_id=e2.event_id,
        to_event_id=e1.event_id,
        evidence=[e3.event_id],
        annotation="insight grounded in observation",
    )
    fetched = engine.relations.get_relation(relation.relation_id)
    assert fetched.relation_type == RelationType.SUPPORTS
    assert fetched.evidence == [e3.event_id]

    confirmed = engine.relations.update_relation(
        relation.relation_id, confirmation_status="confirmed"
    )
    assert confirmed.confirmation_status == ConfirmationStatus.CONFIRMED
    assert confirmed.annotation == "insight grounded in observation"


def test_update_rejects_identity_fields(seeded):
    engine, anchor, (e1, e2, e3) = seeded
    relation = engine.relations.create_relation(
        relation_type="responds_to", from_event_id=e2.event_id, to_event_id=e3.event_id
    )
    with pytest.raises(ImmutableError):
        engine.relations.update_relation(relation.relation_id, relation_type="causes")
    with pytest.raises(ImmutableError):
        engine.relations.update_relation(relation.relation_id, to_event_id=e1.event_id)
    with pytest.raises(CMEValidationError):
        engine.relations.update_relation(relation.relation_id, bogus=1)


def test_manual_supersedes_rejected(seeded):
    # supersedes has exactly one write path: the event service (spec 2.3).
    engine, anchor, (e1, e2, e3) = seeded
    with pytest.raises(ConstraintViolationError):
        engine.relations.create_relation(
            relation_type="supersedes",
            from_event_id=e2.event_id,
            to_event_id=e1.event_id,
        )


def test_causes_requires_evidence_or_confirmation(seeded):
    engine, anchor, (e1, e2, e3) = seeded
    with pytest.raises(ConstraintViolationError):
        engine.relations.create_relation(
            relation_type="causes", from_event_id=e1.event_id, to_event_id=e2.event_id
        )
    ok = engine.relations.create_relation(
        relation_type="causes",
        from_event_id=e1.event_id,
        to_event_id=e2.event_id,
        evidence=[e3.event_id],
    )
    assert ok.relation_type == RelationType.CAUSES


def test_duplicate_triple_rejected(seeded):
    engine, anchor, (e1, e2, e3) = seeded
    engine.relations.create_relation(
        relation_type="supports", from_event_id=e1.event_id, to_event_id=e2.event_id
    )
    with pytest.raises(DuplicateError):
        engine.relations.create_relation(
            relation_type="supports", from_event_id=e1.event_id, to_event_id=e2.event_id
        )


def test_missing_endpoint_rejected(seeded):
    engine, anchor, (e1, e2, e3) = seeded
    with pytest.raises(ReferenceIntegrityError):
        engine.relations.create_relation(
            relation_type="supports",
            from_event_id="evt_ghost",
            to_event_id=e2.event_id,
        )


def test_self_loop_rejected(seeded):
    engine, anchor, (e1, e2, e3) = seeded
    with pytest.raises(CMEValidationError):
        engine.relations.create_relation(
            relation_type="supports",
            from_event_id=e1.event_id,
            to_event_id=e1.event_id,
        )


def test_list_for_event_directions(seeded):
    engine, anchor, (e1, e2, e3) = seeded
    engine.relations.create_relation(
        relation_type="supports", from_event_id=e1.event_id, to_event_id=e2.event_id
    )
    outgoing = engine.relations.list_relations_for_event(
        e1.event_id, direction="outgoing"
    )
    assert [r.to_event_id for r in outgoing] == [e2.event_id]
    incoming = engine.relations.list_relations_for_event(
        e2.event_id, direction="incoming"
    )
    assert [r.from_event_id for r in incoming] == [e1.event_id]
    with pytest.raises(ReferenceIntegrityError):
        engine.relations.list_relations_for_event("evt_ghost")

"""Integration tests: anchor service + repository (spec 3.1)."""

import pytest

from cme.core.exceptions import DuplicateError, NotFoundError, ReferenceIntegrityError
from cme.core.models import AnchorStatus, AnchorType


def test_create_and_get_roundtrip(engine):
    anchor = engine.anchors.create_anchor(
        anchor_type="topic",
        name="memory-engineering",
        definition="How agents remember",
        aliases=["CME", "memory engine"],
    )
    fetched = engine.anchors.get_anchor(anchor.anchor_id)
    assert fetched.anchor_id == anchor.anchor_id
    assert fetched.name == "memory-engineering"
    assert fetched.definition == "How agents remember"
    assert fetched.aliases == ["CME", "memory engine"]
    assert fetched.anchor_type == AnchorType.TOPIC


def test_get_missing_anchor_raises(engine):
    with pytest.raises(NotFoundError):
        engine.anchors.get_anchor("anc_missing")


def test_create_rejects_duplicate_name_per_type(engine):
    engine.anchors.create_anchor(anchor_type="topic", name="dup")
    with pytest.raises(DuplicateError):
        engine.anchors.create_anchor(anchor_type="topic", name="dup")
    # same name in a different type is a different semantic identity
    other = engine.anchors.create_anchor(anchor_type="concept", name="dup")
    assert other.anchor_type == AnchorType.CONCEPT


def test_create_rejects_missing_parent(engine):
    with pytest.raises(ReferenceIntegrityError):
        engine.anchors.create_anchor(
            anchor_type="topic", name="child", parent_anchor_ids=["anc_ghost"]
        )


def test_rename_keeps_old_name_in_aliases(engine):
    anchor = engine.anchors.create_anchor(
        anchor_type="concept", name="OldName", aliases=["ON"]
    )
    updated = engine.anchors.update_anchor(anchor.anchor_id, name="NewName")
    assert updated.name == "NewName"
    # traceability: the previous name survives as an alias (spec 3.1.3)
    assert updated.aliases == ["ON", "OldName"]


def test_update_definition_and_status(engine):
    anchor = engine.anchors.create_anchor(anchor_type="method", name="A/B test")
    updated = engine.anchors.update_anchor(
        anchor.anchor_id, definition="Controlled experiment", status="deprecated"
    )
    assert updated.definition == "Controlled experiment"
    assert updated.status == AnchorStatus.DEPRECATED
    # name untouched -> no alias appended
    assert updated.aliases == []


def test_search_filters(engine):
    a1 = engine.anchors.create_anchor(
        anchor_type="method", name="A/B test", aliases=["split test"]
    )
    a2 = engine.anchors.create_anchor(anchor_type="topic", name="testing")
    by_type = engine.anchors.search_anchors(anchor_type="method")
    assert [a.anchor_id for a in by_type] == [a1.anchor_id]
    by_query = engine.anchors.search_anchors(query="split test")
    assert [a.anchor_id for a in by_query] == [a1.anchor_id]
    all_active = engine.anchors.search_anchors()
    assert {a.anchor_id for a in all_active} >= {a1.anchor_id, a2.anchor_id}

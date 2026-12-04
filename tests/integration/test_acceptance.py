"""Formal P1 acceptance suite - one test per acceptance criterion (spec 11.1).

1. 核心对象可独立创建、读取、更新
2. 事件与锚点引用完整
3. 一个事件可被多个路径节点引用
4. Path Node 明确具有 path_id
5. 路径版本可保存主干序列、补充节点和关系边
6. 数据模型具有基本校验能力
"""

import sqlite3

import pytest

from cme.core.exceptions import (
    CMEValidationError,
    ConstraintViolationError,
    ImmutableError,
    InvalidIDError,
    NotFoundError,
    ReferenceIntegrityError,
)
from cme.core.models import AnchorType, PathEdgeRelation


def test_c1_core_objects_support_independent_crud(engine):
    # anchors
    anchor = engine.anchors.create_anchor(anchor_type="topic", name="T")
    anchor = engine.anchors.update_anchor(anchor.anchor_id, definition="d")
    assert engine.anchors.get_anchor(anchor.anchor_id).definition == "d"
    # events
    event = engine.events.create_event(
        event_type="observation", raw_content="r", anchor_ids=[anchor.anchor_id]
    )
    event = engine.events.update_event(event.event_id, stance="neutral")
    assert engine.events.get_event(event.event_id).event_id == event.event_id
    # relations
    other = engine.events.create_event(event_type="insight", raw_content="i")
    relation = engine.relations.create_relation(
        relation_type="supports",
        from_event_id=other.event_id,
        to_event_id=event.event_id,
    )
    relation = engine.relations.update_relation(relation.relation_id, annotation="a")
    assert engine.relations.get_relation(relation.relation_id).annotation == "a"
    # path / nodes / versions
    path = engine.paths.create_path(name="P")
    path = engine.paths.update_path(path.path_id, description="desc")
    node = engine.paths.create_node(path_id=path.path_id, event_id=event.event_id)
    assert engine.paths.get_node(node.node_id).event_id == event.event_id
    version = engine.paths.add_version(path.path_id, node_ids=[node.node_id])
    assert engine.paths.get_version(path.path_id, version.version).version == 1
    # versions are immutable by design: no update API exists at all
    assert not hasattr(engine.paths, "update_version")


def test_c2_references_are_complete_and_enforced(engine):
    anchor = engine.anchors.create_anchor(anchor_type="topic", name="T")
    event = engine.events.create_event(
        event_type="observation", raw_content="r", anchor_ids=[anchor.anchor_id]
    )
    # service-level guards
    with pytest.raises(ReferenceIntegrityError):
        engine.events.create_event(
            event_type="observation", raw_content="x", anchor_ids=["anc_missing"]
        )
    path = engine.paths.create_path(name="P")
    with pytest.raises(ReferenceIntegrityError):
        engine.paths.create_node(path_id=path.path_id, event_id="evt_missing")
    with pytest.raises(ReferenceIntegrityError):
        engine.anchors.create_anchor(
            anchor_type="topic", name="child", parent_anchor_ids=["anc_missing"]
        )
    # database-level safety net: foreign keys enforced even on raw SQL
    with pytest.raises(sqlite3.IntegrityError):
        engine.database.execute(
            "INSERT INTO event_anchors (event_id, anchor_id, position) "
            "VALUES (?, ?, ?)",
            (event.event_id, "anc_missing", 0),
        )


def test_c3_one_event_can_be_referenced_by_many_nodes(engine):
    anchor = engine.anchors.create_anchor(anchor_type="topic", name="T")
    event = engine.events.create_event(
        event_type="observation", raw_content="shared", anchor_ids=[anchor.anchor_id]
    )
    pa = engine.paths.create_path(name="A")
    pb = engine.paths.create_path(name="B")
    created = [
        engine.paths.create_node(path_id=pa.path_id, event_id=event.event_id),
        engine.paths.create_node(path_id=pb.path_id, event_id=event.event_id),
        engine.paths.create_node(
            path_id=pb.path_id, event_id=event.event_id, chain_annotation="again"
        ),
    ]
    referenced = engine.paths.get_nodes_for_event(event.event_id)
    assert {n.node_id for n in referenced} == {n.node_id for n in created}
    assert {n.path_id for n in referenced} == {pa.path_id, pb.path_id}


def test_c4_path_nodes_explicitly_belong_to_a_path(engine):
    anchor = engine.anchors.create_anchor(anchor_type="topic", name="T")
    event = engine.events.create_event(
        event_type="observation", raw_content="r", anchor_ids=[anchor.anchor_id]
    )
    pa = engine.paths.create_path(name="A")
    pb = engine.paths.create_path(name="B")
    node = engine.paths.create_node(path_id=pa.path_id, event_id=event.event_id)
    assert node.path_id == pa.path_id
    # a node of path A can never appear in a snapshot of path B
    with pytest.raises(ConstraintViolationError):
        engine.paths.add_version(pb.path_id, node_ids=[node.node_id])


def test_c5_versions_store_trunk_supplementary_and_edges(engine):
    anchor = engine.anchors.create_anchor(anchor_type="topic", name="T")
    events = [
        engine.events.create_event(
            event_type="observation",
            raw_content=f"e{i}",
            anchor_ids=[anchor.anchor_id],
        )
        for i in range(6)
    ]
    path = engine.paths.create_path(name="P")
    trunk = [
        engine.paths.create_node(
            path_id=path.path_id, event_id=events[i].event_id
        ).node_id
        for i in range(4)
    ]
    extra = [
        engine.paths.create_node(
            path_id=path.path_id,
            event_id=events[4].event_id,
            chain_annotation="branch detail",
        ).node_id,
        engine.paths.create_node(
            path_id=path.path_id,
            event_id=events[5].event_id,
            chain_annotation="counterpoint",
        ).node_id,
    ]
    version = engine.paths.add_version(
        path.path_id,
        node_ids=trunk,
        additional_node_ids=extra,
        path_edges=[
            {
                "from_node_id": trunk[1],
                "to_node_id": extra[0],
                "relation_type": "branches_to",
                "annotation": "dive into detail",
            },
            {
                "from_node_id": extra[0],
                "to_node_id": trunk[2],
                "relation_type": "converges_to",
            },
            {
                "from_node_id": trunk[0],
                "to_node_id": trunk[3],
                "relation_type": "logical_support",
                "confidence": 0.8,
            },
            {
                "from_node_id": trunk[3],
                "to_node_id": extra[1],
                "relation_type": "branches_to",
            },
        ],
        annotation="full structure",
    )
    read_back = engine.paths.get_version(path.path_id, version.version)
    assert read_back.node_ids == trunk
    assert read_back.additional_node_ids == extra
    assert len(read_back.path_edges) == 4
    edge_pairs = {
        (e.from_node_id, e.to_node_id, e.relation_type) for e in read_back.path_edges
    }
    assert edge_pairs == {
        (trunk[1], extra[0], PathEdgeRelation.BRANCHES_TO),
        (extra[0], trunk[2], PathEdgeRelation.CONVERGES_TO),
        (trunk[0], trunk[3], PathEdgeRelation.LOGICAL_SUPPORT),
        (trunk[3], extra[1], PathEdgeRelation.BRANCHES_TO),
    }
    support = next(
        e for e in read_back.path_edges if e.relation_type == PathEdgeRelation.LOGICAL_SUPPORT
    )
    assert support.confidence == 0.8
    # later versions never rewrite earlier ones (spec 3.4.7)
    engine.paths.add_version(path.path_id, node_ids=list(reversed(trunk)))
    assert engine.paths.get_version(path.path_id, 1).node_ids == trunk
    assert engine.paths.get_current_version(path.path_id).version == 2


def test_c6_models_validate_structure(engine):
    anchor = engine.anchors.create_anchor(anchor_type="topic", name="T")
    event = engine.events.create_event(
        event_type="observation", raw_content="r", anchor_ids=[anchor.anchor_id]
    )
    path = engine.paths.create_path(name="P")
    n1 = engine.paths.create_node(
        path_id=path.path_id, event_id=event.event_id
    ).node_id
    # malformed IDs are rejected
    with pytest.raises(InvalidIDError):
        engine.events.create_event(
            event_type="observation", raw_content="x", event_id="wrong_1"
        )
    # empty raw content is rejected
    with pytest.raises(CMEValidationError):
        engine.events.create_event(event_type="observation", raw_content="")
    # invalid enum values are rejected
    with pytest.raises(CMEValidationError):
        engine.events.create_event(event_type="bogus_type", raw_content="x")
    with pytest.raises(CMEValidationError):
        engine.anchors.create_anchor(anchor_type="bogus_type", name="x")
    # event identity fields are immutable
    with pytest.raises(ImmutableError):
        engine.events.update_event(event.event_id, raw_content="changed")
    # version structure: duplicate trunk entries rejected
    with pytest.raises(CMEValidationError):
        engine.paths.add_version(path.path_id, node_ids=[n1, n1])
    # missing objects raise a typed error
    with pytest.raises(NotFoundError):
        engine.paths.get_path("pth_missing")

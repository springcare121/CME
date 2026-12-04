"""Integration tests: path service - registry, nodes, versions (spec 3.3-3.4)."""

import pytest

from cme.core.exceptions import (
    CMEValidationError,
    ConstraintViolationError,
    DuplicateError,
    ImmutableError,
    NotFoundError,
    ReferenceIntegrityError,
)
from cme.core.models import PathStatus


@pytest.fixture
def path_env(seeded):
    """A path with three nodes, one per seeded event."""
    engine, anchor, (e1, e2, e3) = seeded
    path = engine.paths.create_path(name="design-review", description="P1 walkthrough")
    nodes = [
        engine.paths.create_node(path_id=path.path_id, event_id=e1.event_id),
        engine.paths.create_node(path_id=path.path_id, event_id=e2.event_id),
        engine.paths.create_node(path_id=path.path_id, event_id=e3.event_id),
    ]
    return engine, anchor, (e1, e2, e3), path, nodes


def test_create_get_update_path(path_env):
    engine, anchor, events, path, nodes = path_env
    assert path.current_version == 0
    assert path.status == PathStatus.ACTIVE
    fetched = engine.paths.get_path(path.path_id)
    assert fetched.name == "design-review"
    updated = engine.paths.update_path(path.path_id, description="weekly walkthrough")
    assert updated.description == "weekly walkthrough"
    assert updated.name == "design-review"
    with pytest.raises(ImmutableError):
        engine.paths.update_path(path.path_id, current_version=5)


def test_create_node_requires_existing_path_and_event(path_env):
    engine, anchor, events, path, nodes = path_env
    with pytest.raises(NotFoundError):
        engine.paths.create_node(path_id="pth_ghost", event_id=events[0].event_id)
    with pytest.raises(ReferenceIntegrityError):
        engine.paths.create_node(path_id=path.path_id, event_id="evt_ghost")


def test_node_carries_path_id(path_env):
    engine, anchor, events, path, nodes = path_env
    for node in nodes:
        assert node.path_id == path.path_id
        assert node.node_id.startswith("nd_")


def test_event_referenced_by_nodes_across_paths(seeded):
    engine, anchor, (e1, e2, e3) = seeded
    path_a = engine.paths.create_path(name="A")
    path_b = engine.paths.create_path(name="B")
    na1 = engine.paths.create_node(path_id=path_a.path_id, event_id=e1.event_id)
    nb1 = engine.paths.create_node(path_id=path_b.path_id, event_id=e1.event_id)
    nb2 = engine.paths.create_node(
        path_id=path_b.path_id, event_id=e1.event_id, chain_annotation="复盘视角"
    )
    owners = {
        node.node_id: node.path_id
        for node in engine.paths.get_nodes_for_event(e1.event_id)
    }
    assert owners == {
        na1.node_id: path_a.path_id,
        nb1.node_id: path_b.path_id,
        nb2.node_id: path_b.path_id,
    }


def test_same_event_same_path_needs_distinct_annotation(path_env):
    engine, anchor, (e1, e2, e3), path, nodes = path_env
    with pytest.raises(ConstraintViolationError):
        engine.paths.create_node(path_id=path.path_id, event_id=e1.event_id)
    second_view = engine.paths.create_node(
        path_id=path.path_id, event_id=e1.event_id, chain_annotation="second pass"
    )
    assert second_view.chain_annotation == "second pass"


def test_update_node_annotation_frozen_after_snapshot(path_env):
    engine, anchor, events, path, nodes = path_env
    version = engine.paths.add_version(
        path.path_id,
        node_ids=[n.node_id for n in nodes],
        annotation="initial trunk",
    )
    assert version.version == 1
    with pytest.raises(ImmutableError):
        engine.paths.update_node(nodes[0].node_id, chain_annotation="changed mind")
    # a node NOT in any snapshot stays editable
    extra_event = engine.events.create_event(
        event_type="observation", raw_content="extra"
    )
    free_node = engine.paths.create_node(
        path_id=path.path_id, event_id=extra_event.event_id
    )
    edited = engine.paths.update_node(free_node.node_id, chain_annotation="draft note")
    assert edited.chain_annotation == "draft note"


def test_add_version_rejects_foreign_nodes(path_env):
    engine, anchor, events, path, nodes = path_env
    other = engine.paths.create_path(name="other")
    foreign_node = engine.paths.create_node(
        path_id=other.path_id, event_id=events[0].event_id
    )
    with pytest.raises(ConstraintViolationError):
        engine.paths.add_version(
            path.path_id, node_ids=[nodes[0].node_id, foreign_node.node_id]
        )
    with pytest.raises(NotFoundError):
        engine.paths.add_version(path.path_id, node_ids=["nd_ghost"])


def test_add_version_validates_structure(path_env):
    engine, anchor, events, path, nodes = path_env
    n1, n2, n3 = (n.node_id for n in nodes)
    # edge duplicating trunk order is rejected (spec 15.2-6)
    with pytest.raises(CMEValidationError):
        engine.paths.add_version(
            path.path_id,
            node_ids=[n1, n2, n3],
            path_edges=[
                {
                    "from_node_id": n1,
                    "to_node_id": n2,
                    "relation_type": "logical_support",
                }
            ],
        )
    # branches_to must target a supplementary node
    with pytest.raises(CMEValidationError):
        engine.paths.add_version(
            path.path_id,
            node_ids=[n1, n2, n3],
            path_edges=[
                {
                    "from_node_id": n1,
                    "to_node_id": n3,
                    "relation_type": "branches_to",
                }
            ],
        )


def test_version_history_is_immutable_and_bumps_current(path_env):
    engine, anchor, events, path, nodes = path_env
    n1, n2, n3 = (n.node_id for n in nodes)
    v1 = engine.paths.add_version(path.path_id, node_ids=[n1, n2, n3], annotation="v1")
    v2 = engine.paths.add_version(
        path.path_id, node_ids=[n3, n2, n1], annotation="v2 reordered"
    )
    assert v2.version == 2
    assert engine.paths.get_current_version(path.path_id).version == 2
    # v1 untouched after v2 (spec 3.4.7: old versions are never overwritten)
    reread_v1 = engine.paths.get_version(path.path_id, 1)
    assert reread_v1.node_ids == [n1, n2, n3]
    assert reread_v1.annotation == "v1"
    history = engine.paths.list_versions(path.path_id)
    assert [v.version for v in history] == [1, 2]


def test_add_version_is_atomic(path_env):
    engine, anchor, events, path, nodes = path_env
    n1, n2, n3 = (n.node_id for n in nodes)
    engine.paths.add_version(
        path.path_id, node_ids=[n1, n2, n3], path_version_id="pv_fixed"
    )
    with pytest.raises(DuplicateError):
        engine.paths.add_version(
            path.path_id,
            node_ids=[n3, n2, n1],
            path_version_id="pv_fixed",  # colliding snapshot id -> full rollback
        )
    # registry must not have advanced to 2 after the failed insert
    assert engine.paths.get_path(path.path_id).current_version == 1


def test_current_version_before_first_snapshot(path_env):
    engine, anchor, events, path, nodes = path_env
    with pytest.raises(NotFoundError):
        engine.paths.get_current_version(path.path_id)

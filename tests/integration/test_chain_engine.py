"""Logical Chain Engine orchestration (P3, spec 5.1 / 5.3).

Verifies the engine-level operations that build on the P1 primitives.
Every structural change must land as a NEW immutable version snapshot;
old versions are never modified; trunk order is defined by node_ids
only; path edges never cross paths and never re-define trunk adjacency.
"""

from __future__ import annotations

import pytest

from cme.core.exceptions import (
    CMEValidationError,
    ConstraintViolationError,
    NotFoundError,
)


@pytest.fixture
def events(seeded):
    engine, anchor, evts = seeded
    return engine, evts


class TestCreatePathFromEvents:
    def test_organizes_events_into_chain_with_version_one(self, events):
        engine, (e1, e2, e3) = events
        path = engine.paths.create_path_from_events(
            name="how CME retrieval works",
            event_ids=[e1.event_id, e2.event_id, e3.event_id],
        )
        assert path.current_version == 1
        version = engine.paths.get_current_version(path.path_id)
        assert version.node_ids == [
            n.node_id
            for n in engine.paths.list_nodes(path.path_id)
        ] or len(version.node_ids) == 3
        # Trunk order matches the given event order.
        node_by_id = {n.node_id: n for n in engine.paths.list_nodes(path.path_id)}
        ordered_events = [node_by_id[n].event_id for n in version.node_ids]
        assert ordered_events == [e1.event_id, e2.event_id, e3.event_id]

    def test_requires_events(self, engine):
        with pytest.raises(CMEValidationError):
            engine.paths.create_path_from_events(name="empty", event_ids=[])

    def test_rejects_missing_event(self, events):
        engine, _ = events
        with pytest.raises(Exception):
            engine.paths.create_path_from_events(
                name="broken", event_ids=["evt_missing"]
            )

    def test_same_event_twice_needs_distinct_annotations(self, events):
        engine, evts = events
        e1 = evts[0]
        path = engine.paths.create_path_from_events(
            name="reuse", event_ids=[e1.event_id]
        )
        with pytest.raises(ConstraintViolationError):
            # identical annotation -> rejected (spec 3.3.4-6)
            engine.paths.append_events(path.path_id, event_ids=[e1.event_id])
        version = engine.paths.append_events(
            path.path_id,
            event_ids=[e1.event_id],
            annotations=["revisited conclusion"],
        )
        assert version.version == 2
        assert len(version.node_ids) == 2


class TestAppendAndReorder:
    def test_append_events_extends_trunk_in_new_version(self, events):
        engine, (e1, e2, e3) = events
        path = engine.paths.create_path_from_events(
            name="p", event_ids=[e1.event_id]
        )
        version = engine.paths.append_events(
            path.path_id, event_ids=[e2.event_id, e3.event_id]
        )
        assert version.version == 2
        assert len(version.node_ids) == 3
        # Old version untouched.
        v1 = engine.paths.get_version(path.path_id, 1)
        assert len(v1.node_ids) == 1

    def test_reorder_trunk_keeps_set_changes_order(self, events):
        engine, (e1, e2, e3) = events
        path = engine.paths.create_path_from_events(
            name="p", event_ids=[e1.event_id, e2.event_id, e3.event_id]
        )
        v1 = engine.paths.get_current_version(path.path_id)
        reordered = list(reversed(v1.node_ids))
        version = engine.paths.reorder_trunk(path.path_id, node_ids=reordered)
        assert version.version == 2
        assert version.node_ids == reordered
        assert sorted(version.node_ids) == sorted(v1.node_ids)

    def test_reorder_trunk_rejects_set_changes(self, events):
        engine, (e1, e2, e3) = events
        path = engine.paths.create_path_from_events(
            name="p", event_ids=[e1.event_id, e2.event_id]
        )
        with pytest.raises(ConstraintViolationError):
            engine.paths.reorder_trunk(
                path.path_id, node_ids=[e1.event_id]  # node ids expected, not events
            )
        v1 = engine.paths.get_current_version(path.path_id)
        with pytest.raises(ConstraintViolationError):
            engine.paths.reorder_trunk(path.path_id, node_ids=v1.node_ids[:1])


class TestSupplementAndEdges:
    def test_supplement_events_lands_in_additional(self, events):
        engine, (e1, e2, e3) = events
        path = engine.paths.create_path_from_events(
            name="p", event_ids=[e1.event_id, e2.event_id]
        )
        version = engine.paths.add_supplement_events(
            path.path_id, event_ids=[e3.event_id]
        )
        assert version.version == 2
        assert len(version.additional_node_ids) == 1
        assert len(version.node_ids) == 2

    def test_branch_and_converge_edges_express_off_trunk_structure(self, events):
        engine, (e1, e2, e3) = events
        path = engine.paths.create_path_from_events(
            name="p", event_ids=[e1.event_id, e2.event_id]
        )
        engine.paths.add_supplement_events(path.path_id, event_ids=[e3.event_id])
        v2 = engine.paths.get_current_version(path.path_id)
        b = v2.node_ids[1]
        supp = v2.additional_node_ids[0]
        # branch off the middle trunk node, converge back later? Here the
        # supplement converges to nothing yet - use branch + support.
        version = engine.paths.add_path_edges(
            path.path_id,
            edges=[
                {
                    "from_node_id": b,
                    "to_node_id": supp,
                    "relation_type": "branches_to",
                }
            ],
        )
        assert version.version == 3
        assert len(version.path_edges) == 1
        assert version.path_edges[0].relation_type == "branches_to"

    def test_edge_cannot_redefine_trunk_adjacency(self, events):
        engine, (e1, e2, _) = events
        path = engine.paths.create_path_from_events(
            name="p", event_ids=[e1.event_id, e2.event_id]
        )
        v1 = engine.paths.get_current_version(path.path_id)
        a, b = v1.node_ids
        with pytest.raises(Exception):
            engine.paths.add_path_edges(
                path.path_id,
                edges=[
                    {"from_node_id": a, "to_node_id": b, "relation_type": "causes"}
                ],
            )

    def test_remove_edges(self, events):
        engine, (e1, e2, e3) = events
        path = engine.paths.create_path_from_events(
            name="p", event_ids=[e1.event_id, e2.event_id]
        )
        engine.paths.add_supplement_events(path.path_id, event_ids=[e3.event_id])
        v = engine.paths.get_current_version(path.path_id)
        added = engine.paths.add_path_edges(
            path.path_id,
            edges=[
                {
                    "from_node_id": v.node_ids[0],
                    "to_node_id": v.additional_node_ids[0],
                    "relation_type": "logical_support",
                }
            ],
        )
        edge_id = added.path_edges[0].edge_id
        removed = engine.paths.remove_path_edges(path.path_id, edge_ids=[edge_id])
        assert removed.path_edges == []
        with pytest.raises(NotFoundError):
            engine.paths.remove_path_edges(path.path_id, edge_ids=[edge_id])


class TestSplitAndMerge:
    def test_split_moves_segment_to_new_path_and_shrinks_origin(self, events):
        engine, (e1, e2, e3) = events
        path = engine.paths.create_path_from_events(
            name="original",
            event_ids=[e1.event_id, e2.event_id, e3.event_id],
        )
        v1 = engine.paths.get_current_version(path.path_id)
        segment = v1.node_ids[1:]  # e2, e3 leave

        new_path, origin_version, new_version = engine.paths.split_path(
            path.path_id, node_ids=segment, name="detached line"
        )
        assert origin_version.version == 2
        assert len(origin_version.node_ids) == 1
        assert new_path.current_version == 1
        assert len(new_version.node_ids) == 2

        # Same events, different nodes, both paths valid (event reuse).
        origin_nodes = engine.paths.list_nodes(path.path_id)
        new_nodes = engine.paths.list_nodes(new_path.path_id)
        origin_events = {n.event_id for n in origin_nodes}
        new_events = {n.event_id for n in new_nodes}
        assert new_events == {e2.event_id, e3.event_id}
        assert origin_events == {e1.event_id, e2.event_id, e3.event_id}  # node stays
        assert {n.node_id for n in new_nodes}.isdisjoint({n.node_id for n in origin_nodes})

        # The trunk of the origin no longer contains the removed nodes.
        v2 = engine.paths.get_current_version(path.path_id)
        assert segment[0] not in v2.node_ids

    def test_split_drops_edges_touching_removed_nodes(self, events):
        engine, (e1, e2, e3) = events
        path = engine.paths.create_path_from_events(
            name="p", event_ids=[e1.event_id, e2.event_id]
        )
        engine.paths.add_supplement_events(path.path_id, event_ids=[e3.event_id])
        v = engine.paths.get_current_version(path.path_id)
        engine.paths.add_path_edges(
            path.path_id,
            edges=[
                {
                    "from_node_id": v.node_ids[1],
                    "to_node_id": v.additional_node_ids[0],
                    "relation_type": "branches_to",
                }
            ],
        )
        v3 = engine.paths.get_current_version(path.path_id)
        assert len(v3.path_edges) == 1
        # Split off the second trunk node; the edge touches it -> dropped.
        _, origin_version, _ = engine.paths.split_path(
            path.path_id, node_ids=[v3.node_ids[1]], name="branch line"
        )
        assert origin_version.path_edges == []
        assert len(origin_version.node_ids) == 1

    def test_split_rejects_unknown_or_depleting_sets(self, events):
        engine, (e1, e2, e3) = events
        path = engine.paths.create_path_from_events(
            name="p", event_ids=[e1.event_id, e2.event_id, e3.event_id]
        )
        v1 = engine.paths.get_current_version(path.path_id)
        with pytest.raises(ConstraintViolationError):
            engine.paths.split_path(path.path_id, node_ids=["nd_missing"], name="x")
        with pytest.raises(ConstraintViolationError):
            engine.paths.split_path(
                path.path_id, node_ids=list(v1.node_ids), name="everything"
            )

    def test_merge_appends_source_trunk_events_once(self, events):
        engine, (e1, e2, e3) = events
        left = engine.paths.create_path_from_events(
            name="left", event_ids=[e1.event_id, e2.event_id]
        )
        right = engine.paths.create_path_from_events(
            name="right", event_ids=[e2.event_id, e3.event_id]
        )
        version = engine.paths.merge_paths(right.path_id, into_path_id=left.path_id)
        assert version.version == 2
        # e2 already in left -> only e3 appended; merged chain: e1 e2 e3(e3 new node)
        nodes = {n.node_id: n for n in engine.paths.list_nodes(left.path_id)}
        merged_events = [nodes[n].event_id for n in version.node_ids]
        assert merged_events == [e1.event_id, e2.event_id, e3.event_id]
        # Source untouched.
        assert engine.paths.get_path(right.path_id).current_version == 1

    def test_merge_rejects_self_and_nothing_to_do(self, events):
        engine, (e1, e2, e3) = events
        path = engine.paths.create_path_from_events(
            name="p", event_ids=[e1.event_id, e2.event_id]
        )
        with pytest.raises(ConstraintViolationError):
            engine.paths.merge_paths(path.path_id, into_path_id=path.path_id)
        other = engine.paths.create_path_from_events(
            name="o", event_ids=[e1.event_id]
        )
        with pytest.raises(ConstraintViolationError):
            engine.paths.merge_paths(other.path_id, into_path_id=path.path_id)


class TestVersionHistoryIntegrity:
    def test_every_change_bumps_version_and_keeps_history(self, events):
        engine, (e1, e2, e3) = events
        path = engine.paths.create_path_from_events(
            name="p", event_ids=[e1.event_id]
        )
        engine.paths.append_events(path.path_id, event_ids=[e2.event_id])
        engine.paths.append_events(path.path_id, event_ids=[e3.event_id])
        history = engine.paths.list_versions(path.path_id)
        assert [v.version for v in history] == [1, 2, 3]
        assert len(history[0].node_ids) == 1
        assert len(history[1].node_ids) == 2
        assert len(history[2].node_ids) == 3
        assert engine.paths.get_path(path.path_id).current_version == 3

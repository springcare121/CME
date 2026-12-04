"""Unit tests: Pydantic model validation (spec sections 3.1-3.4)."""

import pytest
from pydantic import ValidationError

from cme.core.models import (
    CognitiveEvent,
    EventRelation,
    GlobalAnchor,
    LifecycleStatus,
    PathEdge,
    PathEdgeRelation,
    PathNode,
    PathVersion,
)

# --- anchors -----------------------------------------------------------


def _anchor(**overrides):
    data = {"anchor_id": "anc_a", "anchor_type": "topic", "name": "Alpha"}
    data.update(overrides)
    return GlobalAnchor(**data)


def test_anchor_rejects_empty_name():
    with pytest.raises(ValidationError):
        _anchor(name="")


def test_anchor_rejects_self_parent():
    with pytest.raises(ValidationError):
        _anchor(parent_anchor_ids=["anc_a"])


def test_anchor_rejects_duplicate_parent_ids():
    with pytest.raises(ValidationError):
        _anchor(parent_anchor_ids=["anc_p", "anc_p"])


def test_anchor_rejects_bad_parent_prefix():
    with pytest.raises(ValidationError):
        _anchor(parent_anchor_ids=["evt_x"])


def test_anchor_rejects_duplicate_aliases():
    with pytest.raises(ValidationError):
        _anchor(aliases=["dup", "dup"])


def test_anchor_forbids_unknown_fields():
    with pytest.raises(ValidationError):
        _anchor(bogus_field=1)


def test_anchor_rejects_wrong_id_prefix():
    with pytest.raises(ValidationError):
        _anchor(anchor_id="evt_a")


# --- events ------------------------------------------------------------


def _event(**overrides):
    data = {
        "event_id": "evt_1",
        "event_type": "observation",
        "raw_content": "something was observed",
    }
    data.update(overrides)
    return CognitiveEvent(**data)


def test_event_requires_nonempty_raw_content():
    with pytest.raises(ValidationError):
        _event(raw_content="")


def test_event_rejects_duplicate_anchor_ids():
    with pytest.raises(ValidationError):
        _event(anchor_ids=["anc_a", "anc_a"])


def test_event_rejects_bad_anchor_prefix():
    with pytest.raises(ValidationError):
        _event(anchor_ids=["evt_a"])


def test_event_rejects_self_supersede():
    with pytest.raises(ValidationError):
        _event(supersedes_event_ids=["evt_1"])


def test_event_rejects_wrong_id_prefix():
    with pytest.raises(ValidationError):
        _event(event_id="anc_1")


def test_event_identity_fields_get_defaults():
    event = _event()
    assert event.lifecycle_status == LifecycleStatus.ACTIVE
    assert event.recorded_at is not None
    assert event.created_at is not None


# --- relations ---------------------------------------------------------


def test_relation_rejects_self_loop():
    with pytest.raises(ValidationError):
        EventRelation(
            relation_id="rel_1",
            relation_type="supports",
            from_event_id="evt_1",
            to_event_id="evt_1",
        )


def test_relation_rejects_event_prefix_violation():
    with pytest.raises(ValidationError):
        EventRelation(
            relation_id="rel_1",
            relation_type="supports",
            from_event_id="anc_1",
            to_event_id="evt_2",
        )


# --- path nodes --------------------------------------------------------


def test_path_node_requires_valid_path_and_event_ids():
    node = PathNode(node_id="nd_1", path_id="pth_1", event_id="evt_1")
    assert node.path_id == "pth_1"
    with pytest.raises(ValidationError):
        PathNode(node_id="nd_1", path_id="evt_1", event_id="evt_1")
    with pytest.raises(ValidationError):
        PathNode(node_id="nd_1", path_id="pth_1", event_id="pth_1")


# --- path versions (spec 3.4.8) ----------------------------------------


def _version(node_ids, additional=(), edges=(), **overrides):
    data = {
        "path_version_id": "pv_1",
        "path_id": "pth_1",
        "version": 1,
        "node_ids": list(node_ids),
        "additional_node_ids": list(additional),
        "path_edges": list(edges),
    }
    data.update(overrides)
    return PathVersion(**data)


def _edge(edge_id, source, target, relation, **kwargs):
    data = {
        "edge_id": edge_id,
        "from_node_id": source,
        "to_node_id": target,
        "relation_type": relation,
    }
    data.update(kwargs)
    return PathEdge(**data)


TRUNK = ["nd_1", "nd_2", "nd_3", "nd_4"]


def test_version_rejects_empty_snapshot():
    with pytest.raises(ValidationError):
        _version([])


def test_version_rejects_duplicate_trunk_entries():
    with pytest.raises(ValidationError):
        _version(["nd_1", "nd_1", "nd_2"])


def test_version_rejects_trunk_additional_overlap():
    with pytest.raises(ValidationError):
        _version(TRUNK, additional=["nd_2"])


def test_version_accepts_valid_snapshot_with_edges():
    edges = [
        _edge("pe_1", "nd_2", "nd_x", "branches_to"),
        _edge("pe_2", "nd_x", "nd_3", "converges_to"),
        _edge("pe_3", "nd_1", "nd_4", "logical_support", confidence=0.7),
    ]
    version = _version(TRUNK, additional=["nd_x"], edges=edges)
    assert version.node_ids == TRUNK
    assert version.additional_node_ids == ["nd_x"]
    assert [e.relation_type for e in version.path_edges] == [
        PathEdgeRelation.BRANCHES_TO,
        PathEdgeRelation.CONVERGES_TO,
        PathEdgeRelation.LOGICAL_SUPPORT,
    ]
    assert version.path_edges[2].confidence == 0.7


def test_version_rejects_edge_outside_node_set():
    with pytest.raises(ValidationError):
        _version(TRUNK, edges=[_edge("pe_1", "nd_1", "nd_ghost", "logical_support")])


def test_version_rejects_edges_duplicating_trunk_order():
    with pytest.raises(ValidationError):
        _version(TRUNK, edges=[_edge("pe_1", "nd_1", "nd_2", "logical_support")])
    with pytest.raises(ValidationError):
        _version(TRUNK, edges=[_edge("pe_1", "nd_2", "nd_1", "related_to")])


def test_version_rejects_duplicate_edges():
    with pytest.raises(ValidationError):
        _version(
            TRUNK,
            edges=[
                _edge("pe_1", "nd_1", "nd_4", "logical_support"),
                _edge("pe_2", "nd_1", "nd_4", "logical_support"),
            ],
        )


def test_version_branches_to_must_target_supplementary_node():
    # branches_to pointing back into the trunk is meaningless (spec 3.4.8-7).
    with pytest.raises(ValidationError):
        _version(
            TRUNK,
            additional=["nd_x"],
            edges=[_edge("pe_1", "nd_1", "nd_3", "branches_to")],
        )


def test_version_converges_to_must_start_at_supplementary_node():
    with pytest.raises(ValidationError):
        _version(
            TRUNK,
            additional=["nd_x"],
            edges=[_edge("pe_1", "nd_1", "nd_4", "converges_to")],
        )


def test_version_rejects_invalid_confidence():
    with pytest.raises(ValidationError):
        _version(
            TRUNK,
            edges=[_edge("pe_1", "nd_1", "nd_4", "logical_support", confidence=1.5)],
        )


def test_version_version_number_must_be_positive():
    with pytest.raises(ValidationError):
        _version(TRUNK, version=0)

"""Unit tests for the SMAS runtime posting-list index (spec 4.3)."""

from cme.core.smas.posting import PostingListIndex

K1 = ("anchor:topic", "anc_t1")
K2 = ("anchor:topic", "anc_t2")
K3 = ("event_type", "judgment")


def test_add_and_members():
    idx = PostingListIndex()
    idx.add("evt_1", [K1, K3])
    idx.add("evt_2", [K1])
    assert idx.members(K1) == {"evt_1", "evt_2"}
    assert idx.members(K3) == {"evt_1"}
    assert idx.members(K2) == set()  # unknown key -> empty, no error
    assert idx.has(K1, "evt_1")
    assert not idx.has(K2, "evt_1")


def test_dims_of():
    idx = PostingListIndex()
    idx.add("evt_1", [K1, K3])
    assert idx.dims_of("evt_1") == frozenset({K1, K3})
    assert idx.dims_of("evt_missing") == frozenset()


def test_members_returns_copy():
    idx = PostingListIndex()
    idx.add("evt_1", [K1])
    members = idx.members(K1)
    members.add("evt_forged")
    assert idx.members(K1) == {"evt_1"}


def test_re_add_replaces_previous_keys():
    idx = PostingListIndex()
    idx.add("evt_1", [K1, K3])
    idx.add("evt_1", [K2])
    assert idx.members(K1) == set()
    assert idx.members(K3) == set()
    assert idx.members(K2) == {"evt_1"}
    assert idx.dims_of("evt_1") == frozenset({K2})


def test_remove_cleans_empty_postings_and_is_idempotent():
    idx = PostingListIndex()
    idx.add("evt_1", [K1])
    idx.remove("evt_1")
    assert idx.members(K1) == set()
    assert "evt_1" not in list(idx.dims_of_all())
    # removing an unknown event is a no-op
    idx.remove("evt_missing")
    assert idx.num_events == 0

    # a shared posting survives removal of one member
    idx.add("evt_1", [K1])
    idx.add("evt_2", [K1])
    idx.remove("evt_1")
    assert idx.members(K1) == {"evt_2"}


def test_snapshot_and_iteration_sorted():
    idx = PostingListIndex()
    idx.add("evt_2", [K3])
    idx.add("evt_1", [K1])
    keys = [key for key, _ in idx.iter_postings()]
    assert keys == sorted([K1, K3])
    snap = idx.snapshot()
    assert snap[K1] == frozenset({"evt_1"})
    assert isinstance(snap[K1], frozenset)


def test_statistics():
    idx = PostingListIndex()
    assert idx.num_events == 0
    assert idx.num_dimension_values == 0
    assert idx.dimension_names() == []
    assert len(idx) == 0

    idx.add("evt_1", [K1, K3])
    idx.add("evt_2", [K1, K2])
    assert idx.num_events == 2
    assert idx.num_dimension_values == 3
    assert idx.dimension_names() == ["anchor:topic", "event_type"]


def test_clear():
    idx = PostingListIndex()
    idx.add("evt_1", [K1, K3])
    idx.clear()
    assert idx.num_events == 0
    assert idx.num_dimension_values == 0
    assert idx.members(K1) == set()

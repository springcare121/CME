"""Database-level constraint verification (spec 8.2: service AND database layer).

These tests bypass the service layer and write raw SQL, so they prove
what the SQLite schema itself enforces:

path_nodes:
- PK uniqueness, FK path_id -> paths, FK event_id -> events
- the "(path, event, chain_annotation) distinct" rule is service-only
  (SQL UNIQUE treats NULL annotations as distinct)

path_versions:
- PK uniqueness, FK path_id -> paths, UNIQUE (path_id, version),
  CHECK version >= 1
- node membership inside the JSON snapshot arrays is service-only
  (SQLite cannot foreign-key into JSON array elements)

event_relations:
- PK uniqueness, FKs to events, UNIQUE (relation_type, from, to),
  CHECK from_event_id <> to_event_id (no self-loops)
"""

import sqlite3

import pytest

from cme.core.exceptions import ConstraintViolationError, NotFoundError

T = "2026-12-04T00:00:00Z"


@pytest.fixture
def seeded(engine):
    e1 = engine.events.create_event(event_type="observation", raw_content="x")
    e2 = engine.events.create_event(event_type="observation", raw_content="y")
    p1 = engine.paths.create_path(name="P")
    p2 = engine.paths.create_path(name="Q")
    node = engine.paths.create_node(path_id=p1.path_id, event_id=e1.event_id)
    version = engine.paths.add_version(p1.path_id, node_ids=[node.node_id])
    relation = engine.relations.create_relation(
        relation_type="supports", from_event_id=e2.event_id, to_event_id=e1.event_id
    )
    return {
        "engine": engine,
        "e1": e1,
        "e2": e2,
        "p1": p1,
        "p2": p2,
        "node": node,
        "version": version,
        "relation": relation,
    }


def _reject(engine, sql, params):
    """Assert a raw SQL write is rejected by the database itself."""
    with pytest.raises(sqlite3.IntegrityError):
        engine.database.execute(sql, params)


# --- path_nodes ---------------------------------------------------------


def test_path_nodes_pk_unique(seeded):
    s = seeded
    _reject(
        s["engine"],
        "INSERT INTO path_nodes VALUES (?,?,?,?,?,?)",
        (s["node"].node_id, s["p1"].path_id, s["e1"].event_id, "[]", None, T),
    )


def test_path_nodes_fk_path(seeded):
    s = seeded
    _reject(
        s["engine"],
        "INSERT INTO path_nodes VALUES (?,?,?,?,?,?)",
        ("nd_probe", "pth_ghost", s["e1"].event_id, "[]", None, T),
    )


def test_path_nodes_fk_event(seeded):
    s = seeded
    _reject(
        s["engine"],
        "INSERT INTO path_nodes VALUES (?,?,?,?,?,?)",
        ("nd_probe", s["p1"].path_id, "evt_ghost", "[]", None, T),
    )


def test_path_nodes_null_annotation_unique_in_db(seeded):
    # Partial unique index (path_id, event_id) WHERE chain_annotation IS NULL.
    s = seeded
    _reject(
        s["engine"],
        "INSERT INTO path_nodes VALUES (?,?,?,?,?,?)",
        ("nd_probe", s["p1"].path_id, s["e1"].event_id, "[]", None, T),
    )


def test_path_nodes_same_annotation_unique_in_db(seeded):
    # Partial unique index (path_id, event_id, chain_annotation) WHERE NOT NULL:
    # the first annotated node for an event is fine...
    s = seeded
    s["engine"].database.execute(
        "INSERT INTO path_nodes VALUES (?,?,?,?,?,?)",
        ("nd_ok", s["p1"].path_id, s["e1"].event_id, "[]", "first-annotation", T),
    )
    # ...a different annotation is also fine...
    s["engine"].database.execute(
        "INSERT INTO path_nodes VALUES (?,?,?,?,?,?)",
        ("nd_ok2", s["p1"].path_id, s["e1"].event_id, "[]", "second-annotation", T),
    )
    # ...but duplicating an existing annotation is rejected.
    _reject(
        s["engine"],
        "INSERT INTO path_nodes VALUES (?,?,?,?,?,?)",
        ("nd_probe", s["p1"].path_id, s["e1"].event_id, "[]", "first-annotation", T),
    )


def test_path_nodes_service_still_raises_typed_error(seeded):
    # The service keeps the same rule and reports it as a typed business error
    # (ConstraintViolationError) before the database is reached.
    s = seeded
    with pytest.raises(ConstraintViolationError):
        s["engine"].paths.create_node(path_id=s["p1"].path_id, event_id=s["e1"].event_id)


# --- path_versions ------------------------------------------------------


def test_path_versions_pk_unique(seeded):
    s = seeded
    _reject(
        s["engine"],
        "INSERT INTO path_versions VALUES (?,?,?,?,?,?,?,?)",
        (s["version"].path_version_id, s["p1"].path_id, 2, "[]", "[]", "[]", None, T),
    )


def test_path_versions_fk_path(seeded):
    s = seeded
    _reject(
        s["engine"],
        "INSERT INTO path_versions VALUES (?,?,?,?,?,?,?,?)",
        ("pv_probe", "pth_ghost", 1, "[]", "[]", "[]", None, T),
    )


def test_path_versions_unique_path_version(seeded):
    s = seeded
    _reject(
        s["engine"],
        "INSERT INTO path_versions VALUES (?,?,?,?,?,?,?,?)",
        ("pv_probe", s["p1"].path_id, s["version"].version, "[]", "[]", "[]", None, T),
    )


def test_path_versions_check_version_positive(seeded):
    s = seeded
    _reject(
        s["engine"],
        "INSERT INTO path_versions VALUES (?,?,?,?,?,?,?,?)",
        ("pv_probe", s["p1"].path_id, 0, "[]", "[]", "[]", None, T),
    )


def test_path_versions_json_membership_is_service_enforced(seeded):
    # Ghost nodes inside the JSON arrays cannot be foreign-keyed by SQLite -
    # documented as service-enforced.
    s = seeded
    s["engine"].database.execute(
        "INSERT INTO path_versions VALUES (?,?,?,?,?,?,?,?)",
        ("pv_probe", s["p1"].path_id, 2, '["nd_ghost"]', "[]", "[]", None, T),
    )
    read_back = s["engine"].paths.get_version(s["p1"].path_id, 2)
    assert read_back.node_ids == ["nd_ghost"]  # DB accepted the raw insert...
    # ...but the service never writes such a snapshot:
    with pytest.raises(NotFoundError):
        s["engine"].paths.add_version(
            s["p1"].path_id, node_ids=["nd_ghost2"], path_version_id="pv_probe2"
        )


# --- event_relations ----------------------------------------------------


def test_event_relations_pk_unique(seeded):
    s = seeded
    _reject(
        s["engine"],
        "INSERT INTO event_relations (relation_id, relation_type, from_event_id, to_event_id, source, confirmation_status, evidence, annotation, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            s["relation"].relation_id,
            "contradicts",
            s["e1"].event_id,
            s["e2"].event_id,
            "user",
            "unconfirmed",
            "[]",
            None,
            T,
            T,
        ),
    )


def test_event_relations_fk_from(seeded):
    s = seeded
    _reject(
        s["engine"],
        "INSERT INTO event_relations (relation_id, relation_type, from_event_id, to_event_id, source, confirmation_status, evidence, annotation, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("rel_probe", "supports", "evt_ghost", s["e1"].event_id, "user", "unconfirmed", "[]", None, T, T),
    )


def test_event_relations_fk_to(seeded):
    s = seeded
    _reject(
        s["engine"],
        "INSERT INTO event_relations (relation_id, relation_type, from_event_id, to_event_id, source, confirmation_status, evidence, annotation, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("rel_probe", "supports", s["e1"].event_id, "evt_ghost", "user", "unconfirmed", "[]", None, T, T),
    )


def test_event_relations_unique_triple(seeded):
    s = seeded
    _reject(
        s["engine"],
        "INSERT INTO event_relations (relation_id, relation_type, from_event_id, to_event_id, source, confirmation_status, evidence, annotation, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            "rel_probe",
            s["relation"].relation_type,
            s["relation"].from_event_id,
            s["relation"].to_event_id,
            "user",
            "unconfirmed",
            "[]",
            None,
            T,
            T,
        ),
    )


def test_event_relations_reverse_direction_allowed(seeded):
    # A -> B and B -> A are independent facts: the UNIQUE key is
    # (from, to, relation_type), so the reverse direction must be accepted.
    s = seeded
    s["engine"].database.execute(
        "INSERT INTO event_relations (relation_id, relation_type, from_event_id, to_event_id, source, confirmation_status, evidence, annotation, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            "rel_probe",
            s["relation"].relation_type,
            s["relation"].to_event_id,
            s["relation"].from_event_id,
            "user",
            "unconfirmed",
            "[]",
            None,
            T,
            T,
        ),
    )
    row = s["engine"].database.query_one(
        "SELECT from_event_id, to_event_id FROM event_relations WHERE relation_id='rel_probe'"
    )
    assert row[0] == s["relation"].to_event_id
    assert row[1] == s["relation"].from_event_id


def test_event_relations_different_type_allowed(seeded):
    # Same (from, to) pair with a different relation type is an independent fact.
    s = seeded
    s["engine"].database.execute(
        "INSERT INTO event_relations (relation_id, relation_type, from_event_id, to_event_id, source, confirmation_status, evidence, annotation, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            "rel_probe",
            "causes",
            s["relation"].from_event_id,
            s["relation"].to_event_id,
            "user",
            "confirmed",
            '["evidence"]',
            None,
            T,
            T,
        ),
    )
    count = s["engine"].database.query_one(
        "SELECT COUNT(*) FROM event_relations WHERE from_event_id=? AND to_event_id=?",
        (s["relation"].from_event_id, s["relation"].to_event_id),
    )
    assert count[0] == 2


def test_event_relations_self_loop_rejected_by_db(seeded):
    # CHECK (from_event_id <> to_event_id) - enforced at the database layer,
    # in addition to the model validator.
    s = seeded
    _reject(
        s["engine"],
        "INSERT INTO event_relations (relation_id, relation_type, from_event_id, to_event_id, source, confirmation_status, evidence, annotation, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("rel_probe", "related_to", s["e1"].event_id, s["e1"].event_id, "user", "unconfirmed", "[]", None, T, T),
    )

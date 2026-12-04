"""Rollback-only semantics of the reentrant ``Database.transaction()``.

Design contract (user-confirmed in P2 review):

- An inner (nested) transaction block that raises dooms the whole outer
  transaction, **even if some intermediate caller swallows the
  exception**. The outermost block then rolls back and raises
  ``TransactionRolledBackError`` instead of committing partial writes.
- If nothing fails, nested calls join the outer transaction and commit
  once.
- The rollback-only flag is per-transaction state: it is cleared when
  the outermost block ends, so a later transaction is unaffected.
"""

from __future__ import annotations

import pytest

from cme.core.exceptions import ConstraintViolationError, StorageError, TransactionRolledBackError
from cme.storage.sqlite.database import Database


@pytest.fixture()
def db(tmp_path) -> Database:
    database = Database(str(tmp_path / "txn.db"))
    yield database
    database.close()


class _Boom(Exception):
    pass


def _insert(db: Database, key: str) -> None:
    """Direct SQL write - bypasses services, only proves txn visibility."""
    db.execute(
        "INSERT INTO anchors (anchor_id, anchor_type, name, created_at, updated_at) "
        "VALUES (?, 'topic', ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
        (key, key),
    )


def _count(db: Database, key: str) -> int:
    row = db.query_one("SELECT COUNT(*) AS n FROM anchors WHERE anchor_id = ?", (key,))
    return int(row["n"])


def test_normal_nested_transaction_commits_once(db: Database) -> None:
    with db.transaction():
        _insert(db, "anc_outer")
        with db.transaction():
            _insert(db, "anc_inner")
    assert _count(db, "anc_outer") == 1
    assert _count(db, "anc_inner") == 1


def test_inner_exception_reaching_outer_rolls_back_everything(db: Database) -> None:
    with pytest.raises(_Boom):
        with db.transaction():
            _insert(db, "anc_a")
            with db.transaction():
                _insert(db, "anc_b")
                raise _Boom("inner failure")
    assert _count(db, "anc_a") == 0
    assert _count(db, "anc_b") == 0


def test_swallowed_inner_exception_still_dooms_outer(db: Database) -> None:
    """The core rollback-only scenario: an intermediate caller catches the
    inner exception and lets the outer block exit normally. The outer
    transaction must NOT commit the partial writes - it rolls back and
    raises TransactionRolledBackError so the bulk caller knows."""
    with pytest.raises(TransactionRolledBackError):
        with db.transaction():
            _insert(db, "anc_kept")
            try:
                with db.transaction():
                    _insert(db, "anc_failed")
                    raise ConstraintViolationError("simulated service failure")
            except ConstraintViolationError:
                pass  # intermediate caller swallows and continues
            _insert(db, "anc_after")
    assert _count(db, "anc_kept") == 0
    assert _count(db, "anc_failed") == 0
    assert _count(db, "anc_after") == 0


def test_rolled_back_error_is_storage_error(db: Database) -> None:
    with pytest.raises(StorageError):
        with db.transaction():
            try:
                with db.transaction():
                    raise _Boom()
            except _Boom:
                pass


def test_rollback_only_flag_does_not_leak_into_next_transaction(db: Database) -> None:
    with pytest.raises(TransactionRolledBackError):
        with db.transaction():
            try:
                with db.transaction():
                    raise _Boom()
            except _Boom:
                pass
    # The very next transaction must work normally.
    with db.transaction():
        _insert(db, "anc_fresh")
    assert _count(db, "anc_fresh") == 1


def test_deeply_nested_swallowed_failure_still_blocks_commit(db: Database) -> None:
    """Three levels of nesting: the failure happens two blocks down and is
    swallowed two frames up; the outermost block still must not commit."""
    with pytest.raises(TransactionRolledBackError):
        with db.transaction():  # level 1 (outermost)
            _insert(db, "anc_l1")
            with db.transaction():  # level 2
                _insert(db, "anc_l2")
                try:
                    with db.transaction():  # level 3
                        raise _Boom()
                except _Boom:
                    pass
    assert _count(db, "anc_l1") == 0
    assert _count(db, "anc_l2") == 0


def test_bulk_import_validation_failure_outside_txn_commits_rest(tmp_path) -> None:
    """Row validation happens BEFORE any SQL runs (services build the full
    model first, then open the transaction). A swallowed validation error
    therefore leaves no partial state inside the outer transaction and the
    remaining rows may still be committed - this is the supported
    "skip bad rows" import pattern."""
    from cme import CognitiveMemoryEngine

    engine = CognitiveMemoryEngine(str(tmp_path / "engine_skip.db"))
    try:
        with engine.database.transaction():
            for i in range(5):
                try:
                    engine.events.create_event(
                        event_type="observation",
                        # Row 3 fails validation (empty content) before
                        # its inner transaction is ever entered.
                        raw_content="bulk row" if i != 3 else "",
                        anchor_ids=[],
                    )
                except Exception:  # swallowed, no SQL ran for this row
                    pass
        assert len(engine.events.search_events(limit=100)) == 4
    finally:
        engine.close()


def test_bulk_import_sql_failure_inside_txn_rolls_back_all(tmp_path) -> None:
    """A failure that happens INSIDE a nested transaction (e.g. a
    duplicate event id hitting the PK at INSERT time) dooms the whole
    outer bulk transaction: even when the loop swallows the error, the
    outer block rolls back everything and raises loudly."""
    from cme import CognitiveMemoryEngine

    engine = CognitiveMemoryEngine(str(tmp_path / "engine_doom.db"))
    try:
        existing = engine.events.create_event(
            event_type="observation", raw_content="pre-existing", anchor_ids=[]
        )
        with pytest.raises(TransactionRolledBackError):
            with engine.database.transaction():
                for i in range(3):
                    try:
                        engine.events.create_event(
                            event_type="observation",
                            raw_content=f"bulk {i}",
                            anchor_ids=[],
                            # Row 2 collides with an existing PK - the
                            # failure happens mid-transaction.
                            event_id=existing.event_id if i == 2 else None,
                        )
                    except Exception:  # swallowed mid-transaction failure
                        pass
        assert len(engine.events.search_events(limit=100)) == 1  # only the pre-existing row
        assert engine.smas.stats()["indexed_events"] == 1
    finally:
        engine.close()


def test_bulk_rollback_restores_smas_index_after_update(tmp_path) -> None:
    """Rollback must also undo in-transaction RE-indexing: an event updated
    inside a doomed bulk transaction keeps its ORIGINAL postings in the
    runtime index after the rollback (the authoritative store rolled back
    to the original row, so the projection must match it)."""
    from cme import CognitiveMemoryEngine

    engine = CognitiveMemoryEngine(str(tmp_path / "engine_update.db"))
    try:
        anchor_a = engine.anchors.create_anchor(anchor_type="domain", name="dom-a")
        anchor_b = engine.anchors.create_anchor(anchor_type="domain", name="dom-b")
        event = engine.events.create_event(
            event_type="observation",
            raw_content="seed",
            anchor_ids=[anchor_a.anchor_id],
            context={"project_id": "proj-1"},
        )

        with pytest.raises(TransactionRolledBackError):
            with engine.database.transaction():
                engine.events.update_event(
                    event.event_id,
                    anchor_ids=[anchor_b.anchor_id],
                    context={"project_id": "proj-2"},
                )
                try:
                    with engine.database.transaction():
                        raise _Boom()
                except _Boom:
                    pass

        # SQLite rolled back -> the index must show the ORIGINAL dimensions.
        hits_a = engine.smas.query(
            __import__("cme").SmasQuery(include=[("anchor:domain", anchor_a.anchor_id)])
        )
        hits_b = engine.smas.query(
            __import__("cme").SmasQuery(include=[("anchor:domain", anchor_b.anchor_id)])
        )
        assert hits_a.returned == 1, "original posting must survive rollback"
        assert hits_b.returned == 0, "rolled-back projection must not leak"
    finally:
        engine.close()

"""SQLite connection wrapper: schema bootstrap, query helpers and transactions.

The wrapper is intentionally thin: it opens a connection, enables
foreign keys, creates the schema if needed, and provides explicit
transactions. Domain rules live in the service layer, never here.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Callable

from cme.core.exceptions import StorageError, TransactionRolledBackError
from cme.storage.sqlite.schema import SCHEMA_VERSION, get_schema_statements


class Database:
    """A single-connection SQLite wrapper for one CME store."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._txn_depth = 0
        self._txn_rollback_only = False
        self._txn_undos: list[Callable[[], None]] = []
        try:
            # check_same_thread=False: server adapters (HTTP API) call
            # the engine from worker threads under a global lock; the
            # caller owns serialization (single-writer engine).
            self._conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        except sqlite3.Error as exc:
            raise StorageError(f"Failed to open database at {path!r}: {exc}") from exc
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._init_schema()
        except sqlite3.Error as exc:
            self._conn.close()
            raise StorageError(f"Failed to initialize database schema: {exc}") from exc

    def _init_schema(self) -> None:
        for statement in get_schema_statements():
            self._conn.execute(statement)
        current_version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if current_version < SCHEMA_VERSION:
            self._migrate_event_relations_confirmation()
            self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

    def backup_to(self, dest_path: str) -> None:
        """Create a consistent online backup at ``dest_path``.

        Uses SQLite's own backup API (not a file copy): correct even
        while WAL pages are in flight. Writes to a temp file first and
        atomically renames on success, so an interrupted backup never
        silently replaces good data.
        """
        dest = dest_path + ".tmp-cme-backup"
        try:
            target = sqlite3.connect(dest)
            try:
                self._conn.backup(target)
            finally:
                target.close()
            os.replace(dest, dest_path)
        except (sqlite3.Error, OSError) as exc:
            raise StorageError(f"backup to {dest_path!r} failed: {exc}") from exc

    def _migrate_event_relations_confirmation(self) -> None:
        """v4 -> v5: add confirmed_by / confirmed_at to event_relations.

        Schema statements use CREATE TABLE IF NOT EXISTS, so existing
        stores never pick up new columns; backfill them explicitly.
        """
        cols = {
            row[1] for row in
            self._conn.execute("PRAGMA table_info(event_relations)").fetchall()
        }
        for col in ("confirmed_by", "confirmed_at"):
            if col not in cols:
                self._conn.execute(
                    f"ALTER TABLE event_relations ADD COLUMN {col} TEXT"
                )

    @property
    def schema_version(self) -> int:
        return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        """Execute a single statement; raw sqlite3 errors propagate."""
        return self._conn.execute(sql, params)

    def query_one(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Row | None:
        cur = self._conn.execute(sql, params)
        try:
            return cur.fetchone()
        finally:
            cur.close()

    def query_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        cur = self._conn.execute(sql, params)
        try:
            return cur.fetchall()
        finally:
            cur.close()

    @property
    def in_transaction(self) -> bool:
        """True while the outermost ``transaction()`` block is active."""
        return self._txn_depth > 0

    def add_rollback_callback(self, callback: Callable[[], None]) -> None:
        """Register an undo action for the open outer transaction.

        Callers that keep additional in-memory state in sync with SQLite
        (e.g. the SMAS runtime index) arm an undo here right after their
        in-memory write: if the outer transaction rolls back - for any
        reason - the undo runs after the SQLite ROLLBACK and reconciles
        the in-memory state with the authoritative store. Callbacks run
        in LIFO order; they are dropped on commit.
        """
        if not self.in_transaction:
            return
        self._txn_undos.append(callback)

    def _run_txn_undos(self) -> None:
        """Execute pending undos (LIFO) after a rollback; never raises."""
        while self._txn_undos:
            callback = self._txn_undos.pop()
            try:
                callback()
            except Exception:  # defensive: undos must never mask failures
                pass

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Run a block inside one explicit transaction.

        COMMIT on success; ROLLBACK and re-raise on any error, so
        multi-step writes never leave partially applied state
        (spec section 9.2: imports must not break references by
        partial success - the same guarantee applies to all writes).

        Reentrant with rollback-only semantics:

        - nested ``transaction()`` calls join the outermost transaction
          (no-op inside), so bulk callers may wrap many service calls in
          one transaction while each service call keeps transactional
          semantics when invoked standalone;
        - if an inner block raises, the exception propagates AND the
          outer transaction is marked rollback-only: when the outermost
          block later exits, the transaction is rolled back - even if
          some intermediate caller swallowed the exception. If the
          exception reaches the outer block directly, it is re-raised
          after rollback as usual. A "clean" exit with the rollback-only
          flag set raises :class:`TransactionRolledBackError` instead of
          committing, so no caller can mistake a doomed bulk write for a
          successful one.
        """
        if self._txn_depth > 0:
            self._txn_depth += 1
            try:
                yield
            except BaseException:
                self._txn_rollback_only = True
                raise
            finally:
                self._txn_depth -= 1
            return
        self._conn.execute("BEGIN IMMEDIATE")
        self._txn_depth = 1
        try:
            yield
        except BaseException:
            self._txn_depth = 0
            self._txn_rollback_only = False
            try:
                self._conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            self._run_txn_undos()
            raise
        finally:
            self._txn_depth = 0
        if self._txn_rollback_only:
            self._txn_depth = 0
            self._txn_rollback_only = False
            self._conn.execute("ROLLBACK")
            self._run_txn_undos()
            raise TransactionRolledBackError()
        self._conn.execute("COMMIT")
        self._txn_undos.clear()

    def close(self) -> None:
        try:
            self._conn.close()
        except sqlite3.Error:
            pass

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

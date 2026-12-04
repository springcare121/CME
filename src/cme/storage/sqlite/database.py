"""SQLite connection wrapper: schema bootstrap, query helpers and transactions.

The wrapper is intentionally thin: it opens a connection, enables
foreign keys, creates the schema if needed, and provides explicit
transactions. Domain rules live in the service layer, never here.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from cme.core.exceptions import StorageError
from cme.storage.sqlite.schema import SCHEMA_VERSION, get_schema_statements


class Database:
    """A single-connection SQLite wrapper for one CME store."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._txn_depth = 0
        try:
            self._conn = sqlite3.connect(path, isolation_level=None)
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
            self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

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

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Run a block inside one explicit transaction.

        COMMIT on success; ROLLBACK and re-raise on any error, so
        multi-step writes never leave partially applied state
        (spec section 9.2: imports must not break references by
        partial success - the same guarantee applies to all writes).

        Reentrant: nested ``transaction()`` calls join the outermost
        transaction (no-op inside); an inner exception rolls the whole
        outer transaction back. This lets callers batch many service
        calls into one bulk transaction (e.g. ingestion) while each
        service call keeps its own transactional semantics when invoked
        standalone.
        """
        if self._txn_depth > 0:
            self._txn_depth += 1
            try:
                yield
            finally:
                self._txn_depth -= 1
            return
        self._conn.execute("BEGIN IMMEDIATE")
        self._txn_depth = 1
        try:
            yield
        except BaseException:
            try:
                self._conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        else:
            self._conn.execute("COMMIT")
        finally:
            self._txn_depth = 0

    def close(self) -> None:
        try:
            self._conn.close()
        except sqlite3.Error:
            pass

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

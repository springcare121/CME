"""Shared repository helpers: JSON (de)serialization and sqlite error mapping."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from cme.core.exceptions import (
    CMEError,
    CMEValidationError,
    ConstraintViolationError,
    DuplicateError,
    ReferenceIntegrityError,
    StorageError,
)
from cme.storage.sqlite.database import Database


def dumps(value: Any) -> str:
    """Serialize a JSON-compatible value to a compact text column."""
    return json.dumps(value, ensure_ascii=False)


def loads(value: str | None, default: Any) -> Any:
    """Deserialize a JSON text column; ``None`` yields the default."""
    if value is None:
        return default
    return json.loads(value)


class BaseRepository:
    """Base class for all entity repositories.

    Repositories only persist and query rows; they never implement
    business rules. sqlite errors are translated into the CME exception
    hierarchy so callers always see ``CMEError`` subclasses.
    """

    entity_name: str = "object"

    def __init__(self, db: Database) -> None:
        self._db = db

    @property
    def database(self) -> Database:
        """Underlying Database handle (for service-managed transactions)."""
        return self._db

    def _execute(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        try:
            return self._db.execute(sql, params)
        except CMEError:
            raise
        except sqlite3.Error as exc:
            raise self._map_sqlite_error(exc) from exc

    def _query_one(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Row | None:
        try:
            cur = self._db.execute(sql, params)
            try:
                return cur.fetchone()
            finally:
                cur.close()
        except CMEError:
            raise
        except sqlite3.Error as exc:
            raise self._map_sqlite_error(exc) from exc

    def _query_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        try:
            cur = self._db.execute(sql, params)
            try:
                return cur.fetchall()
            finally:
                cur.close()
        except CMEError:
            raise
        except sqlite3.Error as exc:
            raise self._map_sqlite_error(exc) from exc

    def _map_sqlite_error(self, exc: sqlite3.Error) -> CMEError:
        """Translate sqlite errors into domain exceptions (spec 8.2)."""
        if isinstance(exc, sqlite3.IntegrityError):
            message = str(exc)
            if "FOREIGN KEY" in message:
                return ReferenceIntegrityError(
                    f"{self.entity_name}: reference to a missing object "
                    f"(database foreign-key constraint failed)"
                )
            if "UNIQUE" in message:
                return DuplicateError(
                    f"{self.entity_name}: uniqueness constraint violated"
                )
            if "CHECK" in message:
                return CMEValidationError(
                    f"{self.entity_name}: database check constraint failed"
                )
            return ConstraintViolationError(
                f"{self.entity_name}: integrity error ({message})"
            )
        return StorageError(
            f"database error while handling {self.entity_name}: {exc}"
        )

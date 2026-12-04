"""Shared plumbing for the three P5 interfaces: CLI / HTTP API / MCP.

Spec 11: "三种接口共享统一服务层" - the interfaces are thin adapters over
the SAME service layer exposed by :class:`cme.engine.CognitiveMemoryEngine`:

- they never import the storage layer (enforced by an architecture
  guard test);
- they never implement business rules of their own;
- they share this module for engine lifecycle, JSON serialization and
  uniform error payloads, so one operation yields one identical
  result / error shape through every interface (spec 15.2-11).
"""

from __future__ import annotations

import dataclasses
from contextlib import contextmanager
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from cme.core.exceptions import CMEError

DEFAULT_DB_PATH = "cme.db"
DB_ENV_VAR = "CME_DB"


def resolve_db_path(db: str | Path | None) -> str:
    """Resolve the store path: explicit option > env var > ./cme.db."""
    if db is not None and str(db) != "":
        return str(db)
    import os

    env = os.environ.get(DB_ENV_VAR)
    if env:
        return env
    return DEFAULT_DB_PATH


@contextmanager
def open_engine(db_path: str | Path):
    """Open one engine for one interface call, always close it.

    Importing the engine (not the storage layer) keeps the single
    write-entry-point rule intact: interfaces see services only.
    """
    from cme.engine import CognitiveMemoryEngine

    engine = CognitiveMemoryEngine(db_path)
    try:
        yield engine
    finally:
        engine.close()


def dump_jsonable(value: Any) -> Any:
    """Convert services/models to plain JSON-serializable structures.

    Shared by all three interfaces so the SAME object always renders
    the SAME JSON through CLI, HTTP and MCP.
    """
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dump_jsonable(dataclasses.asdict(value))
    if isinstance(value, dict):
        return {dump_jsonable(k): dump_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [dump_jsonable(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    return str(value)


def error_payload(exc: BaseException) -> dict:
    """Uniform error envelope shared by CLI / HTTP / MCP.

    CME errors carry a stable ``code`` (cme.core.exceptions); anything
    else is classified without leaking internals.
    """
    if isinstance(exc, CMEError):
        return {"error": {"code": exc.code, "message": exc.message}}
    if isinstance(exc, ValidationError):
        return {"error": {"code": "validation_error", "message": str(exc)}}
    if isinstance(exc, FileNotFoundError):
        return {"error": {"code": "not_found", "message": str(exc)}}
    if isinstance(exc, (ValueError, TypeError)):
        return {"error": {"code": "invalid_argument", "message": str(exc)}}
    if isinstance(exc, OSError):
        return {"error": {"code": "io_error", "message": str(exc)}}
    return {"error": {"code": "internal_error", "message": str(exc)}}


__all__ = [
    "DEFAULT_DB_PATH",
    "DB_ENV_VAR",
    "dump_jsonable",
    "error_payload",
    "open_engine",
    "resolve_db_path",
]

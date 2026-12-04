"""P5 interface layer: CLI / HTTP API / MCP Server adapters.

Thin adapters over the shared service layer (see ``common.py``) - no
business logic, no storage imports.
"""

from cme.interfaces.common import (
    DEFAULT_DB_PATH,
    DB_ENV_VAR,
    dump_jsonable,
    error_payload,
    open_engine,
    resolve_db_path,
)

__all__ = [
    "DEFAULT_DB_PATH",
    "DB_ENV_VAR",
    "dump_jsonable",
    "error_payload",
    "open_engine",
    "resolve_db_path",
]

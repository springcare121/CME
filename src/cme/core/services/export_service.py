"""JSON export service (P5.4, spec 9.1).

Export serializes the AUTHORITATIVE SQLite store - never the runtime
SMAS posting list (spec: the index is a rebuildable projection, it is
not exported). Every object keeps its original IDs and references, so
an export is a faithful, tool-readable snapshot of the memory
(``cme-json`` format, version 1.0).

Reads go through repositories; export never writes, so it is safe to
run against a live store.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cme.core.models.utils import utc_now

FORMAT_NAME = "cme-json"
FORMAT_VERSION = "1.0"

#: Top-level keys of the ``data`` payload, in dependency order.
#: An exporter SHOULD write them in this order; an importer MUST NOT
#: depend on it (it re-derives the order itself).
DATA_SECTIONS = (
    "anchors",
    "events",
    "relations",
    "paths",
    "path_nodes",
    "path_versions",
    "gaps",
)


def _dump(obj: Any) -> dict[str, Any]:
    return obj.model_dump(mode="json")


class ExportService:
    """Full-store JSON export (``cme-json`` v1.0)."""

    def __init__(self, *, anchors, events, relations, paths, nodes, versions, gaps):
        self._anchors = anchors
        self._events = events
        self._relations = relations
        self._paths = paths
        self._nodes = nodes
        self._versions = versions
        self._gaps = gaps

    # ------------------------------------------------------------------
    def payload(self) -> dict[str, Any]:
        """Build the full export payload (JSON-serializable dict)."""
        return {
            "format": FORMAT_NAME,
            "format_version": FORMAT_VERSION,
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "data": {
                "anchors": [_dump(a) for a in self._anchors.list_all()],
                "events": [_dump(e) for e in self._events.iter_all_models()],
                "relations": [
                    _dump(r)
                    for r in self._relations.list()
                ],
                "paths": [_dump(p) for p in self._paths.list_all()],
                "path_nodes": [_dump(n) for n in self._nodes.list_all()],
                "path_versions": [
                    _dump(v) for v in self._versions.list_all()
                ],
                "gaps": [_dump(g) for g in self._gaps.list_all()],
            },
        }

    def to_file(self, dest: str | Path) -> dict[str, Any]:
        """Write the export to ``dest`` as JSON; returns the payload.

        Written to a temp file first and atomically renamed, so an
        interrupted export never leaves a truncated snapshot that
        looks complete.
        """
        import json
        import os

        payload = self.payload()
        dest = str(dest)
        tmp = dest + ".tmp-cme-export"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, dest)
        return payload

    # ------------------------------------------------------------------
    @staticmethod
    def format_version() -> str:
        return FORMAT_VERSION

"""Repository for PathVersion snapshots (spec section 3.4.3).

Snapshots are immutable: this repository only supports insert and read
operations. Old versions are never overwritten in place (spec 3.4.7-7).
"""

from __future__ import annotations

from cme.core.exceptions import NotFoundError
from cme.core.models.path_node import PathNode  # noqa: F401 (re-export convenience)
from cme.core.models.path_version import PathEdge, PathVersion
from cme.core.models.utils import parse_dt, to_iso_z
from cme.storage.repositories.base import BaseRepository, dumps, loads


class PathVersionRepository(BaseRepository):
    entity_name = "PathVersion"

    def insert(self, version: PathVersion) -> None:
        self._execute(
            """
            INSERT INTO path_versions (
                path_version_id, path_id, version, node_ids,
                additional_node_ids, path_edges, annotation, created_at
            ) VALUES (?,?,?,?,?,?,?,?)
            """,
            (
                version.path_version_id,
                version.path_id,
                version.version,
                dumps(version.node_ids),
                dumps(version.additional_node_ids),
                dumps([edge.model_dump(mode="json") for edge in version.path_edges]),
                version.annotation,
                to_iso_z(version.created_at),
            ),
        )

    def get(self, path_id: str, version: int) -> PathVersion | None:
        row = self._query_one(
            "SELECT * FROM path_versions WHERE path_id = ? AND version = ?",
            (path_id, version),
        )
        return self._to_model(row) if row is not None else None

    def get_by_id(self, path_version_id: str) -> PathVersion | None:
        row = self._query_one(
            "SELECT * FROM path_versions WHERE path_version_id = ?",
            (path_version_id,),
        )
        return self._to_model(row) if row is not None else None

    def get_or_fail(self, path_id: str, version: int) -> PathVersion:
        snapshot = self.get(path_id, version)
        if snapshot is None:
            raise NotFoundError(
                "PathVersion", f"{path_id}#v{version}"
            )
        return snapshot

    def list_all(self) -> list[PathVersion]:
        rows = self._query_all(
            "SELECT * FROM path_versions ORDER BY path_id, version"
        )
        return [self._to_model(row) for row in rows]

    def list_for_path(self, path_id: str) -> list[PathVersion]:
        rows = self._query_all(
            "SELECT * FROM path_versions WHERE path_id = ? ORDER BY version",
            (path_id,),
        )
        return [self._to_model(row) for row in rows]

    def node_in_any_version(self, path_id: str, node_id: str) -> bool:
        """True if the node appears in any snapshot (trunk or additional) of the path."""
        pattern = f'%"{node_id}"%'
        row = self._query_one(
            "SELECT 1 FROM path_versions WHERE path_id = ? "
            "AND (node_ids LIKE ? OR additional_node_ids LIKE ?) LIMIT 1",
            (path_id, pattern, pattern),
        )
        return row is not None

    def _to_model(self, row) -> PathVersion:
        edges_raw = loads(row["path_edges"], [])
        return PathVersion(
            path_version_id=row["path_version_id"],
            path_id=row["path_id"],
            version=row["version"],
            node_ids=loads(row["node_ids"], []),
            additional_node_ids=loads(row["additional_node_ids"], []),
            path_edges=[PathEdge.model_validate(edge) for edge in edges_raw],
            annotation=row["annotation"],
            created_at=parse_dt(row["created_at"]),
        )

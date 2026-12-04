"""Repository for the Path Registry (logical path identities)."""

from __future__ import annotations

from cme.core.exceptions import NotFoundError
from cme.core.models.path import LogicalPath
from cme.core.models.utils import parse_dt, to_iso_z
from cme.storage.repositories.base import BaseRepository


class PathRepository(BaseRepository):
    entity_name = "LogicalPath"

    def insert(self, path: LogicalPath) -> None:
        self._execute(
            """
            INSERT INTO paths (
                path_id, name, description, current_version, status, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?)
            """,
            (
                path.path_id,
                path.name,
                path.description,
                path.current_version,
                path.status.value,
                to_iso_z(path.created_at),
                to_iso_z(path.updated_at),
            ),
        )

    def get(self, path_id: str) -> LogicalPath | None:
        row = self._query_one("SELECT * FROM paths WHERE path_id = ?", (path_id,))
        return self._to_model(row) if row is not None else None

    def get_or_fail(self, path_id: str) -> LogicalPath:
        path = self.get(path_id)
        if path is None:
            raise NotFoundError("LogicalPath", path_id)
        return path

    def list_all(self) -> list[LogicalPath]:
        """All paths, stable order (gap detection iterates the registry)."""
        rows = self._query_all("SELECT * FROM paths ORDER BY path_id")
        return [self._to_model(row) for row in rows]

    def update(self, path: LogicalPath) -> None:
        self._execute(
            """
            UPDATE paths SET
                name = ?, description = ?, current_version = ?, status = ?, updated_at = ?
            WHERE path_id = ?
            """,
            (
                path.name,
                path.description,
                path.current_version,
                path.status.value,
                to_iso_z(path.updated_at),
                path.path_id,
            ),
        )

    def _to_model(self, row) -> LogicalPath:
        return LogicalPath(
            path_id=row["path_id"],
            name=row["name"],
            description=row["description"],
            current_version=row["current_version"],
            status=row["status"],
            created_at=parse_dt(row["created_at"]),
            updated_at=parse_dt(row["updated_at"]),
        )

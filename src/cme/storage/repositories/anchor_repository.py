"""Repository for the Global Anchor Pool."""

from __future__ import annotations

from cme.core.exceptions import NotFoundError
from cme.core.models.anchor import GlobalAnchor
from cme.core.models.utils import parse_dt, to_iso_z
from cme.storage.repositories.base import BaseRepository, dumps, loads


class AnchorRepository(BaseRepository):
    entity_name = "GlobalAnchor"

    def insert(self, anchor: GlobalAnchor) -> None:
        self._execute(
            """
            INSERT INTO anchors (
                anchor_id, anchor_type, name, definition, aliases,
                parent_anchor_ids, related_anchor_ids, status, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                anchor.anchor_id,
                anchor.anchor_type.value,
                anchor.name,
                anchor.definition,
                dumps(anchor.aliases),
                dumps(anchor.parent_anchor_ids),
                dumps(anchor.related_anchor_ids),
                anchor.status.value,
                to_iso_z(anchor.created_at),
                to_iso_z(anchor.updated_at),
            ),
        )

    def get(self, anchor_id: str) -> GlobalAnchor | None:
        row = self._query_one(
            "SELECT * FROM anchors WHERE anchor_id = ?", (anchor_id,)
        )
        return self._to_model(row) if row is not None else None

    def get_or_fail(self, anchor_id: str) -> GlobalAnchor:
        anchor = self.get(anchor_id)
        if anchor is None:
            raise NotFoundError("GlobalAnchor", anchor_id)
        return anchor

    def list_all(self) -> list[GlobalAnchor]:
        rows = self._query_all("SELECT * FROM anchors ORDER BY anchor_id")
        return [self._to_model(row) for row in rows]

    def exists(self, anchor_id: str) -> bool:
        return (
            self._query_one(
                "SELECT 1 FROM anchors WHERE anchor_id = ?", (anchor_id,)
            )
            is not None
        )

    def update(self, anchor: GlobalAnchor) -> None:
        self._execute(
            """
            UPDATE anchors SET
                anchor_type = ?, name = ?, definition = ?, aliases = ?,
                parent_anchor_ids = ?, related_anchor_ids = ?, status = ?, updated_at = ?
            WHERE anchor_id = ?
            """,
            (
                anchor.anchor_type.value,
                anchor.name,
                anchor.definition,
                dumps(anchor.aliases),
                dumps(anchor.parent_anchor_ids),
                dumps(anchor.related_anchor_ids),
                anchor.status.value,
                to_iso_z(anchor.updated_at),
                anchor.anchor_id,
            ),
        )

    def name_exists(
        self, anchor_type: str, name: str, exclude_id: str | None = None
    ) -> bool:
        sql = "SELECT 1 FROM anchors WHERE anchor_type = ? AND name = ?"
        params: list[object] = [anchor_type, name]
        if exclude_id is not None:
            sql += " AND anchor_id <> ?"
            params.append(exclude_id)
        return self._query_one(sql, tuple(params)) is not None

    def find_by_name(self, anchor_type: str, name: str):
        row = self._query_one(
            "SELECT * FROM anchors WHERE anchor_type = ? AND name = ?",
            (anchor_type, name),
        )
        return None if row is None else self._to_model(row)

    def search(
        self,
        *,
        query: str | None = None,
        anchor_type: str | None = None,
        status: str | None = None,
    ) -> list[GlobalAnchor]:
        """Find anchors by type/status and by a substring in name, definition or aliases.

        This is a basic substring search for P1. The multidimensional
        associative discovery mechanism (SMAS) arrives in P2 and will
        not change anchor semantics.
        """
        sql = "SELECT * FROM anchors WHERE 1 = 1"
        params: list[object] = []
        if anchor_type is not None:
            sql += " AND anchor_type = ?"
            params.append(anchor_type)
        if status is not None:
            sql += " AND status = ?"
            params.append(status)
        if query:
            needle = query.lower()
            sql += (
                " AND (instr(lower(name), ?) > 0"
                " OR instr(lower(definition), ?) > 0"
                " OR instr(lower(aliases), ?) > 0)"
            )
            params.extend([needle, needle, needle])
        sql += " ORDER BY name COLLATE NOCASE, anchor_id"
        rows = self._query_all(sql, tuple(params))
        return [self._to_model(row) for row in rows]

    def iter_anchor_types(self):
        """Stream (anchor_id, anchor_type) for all anchors (SMAS rebuild).

        anchor_type is immutable per anchor id, so consumers may cache the
        mapping for the lifetime of the process.
        """
        for row in self._query_all(
            "SELECT anchor_id, anchor_type FROM anchors ORDER BY anchor_id"
        ):
            yield row["anchor_id"], row["anchor_type"]

    def _to_model(self, row) -> GlobalAnchor:
        return GlobalAnchor(
            anchor_id=row["anchor_id"],
            anchor_type=row["anchor_type"],
            name=row["name"],
            definition=row["definition"],
            aliases=loads(row["aliases"], []),
            parent_anchor_ids=loads(row["parent_anchor_ids"], []),
            related_anchor_ids=loads(row["related_anchor_ids"], []),
            status=row["status"],
            created_at=parse_dt(row["created_at"]),
            updated_at=parse_dt(row["updated_at"]),
        )

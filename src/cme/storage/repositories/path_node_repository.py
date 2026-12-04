"""Repository for the Path Node Pool (spec section 3.3)."""

from __future__ import annotations

from cme.core.exceptions import NotFoundError
from cme.core.models.path_node import PathNode
from cme.core.models.utils import parse_dt, to_iso_z
from cme.storage.repositories.base import BaseRepository, dumps, loads


class PathNodeRepository(BaseRepository):
    entity_name = "PathNode"

    def insert(self, node: PathNode) -> None:
        self._execute(
            """
            INSERT INTO path_nodes (
                node_id, path_id, event_id, anchor_ids, chain_annotation, created_at
            ) VALUES (?,?,?,?,?,?)
            """,
            (
                node.node_id,
                node.path_id,
                node.event_id,
                dumps(node.anchor_ids),
                node.chain_annotation,
                to_iso_z(node.created_at),
            ),
        )

    def get(self, node_id: str) -> PathNode | None:
        row = self._query_one(
            "SELECT * FROM path_nodes WHERE node_id = ?", (node_id,)
        )
        return self._to_model(row) if row is not None else None

    def get_or_fail(self, node_id: str) -> PathNode:
        node = self.get(node_id)
        if node is None:
            raise NotFoundError("PathNode", node_id)
        return node

    def update(self, node: PathNode) -> None:
        """Persist mutable node fields (annotation / anchors).

        The service layer blocks updates once a node is referenced by a
        path version snapshot (spec 3.4.7), so snapshots stay stable.
        """
        self._execute(
            """
            UPDATE path_nodes SET anchor_ids = ?, chain_annotation = ?
            WHERE node_id = ?
            """,
            (dumps(node.anchor_ids), node.chain_annotation, node.node_id),
        )

    def list_for_path(self, path_id: str) -> list[PathNode]:
        rows = self._query_all(
            "SELECT * FROM path_nodes WHERE path_id = ? ORDER BY created_at, node_id",
            (path_id,),
        )
        return [self._to_model(row) for row in rows]

    def list_for_event(self, event_id: str) -> list[PathNode]:
        """All nodes (across all paths) that reference one event."""
        rows = self._query_all(
            "SELECT * FROM path_nodes WHERE event_id = ? ORDER BY path_id, created_at, node_id",
            (event_id,),
        )
        return [self._to_model(row) for row in rows]

    def list_all(self) -> list[PathNode]:
        rows = self._query_all("SELECT * FROM path_nodes ORDER BY node_id")
        return [self._to_model(row) for row in rows]

    def list_for_path_and_event(self, path_id: str, event_id: str) -> list[PathNode]:
        rows = self._query_all(
            "SELECT * FROM path_nodes WHERE path_id = ? AND event_id = ? "
            "ORDER BY created_at, node_id",
            (path_id, event_id),
        )
        return [self._to_model(row) for row in rows]

    def _to_model(self, row) -> PathNode:
        return PathNode(
            node_id=row["node_id"],
            path_id=row["path_id"],
            event_id=row["event_id"],
            anchor_ids=loads(row["anchor_ids"], []),
            chain_annotation=row["chain_annotation"],
            created_at=parse_dt(row["created_at"]),
        )

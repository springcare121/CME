"""Repository for event relations (the global relation store, spec 3.2.6)."""

from __future__ import annotations

from cme.core.exceptions import NotFoundError
from cme.core.models.event_relation import EventRelation
from cme.core.models.utils import parse_dt, to_iso_z
from cme.storage.repositories.base import BaseRepository, dumps, loads


class EventRelationRepository(BaseRepository):
    entity_name = "EventRelation"

    def insert(self, relation: EventRelation) -> None:
        self._execute(
            """
            INSERT INTO event_relations (
                relation_id, relation_type, from_event_id, to_event_id,
                source, confirmation_status, evidence, annotation,
                confirmed_by, confirmed_at, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                relation.relation_id,
                relation.relation_type.value,
                relation.from_event_id,
                relation.to_event_id,
                relation.source.value,
                relation.confirmation_status.value,
                dumps(relation.evidence),
                relation.annotation,
                relation.confirmed_by,
                to_iso_z(relation.confirmed_at) if relation.confirmed_at else None,
                to_iso_z(relation.created_at),
                to_iso_z(relation.updated_at),
            ),
        )

    def get(self, relation_id: str) -> EventRelation | None:
        row = self._query_one(
            "SELECT * FROM event_relations WHERE relation_id = ?", (relation_id,)
        )
        return self._to_model(row) if row is not None else None

    def get_or_fail(self, relation_id: str) -> EventRelation:
        relation = self.get(relation_id)
        if relation is None:
            raise NotFoundError("EventRelation", relation_id)
        return relation

    def update(self, relation: EventRelation) -> None:
        self._execute(
            """
            UPDATE event_relations SET
                source = ?, confirmation_status = ?, evidence = ?,
                annotation = ?, confirmed_by = ?, confirmed_at = ?, updated_at = ?
            WHERE relation_id = ?
            """,
            (
                relation.source.value,
                relation.confirmation_status.value,
                dumps(relation.evidence),
                relation.annotation,
                relation.confirmed_by,
                to_iso_z(relation.confirmed_at) if relation.confirmed_at else None,
                to_iso_z(relation.updated_at),
                relation.relation_id,
            ),
        )

    def find_by_triple(
        self, relation_type: str, from_event_id: str, to_event_id: str
    ) -> EventRelation | None:
        row = self._query_one(
            "SELECT * FROM event_relations WHERE relation_type = ? AND from_event_id = ? "
            "AND to_event_id = ?",
            (relation_type, from_event_id, to_event_id),
        )
        return self._to_model(row) if row is not None else None

    def list_for_event(
        self,
        event_id: str,
        *,
        direction: str = "both",
        relation_type: str | None = None,
    ) -> list[EventRelation]:
        """List relations involving an event.

        ``direction``: 'outgoing' (from_event_id), 'incoming'
        (to_event_id) or 'both'.
        """
        if direction == "outgoing":
            clause = "from_event_id = ?"
        elif direction == "incoming":
            clause = "to_event_id = ?"
        elif direction == "both":
            clause = "(from_event_id = ? OR to_event_id = ?)"
        else:
            raise ValueError(f"invalid direction: {direction!r}")
        sql = f"SELECT * FROM event_relations WHERE {clause}"
        params: list[object]
        if direction == "both":
            params = [event_id, event_id]
        else:
            params = [event_id]
        if relation_type is not None:
            sql += " AND relation_type = ?"
            params.append(relation_type)
        sql += " ORDER BY relation_id"
        rows = self._query_all(sql, tuple(params))
        return [self._to_model(row) for row in rows]

    def list(
        self,
        *,
        relation_type: str | None = None,
        confirmation_status: str | None = None,
    ) -> list[EventRelation]:
        sql = "SELECT * FROM event_relations WHERE 1 = 1"
        params: list[object] = []
        if relation_type is not None:
            sql += " AND relation_type = ?"
            params.append(relation_type)
        if confirmation_status is not None:
            sql += " AND confirmation_status = ?"
            params.append(confirmation_status)
        sql += " ORDER BY relation_id"
        rows = self._query_all(sql, tuple(params))
        return [self._to_model(row) for row in rows]

    def _to_model(self, row) -> EventRelation:
        return EventRelation(
            relation_id=row["relation_id"],
            relation_type=row["relation_type"],
            from_event_id=row["from_event_id"],
            to_event_id=row["to_event_id"],
            source=row["source"],
            confirmation_status=row["confirmation_status"],
            evidence=loads(row["evidence"], []),
            annotation=row["annotation"],
            confirmed_by=row["confirmed_by"],
            confirmed_at=parse_dt(row["confirmed_at"]) if row["confirmed_at"] else None,
            created_at=parse_dt(row["created_at"]),
            updated_at=parse_dt(row["updated_at"]),
        )

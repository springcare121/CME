"""Repository for the Cognitive Event Pool.

The ``anchor_ids`` association is stored in the ``event_anchors``
junction table; the ``supersedes_event_ids`` of the domain model are
stored as ``supersedes`` rows in ``event_relations`` (the authoritative
relation store) and reconstructed when an event is read.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

from cme.core.exceptions import NotFoundError
from cme.core.models.event import CognitiveEvent
from cme.core.models.utils import parse_dt, to_iso_z
from cme.core.smas.dimensions import SmasEntry
from cme.storage.repositories.base import BaseRepository, dumps, loads

_SUPERSEDES_TYPE = "supersedes"

# Stay far below SQLite's bound-variable limit for IN (...) batching.
_ID_CHUNK_SIZE = 500


class EventRepository(BaseRepository):
    entity_name = "CognitiveEvent"

    def insert(self, event: CognitiveEvent) -> None:
        self._execute(
            """
            INSERT INTO events (
                event_id, event_type, raw_content, normalized_content, source,
                occurred_at, recorded_at, context, lifecycle_status,
                validation_status, stance, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            self._row_values(event),
        )
        self._insert_anchor_links(event)

    def get(self, event_id: str) -> CognitiveEvent | None:
        row = self._query_one("SELECT * FROM events WHERE event_id = ?", (event_id,))
        if row is None:
            return None
        anchor_ids = [
            r["anchor_id"]
            for r in self._query_all(
                "SELECT anchor_id FROM event_anchors WHERE event_id = ? ORDER BY position",
                (event_id,),
            )
        ]
        supersedes = [
            r["to_event_id"]
            for r in self._query_all(
                "SELECT to_event_id FROM event_relations "
                "WHERE relation_type = ? AND from_event_id = ? ORDER BY relation_id",
                (_SUPERSEDES_TYPE, event_id),
            )
        ]
        return self._to_model(row, anchor_ids, supersedes)

    def get_or_fail(self, event_id: str) -> CognitiveEvent:
        event = self.get(event_id)
        if event is None:
            raise NotFoundError("CognitiveEvent", event_id)
        return event

    def get_by_ids(self, event_ids: Iterable[str]) -> list[CognitiveEvent]:
        """Load full event models for many ids (order preserved, unknown ids skipped).

        Used by SMAS phase 2 to make every query result traceable back to
        complete cognitive events.
        """
        ids: list[str] = []
        for event_id in event_ids:
            if event_id not in ids:
                ids.append(event_id)
        rows: list = []
        for start in range(0, len(ids), _ID_CHUNK_SIZE):
            chunk = ids[start : start + _ID_CHUNK_SIZE]
            placeholders = ",".join("?" * len(chunk))
            chunk_rows = self._query_all(
                f"SELECT * FROM events WHERE event_id IN ({placeholders})",
                tuple(chunk),
            )
            rows.extend(chunk_rows)
        by_id = {row["event_id"]: row for row in rows}
        ordered = [by_id[event_id] for event_id in ids if event_id in by_id]
        return self._assemble_many(ordered)

    def get_projection_map(
        self, event_ids: Iterable[str]
    ) -> dict[str, tuple[str, str, dict]]:
        """Lightweight event projection for SMAS ranking (no model assembly).

        Returns event_id -> (lifecycle_status, occurred_at ISO string,
        context dict). Carries exactly what candidate ranking needs after
        the posting-list stage: mutable status, timestamp filters and
        structured context checks, straight from the authoritative store
        (lifecycle is deliberately not an index dimension, spec 4.2-C).
        """
        ids: list[str] = list(dict.fromkeys(event_ids))
        projection: dict[str, tuple[str, str, dict]] = {}
        for start in range(0, len(ids), _ID_CHUNK_SIZE):
            chunk = ids[start : start + _ID_CHUNK_SIZE]
            placeholders = ",".join("?" * len(chunk))
            rows = self._query_all(
                "SELECT event_id, lifecycle_status, occurred_at, context "
                f"FROM events WHERE event_id IN ({placeholders})",
                tuple(chunk),
            )
            for row in rows:
                raw_context = row["context"]
                context = loads(raw_context, {})
                projection[row["event_id"]] = (
                    row["lifecycle_status"],
                    row["occurred_at"],
                    context,
                )
        return projection

    def exists(self, event_id: str) -> bool:
        return (
            self._query_one("SELECT 1 FROM events WHERE event_id = ?", (event_id,))
            is not None
        )

    def update(self, event: CognitiveEvent) -> None:
        """Persist the mutable subset of an event.

        Immutable identity fields (raw_content, event_type, source,
        occurred_at/recorded_at) are never written here - the service
        layer rejects attempts to change them (spec 3.2.4).
        """
        self._execute(
            """
            UPDATE events SET
                normalized_content = ?, context = ?, lifecycle_status = ?,
                validation_status = ?, stance = ?, updated_at = ?
            WHERE event_id = ?
            """,
            (
                event.normalized_content,
                dumps(event.context),
                event.lifecycle_status.value,
                event.validation_status.value if event.validation_status else None,
                event.stance.value if event.stance else None,
                to_iso_z(event.updated_at),
                event.event_id,
            ),
        )
        self._execute(
            "DELETE FROM event_anchors WHERE event_id = ?", (event.event_id,)
        )
        self._insert_anchor_links(event)

    def search(
        self,
        *,
        event_type: str | None = None,
        anchor_id: str | None = None,
        lifecycle_status: str | None = None,
        validation_status: str | None = None,
        occurred_after: Any = None,
        occurred_before: Any = None,
        query: str | None = None,
        limit: int | None = None,
    ) -> list[CognitiveEvent]:
        """Basic SQL filtering (plain event search).

        This stays independent from SMAS: results are plain events with
        no asserted relations between them.
        """
        sql = "SELECT e.* FROM events e"
        where: list[str] = []
        params: list[object] = []
        if anchor_id is not None:
            sql += " JOIN event_anchors ea ON ea.event_id = e.event_id"
            where.append("ea.anchor_id = ?")
            params.append(anchor_id)
        if event_type is not None:
            where.append("e.event_type = ?")
            params.append(event_type)
        if lifecycle_status is not None:
            where.append("e.lifecycle_status = ?")
            params.append(lifecycle_status)
        if validation_status is not None:
            where.append("e.validation_status = ?")
            params.append(validation_status)
        if occurred_after is not None:
            where.append("e.occurred_at >= ?")
            params.append(to_iso_z(occurred_after))
        if occurred_before is not None:
            where.append("e.occurred_at <= ?")
            params.append(to_iso_z(occurred_before))
        if query:
            needle = query.lower()
            where.append(
                "(instr(lower(e.raw_content), ?) > 0"
                " OR instr(lower(e.normalized_content), ?) > 0)"
            )
            params.extend([needle, needle])
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY e.occurred_at DESC, e.event_id"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        rows = self._query_all(sql, tuple(params))
        return self._assemble_many(rows)

    def iter_smas_entries(self) -> Iterator[SmasEntry]:
        """Stream lightweight projections of all events for SMAS rebuilds.

        Projects exactly the fields dimension extraction needs - no
        content, no supersedes reconstruction - so full index rebuilds
        stay linear and cheap. SQLite is the authoritative store; the
        runtime posting lists are always derivable from these rows
        (spec 4.6).
        """
        anchors: dict[str, list[str]] = {}
        for row in self._query_all(
            "SELECT event_id, anchor_id FROM event_anchors ORDER BY event_id, position"
        ):
            anchors.setdefault(row["event_id"], []).append(row["anchor_id"])

        for row in self._query_all(
            "SELECT event_id, event_type, source, context FROM events ORDER BY event_id"
        ):
            source = loads(row["source"], {})
            yield SmasEntry(
                event_id=row["event_id"],
                event_type=row["event_type"],
                source_type=source.get("source_type", ""),
                anchor_ids=tuple(anchors.get(row["event_id"], ())),
                context=loads(row["context"], {}),
            )

    def iter_all_models(self) -> Iterator[CognitiveEvent]:
        """Stream full event models in event_id order (export only).

        Assembles anchors + supersedes in BATCHES instead of one query
        per event, so a full-store export stays fast on large stores.
        """
        rows = self._query_all(
            "SELECT * FROM events ORDER BY event_id"
        )
        if not rows:
            return
        anchor_map: dict[str, list[str]] = {}
        for row in self._query_all(
            "SELECT event_id, anchor_id FROM event_anchors "
            "ORDER BY event_id, position"
        ):
            anchor_map.setdefault(row["event_id"], []).append(row["anchor_id"])
        supersedes_map: dict[str, list[str]] = {}
        for row in self._query_all(
            "SELECT from_event_id, to_event_id FROM event_relations "
            f"WHERE relation_type = ? ORDER BY from_event_id, relation_id",
            (_SUPERSEDES_TYPE,),
        ):
            supersedes_map.setdefault(row["from_event_id"], []).append(
                row["to_event_id"]
            )
        for row in rows:
            event_id = row["event_id"]
            yield self._to_model(
                row, anchor_map.get(event_id, []), supersedes_map.get(event_id, [])
            )

    def iter_lifecycle_scan(self) -> Iterator[tuple]:
        """Stream (event_id, event_type, lifecycle_status, validation_status,
        recorded_at) for every event - the exact projection gap rules need,
        without assembling full models.

        Gap detection is deterministic over store state; this scan is the
        rule input layer (spec 6.6 'input fields'), so it must stay a
        stable, documented shape.
        """
        for row in self._query_all(
            "SELECT event_id, event_type, lifecycle_status, validation_status, "
            "recorded_at FROM events ORDER BY event_id"
        ):
            yield (
                row["event_id"],
                row["event_type"],
                row["lifecycle_status"],
                row["validation_status"],
                row["recorded_at"],
            )

    def get_smas_entry(self, event_id: str) -> SmasEntry | None:
        """Single-event lightweight projection (index reconciliation undo).

        Returns None when the event is not in the authoritative store -
        exactly the information a post-rollback reconciliation needs to
        decide between "remove ghost postings" and "re-project the real
        (rolled-back) state of the event".
        """
        row = self._query_one(
            "SELECT event_id, event_type, source, context FROM events "
            "WHERE event_id = ?",
            (event_id,),
        )
        if row is None:
            return None
        anchor_rows = self._query_all(
            "SELECT anchor_id FROM event_anchors "
            "WHERE event_id = ? ORDER BY position",
            (event_id,),
        )
        source = loads(row["source"], {})
        return SmasEntry(
            event_id=row["event_id"],
            event_type=row["event_type"],
            source_type=source.get("source_type", ""),
            anchor_ids=tuple(a["anchor_id"] for a in anchor_rows),
            context=loads(row["context"], {}),
        )

    # ------------------------------------------------------------------
    # internals

    def _row_values(self, event: CognitiveEvent) -> tuple:
        return (
            event.event_id,
            event.event_type.value,
            event.raw_content,
            event.normalized_content,
            dumps(event.source.model_dump()),
            to_iso_z(event.occurred_at),
            to_iso_z(event.recorded_at),
            dumps(event.context),
            event.lifecycle_status.value,
            event.validation_status.value if event.validation_status else None,
            event.stance.value if event.stance else None,
            to_iso_z(event.created_at),
            to_iso_z(event.updated_at),
        )

    def _insert_anchor_links(self, event: CognitiveEvent) -> None:
        for position, anchor_id in enumerate(event.anchor_ids):
            self._execute(
                "INSERT INTO event_anchors (event_id, anchor_id, position) VALUES (?,?,?)",
                (event.event_id, anchor_id, position),
            )

    def _assemble_many(self, rows: list) -> list[CognitiveEvent]:
        """Assemble full event models (anchors + supersedes) for many rows."""
        event_ids = [row["event_id"] for row in rows]
        anchors: dict[str, list[str]] = {event_id: [] for event_id in event_ids}
        supersedes: dict[str, list[str]] = {event_id: [] for event_id in event_ids}
        if event_ids:
            for start in range(0, len(event_ids), _ID_CHUNK_SIZE):
                chunk = event_ids[start : start + _ID_CHUNK_SIZE]
                placeholders = ",".join("?" * len(chunk))
                for r in self._query_all(
                    "SELECT event_id, anchor_id FROM event_anchors "
                    f"WHERE event_id IN ({placeholders}) ORDER BY event_id, position",
                    tuple(chunk),
                ):
                    anchors[r["event_id"]].append(r["anchor_id"])
                for r in self._query_all(
                    "SELECT from_event_id, to_event_id FROM event_relations "
                    "WHERE relation_type = ? AND from_event_id IN "
                    f"({placeholders}) ORDER BY from_event_id, relation_id",
                    (_SUPERSEDES_TYPE, *chunk),
                ):
                    supersedes[r["from_event_id"]].append(r["to_event_id"])
        return [
            self._to_model(row, anchors[row["event_id"]], supersedes[row["event_id"]])
            for row in rows
        ]

    def _to_model(self, row, anchor_ids: list[str], supersedes: list[str]) -> CognitiveEvent:
        return CognitiveEvent(
            event_id=row["event_id"],
            event_type=row["event_type"],
            raw_content=row["raw_content"],
            normalized_content=row["normalized_content"],
            source=loads(row["source"], {}),
            occurred_at=parse_dt(row["occurred_at"]),
            recorded_at=parse_dt(row["recorded_at"]),
            anchor_ids=anchor_ids,
            context=loads(row["context"], {}),
            lifecycle_status=row["lifecycle_status"],
            validation_status=row["validation_status"],
            stance=row["stance"],
            supersedes_event_ids=supersedes,
            created_at=parse_dt(row["created_at"]),
            updated_at=parse_dt(row["updated_at"]),
        )

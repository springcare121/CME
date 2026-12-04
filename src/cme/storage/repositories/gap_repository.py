"""Repository for cognitive gaps (P4, spec section 6).

Pure persistence: the gap lifecycle and re-detection orchestration live
in the service layer. The UNIQUE index on (rule_id, rule_version,
trigger_signature) is the integrity backstop for the dedupe contract:
one gap per trigger per rule version - enforced by the database even if
a caller races the in-memory check.
"""

from __future__ import annotations

from cme.core.exceptions import NotFoundError
from cme.core.models.gap import CognitiveGap
from cme.core.models.utils import parse_dt, to_iso_z
from cme.storage.repositories.base import BaseRepository, dumps, loads


class GapRepository(BaseRepository):
    entity_name = "CognitiveGap"

    def insert(self, gap: CognitiveGap) -> None:
        self._execute(
            """
            INSERT INTO gaps (
                gap_id, gap_type, rule_id, rule_version, trigger_signature,
                status, source_event_ids, source_path_id, source_path_version,
                source_relation_id, missing_item, evidence,
                confirmation_question, annotation, resolution_event_ids,
                resolution_note, detected_at, resolved_at, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                gap.gap_id,
                gap.gap_type.value,
                gap.rule_id,
                gap.rule_version,
                gap.trigger_signature,
                gap.status.value,
                dumps(gap.source_event_ids),
                gap.source_path_id,
                gap.source_path_version,
                gap.source_relation_id,
                gap.missing_item,
                dumps(gap.evidence),
                gap.confirmation_question,
                gap.annotation,
                dumps(gap.resolution_event_ids),
                gap.resolution_note,
                to_iso_z(gap.detected_at),
                to_iso_z(gap.resolved_at) if gap.resolved_at else None,
                to_iso_z(gap.created_at),
                to_iso_z(gap.updated_at),
            ),
        )

    def get(self, gap_id: str) -> CognitiveGap | None:
        row = self._query_one("SELECT * FROM gaps WHERE gap_id = ?", (gap_id,))
        return self._to_model(row) if row is not None else None

    def get_or_fail(self, gap_id: str) -> CognitiveGap:
        gap = self.get(gap_id)
        if gap is None:
            raise NotFoundError("CognitiveGap", gap_id)
        return gap

    def update(self, gap: CognitiveGap) -> None:
        self._execute(
            """
            UPDATE gaps SET
                status = ?, annotation = ?, resolution_event_ids = ?,
                resolution_note = ?, resolved_at = ?, updated_at = ?
            WHERE gap_id = ?
            """,
            (
                gap.status.value,
                gap.annotation,
                dumps(gap.resolution_event_ids),
                gap.resolution_note,
                to_iso_z(gap.resolved_at) if gap.resolved_at else None,
                to_iso_z(gap.updated_at),
                gap.gap_id,
            ),
        )

    def list_all(self) -> list[CognitiveGap]:
        rows = self._query_all(
            "SELECT * FROM gaps ORDER BY rule_id, trigger_signature, gap_id"
        )
        return [self._to_model(row) for row in rows]

    def list(
        self,
        *,
        status: str | None = None,
        gap_type: str | None = None,
    ) -> list[CognitiveGap]:
        sql = "SELECT * FROM gaps WHERE 1 = 1"
        params: list[object] = []
        if status is not None:
            sql += " AND status = ?"
            params.append(status)
        if gap_type is not None:
            sql += " AND gap_type = ?"
            params.append(gap_type)
        sql += " ORDER BY rule_id, trigger_signature, gap_id"
        rows = self._query_all(sql, tuple(params))
        return [self._to_model(row) for row in rows]

    def _to_model(self, row) -> CognitiveGap:
        return CognitiveGap(
            gap_id=row["gap_id"],
            gap_type=row["gap_type"],
            rule_id=row["rule_id"],
            rule_version=row["rule_version"],
            trigger_signature=row["trigger_signature"],
            status=row["status"],
            source_event_ids=loads(row["source_event_ids"], []),
            source_path_id=row["source_path_id"],
            source_path_version=row["source_path_version"],
            source_relation_id=row["source_relation_id"],
            missing_item=row["missing_item"],
            evidence=loads(row["evidence"], []),
            confirmation_question=row["confirmation_question"],
            annotation=row["annotation"],
            resolution_event_ids=loads(row["resolution_event_ids"], []),
            resolution_note=row["resolution_note"],
            detected_at=parse_dt(row["detected_at"]),
            resolved_at=parse_dt(row["resolved_at"]) if row["resolved_at"] else None,
            created_at=parse_dt(row["created_at"]),
            updated_at=parse_dt(row["updated_at"]),
        )

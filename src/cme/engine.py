"""Engine facade: storage + services wired into one entry point.

CLI, HTTP API and MCP Server (P5) must go through these services -
never around them (spec 7.3, 15.2-11).

The runtime SMAS index lives next to the services: every write through
EventService keeps it incrementally consistent, and it is fully rebuilt
from SQLite (the authoritative store) when the engine is opened
(spec 4.6).
"""

from __future__ import annotations

from pathlib import Path

from cme.core.detection import GapDetector
from cme.core.services.anchor_service import AnchorService
from cme.core.services.event_service import EventService
from cme.core.services.export_service import ExportService
from cme.core.services.gap_service import GapService
from cme.core.services.import_service import ImportService
from cme.core.services.path_service import PathService
from cme.core.services.relation_service import RelationService
from cme.core.smas import PostingListIndex, SmasService
from cme.storage.repositories import (
    AnchorRepository,
    EventRelationRepository,
    EventRepository,
    GapRepository,
    PathNodeRepository,
    PathRepository,
    PathVersionRepository,
)
from cme.storage.sqlite.database import Database


class CognitiveMemoryEngine:
    """A CME Core instance over one local store (SQLite).

    Example:
        engine = CognitiveMemoryEngine("cme.db")
        anchor = engine.anchors.create_anchor(anchor_type="topic", name="X")
        event = engine.events.create_event(event_type="observation", raw_content="...")
        result = engine.smas.query(SmasQuery(include=[("anchor:topic", anchor.anchor_id)]))
    """

    def __init__(self, db_path: str | Path = "cme.db") -> None:
        self._db = Database(str(db_path))
        anchor_repo = AnchorRepository(self._db)
        event_repo = EventRepository(self._db)
        relation_repo = EventRelationRepository(self._db)
        path_repo = PathRepository(self._db)
        node_repo = PathNodeRepository(self._db)
        version_repo = PathVersionRepository(self._db)

        smas_index = PostingListIndex()
        self.smas: SmasService = SmasService(
            smas_index, event_repo, anchor_repo, database=self._db
        )

        self.anchors: AnchorService = AnchorService(anchor_repo)
        self.events: EventService = EventService(
            event_repo, anchor_repo, relation_repo, smas=self.smas
        )
        self.relations: RelationService = RelationService(relation_repo, event_repo)
        self.paths: PathService = PathService(
            path_repo, node_repo, version_repo, event_repo, anchor_repo
        )
        gap_repo = GapRepository(self._db)
        detector = GapDetector(
            events=event_repo,
            relations=relation_repo,
            paths=path_repo,
            versions=version_repo,
            nodes=node_repo,
        )
        self.gaps: GapService = GapService(gap_repo, detector, event_repo)
        self.exporter: ExportService = ExportService(
            anchors=anchor_repo,
            events=event_repo,
            relations=relation_repo,
            paths=path_repo,
            nodes=node_repo,
            versions=version_repo,
            gaps=gap_repo,
        )
        self.importer: ImportService = ImportService(
            database=self._db,
            anchors=self.anchors,
            events=self.events,
            relations=self.relations,
            paths=self.paths,
            gaps=self.gaps,
            anchor_repo=anchor_repo,
            event_repo=event_repo,
            relation_repo=relation_repo,
            path_repo=path_repo,
            node_repo=node_repo,
            version_repo=version_repo,
            gap_repo=gap_repo,
        )

        # The runtime index is a cache over the persistent facts: rebuild
        # it from SQLite so a freshly opened engine is immediately queryable.
        self.smas.rebuild()

    @property
    def database(self) -> Database:
        return self._db

    @property
    def schema_version(self) -> int:
        """Schema version of the underlying store (read-only metadata)."""
        return self._db.schema_version

    # ------------------------------------------------------------------
    # P5 data management facade (spec 9): export / import / backup all
    # delegate to the services above; the engine itself never writes.
    # ------------------------------------------------------------------
    def export(self) -> dict:
        """Full-store export payload (``cme-json`` v1.0)."""
        return self.exporter.payload()

    def export_to(self, path) -> dict:
        """Write the export to a JSON file; returns the payload."""
        return self.exporter.to_file(path)

    def import_from(
        self,
        payload,
        *,
        strategy: str = "skip",
        source: str = "unspecified",
    ):
        """Import a ``cme-json`` payload or file path (two-phase)."""
        return self.importer.run(payload, strategy=strategy, source=source)

    def backup_to(self, path) -> None:
        """Consistent online backup of the SQLite store."""
        self._db.backup_to(str(path))

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "CognitiveMemoryEngine":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

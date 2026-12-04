"""Engine facade: storage + services wired into one entry point.

CLI, HTTP API and MCP Server (P5) must go through these services -
never around them (spec 7.3, 15.2-11).
"""

from __future__ import annotations

from pathlib import Path

from cme.core.services.anchor_service import AnchorService
from cme.core.services.event_service import EventService
from cme.core.services.path_service import PathService
from cme.core.services.relation_service import RelationService
from cme.storage.repositories import (
    AnchorRepository,
    EventRelationRepository,
    EventRepository,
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
    """

    def __init__(self, db_path: str | Path = "cme.db") -> None:
        self._db = Database(str(db_path))
        anchor_repo = AnchorRepository(self._db)
        event_repo = EventRepository(self._db)
        relation_repo = EventRelationRepository(self._db)
        path_repo = PathRepository(self._db)
        node_repo = PathNodeRepository(self._db)
        version_repo = PathVersionRepository(self._db)

        self.anchors: AnchorService = AnchorService(anchor_repo)
        self.events: EventService = EventService(event_repo, anchor_repo, relation_repo)
        self.relations: RelationService = RelationService(relation_repo, event_repo)
        self.paths: PathService = PathService(
            path_repo, node_repo, version_repo, event_repo, anchor_repo
        )

    @property
    def database(self) -> Database:
        return self._db

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "CognitiveMemoryEngine":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

"""Service layer for the Cognitive Event Pool (spec section 3.2).

Key rules implemented here:
- ``raw_content`` and other identity fields are immutable after
  creation (spec 3.2.4: original expressions must be preserved).
- Referenced anchors and superseded events must exist (spec 8.2).
- Creating an event with ``supersedes_event_ids`` flips the targets'
  lifecycle to ``superseded`` and stores mirrored ``supersedes``
  relations in the global relation store - atomically, in one
  transaction (spec 2.3, 3.2.5, 3.2.6).
- Events are independent of paths; one event may be referenced by many
  path nodes (spec 3.2.7).
- Every successful write keeps the runtime SMAS index in sync
  incrementally; the index itself is derivable from SQLite at any time
  (spec 4.6).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from cme.core.exceptions import DuplicateError, CMEValidationError, ImmutableError
from cme.core.models.event import CognitiveEvent, LifecycleStatus, SourceInfo
from cme.core.models.event_relation import (
    ConfirmationStatus,
    EventRelation,
    RelationSource,
    RelationType,
)
from cme.core.models.ids import IDPrefix, new_id, validate_id
from cme.core.models.utils import utc_now
from cme.core.services.common import build_model, ensure_ids_exist, enum_value
from cme.core.smas.service import SmasService
from cme.storage.repositories.anchor_repository import AnchorRepository
from cme.storage.repositories.event_relation_repository import (
    EventRelationRepository,
)
from cme.storage.repositories.event_repository import EventRepository

#: Fields that define an event's identity; never editable (spec 3.2.4).
_IMMUTABLE_FIELDS = frozenset(
    {
        "event_id",
        "event_type",
        "raw_content",
        "source",
        "occurred_at",
        "recorded_at",
        "created_at",
        "supersedes_event_ids",
    }
)
#: The only fields update_event may change.
_UPDATABLE_FIELDS = frozenset(
    {
        "normalized_content",
        "anchor_ids",
        "context",
        "lifecycle_status",
        "validation_status",
        "stance",
    }
)


class EventService:
    """Create, read, update and search cognitive events."""

    def __init__(
        self,
        events: EventRepository,
        anchors: AnchorRepository,
        relations: EventRelationRepository,
        smas: SmasService | None = None,
    ) -> None:
        self._events = events
        self._anchors = anchors
        self._relations = relations
        self._smas = smas

    def import_event(self, event: CognitiveEvent) -> CognitiveEvent:
        """Restore an exported event as-is (P5 import channel).

        Import restores recorded history; structural side effects are
        NOT recomputed: a superseded event keeps its exported
        lifecycle_status (no supersede flip), and supersedes relations
        are imported as data through their own import channel - one
        fact, one write path, restored not regenerated. The SMAS index
        IS maintained (incremental, consistent with create_event; if
        the surrounding import transaction rolls back, the registered
        undo reconciles it with the store - P2 rollback contract).
        """
        if self._events.exists(event.event_id):
            raise DuplicateError(
                f"CognitiveEvent {event.event_id} already exists; the importer "
                "must resolve ID conflicts before calling this method"
            )
        ensure_ids_exist(
            self._anchors.exists,
            event.anchor_ids,
            field="anchor_ids",
            entity="GlobalAnchor",
        )
        self._events.insert(event)
        if self._smas is not None:
            self._smas.index_event(event)
        return event

    def create_event(
        self,
        *,
        event_type: Any,
        raw_content: str,
        normalized_content: str | None = None,
        source: SourceInfo | dict[str, Any] | None = None,
        occurred_at: datetime | None = None,
        recorded_at: datetime | None = None,
        anchor_ids: list[str] | None = None,
        context: dict[str, Any] | None = None,
        lifecycle_status: LifecycleStatus | str = LifecycleStatus.ACTIVE,
        validation_status: Any = None,
        stance: Any = None,
        supersedes_event_ids: list[str] | None = None,
        event_id: str | None = None,
    ) -> CognitiveEvent:
        """Create a cognitive event.

        All structural changes caused by creation (lifecycle flip of
        superseded events + mirrored supersedes relations) happen in a
        single transaction, so the store never ends up half-updated.
        """
        event_id = event_id or new_id(IDPrefix.EVENT)
        validate_id(event_id, IDPrefix.EVENT, "CognitiveEvent")

        anchor_list = list(anchor_ids or [])
        ensure_ids_exist(
            self._anchors.exists,
            anchor_list,
            field="anchor_ids",
            entity="GlobalAnchor",
        )
        supersedes_list = list(supersedes_event_ids or [])
        ensure_ids_exist(
            self._events.exists,
            supersedes_list,
            field="supersedes_event_ids",
            entity="CognitiveEvent",
        )

        if isinstance(source, SourceInfo):
            source_data = source.model_dump()
        elif isinstance(source, dict):
            source_data = source
        else:
            source_data = {"source_type": "user_input"}

        event = build_model(
            CognitiveEvent,
            {
                "event_id": event_id,
                "event_type": event_type,
                "raw_content": raw_content,
                "normalized_content": normalized_content,
                "source": source_data,
                "occurred_at": occurred_at if occurred_at is not None else utc_now(),
                "recorded_at": recorded_at if recorded_at is not None else utc_now(),
                "anchor_ids": anchor_list,
                "context": context or {},
                "lifecycle_status": enum_value(lifecycle_status),
                "validation_status": validation_status,
                "stance": stance,
                "supersedes_event_ids": supersedes_list,
            },
        )

        with self._events.database.transaction():
            self._events.insert(event)
            for target_id in event.supersedes_event_ids:
                self._mark_superseded(target_id)
                self._mirror_supersedes(event.event_id, target_id)

        if self._smas is not None:
            self._smas.index_event(event)
        return event

    def get_event(self, event_id: str) -> CognitiveEvent:
        return self._events.get_or_fail(event_id)

    def update_event(self, event_id: str, **updates: Any) -> CognitiveEvent:
        """Update the mutable subset of an event; ``None`` values are not supported here.

        Use keyword arguments from ``_UPDATABLE_FIELDS`` only. Identity
        fields (raw_content, event_type, source, timestamps,
        supersedes_event_ids) are rejected: corrections belong in a new
        event that supersedes the old one (spec 3.2.4, 3.2.6).
        """
        invalid = set(updates) - _UPDATABLE_FIELDS
        if invalid:
            forbidden = sorted(invalid & _IMMUTABLE_FIELDS)
            if forbidden:
                raise ImmutableError(
                    "event fields cannot be updated after creation (they define the "
                    f"event's identity): {forbidden}; create a superseding event instead"
                )
            raise CMEValidationError(f"unknown event fields: {sorted(invalid)}")
        if not updates:
            return self.get_event(event_id)

        current = self.get_event(event_id)
        if "anchor_ids" in updates:
            ensure_ids_exist(
                self._anchors.exists,
                updates["anchor_ids"],
                field="anchor_ids",
                entity="GlobalAnchor",
            )
        data = current.model_dump()
        data.update(updates)
        data["updated_at"] = utc_now()
        updated = build_model(CognitiveEvent, data)
        self._events.update(updated)

        if self._smas is not None:
            # anchor_ids / context are mutable -> re-extract dimensions.
            # add() replaces the event's postings atomically.
            self._smas.index_event(updated)
        return updated

    def search_events(
        self,
        *,
        event_type: Any = None,
        anchor_id: str | None = None,
        lifecycle_status: Any = None,
        validation_status: Any = None,
        occurred_after: datetime | None = None,
        occurred_before: datetime | None = None,
        query: str | None = None,
        limit: int | None = None,
    ) -> list[CognitiveEvent]:
        """Basic SQL search over the event pool.

        Multidimensional associative queries live in SMAS
        (``engine.smas``); this method remains the plain, traceable SQL
        filter and never asserts logical relations between results.
        """
        return self._events.search(
            event_type=enum_value(event_type) if event_type is not None else None,
            anchor_id=anchor_id,
            lifecycle_status=enum_value(lifecycle_status)
            if lifecycle_status is not None
            else None,
            validation_status=enum_value(validation_status)
            if validation_status is not None
            else None,
            occurred_after=occurred_after,
            occurred_before=occurred_before,
            query=query,
            limit=limit,
        )

    def get_relations(self, event_id: str, *, direction: str = "both") -> list[EventRelation]:
        """All global relations involving an event."""
        self.get_event(event_id)
        return self._relations.list_for_event(event_id, direction=direction)

    # ------------------------------------------------------------------
    # internals

    def _mark_superseded(self, target_id: str) -> None:
        """Flip a superseded target's lifecycle_status to ``superseded`` (spec 3.2.5)."""
        target = self._events.get_or_fail(target_id)
        if target.lifecycle_status == LifecycleStatus.ACTIVE:
            data = target.model_dump()
            data["lifecycle_status"] = LifecycleStatus.SUPERSEDED.value
            data["updated_at"] = utc_now()
            self._events.update(build_model(CognitiveEvent, data))

    def _mirror_supersedes(self, event_id: str, target_id: str) -> None:
        """Store the ``supersedes`` relation in the global relation store (single source of truth).

        Idempotent: if an identical relation already exists, nothing is
        written.
        """
        existing = self._relations.find_by_triple(
            RelationType.SUPERSEDES.value, event_id, target_id
        )
        if existing is not None:
            return
        relation = build_model(
            EventRelation,
            {
                "relation_id": new_id(IDPrefix.EVENT_RELATION),
                "relation_type": RelationType.SUPERSEDES.value,
                "from_event_id": event_id,
                "to_event_id": target_id,
                "source": RelationSource.SYSTEM.value,
                "confirmation_status": ConfirmationStatus.CONFIRMED.value,
                "annotation": "auto-created from supersedes_event_ids",
            },
        )
        self._relations.insert(relation)

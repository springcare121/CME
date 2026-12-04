"""Service layer for event relations (spec sections 3.2.6, 2.3).

The relation store is the single authoritative location for global
relations between cognitive events. ``supersedes`` records are owned by
the event service (they mirror ``supersedes_event_ids``); creating them
here is rejected to keep exactly one write path per fact.
"""

from __future__ import annotations

from typing import Any

from cme.core.exceptions import (
    CMEValidationError,
    ConstraintViolationError,
    DuplicateError,
    ImmutableError,
    ReferenceIntegrityError,
)
from cme.core.models.event_relation import (
    ConfirmationStatus,
    EventRelation,
    RelationSource,
    RelationType,
)
from cme.core.models.ids import IDPrefix, new_id, validate_id
from cme.core.models.utils import utc_now
from cme.core.services.common import build_model, enum_value
from cme.storage.repositories.event_relation_repository import (
    EventRelationRepository,
)
from cme.storage.repositories.event_repository import EventRepository

#: Fields that define a relation's identity; never editable.
_IMMUTABLE_FIELDS = frozenset(
    {
        "relation_id",
        "relation_type",
        "from_event_id",
        "to_event_id",
        "created_at",
    }
)
#: The only fields update_relation may change. Confirmation status is
#: deliberately NOT here: promoting a candidate to confirmed is a
#: human-only step with its own single write path (``confirm``), so an
#: agent cannot smuggle its own judgement through the generic update
#: channel (spec 3.2.6; v1.0 confirmation boundary).
_UPDATABLE_FIELDS = frozenset({"evidence", "annotation", "source"})


class RelationService:
    """Create, read, update and list directed relations between events."""

    def __init__(
        self, relations: EventRelationRepository, events: EventRepository
    ) -> None:
        self._relations = relations
        self._events = events

    def import_relation(self, relation: EventRelation) -> EventRelation:
        """Restore an exported relation as-is (P5 import channel).

        Import restores recorded facts, so ``supersedes`` mirrors are
        allowed here (unlike create_relation): the mirror is part of
        the exported data and is restored, not regenerated - one fact,
        one write path. Triple uniqueness and endpoint existence are
        still enforced; confirmation_status and evidence are preserved
        untouched (spec 9.2: relations keep their confirmation state).
        """
        if self._relations.get(relation.relation_id) is not None:
            raise DuplicateError(
                f"EventRelation {relation.relation_id} already exists; the "
                "importer must resolve ID conflicts before calling this method"
            )
        for field in ("from_event_id", "to_event_id"):
            event_id = getattr(relation, field)
            if not self._events.exists(event_id):
                raise ReferenceIntegrityError(
                    f"{field} references missing CognitiveEvent: {event_id}"
                )
        if (
            self._relations.find_by_triple(
                relation.relation_type.value,
                relation.from_event_id,
                relation.to_event_id,
            )
            is not None
        ):
            raise DuplicateError(
                f"relation '{relation.relation_type.value}' from "
                f"{relation.from_event_id} to {relation.to_event_id} already "
                "exists"
            )
        self._relations.insert(relation)
        return relation

    def create_relation(
        self,
        *,
        relation_type: RelationType | str,
        from_event_id: str,
        to_event_id: str,
        source: RelationSource | str = RelationSource.USER,
        confirmation_status: ConfirmationStatus | str = (
            ConfirmationStatus.UNCONFIRMED
        ),
        evidence: list[str] | None = None,
        annotation: str | None = None,
        relation_id: str | None = None,
    ) -> EventRelation:
        """Create a directed relation between two existing events.

        Rules:
        - ``supersedes`` cannot be created here: it is owned by the
          event service (``supersedes_event_ids``); one fact, one write
          path.
        - ``causes`` requires explicit evidence or explicit
          confirmation - temporal order alone never implies causation
          (spec 3.2.6).
        - Candidate relations discovered by SMAS (P2) must be confirmed
          here (or by the user) before they count as established facts;
          this method is that explicit write path.
        """
        type_value = enum_value(relation_type)
        if type_value == RelationType.SUPERSEDES.value:
            raise ConstraintViolationError(
                "'supersedes' relations are managed by the event service: create the "
                "new event with supersedes_event_ids instead"
            )
        if not self._events.exists(from_event_id):
            raise ReferenceIntegrityError(
                f"from_event_id references missing CognitiveEvent: {from_event_id}"
            )
        if not self._events.exists(to_event_id):
            raise ReferenceIntegrityError(
                f"to_event_id references missing CognitiveEvent: {to_event_id}"
            )

        evidence_list = list(evidence or [])
        if (
            type_value == RelationType.CAUSES.value
            and enum_value(confirmation_status) != ConfirmationStatus.CONFIRMED.value
            and not evidence_list
        ):
            raise ConstraintViolationError(
                "a 'causes' relation requires explicit evidence or an explicit "
                "confirmation; temporal order alone never implies causation"
            )

        relation_id = relation_id or new_id(IDPrefix.EVENT_RELATION)
        validate_id(relation_id, IDPrefix.EVENT_RELATION, "EventRelation")
        if (
            self._relations.find_by_triple(type_value, from_event_id, to_event_id)
            is not None
        ):
            raise DuplicateError(
                f"relation '{type_value}' from {from_event_id} to {to_event_id} "
                "already exists"
            )
        relation = build_model(
            EventRelation,
            {
                "relation_id": relation_id,
                "relation_type": type_value,
                "from_event_id": from_event_id,
                "to_event_id": to_event_id,
                "source": enum_value(source),
                "confirmation_status": enum_value(confirmation_status),
                "evidence": evidence_list,
                "annotation": annotation,
            },
        )
        self._relations.insert(relation)
        return relation

    def get_relation(self, relation_id: str) -> EventRelation:
        return self._relations.get_or_fail(relation_id)

    def confirm(
        self,
        relation_id: str,
        *,
        confirmed_by: str,
        note: str | None = None,
    ) -> EventRelation:
        """Promote a candidate relation to confirmed - HUMAN ONLY.

        The single write path to ``confirmed``. ``confirmed_by`` records
        who actually confirmed it and is mandatory; an agent's own
        assessment is never a valid value for it. Rejected relations
        stay rejected - a human dismissal is not to be overturned by a
        later confirm call either.
        """
        confirmed_by = (confirmed_by or "").strip()
        if not confirmed_by:
            raise CMEValidationError(
                "confirm requires confirmed_by (who actually confirmed "
                "this relation); an agent's own judgement does not count"
            )
        relation = self.get_relation(relation_id)
        if relation.confirmation_status is not ConfirmationStatus.UNCONFIRMED:
            raise ConstraintViolationError(
                "only an unconfirmed relation can be confirmed; current "
                f"status: {relation.confirmation_status.value}"
            )
        data = relation.model_dump()
        data.update(
            confirmation_status=ConfirmationStatus.CONFIRMED.value,
            confirmed_by=confirmed_by,
            confirmed_at=utc_now(),
            updated_at=utc_now(),
        )
        if note:
            data["annotation"] = (
                f"{data['annotation']}; {note}"
                if data["annotation"] else note
            )
        updated = build_model(EventRelation, data)
        self._relations.update(updated)
        return updated

    def update_relation(self, relation_id: str, **updates: Any) -> EventRelation:
        """Update confirmation status / evidence / annotation / source."""
        invalid = set(updates) - _UPDATABLE_FIELDS
        if invalid:
            forbidden = sorted(invalid & _IMMUTABLE_FIELDS)
            if forbidden:
                raise ImmutableError(
                    f"relation fields cannot be updated after creation: {forbidden}"
                )
            raise CMEValidationError(f"unknown relation fields: {sorted(invalid)}")
        if not updates:
            return self.get_relation(relation_id)
        current = self.get_relation(relation_id)
        data = current.model_dump()
        data.update(updates)
        data["updated_at"] = utc_now()
        updated = build_model(EventRelation, data)
        self._relations.update(updated)
        return updated

    def list_relations_for_event(
        self,
        event_id: str,
        *,
        direction: str = "both",
        relation_type: RelationType | str | None = None,
    ) -> list[EventRelation]:
        """List relations involving one event (``outgoing`` / ``incoming`` / ``both``)."""
        if not self._events.exists(event_id):
            raise ReferenceIntegrityError(
                f"event_id references missing CognitiveEvent: {event_id}"
            )
        return self._relations.list_for_event(
            event_id,
            direction=direction,
            relation_type=enum_value(relation_type)
            if relation_type is not None
            else None,
        )

    def list_relations(
        self,
        *,
        relation_type: RelationType | str | None = None,
        confirmation_status: ConfirmationStatus | str | None = None,
    ) -> list[EventRelation]:
        """List relations across the store, optionally filtered."""
        return self._relations.list(
            relation_type=enum_value(relation_type)
            if relation_type is not None
            else None,
            confirmation_status=enum_value(confirmation_status)
            if confirmation_status is not None
            else None,
        )

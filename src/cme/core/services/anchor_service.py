"""Service layer for the Global Anchor Pool (spec section 3.1).

Services own the business rules; repositories only persist and query
(spec 7.3). All interfaces (CLI / HTTP / MCP, added in P5) must call
this layer instead of implementing their own logic.
"""

from __future__ import annotations

from cme.core.exceptions import DuplicateError
from cme.core.models.anchor import AnchorStatus, AnchorType, GlobalAnchor
from cme.core.models.ids import IDPrefix, new_id, validate_id
from cme.core.models.utils import utc_now
from cme.core.services.common import build_model, ensure_ids_exist, enum_value
from cme.storage.repositories.anchor_repository import AnchorRepository


class AnchorService:
    """Create, read, update and search global semantic anchors."""

    def __init__(self, anchors: AnchorRepository) -> None:
        self._anchors = anchors


    def import_anchor(self, anchor: GlobalAnchor) -> GlobalAnchor:
        """Restore an exported anchor as-is (P5 import channel).

        This is the service-level import path (spec 9.2): the importer
        orchestrates, but the actual write goes through the service and
        keeps the same uniqueness rules. ID, timestamps and status are
        preserved - import restores history, it does not re-create it.
        Semantics are NOT recomputed (no alias merges, no status
        defaults): export/import must round-trip byte-for-byte.
        """
        if self._anchors.exists(anchor.anchor_id):
            raise DuplicateError(
                f"GlobalAnchor {anchor.anchor_id} already exists; the importer "
                "must resolve ID conflicts before calling this method"
            )
        if self._anchors.name_exists(anchor.anchor_type.value, anchor.name):
            raise DuplicateError(
                f"GlobalAnchor of type '{anchor.anchor_type.value}' named "
                f"{anchor.name!r} already exists; the importer must alias "
                "semantic-identity conflicts before calling this method"
            )
        self._anchors.insert(anchor)
        return anchor

    def create_anchor(
        self,
        *,
        anchor_type: AnchorType | str,
        name: str,
        definition: str | None = None,
        aliases: list[str] | None = None,
        parent_anchor_ids: list[str] | None = None,
        related_anchor_ids: list[str] | None = None,
        status: AnchorStatus | str = AnchorStatus.ACTIVE,
        anchor_id: str | None = None,
    ) -> GlobalAnchor:
        """Create a reusable semantic identity object.

        Referenced parent/related anchors must exist (spec 3.1.3, 8.2).
        ``(anchor_type, name)`` must be unique - anchors are semantic
        identities, accidental duplicates would split one concept in
        two; use aliases for alternative expressions.
        """
        anchor_id = anchor_id or new_id(IDPrefix.ANCHOR)
        validate_id(anchor_id, IDPrefix.ANCHOR, "GlobalAnchor")
        type_value = enum_value(anchor_type)
        if self._anchors.name_exists(type_value, name):
            raise DuplicateError(
                f"GlobalAnchor of type '{type_value}' named {name!r} already exists; "
                "use aliases to attach alternative expressions"
            )
        parents = list(parent_anchor_ids or [])
        related = list(related_anchor_ids or [])
        ensure_ids_exist(
            self._anchors.exists,
            parents,
            field="parent_anchor_ids",
            entity="GlobalAnchor",
        )
        ensure_ids_exist(
            self._anchors.exists,
            related,
            field="related_anchor_ids",
            entity="GlobalAnchor",
        )
        anchor = build_model(
            GlobalAnchor,
            {
                "anchor_id": anchor_id,
                "anchor_type": type_value,
                "name": name,
                "definition": definition,
                "aliases": list(aliases or []),
                "parent_anchor_ids": parents,
                "related_anchor_ids": related,
                "status": enum_value(status),
            },
        )
        self._anchors.insert(anchor)
        return anchor

    def get_anchor(self, anchor_id: str) -> GlobalAnchor:
        return self._anchors.get_or_fail(anchor_id)

    def update_anchor(
        self,
        anchor_id: str,
        *,
        name: str | None = None,
        definition: str | None = None,
        aliases: list[str] | None = None,
        parent_anchor_ids: list[str] | None = None,
        related_anchor_ids: list[str] | None = None,
        status: AnchorStatus | str | None = None,
    ) -> GlobalAnchor:
        """Update an anchor; ``None`` means "keep the current value".

        Renames preserve traceability: the previous name is appended to
        ``aliases`` (spec 3.1.3). Anchor definition changes never
        rewrite the original expression of historical events -
        ``raw_content`` is immutable in the event service.
        """
        current = self.get_anchor(anchor_id)
        new_name = name if name is not None else current.name
        new_aliases = list(aliases) if aliases is not None else list(current.aliases)
        if name is not None and name != current.name:
            if self._anchors.name_exists(
                current.anchor_type.value, name, exclude_id=anchor_id
            ):
                raise DuplicateError(
                    f"GlobalAnchor of type '{current.anchor_type.value}' named {name!r} "
                    "already exists"
                )
            if name != current.name and current.name not in new_aliases:
                new_aliases.append(current.name)
        if parent_anchor_ids is not None:
            ensure_ids_exist(
                self._anchors.exists,
                parent_anchor_ids,
                field="parent_anchor_ids",
                entity="GlobalAnchor",
            )
        if related_anchor_ids is not None:
            ensure_ids_exist(
                self._anchors.exists,
                related_anchor_ids,
                field="related_anchor_ids",
                entity="GlobalAnchor",
            )
        updated = build_model(
            GlobalAnchor,
            {
                "anchor_id": current.anchor_id,
                "anchor_type": current.anchor_type.value,
                "name": new_name,
                "definition": definition if definition is not None else current.definition,
                "aliases": new_aliases,
                "parent_anchor_ids": parent_anchor_ids
                if parent_anchor_ids is not None
                else current.parent_anchor_ids,
                "related_anchor_ids": related_anchor_ids
                if related_anchor_ids is not None
                else current.related_anchor_ids,
                "status": enum_value(status) if status is not None else current.status.value,
                "created_at": current.created_at,
                "updated_at": utc_now(),
            },
        )
        self._anchors.update(updated)
        return updated

    def search_anchors(
        self,
        *,
        query: str | None = None,
        anchor_type: AnchorType | str | None = None,
        status: AnchorStatus | str | None = None,
    ) -> list[GlobalAnchor]:
        """Basic substring search over name / definition / aliases.

        Multidimensional associative discovery (SMAS) arrives in P2 and
        will not change anchor semantics.
        """
        return self._anchors.search(
            query=query,
            anchor_type=enum_value(anchor_type) if anchor_type is not None else None,
            status=enum_value(status) if status is not None else None,
        )

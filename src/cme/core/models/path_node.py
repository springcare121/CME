"""Path Node model (spec section 3.3).

A Path Node is *not* a cognitive event: it is how a cognitive event is
presented within one specific logical path. The same event can be
referenced by different nodes in different paths, each with its own
``chain_annotation``.

Core constraints (spec 3.3.4):
1. A node belongs to exactly one logical path (``path_id``).
2. The same event may generate multiple nodes across paths.
3. Nodes in different paths may carry different annotations.
4. A node does not store version numbers or trunk order - membership
   and order are managed by PathVersion snapshots.
5. To present one event twice within the same path with two different
   interpretations, create two distinct nodes referencing the same
   ``event_id``.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from cme.core.models.ids import IDPrefix, validate_id
from cme.core.models.utils import coerce_datetime, utc_now


class PathNode(BaseModel):
    """The presentation of a cognitive event within a specific path."""

    model_config = ConfigDict(extra="forbid")

    node_id: str
    path_id: str
    event_id: str
    #: Optional in-chain semantic anchors (superset of the spec's single
    #: ``anchor_id`` field: "如有多个，应允许扩展为 anchor_ids").
    anchor_ids: list[str] = Field(default_factory=list)
    #: Role / selection rationale / interpretation of this event inside the path.
    chain_annotation: str | None = None
    created_at: datetime = Field(default_factory=utc_now)

    @field_validator("node_id")
    @classmethod
    def _check_node_id(cls, value: str) -> str:
        return validate_id(value, IDPrefix.PATH_NODE, "PathNode")

    @field_validator("path_id")
    @classmethod
    def _check_path_id(cls, value: str) -> str:
        return validate_id(value, IDPrefix.PATH, "PathNode path reference")

    @field_validator("event_id")
    @classmethod
    def _check_event_id(cls, value: str) -> str:
        return validate_id(value, IDPrefix.EVENT, "PathNode event reference")

    @field_validator("anchor_ids")
    @classmethod
    def _check_anchor_ids(cls, value: list[str]) -> list[str]:
        for item in value:
            validate_id(item, IDPrefix.ANCHOR, "anchor reference")
        if len(value) != len(set(value)):
            raise ValueError("anchor_ids must be unique")
        return value

    @field_validator("created_at", mode="before")
    @classmethod
    def _coerce_datetimes(cls, value: object) -> object:
        return coerce_datetime(value)

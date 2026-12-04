"""Global Anchor model - reusable semantic identity objects (spec section 3.1).

A Global Anchor establishes a stable semantic reference so that events
from different times, expressions and contexts can be related to the
same or related concepts.

Anchor definition changes never rewrite the original expression of
historical cognitive events (enforced by the service layer, which keeps
event raw_content immutable). Renames preserve traceability by keeping
the previous name in ``aliases``.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from cme.core.models.ids import IDPrefix, validate_id
from cme.core.models.utils import coerce_datetime, utc_now


class AnchorType(str, Enum):
    """Controlled anchor types (spec 3.1.1)."""

    DOMAIN = "domain"
    ROLE = "role"
    TOPIC = "topic"
    CONCEPT = "concept"
    METHOD = "method"
    SCENARIO = "scenario"
    ORGANIZATION = "organization"
    PROJECT = "project"
    SOURCE = "source"


class AnchorStatus(str, Enum):
    ACTIVE = "active"
    DEPRECATED = "deprecated"


class GlobalAnchor(BaseModel):
    """A reusable semantic identity object."""

    model_config = ConfigDict(extra="forbid")

    anchor_id: str
    anchor_type: AnchorType
    name: str
    definition: str | None = None
    aliases: list[str] = Field(default_factory=list)
    parent_anchor_ids: list[str] = Field(default_factory=list)
    related_anchor_ids: list[str] = Field(default_factory=list)
    status: AnchorStatus = AnchorStatus.ACTIVE
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @field_validator("anchor_id")
    @classmethod
    def _check_anchor_id(cls, value: str) -> str:
        return validate_id(value, IDPrefix.ANCHOR, "GlobalAnchor")

    @field_validator("anchor_type")
    @classmethod
    def _check_anchor_type(cls, value: AnchorType) -> AnchorType:
        if not isinstance(value, AnchorType):
            raise ValueError(f"anchor_type must be one of {[t.value for t in AnchorType]}")
        return value

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("name must not be blank")
        return value

    @field_validator("aliases")
    @classmethod
    def _check_aliases(cls, value: list[str]) -> list[str]:
        for alias in value:
            if not isinstance(alias, str) or not alias.strip():
                raise ValueError("aliases must be non-empty strings")
        if len(value) != len(set(value)):
            raise ValueError("aliases must be unique")
        return value

    @field_validator("parent_anchor_ids", "related_anchor_ids")
    @classmethod
    def _check_anchor_refs(cls, value: list[str]) -> list[str]:
        for item in value:
            validate_id(item, IDPrefix.ANCHOR, "GlobalAnchor reference")
        if len(value) != len(set(value)):
            raise ValueError("anchor reference lists must not contain duplicates")
        return value

    @field_validator("created_at", "updated_at", mode="before")
    @classmethod
    def _coerce_datetimes(cls, value: object) -> object:
        return coerce_datetime(value)

    @model_validator(mode="after")
    def _check_no_self_reference(self) -> "GlobalAnchor":
        if self.anchor_id in self.parent_anchor_ids or self.anchor_id in self.related_anchor_ids:
            raise ValueError("an anchor must not reference itself in parent/related lists")
        return self

"""Logical Path Registry model (spec section 3.4.2).

A logical path has a relatively stable identity while its internal
structure evolves through immutable version snapshots (PathVersion).
The registry stores the identity and current state only; the trunk
order, supplementary nodes and relation edges live in the versions.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from cme.core.models.ids import IDPrefix, validate_id
from cme.core.models.utils import coerce_datetime, utc_now


class PathStatus(str, Enum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class LogicalPath(BaseModel):
    """Identity and current state of a logical path."""

    model_config = ConfigDict(extra="forbid")

    path_id: str
    name: str
    description: str | None = None
    #: Number of the newest version snapshot; 0 means no snapshot yet.
    current_version: int = Field(default=0, ge=0)
    status: PathStatus = PathStatus.ACTIVE
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @field_validator("path_id")
    @classmethod
    def _check_path_id(cls, value: str) -> str:
        return validate_id(value, IDPrefix.PATH, "LogicalPath")

    @field_validator("name")
    @classmethod
    def _check_name(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("name must be a non-empty string")
        return value

    @field_validator("created_at", "updated_at", mode="before")
    @classmethod
    def _coerce_datetimes(cls, value: object) -> object:
        return coerce_datetime(value)

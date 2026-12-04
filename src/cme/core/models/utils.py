"""Shared helpers for CME data models (datetime handling etc.)."""

from __future__ import annotations

from datetime import datetime, timezone


def utc_now() -> datetime:
    """Current time as a timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def normalize_dt(value: datetime) -> datetime:
    """Normalize a datetime to timezone-aware UTC (naive values are assumed UTC)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def parse_dt(value: str) -> datetime:
    """Parse an ISO-8601 string; a trailing 'Z' is accepted as UTC."""
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def to_iso_z(value: datetime) -> str:
    """Serialize a datetime to an ISO-8601 UTC string with a trailing 'Z'."""
    value = normalize_dt(value)
    return value.isoformat().replace("+00:00", "Z")


def coerce_datetime(value: object) -> object:
    """Pydantic ``mode='before'`` helper: accept a datetime or an ISO-8601 string."""
    if isinstance(value, datetime):
        return normalize_dt(value)
    if isinstance(value, str):
        try:
            return parse_dt(value)
        except ValueError as exc:
            raise ValueError(f"Invalid datetime value: {value!r}") from exc
    raise ValueError(f"Invalid datetime value: {value!r}")

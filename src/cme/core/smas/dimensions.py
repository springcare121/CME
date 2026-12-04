"""Dimension key extraction for the Sparse Multidimensional Associative Space.

Spec section 4.2 classifies potential dimensions into four groups; only
group A (discrete semantic dimensions) and group B (structured context,
once normalized) enter the runtime posting-list index:

- ``anchor:<anchor_type>`` -> anchor_id
  Each anchor type (domain, role, topic, concept, method, scenario, ...)
  is its own dimension. This is what makes the space *multidimensional*:
  two events sharing a role but no topic are addressable through the role
  dimension alone.
- ``event_type`` -> cognitive event type (observation, judgment, ...)
- ``source_type`` -> provenance type of the event source
- ``context:<key>`` -> normalized discrete value, e.g. project_id /
  customer_id / task_stage_id. Only values that look like discrete
  identifiers are indexed; free-text context is never used as a base
  hash key (spec 4.2-B).

Time (group C) is deliberately NOT a posting-list dimension: timestamps
are high-cardinality values and are filtered by the query layer instead
(spec 4.2-C). Free text (group D) stays in the event and is searchable
through SQLite, not through SMAS.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Iterable, Mapping, Optional

if TYPE_CHECKING:  # pragma: no cover - annotations only, avoids import cycles
    from cme.core.models.event import EventType

# Fully-qualified dimension name -> value. Examples:
#   ("anchor:domain", "anc_dom_01")
#   ("event_type", "judgment")
#   ("context:project_id", "proj_alpha")
DimensionKey = tuple[str, str]

DIM_ANCHOR_PREFIX = "anchor:"
DIM_EVENT_TYPE = "event_type"
DIM_SOURCE_TYPE = "source_type"
DIM_CONTEXT_PREFIX = "context:"

# A value may act as a discrete dimension value when it looks like a
# normalized identifier: starts alphanumeric, no whitespace, reasonably
# short. Sentences and free text never match, which keeps group D out of
# the index without needing a per-key allowlist.
_DISCRETE_VALUE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:\-]{0,63}$")

# Context keys must look like identifiers as well ("project_id", not "notes").
_DISCRETE_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")


@dataclass(frozen=True)
class SmasEntry:
    """Lightweight projection of an event for index (re)building.

    Carries exactly the fields dimension extraction needs - no content,
    no supersedes reconstruction - so full rebuilds stay cheap.
    """

    event_id: str
    event_type: str
    source_type: str
    anchor_ids: tuple[str, ...] = field(default_factory=tuple)
    context: Mapping[str, object] = field(default_factory=dict)


def is_discrete_value(value: object) -> bool:
    """Return True when *value* is a normalized discrete identifier (str)."""
    return isinstance(value, str) and bool(_DISCRETE_VALUE_RE.match(value))


def extract_dimensions(
    *,
    event_type: str | EventType,
    source_type: str,
    anchor_ids: Iterable[str],
    context: Mapping[str, object],
    anchor_types: Mapping[str, str],
) -> list[DimensionKey]:
    """Extract all posting-list dimension keys of one cognitive event.

    ``anchor_types`` maps anchor_id -> anchor_type (types are immutable,
    so callers may cache this mapping for the lifetime of the process).
    Unknown anchor ids are skipped defensively; referential integrity is
    enforced upstream by the service and database layers.

    The same function serves both incremental writes (given a
    CognitiveEvent) and full rebuilds (given SmasEntry rows), so the two
    paths can never diverge.
    """
    keys: list[DimensionKey] = []

    for anchor_id in anchor_ids:
        anchor_type = anchor_types.get(anchor_id)
        if anchor_type is not None:
            # normalize enum -> plain value (rebuild path already yields str)
            dim_type = getattr(anchor_type, "value", anchor_type)
            keys.append((f"{DIM_ANCHOR_PREFIX}{dim_type}", anchor_id))

    keys.append((DIM_EVENT_TYPE, getattr(event_type, "value", event_type)))
    keys.append((DIM_SOURCE_TYPE, source_type))

    for ctx_key, ctx_value in context.items():
        if (
            isinstance(ctx_key, str)
            and _DISCRETE_KEY_RE.match(ctx_key)
            and is_discrete_value(ctx_value)
        ):
            keys.append((f"{DIM_CONTEXT_PREFIX}{ctx_key}", ctx_value))

    # de-duplicate while keeping order stable (repeated anchor ids are
    # already rejected at the model layer; this is cheap insurance)
    seen: set[DimensionKey] = set()
    unique: list[DimensionKey] = []
    for key in keys:
        if key not in seen:
            seen.add(key)
            unique.append(key)
    return unique


def dimension_value_counts(
    postings: Mapping[DimensionKey, Iterable[str]],
) -> dict[str, int]:
    """Aggregate statistics: dimension name -> number of distinct values."""
    stats: dict[str, int] = {}
    for dim_name, _value in postings.keys():
        stats[dim_name] = stats.get(dim_name, 0) + 1
    return stats


def dimension_key_str(key: DimensionKey) -> str:
    """Human-readable representation: ``dimension=value``."""
    return f"{key[0]}={key[1]}"


def optional_dimension_counts(
    dimensions: Optional[Mapping[str, int]],
) -> dict[str, int]:
    return dict(dimensions) if dimensions else {}

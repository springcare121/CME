"""Unit tests for SMAS dimension extraction (spec 4.2)."""

from datetime import datetime, timezone

from cme.core.models.event import CognitiveEvent
from cme.core.smas.dimensions import (
    DIM_ANCHOR_PREFIX,
    DIM_CONTEXT_PREFIX,
    DIM_EVENT_TYPE,
    DIM_SOURCE_TYPE,
    SmasEntry,
    extract_dimensions,
    is_discrete_value,
)

ANCHOR_TYPES = {"anc_topic": "topic", "anc_role": "role", "anc_domain": "domain"}


def test_anchor_dimensions_are_typed_buckets():
    event = _event(anchor_ids=["anc_topic", "anc_domain"], anchor_types=ANCHOR_TYPES)
    keys = extract_dimensions(**_parts(event), anchor_types=ANCHOR_TYPES)
    assert (f"{DIM_ANCHOR_PREFIX}topic", "anc_topic") in keys
    assert (f"{DIM_ANCHOR_PREFIX}domain", "anc_domain") in keys
    # same anchor type -> own dimension: a domain key never lands in anchor:topic
    assert all(key[0] != f"{DIM_ANCHOR_PREFIX}role" for key in keys)


def test_event_type_and_source_type_always_indexed():
    event = _event(anchor_ids=[], anchor_types={})
    keys = extract_dimensions(**_parts(event), anchor_types={})
    assert (DIM_EVENT_TYPE, "observation") in keys
    assert (DIM_SOURCE_TYPE, "user_input") in keys


def test_enum_event_type_normalized_to_value():
    event = _event(anchor_ids=[])
    # CognitiveEvent.event_type is an enum; extraction must yield the plain value
    keys = extract_dimensions(**_parts(event), anchor_types={})
    assert (DIM_EVENT_TYPE, "observation") in keys


def test_structured_context_dimensions_are_indexed():
    event = _event(
        anchor_ids=[],
        context={"project_id": "proj-alpha", "task_stage_id": "STAGE_1"},
    )
    keys = extract_dimensions(**_parts(event), anchor_types={})
    assert (f"{DIM_CONTEXT_PREFIX}project_id", "proj-alpha") in keys
    assert (f"{DIM_CONTEXT_PREFIX}task_stage_id", "STAGE_1") in keys


def test_free_text_context_never_becomes_a_dimension():
    event = _event(
        anchor_ids=[],
        context={
            "notes": "the customer wants a single sign-on flow for all apps",
            "project_id": "proj-alpha",
        },
    )
    keys = extract_dimensions(**_parts(event), anchor_types={})
    ctx_keys = [key for key in keys if key[0].startswith(DIM_CONTEXT_PREFIX)]
    assert ctx_keys == [(f"{DIM_CONTEXT_PREFIX}project_id", "proj-alpha")]


def test_non_identifier_context_keys_and_values_excluded():
    event = _event(
        anchor_ids=[],
        context={
            "1bad_key": "value-1",  # key must start with a letter
            "customer id": "x",  # whitespace in key
            "count": 7,  # non-str values stay in the filter layer
            "flag": True,
        },
    )
    keys = extract_dimensions(**_parts(event), anchor_types={})
    assert all(not key[0].startswith(DIM_CONTEXT_PREFIX) for key in keys)


def test_unknown_anchor_ids_skipped_defensively():
    event = _event(anchor_ids=["anc_ghost"])
    keys = extract_dimensions(**_parts(event), anchor_types={})
    assert all(not key[0].startswith(DIM_ANCHOR_PREFIX) for key in keys)


def test_event_and_smas_entry_paths_agree():
    """Incremental (CognitiveEvent) and rebuild (SmasEntry) paths must
    produce identical dimension keys (spec 4.6 repeatability)."""
    event = _event(
        anchor_ids=["anc_topic", "anc_domain"],
        context={"project_id": "proj-alpha", "notes": "free text ignored"},
    )
    entry = SmasEntry(
        event_id="evt_1",
        event_type=event.event_type.value,
        source_type=event.source.source_type,
        anchor_ids=tuple(event.anchor_ids),
        context=event.context,
    )
    from_event = extract_dimensions(**_parts(event), anchor_types=ANCHOR_TYPES)
    from_entry = extract_dimensions(
        event_type=entry.event_type,
        source_type=entry.source_type,
        anchor_ids=entry.anchor_ids,
        context=entry.context,
        anchor_types=ANCHOR_TYPES,
    )
    assert from_event == from_entry
    assert len(from_event) > 0


def test_is_discrete_value():
    assert is_discrete_value("proj-001")
    assert is_discrete_value("2026-Q4")
    assert not is_discrete_value("a sentence with spaces")
    assert not is_discrete_value("")
    assert not is_discrete_value(7)
    assert not is_discrete_value(None)
    assert not is_discrete_value("x" * 100)


# ----------------------------------------------------------------------
# helpers

def _event(anchor_ids, context=None, anchor_types=None):
    kwargs = {}
    if anchor_ids:
        kwargs["anchor_ids"] = anchor_ids
    if context:
        kwargs["context"] = context
    return CognitiveEvent(
        event_id="evt_1",
        event_type="observation",
        raw_content="some original cognitive expression",
        occurred_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
        recorded_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
        **kwargs,
    )


def _parts(event: CognitiveEvent):
    """Project a model into the keyword parts extract_dimensions accepts."""
    return {
        "event_type": event.event_type,
        "source_type": event.source.source_type,
        "anchor_ids": event.anchor_ids,
        "context": event.context,
    }

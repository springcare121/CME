"""Shared fixtures for the CME test suite."""

import pytest

from cme import CognitiveMemoryEngine


@pytest.fixture
def engine(tmp_path):
    """A CME instance over a fresh temporary SQLite database."""
    eng = CognitiveMemoryEngine(tmp_path / "cme.db")
    yield eng
    eng.close()


@pytest.fixture
def seeded(engine):
    """Engine pre-seeded with one anchor and three active events.

    Returns ``(engine, anchor, (e1, e2, e3))``.
    """
    anchor = engine.anchors.create_anchor(
        anchor_type="topic", name="memory-engineering", aliases=["CME"]
    )
    e1 = engine.events.create_event(
        event_type="observation",
        raw_content="CME stores cognitive events",
        anchor_ids=[anchor.anchor_id],
    )
    e2 = engine.events.create_event(
        event_type="insight",
        raw_content="Paths organize events into logical chains",
        anchor_ids=[anchor.anchor_id],
    )
    e3 = engine.events.create_event(
        event_type="question",
        raw_content="How do agents retrieve the right path?",
        anchor_ids=[anchor.anchor_id],
    )
    return engine, anchor, (e1, e2, e3)

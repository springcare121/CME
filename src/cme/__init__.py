"""Cognitive Memory Engine (CME).

A local-first, agent-independent cognitive memory engine that records
cognitive events (observations, questions, assumptions, judgments,
decisions, actions, feedback, ...) and organizes them into traceable,
evolvable logical paths.

Core idea: events are memory facts, paths are cognitive organization,
associative space is a discovery mechanism, and gap detection is a
quality check.
"""

from cme.core.smas import (
    PostingListIndex,
    SmasExpansion,
    SmasHit,
    SmasQuery,
    SmasResult,
    SmasService,
)
from cme.engine import CognitiveMemoryEngine

__all__ = [
    "CognitiveMemoryEngine",
    "PostingListIndex",
    "SmasQuery",
    "SmasHit",
    "SmasResult",
    "SmasExpansion",
    "SmasService",
    "__version__",
]

__version__ = "0.2.0"

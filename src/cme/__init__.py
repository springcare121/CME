"""Cognitive Memory Engine (CME).

A local-first, agent-independent cognitive memory engine that records
cognitive events (observations, questions, assumptions, judgments,
decisions, actions, feedback, ...) and organizes them into traceable,
evolvable logical paths.

Core idea: events are memory facts, paths are cognitive organization,
associative space is a discovery mechanism, and gap detection is a
quality check.
"""

from cme.engine import CognitiveMemoryEngine

__all__ = ["CognitiveMemoryEngine", "__version__"]

__version__ = "0.1.0"

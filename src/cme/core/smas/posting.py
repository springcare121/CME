"""Runtime posting-list index for SMAS (spec 4.3).

The in-memory inverted mapping ``(dimension, value) -> set[event_id]`` is a
runtime index over the persistent SQLite facts - never the authoritative
store (spec 4.6). It can be rebuilt from SQLite at any time; writes made
through the event service keep it incrementally consistent.

Complexity note (spec 14.3): hash-entry lookup is O(1) on average, but
that is the cost of *reaching* a posting set, not of the whole query -
set intersections scale with the actual sizes of the hit sets.
"""

from __future__ import annotations

from typing import Iterable, Iterator, Mapping

from cme.core.smas.dimensions import DimensionKey


class PostingListIndex:
    """Inverted index: (dimension, value) -> set of event ids.

    Also maintains the reverse mapping event_id -> dimension keys so that
    removing / re-indexing a single event touches only its own postings.
    """

    def __init__(self) -> None:
        self._postings: dict[DimensionKey, set[str]] = {}
        self._event_dims: dict[str, frozenset[DimensionKey]] = {}

    # ------------------------------------------------------------------
    # mutation
    # ------------------------------------------------------------------
    def add(self, event_id: str, dimension_keys: Iterable[DimensionKey]) -> None:
        """Index one event under the given dimension keys (idempotent)."""
        self.remove(event_id)
        keys = frozenset(dimension_keys)
        for key in keys:
            self._postings.setdefault(key, set()).add(event_id)
        self._event_dims[event_id] = keys

    def remove(self, event_id: str) -> None:
        """Drop one event from all postings it participates in."""
        keys = self._event_dims.pop(event_id, None)
        if not keys:
            return
        for key in keys:
            bucket = self._postings.get(key)
            if bucket is not None:
                bucket.discard(event_id)
                if not bucket:
                    del self._postings[key]

    def clear(self) -> None:
        self._postings.clear()
        self._event_dims.clear()

    # ------------------------------------------------------------------
    # lookup
    # ------------------------------------------------------------------
    def members(self, key: DimensionKey) -> set[str]:
        """Return a copy of the posting set for one dimension key."""
        return set(self._postings.get(key, ()))

    def has(self, key: DimensionKey, event_id: str) -> bool:
        return event_id in self._postings.get(key, ())

    def dims_of(self, event_id: str) -> frozenset[DimensionKey]:
        """Return all dimension keys an event is indexed under."""
        return self._event_dims.get(event_id, frozenset())

    def dims_of_all(self) -> Iterable[str]:
        """All indexed event ids (for unconstrained candidate generation)."""
        return self._event_dims.keys()

    def iter_postings(self) -> Iterator[tuple[DimensionKey, set[str]]]:
        """Iterate all postings (sorted for deterministic rebuild checks)."""
        for key in sorted(self._postings):
            yield key, self._postings[key]

    def snapshot(self) -> dict[DimensionKey, frozenset[str]]:
        """Structural copy of the whole index (for equivalence tests)."""
        return {key: frozenset(members) for key, members in self._postings.items()}

    # ------------------------------------------------------------------
    # statistics
    # ------------------------------------------------------------------
    @property
    def num_events(self) -> int:
        return len(self._event_dims)

    @property
    def num_dimension_values(self) -> int:
        return len(self._postings)

    def dimension_names(self) -> list[str]:
        return sorted({dim for dim, _ in self._postings})

    def __len__(self) -> int:  # number of indexed dimension values
        return len(self._postings)

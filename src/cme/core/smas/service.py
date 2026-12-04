"""SMAS service: multidimensional queries, candidate expansion, rebuild.

The service owns the runtime index lifecycle:
- ``index_event`` / ``deindex_event`` are called by the event service on
  every write (incremental consistency);
- ``rebuild`` re-creates the whole index from SQLite (authoritative store,
  spec 4.6) - used at engine startup and available at any time;
- ``query`` implements the two-phase flow of spec 4.5;
- ``expand`` implements the candidate-association extension of spec 4.4
  and NEVER writes any relation - candidates are suggestions only
  (spec 4.7: SMAS discovers, it does not confirm).
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Iterable

from cme.core.exceptions import NotFoundError
from cme.core.models.utils import normalize_dt, parse_dt
from cme.core.smas.dimensions import DimensionKey, SmasEntry, extract_dimensions
from cme.core.smas.posting import PostingListIndex
from cme.core.smas.query import SmasExpansion, SmasHit, SmasQuery, SmasResult

if TYPE_CHECKING:  # pragma: no cover
    from cme.core.models.event import CognitiveEvent
    from cme.storage.repositories.anchor_repository import AnchorRepository
    from cme.storage.repositories.event_repository import EventRepository
    from cme.storage.sqlite.database import Database


class SmasService:
    """Query and maintenance entry point for the sparse multidimensional space."""

    def __init__(
        self,
        index: PostingListIndex,
        events: "EventRepository",
        anchors: "AnchorRepository",
        database: "Database | None" = None,
    ) -> None:
        self._index = index
        self._events = events
        self._anchors = anchors
        # Optional transaction-awareness hook (engine wires it): lets the
        # index arm rollback undos when a bulk transaction is open, so the
        # runtime index can never contain ghost projections of rows that
        # were rolled back in SQLite.
        self._database = database
        # anchor_type is immutable per anchor id -> safe to cache forever.
        self._anchor_type_cache: dict[str, str] = {}

    # ------------------------------------------------------------------
    # anchor type resolution (cached)
    # ------------------------------------------------------------------
    def anchor_type_of(self, anchor_id: str) -> str | None:
        cached = self._anchor_type_cache.get(anchor_id)
        if cached is not None:
            return cached
        anchor = self._anchors.get(anchor_id)
        if anchor is None:
            return None
        # normalize enum -> plain value so the incremental path and the
        # rebuild path (raw SQL strings) produce identical dimension keys
        anchor_type = getattr(anchor.anchor_type, "value", anchor.anchor_type)
        self._anchor_type_cache[anchor_id] = anchor_type
        return anchor_type

    def _anchor_types_for(self, anchor_ids: Iterable[str]) -> dict[str, str]:
        resolved: dict[str, str] = {}
        for anchor_id in anchor_ids:
            anchor_type = self.anchor_type_of(anchor_id)
            if anchor_type is not None:
                resolved[anchor_id] = anchor_type
        return resolved

    # ------------------------------------------------------------------
    # write-path hooks (invoked by EventService after its transactions)
    # ------------------------------------------------------------------
    def index_event(self, event: "CognitiveEvent") -> None:
        keys = extract_dimensions(
            event_type=event.event_type,
            source_type=event.source.source_type,
            anchor_ids=event.anchor_ids,
            context=event.context,
            anchor_types=self._anchor_types_for(event.anchor_ids),
        )
        self._index.add(event.event_id, keys)
        self._arm_undo(event.event_id)

    def deindex_event(self, event_id: str) -> None:
        self._index.remove(event_id)
        self._arm_undo(event_id)

    def _arm_undo(self, event_id: str) -> None:
        """Arm a rollback undo for this event when a bulk transaction is open.

        The in-memory write above is applied immediately so queries inside
        the same transaction see the event; if the SQLite transaction later
        rolls back, the undo re-reads the authoritative store and either
        drops the ghost postings (event no longer exists) or restores the
        pre-update projections. Outside any transaction the write is
        already durable - nothing to arm.
        """
        database = self._database
        if database is None or not database.in_transaction:
            return
        database.add_rollback_callback(lambda: self._undo_index_event(event_id))

    def _undo_index_event(self, event_id: str) -> None:
        """Post-rollback reconciliation of one event's postings (undo path)."""
        self._index.remove(event_id)
        entry = self._events.get_smas_entry(event_id)
        if entry is None:
            return
        keys = extract_dimensions(
            event_type=entry.event_type,
            source_type=entry.source_type,
            anchor_ids=entry.anchor_ids,
            context=entry.context,
            anchor_types=self._anchor_types_for(entry.anchor_ids),
        )
        self._index.add(event_id, keys)

    # ------------------------------------------------------------------
    # rebuild (spec 4.6)
    # ------------------------------------------------------------------
    def rebuild(self) -> int:
        """Recreate the runtime index from SQLite; returns indexed event count.

        The SQLite store is the only source of truth; this method makes the
        in-memory posting lists fully derivable, repeatable and testable.
        """
        self._index.clear()
        self._anchor_type_cache.clear()
        anchor_types: dict[str, str] = {}
        for anchor_id, anchor_type in self._anchors.iter_anchor_types():
            anchor_types[anchor_id] = anchor_type
        self._anchor_type_cache.update(anchor_types)

        count = 0
        for entry in self._events.iter_smas_entries():
            keys = extract_dimensions(
                event_type=entry.event_type,
                source_type=entry.source_type,
                anchor_ids=entry.anchor_ids,
                context=entry.context,
                anchor_types=anchor_types,
            )
            self._index.add(entry.event_id, keys)
            count += 1
        return count

    # ------------------------------------------------------------------
    # queries (spec 4.4 / 4.5)
    # ------------------------------------------------------------------
    def query(self, query: SmasQuery) -> SmasResult:
        """Two-phase multidimensional query.

        Phase 1 (candidate generation): include = AND, any_of = OR,
        exclude = NOT, computed over posting lists; every hash entry is
        an average O(1) lookup, but the set operations themselves scale
        with the actual posting sizes (spec 14.3).

        Phase 2 (filtering & ranking): time window, lifecycle status and
        structured context; ordering by hit count then recency. Hit count
        measures dimensional overlap - never causality or correctness.
        """
        # ---- phase 1: candidate generation ----
        candidates: set[str] | None = None
        if query.include:
            for key in query.include:
                members = self._index.members(key)
                candidates = members if candidates is None else candidates & members
                if not candidates:
                    break
        if query.any_of:
            union: set[str] = set()
            for key in query.any_of:
                union |= self._index.members(key)
            candidates = union if candidates is None else candidates & union
        if candidates is None:
            # no dimensional condition at all: every indexed event is a candidate
            candidates = set(self._index.dims_of_all())
        if query.exclude:
            excluded: set[str] = set()
            for key in query.exclude:
                excluded |= self._index.members(key)
            candidates -= excluded

        candidates_total = len(candidates)
        query_keys = set(query.include) | set(query.any_of)

        # ---- phase 2: filtering & ranking ----
        events = self._load_events(candidates)
        hits: list[SmasHit] = []
        for event in events:
            if not self._phase2_keep(event, query):
                continue
            hit_dims = sorted(self._index.dims_of(event.event_id) & query_keys)
            if len(hit_dims) < query.min_hits:
                continue
            hits.append(
                SmasHit(event=event, hit_dimensions=hit_dims, hit_count=len(hit_dims))
            )

        hits.sort(
            key=lambda hit: (
                -hit.hit_count,
                -normalize_dt(hit.event.occurred_at).timestamp(),
                hit.event.event_id,
            )
        )
        truncated = query.limit is not None and len(hits) > query.limit
        if query.limit is not None:
            hits = hits[: query.limit]
        return SmasResult(
            hits=hits,
            candidates_total=candidates_total,
            returned=len(hits),
            truncated=truncated,
        )

    def expand(
        self,
        seed_event_id: str,
        *,
        occurred_after: datetime | None = None,
        occurred_before: datetime | None = None,
        lifecycle_status: str | None = "active",
        context_filters: dict[str, str] | None = None,
        limit: int | None = 50,
    ) -> SmasExpansion:
        """Candidate-association extension (spec 4.4): given a seed event,
        rank other events by how many dimensions they share with it.

        This is the cross-dimensional discovery primitive: the seed's
        dimensions may include role / domain / scenario / event-type keys
        that never coincide with any single "topic" lookup. Results are
        candidates only - writing a real EventRelation always goes
        through the relation service with explicit confirmation.
        """
        if self._events.get(seed_event_id) is None:
            raise NotFoundError("event", seed_event_id)

        seed_dims = self._index.dims_of(seed_event_id)
        candidates: set[str] = set()
        for key in seed_dims:
            candidates |= self._index.members(key)
        candidates.discard(seed_event_id)
        candidates_total = len(candidates)

        # Phase 1 (pure memory): rank candidates by shared posting-list
        # dimensions. All hit-count arithmetic lives in the runtime index;
        # no SQL is involved yet.
        scored: list[tuple[int, str, list[DimensionKey]]] = []
        for eid in candidates:
            shared = self._index.dims_of(eid) & seed_dims
            if shared:
                scored.append((len(shared), eid, sorted(shared)))

        # Phase 1b (lightweight SQL): lifecycle, timestamps and context are
        # authoritative-store fields, not posting-list dimensions (spec
        # 4.2-C; lifecycle is mutable), so they are checked against a raw
        # projection instead of assembling full models for every candidate.
        projection = self._events.get_projection_map(eid for _, eid, _ in scored)
        after = normalize_dt(occurred_after).timestamp() if occurred_after is not None else None
        before = normalize_dt(occurred_before).timestamp() if occurred_before is not None else None
        ctx_filters = dict(context_filters or {})
        ranked: list[tuple[int, str, list[DimensionKey], float]] = []
        for hit_count, eid, shared in scored:
            info = projection.get(eid)
            if info is None:  # index staleness guard - rebuild() reconciles
                continue
            status, occurred_raw, context = info
            if lifecycle_status is not None and status != lifecycle_status:
                continue
            ts = normalize_dt(parse_dt(occurred_raw)).timestamp()
            if after is not None and ts < after:
                continue
            if before is not None and ts > before:
                continue
            if any(context.get(key) != value for key, value in ctx_filters.items()):
                continue
            ranked.append((hit_count, eid, shared, ts))

        ranked.sort(key=lambda item: (-item[0], -item[3], item[1]))
        truncated = limit is not None and len(ranked) > limit
        if limit is not None:
            ranked = ranked[:limit]

        # Phase 2: assemble full events only for the returned page so hits
        # stay traceable to complete cognitive events (spec 4.5).
        by_id = {
            event.event_id: event
            for event in self._load_events(eid for _, eid, _, _ in ranked)
        }
        hits: list[SmasHit] = []
        for hit_count, eid, shared, _ts in ranked:
            event = by_id.get(eid)
            if event is None:
                continue
            hits.append(SmasHit(event=event, hit_dimensions=shared, hit_count=hit_count))
        return SmasExpansion(
            hits=hits,
            candidates_total=candidates_total,
            returned=len(hits),
            truncated=truncated,
            seed_event_id=seed_event_id,
            seed_dimensions=sorted(seed_dims),
        )

    # ------------------------------------------------------------------
    # statistics
    # ------------------------------------------------------------------
    def stats(self) -> dict[str, object]:
        """Runtime index statistics (sizes only - no interpretation)."""
        return {
            "indexed_events": self._index.num_events,
            "dimension_values": self._index.num_dimension_values,
            "dimensions": self._index.dimension_names(),
        }

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------
    def _load_events(self, event_ids: Iterable[str]) -> list["CognitiveEvent"]:
        ids = list(event_ids)
        if not ids:
            return []
        return self._events.get_by_ids(ids)

    @staticmethod
    def _phase2_keep(event: "CognitiveEvent", query: SmasQuery) -> bool:
        if query.lifecycle_status is not None and event.lifecycle_status != query.lifecycle_status:
            return False
        if query.occurred_after is not None and normalize_dt(event.occurred_at) < normalize_dt(query.occurred_after):
            return False
        if query.occurred_before is not None and normalize_dt(event.occurred_at) > normalize_dt(query.occurred_before):
            return False
        for key, value in query.context_filters.items():
            if event.context.get(key) != value:
                return False
        return True

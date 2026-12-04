"""SQLite schema definition for CME (P1 scope, spec sections 3, 8, 10).

Design notes:
- Anchors keep alias / hierarchy lists as JSON text columns; the
  existence of referenced anchors is validated by the service layer.
- Event-anchor associations are normalized into the ``event_anchors``
  junction table to get database-level foreign keys and an index for
  filtered queries (spec 8.2: integrity should be enforced at the
  service and database layer as much as possible).
- ``supersedes`` is NOT a column on ``events``: the authoritative store
  for relations between events is ``event_relations`` (spec 2.3). The
  service mirrors the ``supersedes_event_ids`` declared at event
  creation into it, and reconstructs the list when reading an event -
  one fact, one authoritative location.
- ``event_relations`` enforces referential integrity (FK to events),
  directed-triple uniqueness (``from``, ``to``, ``relation_type``) and
  no self-loops at the database layer. The same (from, to, type) row
  cannot repeat, but the reverse direction (to -> from) and any other
  relation type between the same pair are independent facts and may
  coexist.
- ``path_nodes``: the "one interpretation per (path, event)" rule is
  enforced at the database layer via two partial unique indexes:
  NULL ``chain_annotation`` allows at most one row per (path, event),
  non-NULL annotations must be distinct per (path, event). The service
  keeps the same check to raise a typed, user-friendly error first.
- ``path_versions`` stores full immutable snapshots; trunk order,
  supplementary nodes and edges are JSON arrays inside the snapshot.
  Membership of nodes inside those JSON arrays cannot be expressed as
  SQLite foreign keys and is therefore validated by the service layer
  (PathService.add_version).
- ``import_batches`` (P5) records every import run for identifiability
  and idempotency audits (spec 9.3): batch id, source, strategy,
  counts and a JSON summary. Repeated imports of the same data are
  always attributable to a batch.
- Tables for ``ctx_`` (contexts) are reserved for later phases and
  intentionally not created here.
"""

from __future__ import annotations

SCHEMA_VERSION = 5

_SCHEMA: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS anchors (
        anchor_id TEXT PRIMARY KEY,
        anchor_type TEXT NOT NULL,
        name TEXT NOT NULL,
        definition TEXT,
        aliases TEXT NOT NULL DEFAULT '[]',
        parent_anchor_ids TEXT NOT NULL DEFAULT '[]',
        related_anchor_ids TEXT NOT NULL DEFAULT '[]',
        status TEXT NOT NULL DEFAULT 'active',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (anchor_type, name)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS events (
        event_id TEXT PRIMARY KEY,
        event_type TEXT NOT NULL,
        raw_content TEXT NOT NULL,
        normalized_content TEXT,
        source TEXT NOT NULL,
        occurred_at TEXT NOT NULL,
        recorded_at TEXT NOT NULL,
        context TEXT NOT NULL DEFAULT '{}',
        lifecycle_status TEXT NOT NULL DEFAULT 'active',
        validation_status TEXT,
        stance TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_events_event_type ON events (event_type)",
    "CREATE INDEX IF NOT EXISTS idx_events_occurred_at ON events (occurred_at)",
    """
    CREATE TABLE IF NOT EXISTS event_anchors (
        event_id TEXT NOT NULL REFERENCES events (event_id),
        anchor_id TEXT NOT NULL REFERENCES anchors (anchor_id),
        position INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (event_id, anchor_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_event_anchors_anchor ON event_anchors (anchor_id)",
    """
    CREATE TABLE IF NOT EXISTS event_relations (
        relation_id TEXT PRIMARY KEY,
        relation_type TEXT NOT NULL,
        from_event_id TEXT NOT NULL REFERENCES events (event_id),
        to_event_id TEXT NOT NULL REFERENCES events (event_id),
        source TEXT NOT NULL DEFAULT 'user',
        confirmation_status TEXT NOT NULL DEFAULT 'unconfirmed',
        evidence TEXT NOT NULL DEFAULT '[]',
        annotation TEXT,
        confirmed_by TEXT,
        confirmed_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (from_event_id, to_event_id, relation_type),
        CHECK (from_event_id <> to_event_id)
    )
    """,
    # idx_event_relations_from is covered by the UNIQUE index prefix
    # (from_event_id, to_event_id); only the reverse lookup needs its own index.
    "CREATE INDEX IF NOT EXISTS idx_event_relations_to ON event_relations (to_event_id)",
    """
    CREATE TABLE IF NOT EXISTS paths (
        path_id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        description TEXT,
        current_version INTEGER NOT NULL DEFAULT 0 CHECK (current_version >= 0),
        status TEXT NOT NULL DEFAULT 'active',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS path_nodes (
        node_id TEXT PRIMARY KEY,
        path_id TEXT NOT NULL REFERENCES paths (path_id),
        event_id TEXT NOT NULL REFERENCES events (event_id),
        anchor_ids TEXT NOT NULL DEFAULT '[]',
        chain_annotation TEXT,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_path_nodes_path ON path_nodes (path_id)",
    "CREATE INDEX IF NOT EXISTS idx_path_nodes_event ON path_nodes (event_id)",
    # Partial unique indexes: at most one NULL annotation per (path, event);
    # non-NULL annotations must be distinct per (path, event).
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_path_nodes_null_annot
        ON path_nodes (path_id, event_id)
        WHERE chain_annotation IS NULL
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_path_nodes_annot
        ON path_nodes (path_id, event_id, chain_annotation)
        WHERE chain_annotation IS NOT NULL
    """,
    """
    CREATE TABLE IF NOT EXISTS path_versions (
        path_version_id TEXT PRIMARY KEY,
        path_id TEXT NOT NULL REFERENCES paths (path_id),
        version INTEGER NOT NULL CHECK (version >= 1),
        node_ids TEXT NOT NULL,
        additional_node_ids TEXT NOT NULL DEFAULT '[]',
        path_edges TEXT NOT NULL DEFAULT '[]',
        annotation TEXT,
        created_at TEXT NOT NULL,
        UNIQUE (path_id, version)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_path_versions_path ON path_versions (path_id)",
    """
    CREATE TABLE IF NOT EXISTS gaps (
        gap_id TEXT PRIMARY KEY,
        gap_type TEXT NOT NULL,
        rule_id TEXT NOT NULL,
        rule_version TEXT NOT NULL,
        trigger_signature TEXT NOT NULL,
        status TEXT NOT NULL,
        source_event_ids TEXT NOT NULL DEFAULT '[]',
        source_path_id TEXT REFERENCES paths (path_id),
        source_path_version INTEGER,
        source_relation_id TEXT,
        missing_item TEXT,
        evidence TEXT NOT NULL DEFAULT '[]',
        confirmation_question TEXT,
        annotation TEXT,
        resolution_event_ids TEXT NOT NULL DEFAULT '[]',
        resolution_note TEXT,
        detected_at TEXT NOT NULL,
        resolved_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (rule_id, rule_version, trigger_signature),
        CHECK (gap_type IN ('missing_link', 'unresolved_question',
                             'contradiction', 'unverified_assumption')),
        CHECK (status IN ('detected', 'suggested', 'confirmed',
                          'dismissed', 'deferred', 'resolved')),
        CHECK (status <> 'resolved' OR resolved_at IS NOT NULL)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_gaps_status ON gaps (status)",
    """
    CREATE TABLE IF NOT EXISTS import_batches (
        import_batch_id TEXT PRIMARY KEY,
        source TEXT NOT NULL,
        strategy TEXT NOT NULL CHECK (strategy IN ('skip', 'new_id_remap')),
        format_version TEXT NOT NULL,
        imported_at TEXT NOT NULL,
        created_count INTEGER NOT NULL,
        skipped_count INTEGER NOT NULL,
        remapped_count INTEGER NOT NULL,
        rejected_count INTEGER NOT NULL,
        summary TEXT NOT NULL DEFAULT '[]'
    )
    """,
)


def get_schema_statements() -> tuple[str, ...]:
    """Return the DDL statements to (re)create the P1 schema."""
    return _SCHEMA

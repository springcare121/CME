"""Service layer for logical paths: registry, nodes and version snapshots.

This is the P1 foundation of the Logical Chain Engine (P3). P1 already
enforces the structural invariants of spec 3.4.8:

- snapshots are immutable and versioned (old versions are never
  overwritten in place);
- trunk order is defined by ``node_ids`` only;
- supplementary nodes live in ``additional_node_ids``;
- edge endpoints must belong to the version's node set;
- ``path_edges`` never re-define trunk adjacency.

The P3 orchestration layer (spec 5.3) is built on top of
``add_version`` and never bypasses these invariants: every structure
change reads the current version, builds a candidate structure,
validates it and lands as a NEW immutable snapshot while the registry
bump stays transactional. Old versions are always preserved.
"""

from __future__ import annotations

from typing import Any

from cme.core.exceptions import (
    CMEValidationError,
    ConstraintViolationError,
    ImmutableError,
    NotFoundError,
    ReferenceIntegrityError,
)
from cme.core.models.ids import IDPrefix, new_id, validate_id
from cme.core.models.path import LogicalPath, PathStatus
from cme.core.models.path_node import PathNode
from cme.core.models.path_version import PathEdge, PathVersion
from cme.core.models.utils import utc_now
from cme.core.services.common import build_model, ensure_ids_exist, enum_value
from cme.storage.repositories.anchor_repository import AnchorRepository
from cme.storage.repositories.event_repository import EventRepository
from cme.storage.repositories.path_node_repository import PathNodeRepository
from cme.storage.repositories.path_repository import PathRepository
from cme.storage.repositories.path_version_repository import (
    PathVersionRepository,
)

_PATH_IMMUTABLE = frozenset({"path_id", "current_version", "created_at"})
_PATH_UPDATABLE = frozenset({"name", "description", "status"})
_NODE_IMMUTABLE = frozenset({"node_id", "path_id", "event_id", "created_at"})
_NODE_UPDATABLE = frozenset({"chain_annotation", "anchor_ids"})


class PathService:
    """Manage the path registry, path nodes and path version snapshots."""

    def __init__(
        self,
        paths: PathRepository,
        nodes: PathNodeRepository,
        versions: PathVersionRepository,
        events: EventRepository,
        anchors: AnchorRepository,
    ) -> None:
        self._paths = paths
        self._nodes = nodes
        self._versions = versions
        self._events = events
        self._anchors = anchors

    # ------------------------------------------------------------------
    # path registry

    # ------------------------------------------------------------------
    # P5 import channel (spec 9.2): restore exported objects as-is.
    # The importer orchestrates ID-conflict strategy and reference
    # remapping; these methods keep the same structural rules as normal
    # writes and never recompute history (current_version, version
    # numbers, snapshot contents and timestamps are preserved).
    # ------------------------------------------------------------------
    def import_path(self, path: LogicalPath) -> LogicalPath:
        if self._paths.get(path.path_id) is not None:
            raise DuplicateError(
                f"LogicalPath {path.path_id} already exists; the importer must "
                "resolve ID conflicts before calling this method"
            )
        self._paths.insert(path)
        return path

    def import_node(self, node: PathNode) -> PathNode:
        if self._nodes.get(node.node_id) is not None:
            raise DuplicateError(
                f"PathNode {node.node_id} already exists; the importer must "
                "resolve ID conflicts before calling this method"
            )
        if self._paths.get(node.path_id) is None:
            raise ReferenceIntegrityError(
                f"node {node.node_id} references missing LogicalPath: "
                f"{node.path_id}"
            )
        if not self._events.exists(node.event_id):
            raise ReferenceIntegrityError(
                f"node {node.node_id} references missing CognitiveEvent: "
                f"{node.event_id}"
            )
        for existing in self._nodes.list_for_path_and_event(
            node.path_id, node.event_id
        ):
            if existing.chain_annotation == node.chain_annotation:
                raise ConstraintViolationError(
                    f"event {node.event_id} is already referenced in path "
                    f"{node.path_id} with the same chain_annotation "
                    f"({node.chain_annotation!r}); to present the same event "
                    "again, create a node with a different interpretation "
                    "(spec 3.3.4)"
                )
        self._nodes.insert(node)
        return node

    def import_version(self, version: PathVersion) -> PathVersion:
        """Restore a version snapshot byte-for-byte (spec 9.2).

        PathVersion history must NOT be recomputed or overwritten by an
        import: the exported snapshot (trunk order, supplementary nodes,
        edges, annotation, version number) is restored as-is. Node
        membership in the path is still validated - a restored snapshot
        may only reference nodes that belong to the same path
        (spec 3.4.8-5), which the importer guarantees by inserting
        nodes before versions.
        """
        if self._versions.get_by_id(version.path_version_id) is not None:
            raise DuplicateError(
                f"PathVersion {version.path_version_id} already exists; the "
                "importer must resolve ID conflicts before calling this method"
            )
        if self._versions.get(version.path_id, version.version) is not None:
            raise DuplicateError(
                f"PathVersion {version.path_id} v{version.version} already "
                "exists; a version number is history and cannot be imported "
                "twice"
            )
        if self._paths.get(version.path_id) is None:
            raise ReferenceIntegrityError(
                f"version snapshot references missing LogicalPath: "
                f"{version.path_id}"
            )
        for node_id in dict.fromkeys(
            list(version.node_ids) + list(version.additional_node_ids)
        ):
            node = self._nodes.get(node_id)
            if node is None:
                raise ReferenceIntegrityError(
                    f"version snapshot references missing PathNode: {node_id}"
                )
            if node.path_id != version.path_id:
                raise ConstraintViolationError(
                    f"path node {node_id} belongs to path {node.path_id}, not "
                    f"{version.path_id} (spec 3.4.8-5)"
                )
        self._versions.insert(version)
        return version

    def create_path(
        self,
        *,
        name: str,
        description: str | None = None,
        status: PathStatus | str = PathStatus.ACTIVE,
        path_id: str | None = None,
    ) -> LogicalPath:
        """Create a logical path. It starts at version 0 (no snapshot yet)."""
        path_id = path_id or new_id(IDPrefix.PATH)
        validate_id(path_id, IDPrefix.PATH, "LogicalPath")
        path = build_model(
            LogicalPath,
            {
                "path_id": path_id,
                "name": name,
                "description": description,
                "current_version": 0,
                "status": enum_value(status),
            },
        )
        self._paths.insert(path)
        return path

    def get_path(self, path_id: str) -> LogicalPath:
        return self._paths.get_or_fail(path_id)

    def update_path(self, path_id: str, **updates: Any) -> LogicalPath:
        """Update registry-level fields (name / description / status).

        Display-level adjustments do not create a new version (spec
        3.4.7). Structural changes go through ``add_version``.
        """
        invalid = set(updates) - _PATH_UPDATABLE
        if invalid:
            forbidden = sorted(invalid & _PATH_IMMUTABLE)
            if forbidden:
                raise ImmutableError(
                    f"path fields cannot be updated directly: {forbidden}; structural "
                    "changes belong to a new path version (add_version)"
                )
            raise CMEValidationError(f"unknown path fields: {sorted(invalid)}")
        if not updates:
            return self.get_path(path_id)
        current = self.get_path(path_id)
        data = current.model_dump()
        data.update(updates)
        data["updated_at"] = utc_now()
        updated = build_model(LogicalPath, data)
        self._paths.update(updated)
        return updated

    # ------------------------------------------------------------------
    # path nodes

    def create_node(
        self,
        *,
        path_id: str,
        event_id: str,
        anchor_ids: list[str] | None = None,
        chain_annotation: str | None = None,
        node_id: str | None = None,
    ) -> PathNode:
        """Reference a cognitive event inside a path (spec 3.3).

        - The path must exist and be active; the referenced event and
          anchors must exist (spec 8.2).
        - The same event may appear twice in one path only under a
          *different* interpretation: a second node with an identical
          ``chain_annotation`` is rejected (spec 3.3.4-6).
        - The same event can be referenced by nodes of any number of
          paths (spec 3.3.4-2).
        """
        path = self.get_path(path_id)
        if path.status != PathStatus.ACTIVE:
            raise ConstraintViolationError(
                f"path {path_id} is {path.status.value}; nodes can only be added "
                "to active paths"
            )
        if not self._events.exists(event_id):
            raise ReferenceIntegrityError(
                f"event_id references missing CognitiveEvent: {event_id}"
            )
        anchors_list = list(anchor_ids or [])
        ensure_ids_exist(
            self._anchors.exists,
            anchors_list,
            field="anchor_ids",
            entity="GlobalAnchor",
        )
        for existing in self._nodes.list_for_path_and_event(path_id, event_id):
            if existing.chain_annotation == chain_annotation:
                raise ConstraintViolationError(
                    f"event {event_id} is already referenced in path {path_id} with "
                    f"the same chain_annotation ({chain_annotation!r}); to present the "
                    "same event again, create a node with a different interpretation "
                    "(spec 3.3.4)"
                )
        node_id = node_id or new_id(IDPrefix.PATH_NODE)
        validate_id(node_id, IDPrefix.PATH_NODE, "PathNode")
        node = build_model(
            PathNode,
            {
                "node_id": node_id,
                "path_id": path_id,
                "event_id": event_id,
                "anchor_ids": anchors_list,
                "chain_annotation": chain_annotation,
            },
        )
        self._nodes.insert(node)
        return node

    def get_node(self, node_id: str) -> PathNode:
        return self._nodes.get_or_fail(node_id)

    def update_node(self, node_id: str, **updates: Any) -> PathNode:
        """Update a node's chain_annotation / anchor_ids.

        Once a node is referenced by any version snapshot, its
        interpretation is frozen: snapshots must stay stable, so a
        changed annotation belongs to a NEW node plus a new version
        (spec 3.4.7).
        """
        invalid = set(updates) - _NODE_UPDATABLE
        if invalid:
            forbidden = sorted(invalid & _NODE_IMMUTABLE)
            if forbidden:
                raise ImmutableError(
                    f"path node fields cannot be updated: {forbidden}"
                )
            raise CMEValidationError(f"unknown path node fields: {sorted(invalid)}")
        if not updates:
            return self.get_node(node_id)
        node = self.get_node(node_id)
        if self._versions.node_in_any_version(node.path_id, node_id):
            raise ImmutableError(
                f"path node {node_id} is referenced by a version snapshot of path "
                f"{node.path_id}; create a new node and a new path version instead "
                "(spec 3.4.7: snapshots must stay stable)"
            )
        if "anchor_ids" in updates:
            ensure_ids_exist(
                self._anchors.exists,
                updates["anchor_ids"],
                field="anchor_ids",
                entity="GlobalAnchor",
            )
        if "chain_annotation" in updates:
            for existing in self._nodes.list_for_path_and_event(
                node.path_id, node.event_id
            ):
                if (
                    existing.node_id != node_id
                    and existing.chain_annotation == updates["chain_annotation"]
                ):
                    raise ConstraintViolationError(
                        f"another node in path {node.path_id} already references "
                        f"event {node.event_id} with the same chain_annotation "
                        f"({updates['chain_annotation']!r})"
                    )
        data = node.model_dump()
        data.update(updates)
        updated = build_model(PathNode, data)
        self._nodes.update(updated)
        return updated

    def list_nodes(self, path_id: str) -> list[PathNode]:
        """All nodes created for a path (regardless of version membership)."""
        self.get_path(path_id)
        return self._nodes.list_for_path(path_id)

    def get_nodes_for_event(self, event_id: str) -> list[PathNode]:
        """All nodes in any path referencing one event (cross-path reuse view)."""
        if not self._events.exists(event_id):
            raise ReferenceIntegrityError(
                f"event_id references missing CognitiveEvent: {event_id}"
            )
        return self._nodes.list_for_event(event_id)

    # ------------------------------------------------------------------
    # path versions

    def add_version(
        self,
        path_id: str,
        *,
        node_ids: list[str],
        additional_node_ids: list[str] | None = None,
        path_edges: list[PathEdge | dict[str, Any]] | None = None,
        annotation: str | None = None,
        path_version_id: str | None = None,
    ) -> PathVersion:
        """Create a new immutable snapshot and bump ``current_version``.

        Structural validation (spec 3.4.8) happens in the PathVersion
        model; node membership in this path is checked here. The
        snapshot insert and the registry bump run in one transaction,
        so the registry can never point at a missing snapshot.
        """
        path = self.get_path(path_id)
        trunk = list(node_ids or [])
        additional = list(additional_node_ids or [])
        for node_id in dict.fromkeys(trunk + additional):
            node = self._nodes.get(node_id)
            if node is None:
                raise NotFoundError("PathNode", node_id)
            if node.path_id != path_id:
                raise ConstraintViolationError(
                    f"path node {node_id} belongs to path {node.path_id}, not "
                    f"{path_id} (spec 3.4.8-5: all nodes must belong to the path)"
                )
        edges = [self._build_edge(raw) for raw in (path_edges or [])]
        version_number = path.current_version + 1
        path_version_id = path_version_id or new_id(IDPrefix.PATH_VERSION)
        validate_id(path_version_id, IDPrefix.PATH_VERSION, "PathVersion")
        snapshot = build_model(
            PathVersion,
            {
                "path_version_id": path_version_id,
                "path_id": path_id,
                "version": version_number,
                "node_ids": trunk,
                "additional_node_ids": additional,
                "path_edges": [edge.model_dump(mode="json") for edge in edges],
                "annotation": annotation,
            },
        )
        with self._paths.database.transaction():
            self._versions.insert(snapshot)
            data = path.model_dump()
            data["current_version"] = version_number
            data["updated_at"] = utc_now()
            self._paths.update(build_model(LogicalPath, data))
        return snapshot

    def get_version(self, path_id: str, version: int) -> PathVersion:
        self.get_path(path_id)
        return self._versions.get_or_fail(path_id, version)

    def get_current_version(self, path_id: str) -> PathVersion:
        path = self.get_path(path_id)
        if path.current_version == 0:
            raise NotFoundError(
                "PathVersion", f"{path_id}#current (path has no version snapshots yet)"
            )
        return self._versions.get_or_fail(path_id, path.current_version)

    def list_versions(self, path_id: str) -> list[PathVersion]:
        """Full version history of a path, oldest first."""
        self.get_path(path_id)
        return self._versions.list_for_path(path_id)

    # ------------------------------------------------------------------
    # Logical Chain Engine orchestration (spec 5.1 / 5.3)
    #
    # Every method here follows the same discipline: read the current
    # version -> build the candidate structure -> validate through
    # add_version / the PathVersion model -> land as a NEW immutable
    # snapshot. Nothing ever mutates an existing version, and the
    # registry bump remains a single transaction inside add_version.
    # ------------------------------------------------------------------

    def create_path_from_events(
        self,
        *,
        name: str,
        event_ids: list[str],
        annotations: list[str | None] | None = None,
        description: str | None = None,
        path_id: str | None = None,
    ) -> LogicalPath:
        """Organize existing cognitive events into a new logical chain.

        Creates the path, one node per event (in the given order) and
        the first version snapshot. Convenience only - semantically
        identical to create_path + create_node + add_version.
        """
        if not event_ids:
            raise CMEValidationError(
                "create_path_from_events requires at least one event"
            )
        ensure_ids_exist(
            self._events.exists, event_ids, field="event_ids", entity="CognitiveEvent"
        )
        padded = self._pad_annotations(annotations, len(event_ids))
        path = self.create_path(name=name, description=description, path_id=path_id)
        nodes = [
            self.create_node(
                path_id=path.path_id,
                event_id=event_id,
                chain_annotation=annotation,
            )
            for event_id, annotation in zip(event_ids, padded)
        ]
        self.add_version(path.path_id, node_ids=[n.node_id for n in nodes])
        # Re-read: add_version bumped current_version in the registry.
        return self.get_path(path.path_id)

    def append_events(
        self,
        path_id: str,
        *,
        event_ids: list[str],
        annotations: list[str | None] | None = None,
    ) -> PathVersion:
        """Append events to the END of the current trunk (new version).

        An event already referenced by this path may appear again only
        under a different chain_annotation (create_node enforces it) -
        e.g. the same insight reused at a later reasoning stage.
        """
        trunk, additional, edges = self._snapshot_of(path_id)
        if not event_ids:
            raise CMEValidationError("append_events requires at least one event")
        ensure_ids_exist(
            self._events.exists, event_ids, field="event_ids", entity="CognitiveEvent"
        )
        padded = self._pad_annotations(annotations, len(event_ids))
        nodes = [
            self.create_node(
                path_id=path_id,
                event_id=event_id,
                chain_annotation=annotation,
            )
            for event_id, annotation in zip(event_ids, padded)
        ]
        return self.add_version(
            path_id,
            node_ids=trunk + [n.node_id for n in nodes],
            additional_node_ids=additional,
            path_edges=edges,
        )

    def reorder_trunk(self, path_id: str, *, node_ids: list[str]) -> PathVersion:
        """Reorder the trunk: same node set, new sequence (spec 5.1).

        Trunk order is the ONLY thing this changes - additional nodes and
        edges are carried over untouched.
        """
        trunk, additional, edges = self._snapshot_of(path_id)
        ordered = list(dict.fromkeys(node_ids))
        if sorted(ordered) != sorted(trunk) or len(ordered) != len(trunk):
            raise ConstraintViolationError(
                "reorder_trunk requires exactly the current trunk nodes, "
                "in a new order; adding or removing nodes is a different operation"
            )
        return self.add_version(
            path_id,
            node_ids=ordered,
            additional_node_ids=additional,
            path_edges=edges,
        )

    def add_supplement_events(
        self,
        path_id: str,
        *,
        event_ids: list[str],
        annotations: list[str | None] | None = None,
    ) -> PathVersion:
        """Add supplementary nodes (spec 3.4.5): in the version, but not on
        the trunk - they exist to be endpoints of branches/convergence or
        other in-path relations.
        """
        trunk, additional, edges = self._snapshot_of(path_id)
        if not event_ids:
            raise CMEValidationError("add_supplement_events requires at least one event")
        ensure_ids_exist(
            self._events.exists, event_ids, field="event_ids", entity="CognitiveEvent"
        )
        padded = self._pad_annotations(annotations, len(event_ids))
        nodes = [
            self.create_node(
                path_id=path_id,
                event_id=event_id,
                chain_annotation=annotation,
            )
            for event_id, annotation in zip(event_ids, padded)
        ]
        return self.add_version(
            path_id,
            node_ids=trunk,
            additional_node_ids=additional + [n.node_id for n in nodes],
            path_edges=edges,
        )

    def add_path_edges(
        self, path_id: str, *, edges: list[PathEdge | dict[str, Any]]
    ) -> PathVersion:
        """Add supplementary relation edges to the current version (spec
        3.4.6). Trunk adjacency must not be re-defined by an edge - the
        PathVersion model rejects that (spec 3.4.8-9)."""
        trunk, additional, current_edges = self._snapshot_of(path_id)
        if not edges:
            raise CMEValidationError("add_path_edges requires at least one edge")
        new_edges = [self._build_edge(raw) for raw in edges]
        return self.add_version(
            path_id,
            node_ids=trunk,
            additional_node_ids=additional,
            path_edges=current_edges + new_edges,
        )

    def remove_path_edges(
        self, path_id: str, *, edge_ids: list[str]
    ) -> PathVersion:
        """Remove supplementary relation edges from the current version."""
        trunk, additional, current_edges = self._snapshot_of(path_id)
        removed = set(edge_ids)
        if not removed:
            raise CMEValidationError("remove_path_edges requires at least one edge id")
        existing = {edge.edge_id for edge in current_edges}
        missing = sorted(removed - existing)
        if missing:
            raise NotFoundError("PathEdge", ", ".join(missing))
        kept = [edge for edge in current_edges if edge.edge_id not in removed]
        return self.add_version(
            path_id,
            node_ids=trunk,
            additional_node_ids=additional,
            path_edges=kept,
        )

    def split_path(
        self,
        path_id: str,
        *,
        node_ids: list[str],
        name: str,
        description: str | None = None,
    ) -> tuple[LogicalPath, PathVersion, PathVersion]:
        """Split trunk nodes out into a NEW independent path (spec 5.1).

        - The events keep their order and annotations; they are
          re-referenced by fresh nodes in the new path (event reuse
          across paths, spec 3.3.4-2 - a node never crosses paths).
        - The origin path gets a new version without those nodes; edges
          touching them are dropped together with them, because path
          edges are path-internal and never cross paths (spec 5.4).
        - Both sides remain valid chains; the link between the paths is
          the shared events (and any global event relations), not a
          cross-path edge.
        """
        trunk, additional, edges = self._snapshot_of(path_id)
        removed = list(dict.fromkeys(node_ids))
        removed_set = set(removed)
        unknown = [n for n in removed if n not in trunk]
        if unknown:
            raise ConstraintViolationError(
                f"split nodes are not in the current trunk of {path_id}: {unknown}"
            )
        remaining = [n for n in trunk if n not in removed_set]
        if not remaining:
            raise ConstraintViolationError(
                "split_path would leave the origin path with no trunk nodes; "
                "archiving the whole path is a registry status change instead"
            )
        kept_edges = [
            edge
            for edge in edges
            if edge.from_node_id not in removed_set
            and edge.to_node_id not in removed_set
        ]
        node_map = {node.node_id: node for node in (self.get_node(n) for n in removed)}
        new_path = self.create_path_from_events(
            name=name,
            event_ids=[node_map[n].event_id for n in removed],
            annotations=[node_map[n].chain_annotation for n in removed],
            description=description,
        )
        origin_version = self.add_version(
            path_id,
            node_ids=remaining,
            additional_node_ids=additional,
            path_edges=kept_edges,
        )
        new_version = self.get_current_version(new_path.path_id)
        # Re-read: create_path_from_events already bumped the registry.
        return self.get_path(new_path.path_id), origin_version, new_version

    def merge_paths(
        self, source_path_id: str, *, into_path_id: str
    ) -> PathVersion:
        """Merge another path's trunk into this one (spec 5.1).

        Event-level append: every source trunk event not already
        referenced by the target is appended to the target trunk (fresh
        nodes, event reuse); events already present are skipped. The
        source path is not modified - both histories stay intact.
        """
        if source_path_id == into_path_id:
            raise ConstraintViolationError("a path cannot merge into itself")
        s_trunk, _s_additional, _s_edges = self._snapshot_of(source_path_id)
        t_trunk, t_additional, t_edges = self._snapshot_of(into_path_id)
        if not s_trunk:
            raise ConstraintViolationError(
                f"source path {source_path_id} has no trunk nodes to merge"
            )
        target_nodes = self._nodes.list_for_path(into_path_id)
        # Events already referenced by the CURRENT version structure are
        # skipped; events that are path members but not referenced right
        # now (e.g. split off in an earlier version) get their EXISTING
        # node re-referenced - nodes are path members, snapshots only
        # reference them (spec 3.4.7: versions reuse node ids).
        structure_ids = set(t_trunk) | set(t_additional)
        target_events = {
            node.event_id for node in target_nodes if node.node_id in structure_ids
        }
        member_by_event: dict[str, PathNode] = {}
        for node in target_nodes:
            member_by_event.setdefault(node.event_id, node)
        source_nodes = {
            node.node_id: node for node in (self.get_node(n) for n in s_trunk)
        }
        tail: list[str] = []
        fresh: list[tuple[str, str | None]] = []
        for node_id in s_trunk:
            event_id = source_nodes[node_id].event_id
            if event_id in target_events:
                continue
            existing = member_by_event.get(event_id)
            if existing is not None:
                tail.append(existing.node_id)
                continue
            fresh.append((event_id, source_nodes[node_id].chain_annotation))
        for event_id, annotation in fresh:
            node = self.create_node(
                path_id=into_path_id,
                event_id=event_id,
                chain_annotation=annotation,
            )
            tail.append(node.node_id)
        if not tail:
            raise ConstraintViolationError(
                f"nothing to merge: every trunk event of {source_path_id} "
                f"is already referenced by {into_path_id}"
            )
        return self.add_version(
            into_path_id,
            node_ids=t_trunk + tail,
            additional_node_ids=t_additional,
            path_edges=t_edges,
        )

    # ------------------------------------------------------------------
    # orchestration internals

    def _snapshot_of(
        self, path_id: str
    ) -> tuple[list[str], list[str], list[PathEdge]]:
        """Read the current version structure (spec 5.3 step 1).

        A path that has not received any version yet has an empty
        structure - orchestration methods treat it as an empty chain and
        add_version will produce version 1.
        """
        path = self.get_path(path_id)
        if path.current_version == 0:
            return [], [], []
        version = self.get_current_version(path_id)
        return (
            list(version.node_ids),
            list(version.additional_node_ids),
            list(version.path_edges),
        )

    @staticmethod
    def _pad_annotations(
        annotations: list[str | None] | None, count: int
    ) -> list[str | None]:
        if annotations is None:
            return [None] * count
        if len(annotations) != count:
            raise CMEValidationError(
                f"annotations must match event_ids one-to-one "
                f"({len(annotations)} given, {count} events)"
            )
        return list(annotations)

    # ------------------------------------------------------------------
    # internal

    def _build_edge(self, raw: PathEdge | dict[str, Any]) -> PathEdge:
        """Normalize a path edge input (model or dict), auto-assigning edge_id."""
        if isinstance(raw, PathEdge):
            data = raw.model_dump()
        elif isinstance(raw, dict):
            data = dict(raw)
        else:
            raise CMEValidationError(f"invalid path edge definition: {raw!r}")
        data.setdefault("edge_id", new_id(IDPrefix.PATH_EDGE))
        return build_model(PathEdge, data)

"""Service layer for logical paths: registry, nodes and version snapshots.

This is the P1 foundation of the Logical Chain Engine (P3). P1 already
enforces the structural invariants of spec 3.4.8:

- snapshots are immutable and versioned (old versions are never
  overwritten in place);
- trunk order is defined by ``node_ids`` only;
- supplementary nodes live in ``additional_node_ids``;
- edge endpoints must belong to the version's node set;
- ``path_edges`` never re-define trunk adjacency.

Higher-level Logical Chain Engine operations (branch, converge, split,
merge, reorder helpers) will be built on top of ``add_version`` in P3
without changing these invariants.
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

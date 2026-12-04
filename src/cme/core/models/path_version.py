"""Path Version model - immutable structure snapshots (spec section 3.4).

Each PathVersion is a full snapshot of:
- ``node_ids``: the ordered trunk sequence (the single source of truth
  for trunk order),
- ``additional_node_ids``: supplementary nodes not on the trunk,
- ``path_edges``: supplementary relations the trunk order cannot express.

Consistency rules enforced here (spec 3.4.8 + 3.4.5):
1. No duplicates within ``node_ids``.
2. No duplicates within ``additional_node_ids``.
3. Trunk and supplementary sets must be disjoint.
4. Edge endpoints must belong to this version's node set.
5. A snapshot must contain at least one node.
6. ``path_edges`` must not re-define trunk adjacency: an edge whose two
   endpoints are consecutive trunk nodes duplicates the order defined by
   ``node_ids`` and is rejected (any relation type, either direction).
7. ``branches_to`` must point to an additional node; ``converges_to``
   must originate from an additional node.
8. Edge ids and (from, to, relation_type) pairs must be unique within
   the version.

Cross-object checks (all nodes belong to the same path, referenced
events exist) are enforced by the service layer.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from cme.core.models.ids import IDPrefix, validate_id
from cme.core.models.utils import coerce_datetime, utc_now


class PathEdgeRelation(str, Enum):
    """Supplementary relation types within a path version (spec 3.4.6)."""

    BRANCHES_TO = "branches_to"
    CONVERGES_TO = "converges_to"
    LOGICAL_SUPPORT = "logical_support"
    CONTRADICTS = "contradicts"
    CAUSES = "causes"
    RELATED_TO = "related_to"


class PathEdge(BaseModel):
    """A supplementary relation edge between two nodes of one path version."""

    model_config = ConfigDict(extra="forbid")

    edge_id: str
    from_node_id: str
    to_node_id: str
    relation_type: PathEdgeRelation
    annotation: str | None = None
    evidence_event_ids: list[str] = Field(default_factory=list)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    created_at: datetime = Field(default_factory=utc_now)

    @field_validator("edge_id")
    @classmethod
    def _check_edge_id(cls, value: str) -> str:
        return validate_id(value, IDPrefix.PATH_EDGE, "PathEdge")

    @field_validator("from_node_id", "to_node_id")
    @classmethod
    def _check_node_refs(cls, value: str) -> str:
        return validate_id(value, IDPrefix.PATH_NODE, "PathNode reference")

    @field_validator("evidence_event_ids")
    @classmethod
    def _check_evidence(cls, value: list[str]) -> list[str]:
        for item in value:
            validate_id(item, IDPrefix.EVENT, "evidence event reference")
        if len(value) != len(set(value)):
            raise ValueError("evidence_event_ids must be unique")
        return value

    @field_validator("created_at", mode="before")
    @classmethod
    def _coerce_datetimes(cls, value: object) -> object:
        return coerce_datetime(value)

    @model_validator(mode="after")
    def _check_no_self_loop(self) -> "PathEdge":
        if self.from_node_id == self.to_node_id:
            raise ValueError("a path edge must connect two different nodes")
        return self


class PathVersion(BaseModel):
    """An immutable snapshot of a path's structure."""

    model_config = ConfigDict(extra="forbid")

    path_version_id: str
    path_id: str
    version: int = Field(ge=1)
    node_ids: list[str] = Field(default_factory=list)
    additional_node_ids: list[str] = Field(default_factory=list)
    path_edges: list[PathEdge] = Field(default_factory=list)
    annotation: str | None = None
    created_at: datetime = Field(default_factory=utc_now)

    @field_validator("path_version_id")
    @classmethod
    def _check_version_id(cls, value: str) -> str:
        return validate_id(value, IDPrefix.PATH_VERSION, "PathVersion")

    @field_validator("path_id")
    @classmethod
    def _check_path_id(cls, value: str) -> str:
        return validate_id(value, IDPrefix.PATH, "PathVersion path reference")

    @field_validator("node_ids", "additional_node_ids")
    @classmethod
    def _check_node_lists(cls, value: list[str]) -> list[str]:
        for item in value:
            validate_id(item, IDPrefix.PATH_NODE, "PathNode reference")
        if len(value) != len(set(value)):
            raise ValueError("node lists must not contain duplicates")
        return value

    @field_validator("version")
    @classmethod
    def _check_version(cls, value: int) -> int:
        if value < 1:
            raise ValueError("version must be >= 1")
        return value

    @field_validator("created_at", mode="before")
    @classmethod
    def _coerce_datetimes(cls, value: object) -> object:
        return coerce_datetime(value)

    @model_validator(mode="after")
    def _check_structure(self) -> "PathVersion":
        trunk = self.node_ids
        additional = self.additional_node_ids

        overlap = set(trunk) & set(additional)
        if overlap:
            raise ValueError(
                f"nodes appear in both trunk and additional sets: {sorted(overlap)}"
            )
        if not trunk and not additional:
            raise ValueError("a path version must contain at least one node")

        universe = set(trunk) | set(additional)
        additional_set = set(additional)
        trunk_pairs = {
            (trunk[i], trunk[i + 1]) for i in range(len(trunk) - 1)
        }

        seen_edge_ids: set[str] = set()
        seen_pairs: set[tuple[str, str, PathEdgeRelation]] = set()
        for edge in self.path_edges:
            if edge.edge_id in seen_edge_ids:
                raise ValueError(f"duplicate edge_id in path version: {edge.edge_id}")
            seen_edge_ids.add(edge.edge_id)

            for endpoint in (edge.from_node_id, edge.to_node_id):
                if endpoint not in universe:
                    raise ValueError(
                        f"path edge {edge.edge_id} references node {endpoint} "
                        "which is not part of this version's node set"
                    )

            pair_key = (edge.from_node_id, edge.to_node_id, edge.relation_type)
            if pair_key in seen_pairs:
                raise ValueError(
                    f"duplicate edge ({edge.from_node_id} -> {edge.to_node_id}, "
                    f"{edge.relation_type.value}) in path version"
                )
            seen_pairs.add(pair_key)

            if (
                (edge.from_node_id, edge.to_node_id) in trunk_pairs
                or (edge.to_node_id, edge.from_node_id) in trunk_pairs
            ):
                raise ValueError(
                    f"path edge {edge.edge_id} duplicates trunk adjacency between "
                    f"{edge.from_node_id} and {edge.to_node_id}; trunk order is "
                    "defined by node_ids only"
                )

            if (
                edge.relation_type == PathEdgeRelation.BRANCHES_TO
                and edge.to_node_id not in additional_set
            ):
                raise ValueError(
                    f"branches_to edge {edge.edge_id} must point to an additional node"
                )
            if (
                edge.relation_type == PathEdgeRelation.CONVERGES_TO
                and edge.from_node_id not in additional_set
            ):
                raise ValueError(
                    f"converges_to edge {edge.edge_id} must originate from an "
                    "additional node"
                )
        return self

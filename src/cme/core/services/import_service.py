"""JSON import service (P5.4, spec 9.2 / 9.3).

The importer ORCHESTRATES; the actual writes go through the service
layer's import channel (``import_anchor`` / ``import_event`` / ...).
There is no special bulk-write path that bypasses services - batch
import is not a loophole around the single-writer architecture.

Two phases, aligned with the P2 transaction semantics:

**Phase 1 - validation (no writes).** Parse rows, resolve ID conflicts
against the store (``skip`` keeps existing objects untouched;
``new_id_remap`` assigns fresh IDs and translates EVERY internal
reference, including node ids inside version snapshots and object ids
embedded in gap trigger signatures). Anchors are identity objects: an
imported anchor whose (type, name) already exists in the store is
ALIASED to the store anchor for both strategies - remapping it would
create a second anchor for the same identity. Rows failing validation
are rejected with a reason; dangling references cascade (dropping a row
can dangle others, so the check iterates to a fixed point).

**Phase 2 - execution (one transaction).** Surviving rows are written
in dependency order inside a single store transaction. Any failure
there rolls the WHOLE import back - including the SMAS index undo hooks
registered in P2. The importer never produces a partially committed
state to "get as much in as possible": rows skipped or rejected in
phase 1 are safe; a mid-execution failure means the import did not
happen. The attempt is still recorded in ``import_batches`` for audit
(spec 9.3), with the failure in the summary.

Import restores recorded history and never recomputes it: lifecycle
statuses, confirmation states, version numbers, snapshot contents,
timestamps and gap rule versions are preserved as-is.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from cme.core.exceptions import CMEError
from cme.core.models.anchor import GlobalAnchor
from cme.core.models.event import CognitiveEvent
from cme.core.models.event_relation import EventRelation
from cme.core.models.gap import CognitiveGap
from cme.core.models.ids import IDPrefix, new_id
from cme.core.models.path import LogicalPath
from cme.core.models.path_node import PathNode
from cme.core.models.path_version import PathVersion
from cme.core.models.utils import utc_now
from cme.core.services.export_service import DATA_SECTIONS, FORMAT_NAME

SUPPORTED_FORMAT_VERSIONS = ("1.0",)
STRATEGIES = ("skip", "new_id_remap")

#: model class per section, in the order sections must be written
_SECTION_MODEL: dict[str, type] = {
    "anchors": GlobalAnchor,
    "events": CognitiveEvent,
    "relations": EventRelation,
    "paths": LogicalPath,
    "path_nodes": PathNode,
    "path_versions": PathVersion,
    "gaps": CognitiveGap,
}

#: primary id attribute per section
_ID_ATTR = {
    "anchors": "anchor_id",
    "events": "event_id",
    "relations": "relation_id",
    "paths": "path_id",
    "path_nodes": "node_id",
    "path_versions": "path_version_id",
    "gaps": "gap_id",
}

#: new-id prefix per section (new_id_remap); path_versions have a
#: composite key (path_id, version) and are never id-remapped themselves
_SECTION_PREFIX = {
    "anchors": IDPrefix.ANCHOR,
    "events": IDPrefix.EVENT,
    "relations": IDPrefix.EVENT_RELATION,
    "paths": IDPrefix.PATH,
    "path_nodes": IDPrefix.PATH_NODE,
    "path_versions": IDPrefix.PATH_VERSION,
    "gaps": IDPrefix.GAP,
}

#: reference fields per section. ``x[]`` = list field of ids;
#: ``a[].b`` = nested list field. References are translated by
#: new_id_remap and validated by the cascade.
_REF_FIELDS: dict[str, list[str]] = {
    "anchors": ["parent_anchor_ids[]", "related_anchor_ids[]"],
    "events": ["anchor_ids[]", "supersedes_event_ids[]"],
    "relations": ["from_event_id", "to_event_id"],
    "paths": [],
    "path_nodes": ["path_id", "event_id"],
    "path_versions": [
        "path_id",
        "node_ids[]",
        "additional_node_ids[]",
        "path_edges[].from_node_id",
        "path_edges[].to_node_id",
        "path_edges[].evidence_event_ids[]",
    ],
    "gaps": [
        "source_event_ids[]",
        "source_path_id",
        "source_relation_id",
        "resolution_event_ids[]",
    ],
}


class ImportError_(CMEError):
    """Import payload is unusable (bad format / unreadable)."""


@dataclass
class ImportProblem:
    """One rejected/skipped/remapped row with the reason (audit trail)."""

    section: str
    object_id: str
    kind: str  # "rejected" | "skipped" | "remapped"
    reason: str


@dataclass
class ImportReport:
    import_batch_id: str
    strategy: str
    source: str
    format_version: str
    imported_at: datetime
    created: int = 0
    remapped: int = 0
    skipped: int = 0
    rejected: int = 0
    problems: list[ImportProblem] = field(default_factory=list)
    #: set only when execution rolled back - then nothing was written
    error: str | None = None

    @property
    def total(self) -> int:
        return self.created + self.remapped + self.skipped + self.rejected

    def to_payload(self) -> dict[str, Any]:
        return {
            "import_batch_id": self.import_batch_id,
            "strategy": self.strategy,
            "source": self.source,
            "format_version": self.format_version,
            "imported_at": self.imported_at.isoformat(),
            "created": self.created,
            "remapped": self.remapped,
            "skipped": self.skipped,
            "rejected": self.rejected,
            "total": self.total,
            "problems": [p.__dict__ for p in self.problems],
            "error": self.error,
        }


class _Row:
    """One validated, in-flight import row."""

    __slots__ = ("section", "obj", "row_id", "remapped")

    def __init__(self, section: str, obj: Any, remapped: bool = False):
        self.section = section
        self.obj = obj
        self.remapped = remapped
        self.row_id = _row_id_of(section, obj)

    def refresh_id(self) -> None:
        self.row_id = _row_id_of(self.section, self.obj)


def _row_id_of(section: str, obj: Any) -> str:
    return getattr(obj, _ID_ATTR[section])


def _collect_refs(section: str, obj: Any) -> set[str]:
    refs: set[str] = set()
    for spec in _REF_FIELDS[section]:
        if "[]." in spec:
            attr, sub = spec.split("[].", 1)
            for item in getattr(obj, attr):
                if sub.endswith("[]"):
                    refs.update(getattr(item, sub[:-2]))
                else:
                    value = getattr(item, sub)
                    if value is not None:
                        refs.add(value)
        elif spec.endswith("[]"):
            refs.update(getattr(obj, spec[:-2]))
        else:
            value = getattr(obj, spec)
            if value is not None:
                refs.add(value)
    return refs


def _rewrite_refs(section: str, obj: Any, translation: dict[str, str]) -> None:
    """Translate every referenced ID in place (new_id_remap / alias)."""
    for spec in _REF_FIELDS[section]:
        if "[]." in spec:
            attr, sub = spec.split("[].", 1)
            for item in getattr(obj, attr):
                if sub.endswith("[]"):
                    inner = sub[:-2]
                    setattr(
                        item,
                        inner,
                        [translation.get(v, v) for v in getattr(item, inner)],
                    )
                else:
                    current = getattr(item, sub)
                    if current is not None:
                        setattr(item, sub, translation.get(current, current))
        elif spec.endswith("[]"):
            attr = spec[:-2]
            setattr(obj, attr, [translation.get(v, v) for v in getattr(obj, attr)])
        else:
            current = getattr(obj, spec)
            if current is not None:
                setattr(obj, spec, translation.get(current, current))


def _rewrite_gap_signature(gap: CognitiveGap, translation: dict[str, str]) -> None:
    """Translate object ids embedded in the trigger signature.

    Signatures embed rule-specific ids (path/node for GAP-001, event for
    GAP-002/004, relation for GAP-003). Without this rewrite a remapped
    import would carry stale keys while the next ``recheck`` fires fresh
    gaps for the remapped ids - breaking the one-gap-per-trigger
    contract. ``mode="json"`` revalidation keeps enum/format integrity.
    """
    if not translation:
        return
    signature = gap.trigger_signature
    for old, new in translation.items():
        signature = signature.replace(old, new)
    if signature != gap.trigger_signature:
        gap.trigger_signature = signature


class ImportService:
    """Two-phase JSON import (``cme-json`` v1.0)."""

    def __init__(
        self,
        *,
        database,
        anchors,
        events,
        relations,
        paths,
        gaps,
        anchor_repo,
        event_repo,
        relation_repo,
        path_repo,
        node_repo,
        version_repo,
        gap_repo,
    ):
        self._db = database
        self._anchors = anchors
        self._events = events
        self._relations = relations
        self._paths = paths
        self._gaps = gaps
        self._anchor_repo = anchor_repo
        self._event_repo = event_repo
        self._relation_repo = relation_repo
        self._path_repo = path_repo
        self._node_repo = node_repo
        self._version_repo = version_repo
        self._gap_repo = gap_repo

    # ------------------------------------------------------------------
    # public API
    # ------------------------------------------------------------------
    def run(
        self,
        payload: dict[str, Any] | str,
        *,
        strategy: str = "skip",
        source: str = "unspecified",
    ) -> ImportReport:
        """Validate + execute an import; never partially commits."""
        if strategy not in STRATEGIES:
            raise ImportError_(
                f"unknown strategy {strategy!r}; use one of {STRATEGIES}"
            )
        if isinstance(payload, str):
            with open(payload, encoding="utf-8") as handle:
                payload = json.load(handle)

        report = ImportReport(
            import_batch_id=new_id(IDPrefix.IMPORT_BATCH),
            strategy=strategy,
            source=source,
            format_version=str(payload.get("format_version")),
            imported_at=utc_now(),
        )

        self._check_format(payload)
        rows, problems = self._validate(payload["data"], strategy)
        report.problems = problems
        report.skipped = sum(1 for p in problems if p.kind == "skipped")
        report.rejected = sum(1 for p in problems if p.kind == "rejected")

        if rows:
            self._execute(rows, report)

        if report.error is None:
            report.created = sum(1 for r in rows if not r.remapped)
            report.remapped = sum(1 for r in rows if r.remapped)
        self._record_batch(report)
        return report

    # ------------------------------------------------------------------
    # phase 1: validation (no writes)
    # ------------------------------------------------------------------
    def _check_format(self, payload: Any) -> None:
        if not isinstance(payload, dict):
            raise ImportError_("payload root must be a JSON object")
        fmt = payload.get("format")
        if fmt != FORMAT_NAME:
            raise ImportError_(f"unsupported format {fmt!r}; expected {FORMAT_NAME!r}")
        version = str(payload.get("format_version"))
        if version not in SUPPORTED_FORMAT_VERSIONS:
            raise ImportError_(
                f"unsupported format_version {version!r}; supported: "
                + ", ".join(SUPPORTED_FORMAT_VERSIONS)
            )
        data = payload.get("data")
        if not isinstance(data, dict):
            raise ImportError_("payload is missing the 'data' object")
        unknown = [k for k in data if k not in DATA_SECTIONS]
        if unknown:
            raise ImportError_(f"unknown data sections: {', '.join(sorted(unknown))}")
        for section in DATA_SECTIONS:
            if section not in data:
                raise ImportError_(f"data is missing section {section!r}")
            if not isinstance(data[section], list):
                raise ImportError_(f"section {section!r} must be a JSON array")

    def _validate(
        self, data: dict, strategy: str
    ) -> tuple[list[_Row], list[ImportProblem]]:
        problems: list[ImportProblem] = []

        # ---- 1. parse + payload-internal id uniqueness ----------------
        parsed: list[_Row] = []
        seen_ids: set[str] = set()
        for section in DATA_SECTIONS:
            model = _SECTION_MODEL[section]
            for raw in data[section]:
                try:
                    obj = model.model_validate(raw)
                except Exception as exc:  # pydantic ValidationError (+ defensive: malformed raw dicts)
                    problems.append(
                        ImportProblem(
                            section,
                            str(raw.get(_row_key_name(section))) if isinstance(raw, dict) else "<unreadable>",
                            "rejected",
                            f"validation failed: {exc}",
                        )
                    )
                    continue
                row = _Row(section, obj)
                if row.row_id in seen_ids:
                    problems.append(
                        ImportProblem(
                            section, row.row_id, "rejected",
                            "duplicate id inside the import payload",
                        )
                    )
                    continue
                seen_ids.add(row.row_id)
                parsed.append(row)

        # ---- 2. store identity conflicts (skip / remap / alias) -------
        translation: dict[str, str] = {}
        live: list[_Row] = []
        for row in parsed:
            self._resolve_store_conflict(row, strategy, translation, live, problems)
        for row in live:
            row.refresh_id()

        # ---- 3. apply translation to every surviving row --------------
        if translation:
            for row in live:
                _rewrite_refs(row.section, row.obj, translation)
                if row.section == "gaps":
                    _rewrite_gap_signature(row.obj, translation)
            for row in live:
                row.refresh_id()

        # ---- 4. semantic duplicates (payload + store) ----------------
        skipped = self._filter_semantic_duplicates(live, problems)
        live = [r for r in live if id(r) not in {id(s) for s in skipped}]

        # ---- 5. prune to a fixed point ---------------------------------
        # Reference cascades and the path current_version check feed each
        # other: dropping a path (bad current_version) dangles its nodes
        # and snapshots; dropping a snapshot dangles a path's
        # current_version. Both run inside ONE loop until stable, or a
        # later structural reject would surface as a mid-import rollback
        # instead of a validation-time reject.
        live = self._prune_to_fixpoint(live, problems)

        return live, problems

    def _resolve_store_conflict(
        self,
        row: _Row,
        strategy: str,
        translation: dict[str, str],
        live: list[_Row],
        problems: list[ImportProblem],
    ) -> None:
        section, obj = row.section, row.obj

        if section == "anchors":
            existing = self._anchor_repo.find_by_name(
                obj.anchor_type.value, obj.name
            )
            if existing is not None:
                if existing.anchor_id == obj.anchor_id:
                    problems.append(
                        ImportProblem(
                            "anchors", row.row_id, "skipped",
                            "identical anchor already exists in the store",
                        )
                    )
                    return
                # same (type, name) under a different id is THE SAME
                # identity object: alias it for both strategies - remapping
                # would create a second anchor for one identity
                translation[obj.anchor_id] = existing.anchor_id
                problems.append(
                    ImportProblem(
                        "anchors", obj.anchor_id, "skipped",
                        f"alias: anchor identity ('{obj.anchor_type.value}', "
                        f"{obj.name!r}) already exists as {existing.anchor_id}; "
                        "references were translated to the existing anchor",
                    )
                )
                return
        if section == "path_versions":
            # a version snapshot carries TWO identities: its row id
            # (remappable) and its semantic key (path_id, version) -
            # version numbers are history and must never be renumbered.
            # The path REFERENCE is translated before the key check, else
            # a snapshot of a remapped path would collide with the old
            # path's snapshots.
            translated_path = translation.get(obj.path_id, obj.path_id)
            id_conflict = self._version_repo.get_by_id(
                obj.path_version_id
            ) is not None
            key_conflict = (
                self._version_repo.get(translated_path, obj.version) is not None
            )
            if id_conflict or key_conflict:
                if strategy == "skip":
                    problems.append(
                        ImportProblem(
                            section, row.row_id, "skipped",
                            "a version snapshot with this identity already "
                            "exists in the store (strategy: skip)",
                        )
                    )
                    return
                if key_conflict:
                    raise ImportError_(
                        "new_id_remap cannot remap a PathVersion: the "
                        f"version number {obj.version} of "
                        f"{translated_path} is part of its identity and "
                        f"already has a snapshot in the store; re-export or "
                        "choose the skip strategy"
                    )
                new = new_id(IDPrefix.PATH_VERSION)
                translation[obj.path_version_id] = new
                obj.path_version_id = new
                row.remapped = True
                problems.append(
                    ImportProblem(
                        section, row.row_id, "remapped",
                        f"id conflicted in the store and was remapped to {new}",
                    )
                )
            live.append(row)
            return
        if self._store_exists(section, obj):
            if strategy == "skip":
                problems.append(
                    ImportProblem(
                        section, row.row_id, "skipped",
                        "an object with this identity already exists in the "
                        "store (strategy: skip)",
                    )
                )
                return
            new = new_id(_SECTION_PREFIX[section])
            # record the mapping FIRST - every later row (nodes, version
            # snapshots, gap sources, trigger signatures) rewrites its
            # references through this translation table
            translation[getattr(obj, _ID_ATTR[section])] = new
            setattr(obj, _ID_ATTR[section], new)
            row.remapped = True
            problems.append(
                ImportProblem(
                    section, row.row_id, "remapped",
                    f"id conflicted in the store and was remapped to {new}",
                )
            )
        live.append(row)

    def _store_exists(self, section: str, obj: Any) -> bool:
        if section == "anchors":
            return self._anchor_repo.exists(obj.anchor_id)
        if section == "events":
            return self._event_repo.exists(obj.event_id)
        if section == "relations":
            return self._relation_repo.get(obj.relation_id) is not None
        if section == "paths":
            return self._path_repo.get(obj.path_id) is not None
        if section == "path_nodes":
            return self._node_repo.get(obj.node_id) is not None
        if section == "gaps":
            return self._gap_repo.get(obj.gap_id) is not None
        raise AssertionError(section)

    def _filter_semantic_duplicates(
        self, live: list[_Row], problems: list[ImportProblem]
    ) -> list[_Row]:
        """Uniqueness rules the store enforces beyond raw ids."""
        skipped: list[_Row] = []
        relations = [r for r in live if r.section == "relations"]
        triples_seen: set[tuple] = set()
        for row in live:
            obj = row.obj
            reason = None
            if row.section == "relations":
                triple = (
                    obj.relation_type.value,
                    obj.from_event_id,
                    obj.to_event_id,
                )
                if triple in triples_seen:
                    reason = (
                        "the payload contains another identical relation "
                        f"'{triple[0]}' {triple[1]} -> {triple[2]}"
                    )
                else:
                    dup = self._relation_repo.find_by_triple(*triple)
                    if dup is not None:
                        reason = (
                            f"a '{triple[0]}' relation {triple[1]} -> {triple[2]} "
                            f"already exists in the store ({dup.relation_id})"
                        )
                triples_seen.add(
                    (obj.relation_type.value, obj.from_event_id, obj.to_event_id)
                )
            elif row.section == "path_nodes":
                for existing in self._node_repo.list_for_path_and_event(
                    obj.path_id, obj.event_id
                ):
                    if existing.chain_annotation == obj.chain_annotation:
                        reason = (
                            f"path {obj.path_id} already presents event "
                            f"{obj.event_id} with the same chain_annotation"
                        )
                        break
            elif row.section == "gaps":
                for existing in self._gap_repo.list_all():
                    if existing.key == obj.key:
                        reason = (
                            f"a gap for rule {obj.rule_id} v{obj.rule_version} "
                            f"with the same trigger already exists "
                            f"({existing.gap_id})"
                        )
                        break
            if reason is not None:
                problems.append(
                    ImportProblem(row.section, row.row_id, "skipped", reason)
                )
                skipped.append(row)
        return skipped

    def _prune_to_fixpoint(
        self, live: list[_Row], problems: list[ImportProblem]
    ) -> list[_Row]:
        alive = list(live)
        while True:
            after_refs = self._cascade_refs(alive, problems)
            after_cv = self._check_current_versions(after_refs, problems)
            if len(after_cv) == len(alive):
                return after_cv
            alive = after_cv

    def _cascade_refs(
        self, live: list[_Row], problems: list[ImportProblem]
    ) -> list[_Row]:
        """Drop rows whose references dangle; iterate to a fixed point."""
        alive = list(live)
        while True:
            available = {row.row_id for row in alive}
            dropped: list[_Row] = []
            for row in alive:
                for ref in _collect_refs(row.section, row.obj):
                    if ref not in available and not self._ref_in_store(ref):
                        dropped.append(row)
                        problems.append(
                            ImportProblem(
                                row.section, row.row_id, "rejected",
                                f"references missing object {ref} and was "
                                "dropped (cascading reject)",
                            )
                        )
                        break
            if not dropped:
                return alive
            dropped_ids = {id(r) for r in dropped}
            alive = [r for r in alive if id(r) not in dropped_ids]

    def _ref_in_store(self, ref: str) -> bool:
        if ref.startswith(IDPrefix.ANCHOR):
            return self._anchor_repo.exists(ref)
        if ref.startswith(IDPrefix.EVENT):
            return self._event_repo.exists(ref)
        if ref.startswith(IDPrefix.PATH_NODE):
            return self._node_repo.get(ref) is not None
        if ref.startswith(IDPrefix.PATH):
            return self._path_repo.get(ref) is not None
        if ref.startswith(IDPrefix.EVENT_RELATION):
            return self._relation_repo.get(ref) is not None
        return False

    def _check_current_versions(
        self, live: list[_Row], problems: list[ImportProblem]
    ) -> list[_Row]:
        """A path's current_version must point at an existing snapshot."""
        snapshots = {
            (row.obj.path_id, row.obj.version)
            for row in live
            if row.section == "path_versions"
        }
        alive: list[_Row] = []
        for row in live:
            if row.section == "paths" and row.obj.current_version > 0:
                cv = row.obj.current_version
                if (
                    (row.obj.path_id, cv) not in snapshots
                    and self._version_repo.get(row.obj.path_id, cv) is None
                ):
                    problems.append(
                        ImportProblem(
                            "paths", row.row_id, "rejected",
                            f"current_version v{cv} has no snapshot in the "
                            "payload or the store",
                        )
                    )
                    continue
            alive.append(row)
        return alive

    # ------------------------------------------------------------------
    # phase 2: execution (one transaction)
    # ------------------------------------------------------------------
    def _execute(self, rows: list[_Row], report: ImportReport) -> None:
        ordered = sorted(rows, key=lambda r: DATA_SECTIONS.index(r.section))
        failed: _Row | None = None
        try:
            with self._db.transaction():
                for row in ordered:
                    failed = row
                    self._import_one(row)
        except CMEError as exc:
            report.error = (
                f"import rolled back after failure on {failed.section} "
                f"{failed.row_id}: {exc}"
            )

    def _import_one(self, row: _Row) -> None:
        section, obj = row.section, row.obj
        if section == "anchors":
            self._anchors.import_anchor(obj)
        elif section == "events":
            self._events.import_event(obj)
        elif section == "relations":
            self._relations.import_relation(obj)
        elif section == "paths":
            self._paths.import_path(obj)
        elif section == "path_nodes":
            self._paths.import_node(obj)
        elif section == "path_versions":
            self._paths.import_version(obj)
        elif section == "gaps":
            self._gaps.import_gap(obj)
        else:  # pragma: no cover
            raise AssertionError(section)

    # ------------------------------------------------------------------
    # audit (spec 9.3)
    # ------------------------------------------------------------------
    def _record_batch(self, report: ImportReport) -> None:
        """Record the attempt - success OR rollback - for audit."""
        summary = report.to_payload()
        try:
            self._db.execute(
                """
                INSERT INTO import_batches (
                    import_batch_id, source, strategy, format_version,
                    imported_at, created_count, skipped_count,
                    remapped_count, rejected_count, summary
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report.import_batch_id,
                    report.source,
                    report.strategy,
                    report.format_version,
                    report.imported_at.isoformat(),
                    report.created,
                    report.skipped,
                    report.remapped,
                    report.rejected,
                    json.dumps(summary, ensure_ascii=False),
                ),
            )
        except CMEError:
            # audit is best-effort; it must never mask the import result
            pass


def _row_key_name(section: str) -> str:
    return _ID_ATTR.get(section, "id")

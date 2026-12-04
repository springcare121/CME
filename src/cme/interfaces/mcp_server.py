"""CME MCP Server (spec 11.3): cognitive-task tools for agents.

Spec 11.3: "MCP Server 只负责协议适配和工具暴露，不承担独立的
认知推理或数据管理逻辑" - every tool is a thin wrapper over one
service facade method, serialized with the shared ``dump_jsonable``
and rendered through the shared error envelope (same shape as CLI and
HTTP), so agents see one consistent CME across all interfaces.

Tool semantics follow the P5 review point 5: tools are grouped by
what they mean for an agent, not by database CRUD:

- DISCOVERY tools (read-only): find candidates without changing
  memory - ``search_anchors``, ``search_events``, ``get_event``,
  ``get_path``, ``get_path_history``, ``get_gap``;
- MEMORY-WRITING tools (change the user's memory - require explicit
  user confirmation per spec 12.4): ``create_anchor``, ``create_event``,
  ``create_path``, ``update_path``, ``import_data``;
- GAP WORKFLOW tools: ``detect_gaps`` (deterministic detection +
  reconciliation bookkeeping - it records gap findings but never
  alters user memory), ``update_gap_status`` (records the user's
  explicit processing decision);
- DATA tools: ``export_data`` (read-only snapshot).

Error semantics: every CME error surfaces as a ToolError whose text is
the shared JSON error envelope, so agents can branch on ``error.code``
exactly like CLI/HTTP callers do.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

from cme.core.exceptions import CMEError, CMEValidationError
from cme.core.smas import SmasQuery
from cme.engine import CognitiveMemoryEngine
from cme.interfaces.common import dump_jsonable, error_payload, resolve_db_path


def _guard(fn: Callable[[], Any]) -> str:
    """Run one service call: JSON out, shared error envelope up."""
    try:
        return json.dumps(dump_jsonable(fn()), indent=2, ensure_ascii=False)
    except CMEError as exc:
        raise ToolError(json.dumps(error_payload(exc), ensure_ascii=False)) from exc


def _parse_iso(value: str, field: str) -> datetime:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ToolError(json.dumps(
            {"error": {"code": "validation_error",
                       "message": f"{field} must be an ISO-8601 datetime: {value!r}"}},
            ensure_ascii=False,
        )) from exc


def create_mcp_server(db_path: str | None = None) -> FastMCP:
    """Build the CME MCP server over one store (env CME_DB / ./cme.db).

    The engine lives for the whole server process (stdio servers run a
    single request loop - no extra concurrency semantics needed).
    """
    engine = CognitiveMemoryEngine(resolve_db_path(db_path))
    server = FastMCP(
        "cme",
        instructions=(
            "Cognitive Memory Engine: durable cognitive memory for agents. "
            "Use discovery tools to find candidates, then ask the user to "
            "confirm before writing memory. raw_content is stored verbatim - "
            "never paraphrase the user. Gap states: detected/suggested/"
            "confirmed/deferred count as open (waiting); dismissed/resolved "
            "are terminal; auto_resolved only means the trigger condition "
            "cleared - NOT that the user solved the underlying question."
        ),
    )

    # ------------------------------------------------------------------
    # memory-writing tools (require user confirmation, spec 12.4)
    # ------------------------------------------------------------------

    @server.tool()
    def create_anchor(
        anchor_type: str,
        name: str,
        definition: str = "",
        parent_anchor_ids: list[str] | None = None,
    ) -> str:
        """Create a global semantic anchor (WRITES memory - confirm with
        the user first: spec 12.4 requires explicit confirmation before
        creating new anchors).

        anchor_type: topic | domain | role | concept | method | scenario |
        organization | project | source.
        """
        return _guard(lambda: engine.anchors.create_anchor(
            anchor_type=anchor_type,
            name=name,
            definition=definition or None,
            parent_anchor_ids=parent_anchor_ids or None,
        ))

    @server.tool()
    def create_event(
        event_type: str,
        raw_content: str,
        anchor_ids: list[str] | None = None,
        context: dict[str, str] | None = None,
        occurred_at: str = "",
        normalized_content: str = "",
        source_type: str = "user_input",
        source_id: str = "",
        source_reference: str = "",
    ) -> str:
        """Record one cognitive event (WRITES memory - this is how user
        cognition becomes durable). raw_content must be the user's
        original expression, verbatim - never a summary or paraphrase;
        put restatements into normalized_content instead.

        event_type: observation | insight | judgment | decision | question |
        confirmation_question | assumption | contradiction | correction | ...
        source_type: provenance (user_input | document_reference |
        inference_product | ...); source_id/reference locate it, e.g.
        source_type=chat_message source_id=conversation-123.
        """
        occurred = _parse_iso(occurred_at, "occurred_at") if occurred_at else None
        source = {"source_type": source_type}
        if source_id:
            source["source_id"] = source_id
        if source_reference:
            source["source_reference"] = source_reference
        return _guard(lambda: engine.events.create_event(
            event_type=event_type,
            raw_content=raw_content,
            normalized_content=normalized_content or None,
            anchor_ids=anchor_ids or None,
            context=context or None,
            occurred_at=occurred,
            source=source,
        ))

    @server.tool()
    def create_path(name: str, event_ids: list[str], description: str = "") -> str:
        """Organize existing events into a new logical path, version 1
        (WRITES memory - confirm with the user first; large-scale path
        restructuring needs explicit approval, spec 12.4).

        event_ids are the trunk events in order; each event must exist.
        """
        return _guard(lambda: engine.paths.create_path_from_events(
            name=name, event_ids=list(event_ids), description=description or None,
        ))

    @server.tool()
    def create_relation(
        relation_type: str,
        from_event_id: str,
        to_event_id: str,
        evidence: list[str] | None = None,
        annotation: str | None = None,
    ) -> str:
        """Create a directed relation between two existing events
        (WRITES memory). The relation is ALWAYS created unconfirmed -
        a candidate, never a fact.

        relation_type: responds_to | logical_support | contradicts | causes.

        Discipline:
        - relations found via search are CANDIDATES; presenting them to
          the user is presentation, not confirmation;
        - this tool NEVER marks a relation confirmed - your own
          judgement about plausibility is NOT user confirmation;
        - promotion to confirmed happens ONLY via confirm_relation,
          after the user actually confirmed;
        - ``causes`` requires non-empty evidence - temporal order alone
          never implies causation;
        - ``supersedes`` is not creatable here (owned by event updates).
        """
        return _guard(
            lambda: engine.relations.create_relation(
                relation_type=relation_type,
                from_event_id=from_event_id,
                to_event_id=to_event_id,
                evidence=evidence,
                annotation=annotation,
            )
        )

    @server.tool()
    def confirm_relation(
        relation_id: str,
        confirmed_by: str,
        note: str | None = None,
    ) -> str:
        """Promote an unconfirmed candidate relation to confirmed
        (WRITES memory). HUMAN-CONFIRMATION STEP ONLY.

        Call this ONLY after the user explicitly confirmed the relation
        in the conversation. ``confirmed_by`` must faithfully record who
        actually confirmed it (e.g. "user:<name> via chat <date>") - an
        agent's own assessment is never a valid confirmation. Agents
        that pass their own judgement off as human confirmation corrupt
        the audit trail of this memory.
        """
        return _guard(
            lambda: engine.relations.confirm(
                relation_id, confirmed_by=confirmed_by, note=note
            )
        )

    @server.tool()
    def update_path(
        path_id: str,
        append_event_ids: list[str] | None = None,
        append_supplement_ids: list[str] | None = None,
    ) -> str:
        """Append events to a path trunk or add supplement events
        (WRITES memory). Each append creates a NEW immutable version -
        old versions are never modified. Returns the new current
        version snapshot. At least one of the two lists is required.
        """
        def _call() -> Any:
            if not append_event_ids and not append_supplement_ids:
                raise CMEValidationError(
                    "update_path requires append_event_ids or append_supplement_ids"
                )
            if append_event_ids:
                engine.paths.append_events(path_id, event_ids=list(append_event_ids))
            if append_supplement_ids:
                engine.paths.add_supplement_events(
                    path_id, event_ids=list(append_supplement_ids)
                )
            return engine.paths.get_current_version(path_id)
        return _guard(_call)

    @server.tool()
    def import_data(path: str, strategy: str = "skip") -> str:
        """Import a cme-json file into the store (WRITES memory).
        Two-phase: validation rejects bad rows first, then everything
        else commits in ONE transaction (rollback on any failure).
        strategy 'skip' keeps existing ids (skips conflicts);
        'new_id_remap' reassigns conflicting ids and translates ALL
        internal references. Confirm with the user before using
        new_id_remap (spec 12.4).
        """
        return _guard(lambda: engine.import_from(path, strategy=strategy, source="mcp"))

    # ------------------------------------------------------------------
    # discovery tools (read-only)
    # ------------------------------------------------------------------

    @server.tool()
    def search_anchors(query: str = "", anchor_type: str = "") -> str:
        """Find global anchors by substring over name/definition/aliases
        (read-only). Use before create_anchor to avoid duplicates - a
        same-(type,name) anchor already existing is an error.
        """
        return _guard(lambda: engine.anchors.search_anchors(
            query=query or None, anchor_type=anchor_type or None,
        ))

    @server.tool()
    def get_event(event_id: str) -> str:
        """Fetch one cognitive event with full details (read-only)."""
        return _guard(lambda: engine.events.get_event(event_id))

    @server.tool()
    def search_events(
        anchor_ids: list[str] | None = None,
        context: dict[str, str] | None = None,
        occurred_after: str = "",
        occurred_before: str = "",
        limit: int = 50,
    ) -> str:
        """Search events by multidimensional conditions via SMAS
        (read-only). Conditions combine with AND semantics. Each hit
        includes the event and the dimensions that matched - use them
        to explain WHY events are related, not just that they are.
        """
        def _call() -> Any:
            include: list[tuple[str, str]] = []
            for anchor_id in anchor_ids or []:
                anchor = engine.anchors.get_anchor(anchor_id)
                include.append((f"anchor:{anchor.anchor_type.value}", anchor_id))
            for key, value in (context or {}).items():
                include.append((f"context:{key}", value))
            return engine.smas.query(SmasQuery(
                include=include,
                occurred_after=_parse_iso(occurred_after, "occurred_after") if occurred_after else None,
                occurred_before=_parse_iso(occurred_before, "occurred_before") if occurred_before else None,
                limit=limit,
            ))
        return _guard(_call)

    @server.tool()
    def get_path(path_id: str, version: int = 0) -> str:
        """Show a logical path and one version snapshot (read-only).
        version 0 means the current snapshot; version >= 1 fetches a
        historical snapshot - history is immutable.
        """
        def _call() -> Any:
            path = engine.paths.get_path(path_id)
            snapshot = (
                engine.paths.get_version(path_id, version)
                if version >= 1
                else engine.paths.get_current_version(path_id)
            )
            return {"path": path, "version": snapshot}
        return _guard(_call)

    @server.tool()
    def get_path_history(path_id: str) -> str:
        """List every version snapshot of a path, oldest first
        (read-only). Use this to review how a judgment evolved."""
        return _guard(lambda: engine.paths.list_versions(path_id))

    @server.tool()
    def get_gap(gap_id: str) -> str:
        """Fetch one cognitive gap with its full evidence: rule id and
        version, source events/paths, the confirmation question and
        processing status (read-only). Use the evidence to decide -
        with the user - what to do with the gap."""
        return _guard(lambda: engine.gaps.get_gap(gap_id))

    @server.tool()
    def export_data() -> str:
        """Export the whole store as a cme-json payload (read-only
        snapshot). SMAS posting lists are never exported - they rebuild
        from data. Use for backup and for moving a store."""
        return _guard(lambda: engine.export())

    # ------------------------------------------------------------------
    # gap workflow tools
    # ------------------------------------------------------------------

    @server.tool()
    def detect_gaps(assumption_window_days: int = 30) -> str:
        """Run deterministic gap detection over the store and reconcile
        with stored gaps (records gap bookkeeping - never alters user
        memory). Returns created (new findings), still_present (known
        open gaps) and auto_resolved (trigger cleared; NOT the same as
        the user having solved anything). Ask the user about open gaps;
        detection itself makes no claims about their answers."""
        return _guard(lambda: engine.gaps.recheck(
            assumption_window_days=assumption_window_days,
        ))

    @server.tool()
    def update_gap_status(
        gap_id: str,
        status: str,
        annotation: str = "",
        resolution_event_ids: list[str] | None = None,
        note: str = "",
    ) -> str:
        """Record the user's decision on a gap (WRITES the gap lifecycle
        only - source events/paths are never touched).

        status semantics (ask the user, then record):
        - confirmed: user acknowledged the gap; it is STILL open;
        - deferred: user postponed it; STILL open and re-enters handling
          whenever the user returns to it (deferred != resolved);
        - dismissed: user rejected it as not worth pursuing (terminal -
          it never reappears in detection);
        - resolved: user worked it through (terminal). Link the
          answering events via resolution_event_ids so the resolution
          stays traceable.
        """
        def _call() -> Any:
            if status == "confirmed":
                return engine.gaps.confirm(gap_id, annotation=annotation or None)
            if status == "dismissed":
                return engine.gaps.dismiss(gap_id, annotation=annotation or None)
            if status == "deferred":
                return engine.gaps.defer(gap_id, annotation=annotation or None)
            if status == "resolved":
                return engine.gaps.resolve(
                    gap_id,
                    resolution_event_ids=resolution_event_ids or None,
                    note=note or annotation or None,
                )
            raise CMEValidationError(
                "status must be one of: confirmed, dismissed, deferred, resolved"
            )
        return _guard(_call)

    return server


def main() -> None:
    """Console entry point: stdio MCP server over env CME_DB / ./cme.db."""
    create_mcp_server().run()


if __name__ == "__main__":  # pragma: no cover
    main()

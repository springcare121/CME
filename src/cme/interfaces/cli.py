"""CME command-line interface (spec 11.1).

A thin adapter over the service layer (spec 11, 15.2-11): every command
opens one engine, calls one service facade method and prints its JSON
result. Commands never touch repositories or SQLite directly; the only
storage-adjacent operations (backup/restore) go through the engine's
backup facade. Errors render as the shared JSON error envelope with
exit code 1, so CLI semantics match HTTP and MCP (P5 consistency).

Command set (spec 11.1 MVP, plus ``gap update`` for the P5 review
requirement that an external caller must be able to update a gap's
processing state through every interface):

    cme init | anchor create | event add | event get | event search |
    path create | path show | path update | path history | gap detect |
    gap update | export | import | backup | restore
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Annotated, Optional

import typer
from pydantic import ValidationError

from cme.core.exceptions import (
    CMEError,
    CMEValidationError,
    ConstraintViolationError,
    NotFoundError,
)
from cme.core.smas import SmasQuery
from cme.interfaces.http_api import create_app
from cme.interfaces.common import (
    dump_jsonable,
    error_payload,
    open_engine,
    resolve_db_path,
)

app = typer.Typer(
    name="cme",
    help="Cognitive Memory Engine - local-first cognitive memory for agents.",
    no_args_is_help=True,
    pretty_exceptions_show_locals=False,
)

anchor_app = typer.Typer(help="Manage global semantic anchors.", no_args_is_help=True)
event_app = typer.Typer(help="Manage cognitive events.", no_args_is_help=True)
path_app = typer.Typer(help="Manage logical paths.", no_args_is_help=True)
gap_app = typer.Typer(help="Detect and process cognitive gaps.", no_args_is_help=True)
app.add_typer(anchor_app, name="anchor")
app.add_typer(event_app, name="event")
app.add_typer(path_app, name="path")
app.add_typer(gap_app, name="gap")

DbOption = Annotated[
    Optional[str],
    typer.Option(
        "--db",
        envvar="CME_DB",
        help="Path to the CME store [env var: CME_DB, default: ./cme.db].",
    ),
]


def _db_from(ctx: typer.Context) -> str:
    return resolve_db_path(ctx.obj)


def _echo(value: object) -> None:
    typer.echo(json.dumps(dump_jsonable(value), indent=2, ensure_ascii=False))


def _fail(exc: BaseException) -> None:
    typer.echo(json.dumps(error_payload(exc), indent=2, ensure_ascii=False), err=True)
    raise SystemExit(1)


def _parse_datetime(value: str, option: str) -> datetime:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise CMEValidationError(f"{option} expects an ISO-8601 datetime: {value!r}") from exc


def _parse_kv(items: list[str], option: str) -> dict[str, str] | None:
    if not items:
        return None
    parsed: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise CMEValidationError(f"{option} expects key=value pairs, got {item!r}")
        key, _, value = item.partition("=")
        parsed[key] = value
    return parsed


@app.callback()
def _root(ctx: typer.Context, db: DbOption = None) -> None:
    """Cognitive Memory Engine CLI."""
    ctx.obj = db


# ---------------------------------------------------------------------------
# top-level: init / export / import / backup / restore
# ---------------------------------------------------------------------------

@app.command("init")
def init(ctx: typer.Context) -> None:
    """Create or verify the store; report its schema version."""
    db = _db_from(ctx)
    with open_engine(db) as engine:
        _echo({"db": str(Path(db).resolve()), "schema_version": engine.schema_version})


@app.command("export")
def export(
    ctx: typer.Context,
    out: Annotated[Optional[Path], typer.Option("--out", help="Write the payload to this JSON file instead of stdout.")] = None,
) -> None:
    """Export the whole store as a cme-json payload."""
    with open_engine(_db_from(ctx)) as engine:
        payload = engine.export_to(out) if out is not None else engine.export()
    _echo(payload)


@app.command("import")
def import_cmd(
    ctx: typer.Context,
    source: Annotated[Path, typer.Argument(help="Path to a cme-json file.")],
    strategy: Annotated[str, typer.Option(help="ID-conflict strategy: skip | new_id_remap.")] = "skip",
) -> None:
    """Import a cme-json file (two-phase: validate, then one transaction)."""
    with open_engine(_db_from(ctx)) as engine:
        report = engine.import_from(str(source), strategy=strategy, source=f"cli:{Path(source).name}")
    _echo(report)


@app.command("backup")
def backup(
    ctx: typer.Context,
    out: Annotated[Path, typer.Argument(help="Destination file for the consistent store copy.")],
) -> None:
    """Take a consistent online backup of the store."""
    with open_engine(_db_from(ctx)) as engine:
        engine.backup_to(str(out))
    _echo({"ok": True, "backup": str(out)})


@app.command("mcp")
def mcp(
    ctx: typer.Context,
) -> None:
    """Run the MCP stdio server over the shared service layer."""
    from cme.interfaces.mcp_server import create_mcp_server

    create_mcp_server(resolve_db_path(ctx.obj)).run()


@app.command("serve")
def serve(
    ctx: typer.Context,
    host: Annotated[str, typer.Option(help="Bind host.")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Bind port.")] = 8000,
) -> None:
    """Start the HTTP API server (uvicorn over the shared service layer)."""
    import uvicorn

    db = resolve_db_path(ctx.obj)
    uvicorn.run(create_app(db), host=host, port=port, log_level="info")


@app.command("restore")
def restore(
    ctx: typer.Context,
    source: Annotated[Path, typer.Argument(help="A CME store backup file to restore from.")],
    db: Annotated[Optional[str], typer.Option("--db", envvar="CME_DB", help="Target store path [env var: CME_DB, default: ./cme.db].")] = None,
    force: Annotated[bool, typer.Option("--force", help="Overwrite a non-empty target store.")] = False,
) -> None:
    """Restore the store from a backup file (atomic file replacement)."""
    source_path = Path(source)
    if not source_path.exists():
        raise NotFoundError("backup file", str(source_path))
    dest = Path(resolve_db_path(db if db is not None else ctx.obj))
    if dest.exists() and dest.stat().st_size > 0 and not force:
        raise ConstraintViolationError(
            f"target store {dest} exists and is not empty; pass --force to overwrite it"
        )
    if dest.resolve() == source_path.resolve():
        raise ConstraintViolationError("restore source and target are the same file")
    # restoring = copying the consistent backup onto the target path;
    # done through the engine's backup facade (atomic replacement).
    with open_engine(source_path) as engine:
        engine.backup_to(str(dest))
    _echo({"ok": True, "restored": str(dest), "from": str(source_path)})


# ---------------------------------------------------------------------------
# anchor
# ---------------------------------------------------------------------------

@anchor_app.command("create")
def anchor_create(
    ctx: typer.Context,
    anchor_type: Annotated[str, typer.Argument(help="topic | domain | role | concept | method | scenario | organization | project | source.")],
    name: Annotated[str, typer.Argument()],
    definition: Annotated[Optional[str], typer.Option(help="One-sentence definition of the anchor.")] = None,
    parent: Annotated[Optional[list[str]], typer.Option("--parent", help="Parent anchor id (repeatable).")] = None,
) -> None:
    """Create a global semantic anchor."""
    with open_engine(_db_from(ctx)) as engine:
        anchor = engine.anchors.create_anchor(
            anchor_type=anchor_type,
            name=name,
            definition=definition,
            parent_anchor_ids=list(parent) if parent else None,
        )
    _echo(anchor)


# ---------------------------------------------------------------------------
# event
# ---------------------------------------------------------------------------

@event_app.command("add")
def event_add(
    ctx: typer.Context,
    event_type: Annotated[str, typer.Argument(help="observation | insight | judgment | decision | question | confirmation_question | ...")],
    content: Annotated[str, typer.Argument(help="The user's original expression (verbatim).")],
    anchor: Annotated[Optional[list[str]], typer.Option("--anchor", help="Anchor id to attach (repeatable).")] = None,
    context: Annotated[Optional[list[str]], typer.Option("--context", help="context key=value (repeatable).")] = None,
    occurred_at: Annotated[Optional[str], typer.Option(help="ISO-8601 occurrence timestamp.")] = None,
    normalized: Annotated[Optional[str], typer.Option(help="Normalized restatement of the content.")] = None,
) -> None:
    """Record a cognitive event (writes go through EventService)."""
    with open_engine(_db_from(ctx)) as engine:
        event = engine.events.create_event(
            event_type=event_type,
            raw_content=content,
            normalized_content=normalized,
            anchor_ids=list(anchor) if anchor else None,
            context=_parse_kv(list(context or []), "--context"),
            occurred_at=_parse_datetime(occurred_at, "--occurred-at") if occurred_at else None,
        )
    _echo(event)


@event_app.command("get")
def event_get(
    ctx: typer.Context,
    event_id: Annotated[str, typer.Argument()],
) -> None:
    """Fetch one cognitive event by id."""
    with open_engine(_db_from(ctx)) as engine:
        _echo(engine.events.get_event(event_id))


@event_app.command("search")
def event_search(
    ctx: typer.Context,
    anchor: Annotated[Optional[list[str]], typer.Option("--anchor", help="Anchor id to filter on (repeatable, AND).")] = None,
    context: Annotated[Optional[list[str]], typer.Option("--context", help="context key=value (repeatable, AND).")] = None,
    occurred_after: Annotated[Optional[str], typer.Option(help="ISO-8601 lower bound.")] = None,
    occurred_before: Annotated[Optional[str], typer.Option(help="ISO-8601 upper bound.")] = None,
    limit: Annotated[int, typer.Option(help="Max hits returned.")] = 50,
) -> None:
    """Search events via SMAS multidimensional query."""
    include: list[tuple[str, str]] = []
    with open_engine(_db_from(ctx)) as engine:
        for anchor_id in anchor or []:
            found = engine.anchors.get_anchor(anchor_id)
            include.append((f"anchor:{found.anchor_type.value}", anchor_id))
        for key, value in (_parse_kv(list(context or []), "--context") or {}).items():
            include.append((f"context:{key}", value))
        result = engine.smas.query(
            SmasQuery(
                include=include,
                occurred_after=_parse_datetime(occurred_after, "--occurred-after") if occurred_after else None,
                occurred_before=_parse_datetime(occurred_before, "--occurred-before") if occurred_before else None,
                limit=limit,
            )
        )
    _echo(result)


# ---------------------------------------------------------------------------
# path
# ---------------------------------------------------------------------------

@path_app.command("create")
def path_create(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument()],
    event: Annotated[list[str], typer.Option("--event", help="Event id in trunk order (repeatable, >= 1).")],
    description: Annotated[Optional[str], typer.Option()] = None,
) -> None:
    """Organize existing events into a new logical path (version 1)."""
    if not event:
        raise CMEValidationError("path create requires at least one --event")
    with open_engine(_db_from(ctx)) as engine:
        path = engine.paths.create_path_from_events(
            name=name, event_ids=list(event), description=description
        )
    _echo(path)


@path_app.command("show")
def path_show(
    ctx: typer.Context,
    path_id: Annotated[str, typer.Argument()],
    version: Annotated[Optional[int], typer.Option("--version", help="Show this version instead of the current one.")] = None,
) -> None:
    """Show a path and one of its version snapshots."""
    with open_engine(_db_from(ctx)) as engine:
        path = engine.paths.get_path(path_id)
        snapshot = (
            engine.paths.get_version(path_id, version)
            if version is not None
            else engine.paths.get_current_version(path_id)
        )
    _echo({"path": path, "version": snapshot})


@path_app.command("update")
def path_update(
    ctx: typer.Context,
    path_id: Annotated[str, typer.Argument()],
    append_event: Annotated[Optional[list[str]], typer.Option("--append-event", help="Append event ids to the trunk (repeatable).")] = None,
    append_supplement: Annotated[Optional[list[str]], typer.Option("--append-supplement", help="Add supplement events (repeatable).")] = None,
    annotation: Annotated[Optional[str], typer.Option(help="Chain annotation for the appended events.")] = None,
) -> None:
    """Update the path by appending events (each append creates a new version)."""
    if not append_event and not append_supplement:
        raise CMEValidationError("path update requires --append-event or --append-supplement")
    with open_engine(_db_from(ctx)) as engine:
        if append_event:
            engine.paths.append_events(
                path_id,
                event_ids=list(append_event),
                annotations=[annotation] * len(append_event) if annotation else None,
            )
        if append_supplement:
            engine.paths.add_supplement_events(
                path_id,
                event_ids=list(append_supplement),
                annotations=[annotation] * len(append_supplement) if annotation else None,
            )
        snapshot = engine.paths.get_current_version(path_id)
    _echo(snapshot)


@path_app.command("history")
def path_history(
    ctx: typer.Context,
    path_id: Annotated[str, typer.Argument()],
) -> None:
    """List every version snapshot of the path (history is append-only)."""
    with open_engine(_db_from(ctx)) as engine:
        versions = engine.paths.list_versions(path_id)
    _echo(versions)


# ---------------------------------------------------------------------------
# gap
# ---------------------------------------------------------------------------

@gap_app.command("detect")
def gap_detect(
    ctx: typer.Context,
    window: Annotated[int, typer.Option("--window", help="Assumption staleness window in days (GAP-004).")] = 30,
) -> None:
    """Run gap detection and reconcile with stored gaps (recheck)."""
    with open_engine(_db_from(ctx)) as engine:
        report = engine.gaps.recheck(assumption_window_days=window)
    _echo(report)


@gap_app.command("list")
def gap_list(
    ctx: typer.Context,
    status: Annotated[Optional[str], typer.Option(help="Filter by status.")] = None,
    gap_type: Annotated[Optional[str], typer.Option(help="Filter by gap type.")] = None,
) -> None:
    """List stored gaps, optionally filtered by status / type."""
    with open_engine(_db_from(ctx)) as engine:
        gaps = engine.gaps.list_gaps(status=status, gap_type=gap_type)
    _echo(gaps)


@gap_app.command("update")
def gap_update(
    ctx: typer.Context,
    gap_id: Annotated[str, typer.Argument()],
    status: Annotated[str, typer.Option(help="confirmed | dismissed | deferred | resolved.")],
    annotation: Annotated[Optional[str], typer.Option(help="Note recorded with the transition.")] = None,
    resolution_event: Annotated[Optional[list[str]], typer.Option("--resolution-event", help="Event ids supporting the resolution (resolved only, repeatable).")] = None,
    note: Annotated[Optional[str], typer.Option(help="Free-form resolution note (resolved only).")] = None,
) -> None:
    """Update a gap's processing state (lifecycle transitions only)."""
    with open_engine(_db_from(ctx)) as engine:
        if status == "confirmed":
            gap = engine.gaps.confirm(gap_id, annotation=annotation)
        elif status == "dismissed":
            gap = engine.gaps.dismiss(gap_id, annotation=annotation)
        elif status == "deferred":
            gap = engine.gaps.defer(gap_id, annotation=annotation)
        elif status == "resolved":
            gap = engine.gaps.resolve(
                gap_id,
                resolution_event_ids=list(resolution_event) if resolution_event else None,
                note=note or annotation,
            )
        else:
            raise CMEValidationError(
                "status must be one of: confirmed, dismissed, deferred, resolved"
            )
    _echo(gap)


def main() -> None:
    """Console-script entry point with the shared error envelope."""
    try:
        app()
    except CMEError as exc:
        _fail(exc)
    except ValidationError as exc:
        _fail(exc)
    except (ValueError, OSError) as exc:
        _fail(exc)


if __name__ == "__main__":  # pragma: no cover
    main()

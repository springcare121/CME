"""CME HTTP API (spec 11.2): FastAPI adapter over the shared service layer.

Same rules as the CLI (spec 11, 15.2-11): every endpoint calls one
service facade method and returns its JSON form via the shared
serializer; errors render through the shared error envelope, so HTTP
responses carry the same results and error semantics as CLI and MCP.

Concurrency: CME Core is a single-writer, local-first engine (SQLite,
one connection). The HTTP adapter reflects that honestly: one engine
per app process, one global lock around service calls - no partial
concurrency semantics are invented at the interface layer.
"""

from __future__ import annotations

import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from cme.core.exceptions import (
    CMEError,
    CMEValidationError,
    ConstraintViolationError,
    NotFoundError,
)
from cme.core.smas import SmasQuery
from cme.engine import CognitiveMemoryEngine
from cme.interfaces.common import dump_jsonable, error_payload, resolve_db_path

_STATUS_BY_CODE = {
    "not_found": 404,
    "duplicate": 409,
    "constraint_violation": 409,
    "immutable": 409,
    "reference_integrity": 422,
    "validation_error": 422,
    "invalid_id": 422,
    "invalid_argument": 422,
    "storage": 500,
    "io_error": 500,
    "internal_error": 500,
}


def create_app(db_path: str | None = None) -> FastAPI:
    """Build a CME HTTP app over one store (default: env CME_DB / ./cme.db)."""
    resolved_db = resolve_db_path(db_path)
    state_lock = threading.Lock()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.engine = CognitiveMemoryEngine(resolved_db)
        app.state.lock = state_lock
        app.state.db_path = resolved_db
        try:
            yield
        finally:
            app.state.engine.close()

    app = FastAPI(
        title="Cognitive Memory Engine",
        version="1.0.0",
        description="Local-first cognitive memory for agents (CME Core).",
        lifespan=lifespan,
    )

    # ------------------------------------------------------------------
    # shared error envelope (same payload shape as CLI / MCP)
    # ------------------------------------------------------------------
    @app.exception_handler(CMEError)
    async def _cme_error_handler(request: Request, exc: CMEError):
        status = _STATUS_BY_CODE.get(exc.code, 400)
        return JSONResponse(status_code=status, content=error_payload(exc))

    @app.exception_handler(RequestValidationError)
    async def _request_validation_handler(request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={"error": {"code": "validation_error", "message": str(exc.errors())}},
        )

    # ------------------------------------------------------------------
    # health
    # ------------------------------------------------------------------
    @app.get("/health")
    def health():
        with state_lock:
            return {
                "ok": True,
                "db": str(Path(resolved_db).resolve()),
                "schema_version": app.state.engine.schema_version,
            }

    # ------------------------------------------------------------------
    # anchors (spec 11.2: Anchors CRUD)
    # ------------------------------------------------------------------
    @app.post("/anchors")
    def create_anchor(body: dict[str, Any]):
        with state_lock:
            anchor = app.state.engine.anchors.create_anchor(**body)
        return dump_jsonable(anchor)

    @app.get("/anchors")
    def search_anchors(
        q: Optional[str] = None,
        anchor_type: Optional[str] = None,
        status: Optional[str] = None,
    ):
        with state_lock:
            found = app.state.engine.anchors.search_anchors(
                query=q, anchor_type=anchor_type, status=status
            )
        return dump_jsonable(found)

    @app.get("/anchors/{anchor_id}")
    def get_anchor(anchor_id: str):
        with state_lock:
            return dump_jsonable(app.state.engine.anchors.get_anchor(anchor_id))

    @app.patch("/anchors/{anchor_id}")
    def update_anchor(anchor_id: str, body: dict[str, Any]):
        with state_lock:
            return dump_jsonable(app.state.engine.anchors.update_anchor(anchor_id, **body))

    # ------------------------------------------------------------------
    # events (spec 11.2: Events CRUD)
    # ------------------------------------------------------------------
    @app.post("/events")
    def create_event(body: dict[str, Any]):
        with state_lock:
            event = app.state.engine.events.create_event(**body)
        return dump_jsonable(event)

    @app.get("/events/{event_id}")
    def get_event(event_id: str):
        with state_lock:
            return dump_jsonable(app.state.engine.events.get_event(event_id))

    @app.patch("/events/{event_id}")
    def update_event(event_id: str, body: dict[str, Any]):
        with state_lock:
            return dump_jsonable(app.state.engine.events.update_event(event_id, **body))

    @app.get("/events/{event_id}/relations")
    def list_event_relations(event_id: str):
        with state_lock:
            found = app.state.engine.relations.list_relations_for_event(event_id)
        return dump_jsonable(found)

    # ------------------------------------------------------------------
    # relations (spec 11.2: Event Relations)
    # ------------------------------------------------------------------
    @app.post("/relations")
    def create_relation(body: dict[str, Any]):
        with state_lock:
            relation = app.state.engine.relations.create_relation(**body)
        return dump_jsonable(relation)

    @app.get("/relations")
    def list_relations(
        relation_type: Optional[str] = None,
        confirmation_status: Optional[str] = None,
    ):
        with state_lock:
            found = app.state.engine.relations.list_relations(
                relation_type=relation_type, confirmation_status=confirmation_status
            )
        return dump_jsonable(found)

    @app.get("/relations/{relation_id}")
    def get_relation(relation_id: str):
        with state_lock:
            return dump_jsonable(app.state.engine.relations.get_relation(relation_id))

    @app.post("/relations/{relation_id}/confirm")
    def confirm_relation(relation_id: str, body: dict[str, Any]):
        confirmed_by = (body.get("confirmed_by") or "").strip()
        if not confirmed_by:
            raise CMEValidationError(
                "confirm requires confirmed_by (who actually confirmed "
                "this relation); an agent's own judgement does not count"
            )
        with state_lock:
            relation = app.state.engine.relations.confirm(
                relation_id,
                confirmed_by=confirmed_by,
                note=body.get("note"),
            )
        return dump_jsonable(relation)

    @app.patch("/relations/{relation_id}")
    def update_relation(relation_id: str, body: dict[str, Any]):
        with state_lock:
            return dump_jsonable(app.state.engine.relations.update_relation(relation_id, **body))

    # ------------------------------------------------------------------
    # SMAS search (spec 11.2)
    # ------------------------------------------------------------------
    @app.post("/search/events")
    def search_events(query: SmasQuery):
        with state_lock:
            result = app.state.engine.smas.query(query)
        return dump_jsonable(result)

    @app.get("/smas/stats")
    def smas_stats():
        with state_lock:
            return dump_jsonable(app.state.engine.smas.stats())

    # ------------------------------------------------------------------
    # paths (spec 11.2: Paths CRUD + Path Versions)
    # ------------------------------------------------------------------
    @app.post("/paths")
    def create_path(body: dict[str, Any]):
        with state_lock:
            path = app.state.engine.paths.create_path_from_events(**body)
        return dump_jsonable(path)

    @app.get("/paths/{path_id}")
    def get_path(path_id: str):
        with state_lock:
            path = app.state.engine.paths.get_path(path_id)
            current = app.state.engine.paths.get_current_version(path_id)
        return {"path": dump_jsonable(path), "current_version": dump_jsonable(current)}

    @app.get("/paths/{path_id}/versions")
    def list_path_versions(path_id: str):
        with state_lock:
            versions = app.state.engine.paths.list_versions(path_id)
        return dump_jsonable(versions)

    @app.get("/paths/{path_id}/versions/{version}")
    def get_path_version(path_id: str, version: int):
        with state_lock:
            snapshot = app.state.engine.paths.get_version(path_id, version)
        return dump_jsonable(snapshot)

    @app.post("/paths/{path_id}/append-events")
    def append_events(path_id: str, body: dict[str, Any]):
        with state_lock:
            snapshot = app.state.engine.paths.append_events(path_id, **body)
        return dump_jsonable(snapshot)

    @app.post("/paths/{path_id}/supplement-events")
    def supplement_events(path_id: str, body: dict[str, Any]):
        with state_lock:
            snapshot = app.state.engine.paths.add_supplement_events(path_id, **body)
        return dump_jsonable(snapshot)

    # ------------------------------------------------------------------
    # gaps (spec 11.2: Gap Detection)
    # ------------------------------------------------------------------
    @app.post("/gaps/detect")
    def detect_gaps(body: dict[str, Any]):
        window = body.get("assumption_window_days", 30)
        with state_lock:
            report = app.state.engine.gaps.recheck(assumption_window_days=window)
        return dump_jsonable(report)

    @app.get("/gaps")
    def list_gaps(status: Optional[str] = None, gap_type: Optional[str] = None):
        with state_lock:
            found = app.state.engine.gaps.list_gaps(status=status, gap_type=gap_type)
        return dump_jsonable(found)

    @app.get("/gaps/{gap_id}")
    def get_gap(gap_id: str):
        with state_lock:
            return dump_jsonable(app.state.engine.gaps.get_gap(gap_id))

    @app.patch("/gaps/{gap_id}")
    def update_gap(gap_id: str, body: dict[str, Any]):
        status = body.pop("status")
        annotation = body.pop("annotation", None)
        resolution_event_ids = body.pop("resolution_event_ids", None)
        note = body.pop("note", None)
        with state_lock:
            gaps = app.state.engine.gaps
            if status == "confirmed":
                gap = gaps.confirm(gap_id, annotation=annotation)
            elif status == "dismissed":
                gap = gaps.dismiss(gap_id, annotation=annotation)
            elif status == "deferred":
                gap = gaps.defer(gap_id, annotation=annotation)
            elif status == "resolved":
                gap = gaps.resolve(
                    gap_id,
                    resolution_event_ids=resolution_event_ids,
                    note=note or annotation,
                )
            else:
                raise CMEError(
                    "status must be one of: confirmed, dismissed, deferred, resolved",
                    code="validation_error",
                )
        return dump_jsonable(gap)

    # ------------------------------------------------------------------
    # data management (spec 11.2: Import / Export, Backup / Restore)
    # ------------------------------------------------------------------
    @app.get("/export")
    def export_data():
        with state_lock:
            return app.state.engine.export()

    @app.post("/import")
    def import_data(body: dict[str, Any]):
        payload = body.get("payload", body.get("path"))
        if payload is None:
            raise CMEError(
                "import body needs either 'payload' (inline cme-json object) "
                "or 'path' (server-side cme-json file)",
                code="invalid_argument",
            )
        strategy = body.get("strategy", "skip")
        source = body.get("source", "http")
        with state_lock:
            report = app.state.engine.import_from(payload, strategy=strategy, source=source)
        return dump_jsonable(report)

    @app.post("/backup")
    def backup(body: dict[str, Any]):
        dest = body.get("path")
        if not dest:
            raise CMEError("backup body needs 'path'", code="invalid_argument")
        with state_lock:
            app.state.engine.backup_to(str(dest))
        return {"ok": True, "backup": str(dest)}

    @app.post("/restore")
    def restore(body: dict[str, Any]):
        source_path = Path(str(body.get("path", "")))
        force = bool(body.get("force", False))
        if not source_path.exists():
            raise NotFoundError("backup file", str(source_path))
        dest = Path(resolved_db)
        if dest.exists() and dest.stat().st_size > 0 and not force:
            raise ConstraintViolationError(
                f"target store {dest} exists and is not empty; pass force=true"
            )
        if dest.resolve() == source_path.resolve():
            raise ConstraintViolationError("restore source and target are the same file")
        with state_lock:
            # close the live engine, swap the file, reopen - the whole
            # swap happens under the lock so no request sees a half state
            app.state.engine.close()
            try:
                source_engine = CognitiveMemoryEngine(source_path)
                try:
                    source_engine.backup_to(str(dest))
                finally:
                    source_engine.close()
                app.state.engine = CognitiveMemoryEngine(dest)
            except BaseException:
                # never leave the app without a usable engine
                app.state.engine = CognitiveMemoryEngine(dest)
                raise
        return {"ok": True, "restored": str(dest), "from": str(source_path)}

    return app

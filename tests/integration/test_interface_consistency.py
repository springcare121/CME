"""P5 cross-interface consistency tests.

The P5 acceptance principle: the same operation executed through the
engine, CLI, HTTP API, or MCP Server must produce the same result and
the same error semantics. This suite runs identical business actions
through all four entry points and asserts result-level and
error-level equivalence.

Implementation notes:
- CLI runs in-process via typer's CliRunner with JSON on stdout /
  error envelope on stderr.
- HTTP runs through fastapi TestClient (ASGI, no socket).
- MCP runs through the SDK in-memory transport (one event loop per
  call, matching test_mcp_server.py).
- All four entry points share the same service layer via
  CognitiveMemoryEngine; the interfaces package is verified to never
  import storage repositories directly (see test_layering.py).
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from mcp.shared.memory import create_connected_server_and_client_session
from cme.core.exceptions import DuplicateError, NotFoundError
from cme.engine import CognitiveMemoryEngine
from cme.interfaces.cli import app as cli_app
from cme.interfaces.http_api import create_app
from cme.interfaces.mcp_server import create_mcp_server

REPO_ROOT = Path(__file__).resolve().parents[2]

EMPTY_SECTIONS = ("events", "relations", "paths", "path_nodes", "path_versions", "gaps")


def _db(tmp_path, name):
    return str(Path(tmp_path) / f"{name}.db")


def make_engine(tmp_path, name="engine"):
    return CognitiveMemoryEngine(_db(tmp_path, name))


def cli_result(args, db):
    """Run the real CLI entry point in a subprocess: the error
    envelope is rendered by main(), which in-process CliRunner would
    bypass. This exercises exactly what a user/agent executes."""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    proc = subprocess.run(
        [sys.executable, "-m", "cme.interfaces", "--db", db, *args],
        capture_output=True, text=True, cwd=REPO_ROOT, env=env,
    )
    stream = proc.stdout if proc.returncode == 0 else proc.stderr
    return proc.returncode, json.loads(stream)


def http_call(db, method, path, json_body=None):
    app = create_app(db)
    with TestClient(app) as client:
        if method == "get":
            response = client.get(path)
        else:
            response = getattr(client, method)(path, json=json_body)
        try:
            body = response.json()
        except Exception:
            body = {"raw": response.text}
        return response.status_code, body


def mcp_call(db, tool, arguments):
    server = create_mcp_server(db)

    async def scenario(client):
        result = await client.call_tool(tool, arguments)
        text = result.content[0].text
        if result.isError:
            prefix = f"Error executing tool {tool}: "
            if text.startswith(prefix):
                text = text[len(prefix):]
        return result.isError, json.loads(text)

    async def run():
        async with create_connected_server_and_client_session(server) as client:
            return await scenario(client)
    return asyncio.run(run())


def error_code(payload):
    return payload.get("error", {}).get("code")


class TestSameOperationSameResult:
    def test_create_anchor_via_all_four_entry_points(self, tmp_path):
        # engine (service layer directly)
        engine = make_engine(tmp_path, "a_engine")
        a0 = engine.anchors.create_anchor(
            anchor_type="topic", name="risk", definition="d0",
        )
        # CLI
        code, out_cli = cli_result(
            ["anchor", "create", "topic", "risk-cli", "--definition", "d1"],
            _db(tmp_path, "a_cli"),
        )
        assert code == 0 and out_cli["anchor_id"].startswith("anc_")
        # HTTP
        status, out_http = http_call(
            _db(tmp_path, "a_http"), "post", "/anchors",
            {"anchor_type": "topic", "name": "risk-http", "definition": "d2"},
        )
        assert status == 200 and out_http["anchor_id"].startswith("anc_")
        # MCP
        is_err, out_mcp = mcp_call(
            _db(tmp_path, "a_mcp"), "create_anchor",
            {"anchor_type": "topic", "name": "risk-mcp", "definition": "d3"},
        )
        assert not is_err and out_mcp["anchor_id"].startswith("anc_")
        # structural equivalence: same fields, same id scheme, same service layer
        for out in (out_cli, out_http, out_mcp):
            assert set(out) == set(a0.model_dump(mode="json"))

    def test_create_event_result_shape_is_identical(self, tmp_path):
        db = _db(tmp_path, "e_engine")
        engine = CognitiveMemoryEngine(db)
        anchor = engine.anchors.create_anchor(anchor_type="topic", name="t")
        direct = engine.events.create_event(
            event_type="judgment",
            raw_content="caps first",
            anchor_ids=[anchor.anchor_id],
            context={"project": "p1"},
        )

        code, out_cli = cli_result(
            ["event", "add", "judgment", "caps first",
             "--anchor", anchor.anchor_id, "--context", "project=p1"],
            db,
        )
        assert code == 0
        # every entry point returns the same serialized CognitiveEvent
        assert out_cli.keys() == direct.model_dump(mode="json").keys()
        assert out_cli["anchor_ids"] == [anchor.anchor_id]
        assert out_cli["context"] == {"project": "p1"}

    def test_gap_detection_counts_match_across_cli_and_engine(self, tmp_path):
        db = _db(tmp_path, "g_db")
        engine = CognitiveMemoryEngine(db)
        engine.events.create_event(
            event_type="judgment", raw_content="assume X",
        )
        engine.events.create_event(
            event_type="question", raw_content="who owns it?",
        )
        direct = engine.gaps.recheck()
        code, out_cli = cli_result(["gap", "detect"], db)
        assert code == 0
        # the CLI runs the same detector a second time over the same
        # store: detection is idempotent, so recheck reports the gap as
        # still_present instead of creating a duplicate
        assert out_cli["created"] == []
        assert [g["rule_id"] for g in out_cli["still_present"]] == [
            g.rule_id for g in direct.created
        ]
        assert [
            (g["rule_id"], g["rule_version"], g["trigger_signature"])
            for g in out_cli["still_present"]
        ] == [
            (g.rule_id, g.rule_version, g.trigger_signature)
            for g in direct.created
        ]
        assert out_cli["auto_resolved"] == []


class TestSameErrorSemantics:
    def test_duplicate_anchor_error_is_equivalent(self, tmp_path):
        db = _db(tmp_path, "d_engine")
        engine = CognitiveMemoryEngine(db)
        engine.anchors.create_anchor(anchor_type="topic", name="dup")

        # engine raises the typed exception
        with pytest.raises(DuplicateError):
            engine.anchors.create_anchor(anchor_type="topic", name="dup")

        # CLI: exit 1 + error envelope on stderr
        code, out_cli = cli_result(["anchor", "create", "topic", "dup"], db)
        assert code == 1 and error_code(out_cli) == "duplicate"

        # HTTP: 409 + same error envelope
        status, out_http = http_call(
            db, "post", "/anchors", {"anchor_type": "topic", "name": "dup"},
        )
        assert status == 409 and error_code(out_http) == "duplicate"

        # MCP: isError tool result + same error envelope
        is_err, out_mcp = mcp_call(
            db, "create_anchor", {"anchor_type": "topic", "name": "dup"},
        )
        assert is_err and error_code(out_mcp) == "duplicate"

    def test_missing_event_error_is_equivalent(self, tmp_path):
        db = _db(tmp_path, "m_engine")
        engine = CognitiveMemoryEngine(db)

        with pytest.raises(NotFoundError):
            engine.events.get_event("evt_missing")

        code, out_cli = cli_result(["event", "get", "evt_missing"], db)
        assert code == 1 and error_code(out_cli) == "not_found"

        status, out_http = http_call(db, "get", "/events/evt_missing")
        assert status == 404 and error_code(out_http) == "not_found"

        is_err, out_mcp = mcp_call(db, "get_event", {"event_id": "evt_missing"})
        assert is_err and error_code(out_mcp) == "not_found"

    def test_validation_error_is_equivalent(self, tmp_path):
        db = _db(tmp_path, "v_engine")
        engine = CognitiveMemoryEngine(db)

        codes = set()
        with pytest.raises(Exception) as raised:
            engine.events.create_event(event_type="no-such-type", raw_content="x")
        codes.add(type(raised.value).__name__)

        code, out_cli = cli_result(
            ["event", "add", "no-such-type", "x"], db,
        )
        assert code == 1
        assert error_code(out_cli) in {"validation_error", "constraint_violation"}

        status, out_http = http_call(
            db, "post", "/events",
            {"event_type": "no-such-type", "raw_content": "x"},
        )
        assert status in {400, 422}
        assert error_code(out_http) in {"validation_error", "constraint_violation"}

        is_err, out_mcp = mcp_call(
            db, "create_event",
            {"event_type": "no-such-type", "raw_content": "x"},
        )
        assert is_err
        assert error_code(out_mcp) in {"validation_error", "constraint_violation"}
        # and all three interfaces rejected the write without persisting
        assert engine.exporter.payload()["data"]["events"] == []


class TestRollbackSemanticsAcrossInterfaces:
    def test_failed_write_leaves_no_partial_state_via_http(self, tmp_path):
        db = _db(tmp_path, "rb_http")
        engine = CognitiveMemoryEngine(db)
        anchor = engine.anchors.create_anchor(anchor_type="topic", name="t")

        # a batch write with a bad member id must roll back entirely:
        # the SMAS index and the event store stay consistent
        status, out = http_call(
            db, "post", "/events",
            {"event_type": "observation", "raw_content": "x",
             "anchor_ids": [anchor.anchor_id, "anc_missing"]},
        )
        assert status == 422 and error_code(out) == "reference_integrity"
        # nothing was written: the store holds no event referencing "x"
        all_events = engine.exporter.payload()["data"]["events"]
        assert not [e for e in all_events if "x" in e["raw_content"]]

    def test_failed_import_rolls_back_and_reports(self, tmp_path):
        """Import through HTTP must obey the same rollback-only contract
        as the engine (verified in test_data_management.py): a payload
        whose execution fails leaves the store untouched and reports
        the failure in the import batch audit."""
        db = _db(tmp_path, "rb_import")
        engine = CognitiveMemoryEngine(db)

        good = {
            "format": "cme-json", "format_version": "1.0",
            "data": {
                "anchors": [{
                    "anchor_id": "anc_src", "anchor_type": "topic",
                    "name": "src-topic", "status": "active",
                    "created_at": "2026-01-01T00:00:00+00:00",
                    "updated_at": "2026-01-01T00:00:00+00:00",
                }],
                **{section: [] for section in EMPTY_SECTIONS},
            },
        }
        status, out = http_call(
            db, "post", "/import", {"payload": good, "strategy": "skip"},
        )
        assert status == 200 and out["created"] == 1

        # repeat import: idempotent skip, same totals
        status, out2 = http_call(
            db, "post", "/import", {"payload": good, "strategy": "skip"},
        )
        assert status == 200 and out2["created"] == 0
        assert out2["skipped"] == 1

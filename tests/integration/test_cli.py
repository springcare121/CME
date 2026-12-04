"""P5.1 CLI tests: the command line as a thin service-layer adapter.

Two families:

1. command tests (typer CliRunner) - successful calls return the same
   JSON the services produce; failures propagate the very same CME
   errors the service layer raises (identical error semantics);
2. one subprocess test for the console entry point - the ``main``
   wrapper renders those errors as the shared JSON envelope on stderr
   with exit code 1.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from cme.core.exceptions import (
    CMEError,
    ConstraintViolationError,
    DuplicateError,
    NotFoundError,
)
from cme.interfaces.cli import app

runner = CliRunner()

SRC = Path(__file__).resolve().parents[2] / "src"


def invoke(*args: str, env: dict | None = None):
    base = dict(os.environ)
    base.pop("CME_DB", None)
    base["PYTHONPATH"] = str(SRC)
    if env:
        base.update(env)
    return runner.invoke(app, list(args), env=base, catch_exceptions=False)


def out_json(result) -> dict:
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


class TestStoreCommands:
    def test_init_creates_store(self, tmp_path):
        db = tmp_path / "new.db"
        payload = out_json(invoke("--db", str(db), "init"))
        assert payload["schema_version"] == 4
        assert db.exists()

    def test_anchor_create_and_duplicate_detected(self, tmp_path):
        db = str(tmp_path / "t.db")
        invoke("--db", db, "init")
        anchor = out_json(invoke("--db", db, "anchor", "create", "topic", "risk"))
        assert anchor["anchor_id"].startswith("anc_")
        assert anchor["anchor_type"] == "topic"
        with pytest.raises(DuplicateError):
            invoke("--db", db, "anchor", "create", "topic", "risk")


class TestEventCommands:
    def test_add_get_and_search(self, tmp_path):
        db = str(tmp_path / "t.db")
        anchor = out_json(invoke("--db", db, "anchor", "create", "topic", "risk"))
        event = out_json(invoke(
            "--db", db, "event", "add", "judgment", "caps first",
            "--anchor", anchor["anchor_id"], "--context", "project=p1",
        ))
        assert event["event_type"] == "judgment"
        assert event["anchor_ids"] == [anchor["anchor_id"]]
        assert event["context"] == {"project": "p1"}
        assert event["raw_content"] == "caps first"

        fetched = out_json(invoke("--db", db, "event", "get", event["event_id"]))
        assert fetched == event

        result = out_json(invoke(
            "--db", db, "event", "search", "--anchor", anchor["anchor_id"],
        ))
        assert [h["event"]["event_id"] for h in result["hits"]] == [event["event_id"]]
        assert result["hits"][0]["hit_count"] >= 1

    def test_get_missing_event_raises_service_error(self, tmp_path):
        db = str(tmp_path / "t.db")
        invoke("--db", db, "init")
        with pytest.raises(NotFoundError):
            invoke("--db", db, "event", "get", "evt_missing")

    def test_search_rejects_malformed_context(self, tmp_path):
        db = str(tmp_path / "t.db")
        invoke("--db", db, "init")
        with pytest.raises(CMEError):
            invoke("--db", db, "event", "search", "--context", "no-equals-sign")

    def test_occurred_at_rejects_non_iso(self, tmp_path):
        db = str(tmp_path / "t.db")
        invoke("--db", db, "init")
        with pytest.raises(CMEError):
            invoke("--db", db, "event", "add", "observation", "x",
                   "--occurred-at", "not-a-date")


class TestPathCommands:
    def test_create_show_update_history(self, tmp_path):
        db = str(tmp_path / "t.db")
        e1 = out_json(invoke("--db", db, "event", "add", "observation", "first"))
        e2 = out_json(invoke("--db", db, "event", "add", "observation", "second"))

        path = out_json(invoke(
            "--db", db, "path", "create", "chain", "--event", e1["event_id"],
        ))
        assert path["path_id"].startswith("pth_")
        assert path["current_version"] == 1

        shown = out_json(invoke("--db", db, "path", "show", path["path_id"]))
        assert shown["version"]["version"] == 1

        updated = out_json(invoke(
            "--db", db, "path", "update", path["path_id"],
            "--append-event", e2["event_id"],
        ))
        assert updated["version"] == 2

        shown_v1 = out_json(invoke(
            "--db", db, "path", "show", path["path_id"], "--version", "1",
        ))
        assert shown_v1["version"]["version"] == 1

        history = out_json(invoke("--db", db, "path", "history", path["path_id"]))
        assert [v["version"] for v in history] == [1, 2]

    def test_update_requires_events(self, tmp_path):
        db = str(tmp_path / "t.db")
        e1 = out_json(invoke("--db", db, "event", "add", "observation", "x"))
        path = out_json(invoke(
            "--db", db, "path", "create", "p", "--event", e1["event_id"],
        ))
        with pytest.raises(CMEError):
            invoke("--db", db, "path", "update", path["path_id"])

    def test_show_missing_path_raises(self, tmp_path):
        db = str(tmp_path / "t.db")
        invoke("--db", db, "init")
        with pytest.raises(NotFoundError):
            invoke("--db", db, "path", "show", "pth_missing")


class TestGapCommands:
    def test_detect_and_lifecycle_update(self, tmp_path):
        db = str(tmp_path / "t.db")
        invoke("--db", db, "event", "add", "judgment", "old assumption")
        question = out_json(invoke("--db", db, "event", "add", "question", "?"))

        report = out_json(invoke("--db", db, "gap", "detect"))
        assert report["created"], "an unresolved question must fire GAP-002"
        gap = report["created"][0]
        assert gap["rule_id"] == "GAP-002"
        assert question["event_id"] in gap["source_event_ids"]

        confirmed = out_json(invoke(
            "--db", db, "gap", "update", gap["gap_id"],
            "--status", "confirmed", "--annotation", "waiting",
        ))
        assert confirmed["status"] == "confirmed"

        answer = out_json(invoke("--db", db, "event", "add", "decision", "answer"))
        resolved = out_json(invoke(
            "--db", db, "gap", "update", gap["gap_id"],
            "--status", "resolved", "--resolution-event", answer["event_id"],
            "--note", "owner answered",
        ))
        assert resolved["status"] == "resolved"
        assert resolved["resolution_event_ids"] == [answer["event_id"]]

        # a resolved gap never reappears in recheck
        again = out_json(invoke("--db", db, "gap", "detect"))
        keys = {
            (g["rule_id"], g["rule_version"], g["trigger_signature"])
            for g in again["still_present"] + again["created"]
        }
        assert (gap["rule_id"], gap["rule_version"], gap["trigger_signature"]) not in keys

    def test_update_rejects_unknown_status(self, tmp_path):
        db = str(tmp_path / "t.db")
        invoke("--db", db, "init")
        with pytest.raises(CMEError):
            invoke("--db", db, "gap", "update", "gap_x", "--status", "bogus")

    def test_update_missing_gap_raises(self, tmp_path):
        db = str(tmp_path / "t.db")
        invoke("--db", db, "init")
        with pytest.raises(NotFoundError):
            invoke("--db", db, "gap", "update", "gap_x", "--status", "confirmed")


class TestDataCommands:
    def _seed(self, db: str) -> dict:
        invoke("--db", db, "anchor", "create", "topic", "risk")
        invoke("--db", db, "event", "add", "observation", "one", "--context", "project=p1")
        invoke("--db", db, "event", "add", "question", "?")
        invoke("--db", db, "gap", "detect")
        return out_json(invoke("--db", db, "export"))

    def test_export_import_roundtrip_and_idempotence(self, tmp_path):
        source_db = str(tmp_path / "src.db")
        payload = self._seed(source_db)
        out = tmp_path / "export.json"
        out.write_text(json.dumps(payload), encoding="utf-8")

        target_db = str(tmp_path / "target.db")
        first = out_json(invoke("--db", target_db, "import", str(out)))
        assert first["error"] is None
        total = sum(len(v) for v in payload["data"].values())
        assert first["created"] == total
        assert first["rejected"] == 0

        second = out_json(invoke("--db", target_db, "import", str(out)))
        assert second["created"] == 0
        assert second["skipped"] == total

        remap = out_json(invoke(
            "--db", target_db, "import", str(out), "--strategy", "new_id_remap",
        ))
        assert remap["error"] is None
        assert remap["remapped"] > 0

    def test_backup_and_restore(self, tmp_path):
        db = str(tmp_path / "t.db")
        self._seed(db)

        backup = tmp_path / "backup.db"
        result = out_json(invoke("--db", db, "backup", str(backup)))
        assert result["ok"] is True and backup.exists()

        restored = tmp_path / "restored.db"
        result = out_json(invoke(
            "--db", db, "restore", str(backup), "--db", str(restored),
        ))
        assert result["ok"] is True

        payload = out_json(invoke("--db", str(restored), "export"))
        original = out_json(invoke("--db", db, "export"))
        assert payload["data"] == original["data"]

    def test_restore_refuses_non_empty_target_without_force(self, tmp_path):
        db = str(tmp_path / "t.db")
        self._seed(db)
        backup = tmp_path / "backup.db"
        invoke("--db", db, "backup", str(backup))

        target = tmp_path / "target.db"
        invoke("--db", str(target), "init")
        with pytest.raises(ConstraintViolationError):
            invoke("--db", db, "restore", str(backup), "--db", str(target))

        # --force overwrites
        result = out_json(invoke(
            "--db", db, "restore", str(backup), "--db", str(target), "--force",
        ))
        assert result["ok"] is True

    def test_restore_missing_source_raises(self, tmp_path):
        with pytest.raises(NotFoundError):
            invoke("--db", str(tmp_path / "t.db"), "restore", str(tmp_path / "nope.db"))


class TestConsoleEntryPoint:
    def test_main_renders_shared_error_envelope(self, tmp_path):
        """The console entry point prints the SAME error payload as the
        HTTP/MCP adapters and exits 1."""
        db = str(tmp_path / "t.db")
        proc = subprocess.run(
            [sys.executable, "-m", "cme.interfaces", "--db", db,
             "event", "get", "evt_missing"],
            capture_output=True, text=True,
            env={**os.environ, "PYTHONPATH": str(SRC), "CME_DB": ""},
        )
        assert proc.returncode == 1
        envelope = json.loads(proc.stderr)
        assert envelope["error"]["code"] == "not_found"
        assert "evt_missing" in envelope["error"]["message"]

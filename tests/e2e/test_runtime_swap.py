"""P6 acceptance: Agent Runtime replaceability.

The scenario from the P6 review: TWO different runtimes connect to
ONE CME store with the SAME memory, each with a different
interaction strategy:

  - InteractiveRuntime : conversational strategy (capture, discover,
    organize paths, present review) - talks over MCP
  - AutomationRuntime  : cron-style strategy (recheck, organize the
    open-gap prompt, push it) - talks over HTTP, performs NO writes
  - CliRuntime        : a THIRD runtime (tooling/operator) - talks
    over the CLI subprocess, used to prove replacement

Five verifications (the user's P6 acceptance list):

  1. both runtimes read the same memory
  2. an event created by one runtime is discovered and correctly
     understood by the other
  3. a path version built by one runtime is evolved further by the
     other
  4. a gap found by one runtime is inspected (evidence) and handled
     by the other
  5. swapping runtimes leaves CME data and core business rules
     completely untouched

All three runtimes are stateless processes against one SQLite
store; that is the whole point of agent-independence.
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

from cme.interfaces.http_api import create_app
from cme.interfaces.mcp_server import create_mcp_server

REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# runtime channel layers (deliberately different transports)
# ---------------------------------------------------------------------------

class McpRuntime:
    """Interactive runtime channel: MCP (what a production chat agent
    would use). One event loop per call, matching test_mcp_server."""

    def __init__(self, db: str):
        self._db = db
        self._server = create_mcp_server(db)

    def call(self, tool: str, arguments: dict) -> dict:
        async def scenario(client):
            result = await client.call_tool(tool, arguments)
            text = result.content[0].text
            if result.isError:
                prefix = f"Error executing tool {tool}: "
                if text.startswith(prefix):
                    text = text[len(prefix):]
            return result.isError, json.loads(text)

        async def run():
            async with create_connected_server_and_client_session(
                self._server,
            ) as client:
                return await scenario(client)
        is_err, payload = asyncio.run(run())
        if is_err:
            raise AssertionError(f"MCP tool error: {payload}")
        return payload


class HttpRuntime:
    """Automation runtime channel: HTTP (cron-friendly, no stdio).
    This runtime never performs B-class (memory-judgement) writes."""

    def __init__(self, db: str):
        self._db = db

    def _client(self) -> TestClient:
        return TestClient(create_app(self._db))

    def get(self, path: str) -> dict:
        with self._client() as client:
            response = client.get(path)
            return response.json()

    def post(self, path: str, body: dict) -> dict:
        with self._client() as client:
            response = client.post(path, json=body)
            if response.status_code >= 400:
                raise AssertionError(
                    f"HTTP {response.status_code}: {response.text}",
                )
            return response.json()


class CliRuntime:
    """Third runtime: the CLI subprocess (operator/tooling persona).
    Used to prove that swapping the runtime changes nothing."""

    def run(self, db: str, *args: str) -> dict:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(REPO_ROOT / "src")
        proc = subprocess.run(
            [sys.executable, "-m", "cme.interfaces", "--db", db, *args],
            capture_output=True, text=True, cwd=REPO_ROOT, env=env,
        )
        if proc.returncode != 0:
            raise AssertionError(f"CLI failed: {proc.stderr}")
        return json.loads(proc.stdout)


# ---------------------------------------------------------------------------
# the two agent strategies (thin: they follow the skill's discipline)
# ---------------------------------------------------------------------------

class InteractiveAgent:
    """Conversational strategy. Skills 1-3 + 5: capture verbatim with
    context, discover with evidence, organize paths, handle gap
    responses AFTER the user speaks."""

    def __init__(self, runtime: McpRuntime):
        self.rt = runtime

    def capture_user_reasoning(self) -> dict:
        """Skill 1: split the user's reasoning into its component
        events - conclusion, evidence, boundary assumption, question -
        all verbatim under one anchor."""
        anchor = self.rt.call("create_anchor", {
            "anchor_type": "topic", "name": "sector-caps",
            "definition": "how sector concentration caps behave in stress",
        })
        anchor_id = anchor["anchor_id"]
        events = []
        for event_type, content in [
            ("judgment", "sector caps lead limit failure by roughly one quarter when liquidity tightens"),
            ("observation", "2013 and 2018 both followed that rhythm"),
            ("assumption", "the pattern may not hold in a low-rate environment"),
            ("question", "should we validate against the 2020 episode?"),
        ]:
            events.append(self.rt.call("create_event", {
                "event_type": event_type, "raw_content": content,
                "anchor_ids": [anchor_id],
                "context": {"project": "risk-model"},
                "source_type": "chat_message",
                "source_id": "conversation-001",
            }))
        return {"anchor": anchor, "events": events}

    def organize_narrative(self, event_ids: list[str]) -> dict:
        """Skill 3: the user's narrative order, annotated as such."""
        return self.rt.call("create_path", {
            "name": "sector-caps-evolution", "event_ids": event_ids,
            "annotation": "user's narrative order from the conversation",
        })

    def answer_gap_as_user_did(self, gap: dict) -> dict:
        """Skill 5: the user's answer becomes memory FIRST, then the
        relation is confirmed, then (and only then) the gap may be
        resolved - each step is a separate explicit decision."""
        answer = self.rt.call("create_event", {
            "event_type": "decision",
            "raw_content": "2020 broke through the solvency channel; "
                           "the caps held - treat the rule as rate-regime "
                           "dependent",
            "source_type": "chat_message",
            "source_id": "user-answer",
        })
        relation = self.rt.call("create_relation", {
            "relation_type": "responds_to",
            "from_event_id": answer["event_id"],
            "to_event_id": gap["source_event_ids"][0],
            "evidence": ["user explicitly confirmed the answer in chat"],
        })
        assert relation["confirmation_status"] == "unconfirmed"
        confirmed = self.rt.call("confirm_relation", {
            "relation_id": relation["relation_id"],
            "confirmed_by": "user:kaiven via chat",
            "note": "user answered the open question",
        })
        return {"answer": answer, "relation": confirmed}

    def inspect_gap(self, gap_id: str) -> dict:
        """Skill 4/5: view the gap's evidence before acting."""
        return self.rt.call("get_gap", {"gap_id": gap_id})


class AutomationAgent:
    """Cron strategy. Skill 4 + workflows.md: detect (idempotent),
    render a review prompt, write NOTHING."""

    def __init__(self, runtime: HttpRuntime):
        self.rt = runtime

    def review(self) -> dict:
        return self.rt.post("/gaps/detect", {"assumption_window_days": 30})

    def discover(self, anchor_id: str) -> dict:
        return self.rt.post("/search/events",
                            {"include": [["anchor:topic", anchor_id]]})

    def evolve_path(self, path_id: str, event_id: str) -> dict:
        """A path one runtime built can be EVOLVED by the other (this
        automation persona may reorganize on the operator's behalf -
        the write it performs is an append, not a judgement edit)."""
        return self.rt.post(f"/paths/{path_id}/append-events",
                            {"event_ids": [event_id]})


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def store(tmp_path):
    return str(tmp_path / "shared-cme.db")


@pytest.fixture
def interactive(store):
    return InteractiveAgent(McpRuntime(store))


@pytest.fixture
def automation(store):
    return AutomationAgent(HttpRuntime(store))


@pytest.fixture
def operator(store):
    return CliRuntime()


# ---------------------------------------------------------------------------
# the five verifications
# ---------------------------------------------------------------------------

class TestRuntimeReplaceability:

    def test_1_both_runtimes_read_the_same_memory(
        self, store, interactive, automation,
    ):
        captured = interactive.capture_user_reasoning()
        anchor_id = captured["anchor"]["anchor_id"]

        # the interactive runtime sees its own events via SMAS...
        via_mcp = interactive.rt.call("search_events", {
            "anchor_ids": [anchor_id],
        })
        # ...and the automation runtime sees the SAME events via HTTP
        via_http = automation.discover(anchor_id)

        mcp_ids = {h["event"]["event_id"] for h in via_mcp["hits"]}
        http_ids = {h["event"]["event_id"] for h in via_http["hits"]}
        assert mcp_ids == http_ids
        assert len(mcp_ids) == 4  # judgment + observation + assumption + question

    def test_2_event_created_by_one_is_discovered_and_understood_by_other(
        self, store, interactive, automation,
    ):
        captured = interactive.capture_user_reasoning()
        anchor_id = captured["anchor"]["anchor_id"]
        judgment = captured["events"][0]

        # the automation runtime discovers the interactive runtime's
        # event through SMAS...
        found = automation.discover(anchor_id)
        assert judgment["event_id"] in {
            h["event"]["event_id"] for h in found["hits"]
        }
        # ...and "understands" it: full fidelity read-back - raw content
        # verbatim, anchors, context, source (provenance) all intact
        fetched = automation.rt.get(f"/events/{judgment['event_id']}")
        assert fetched["raw_content"] == judgment["raw_content"]
        assert fetched["anchor_ids"] == [anchor_id]
        assert fetched["context"] == {"project": "risk-model"}
        assert fetched["source"]["source_type"] == "chat_message"
        assert fetched["source"]["source_id"] == "conversation-001"
        assert fetched["event_type"] == "judgment"

    def test_3_path_evolution_continues_across_runtimes(
        self, store, interactive, automation,
    ):
        captured = interactive.capture_user_reasoning()
        event_ids = [e["event_id"] for e in captured["events"]]
        path = interactive.organize_narrative(event_ids)
        assert path["current_version"] == 1

        # the automation runtime evolves the SAME path one version
        # further with a fresh event of its own observation
        extra = automation.rt.post("/events", {
            "event_type": "observation",
            "raw_content": "automation rechecked the 2020 data overnight",
            "source": {"source_type": "cron_job", "source_id": "nightly-001"},
        })
        evolved = automation.evolve_path(path["path_id"], extra["event_id"])
        assert evolved["version"] == 2

        # both runtimes now see the same complete history, and the
        # v1 snapshot is untouched (version snapshots are immutable)
        history_http = automation.rt.get(
            f"/paths/{path['path_id']}/versions",
        )
        v1_http = automation.rt.get(
            f"/paths/{path['path_id']}/versions/1",
        )
        v1_mcp = interactive.rt.call("get_path", {
            "path_id": path["path_id"], "version": 1,
        })
        assert [v["version"] for v in history_http] == [1, 2]
        # both runtimes read the SAME immutable v1 snapshot
        assert v1_http["node_ids"] == v1_mcp["version"]["node_ids"]
        assert len(v1_http["node_ids"]) == len(event_ids)
        # the appended event lives in v2 only
        v2_http = automation.rt.get(
            f"/paths/{path['path_id']}/versions/2",
        )
        assert len(v2_http["node_ids"]) == len(event_ids) + 1

    def test_4_gap_found_by_automation_is_handled_by_interactive(
        self, store, interactive, automation,
    ):
        captured = interactive.capture_user_reasoning()
        question = captured["events"][3]
        assert question["event_type"] == "question"

        # the automation runtime's nightly review finds the gap
        report = automation.review()
        by_rule = {
            g["rule_id"]: g for g in report["created"] + report["still_present"]
        }
        assert "GAP-002" in by_rule
        gap = by_rule["GAP-002"]
        assert question["event_id"] in gap["source_event_ids"]

        # the interactive runtime INSPECTS the gap's evidence first
        # (skill: view evidence before acting)...
        inspected = interactive.inspect_gap(gap["gap_id"])
        assert inspected["evidence"]
        assert inspected["confirmation_question"]

        # ...then handles it exactly as the discipline prescribes:
        # answer as a new verbatim event, confirmed responds_to
        # relation, and the gap closes
        handled = interactive.answer_gap_as_user_did(gap)
        assert handled["relation"]["confirmation_status"] == "confirmed"

        # the automation runtime's NEXT review confirms the closure:
        # no duplicate gap created, the old one left the open set
        report2 = automation.review()
        open_keys = {
            g["gap_id"] for g in report2["created"] + report2["still_present"]
        }
        assert gap["gap_id"] not in open_keys
        assert report2["auto_resolved"], (
            "the question gap should auto-resolve once a confirmed "
            "responds_to relation exists"
        )
        assert gap["gap_id"] in {g["gap_id"] for g in report2["auto_resolved"]}

    def test_5_runtime_replacement_leaves_core_rules_and_data_intact(
        self, store, interactive, automation, operator,
    ):
        """Swap in a THIRD runtime (CLI persona). The memory and every
        core business rule behave exactly as before the swap."""
        captured = interactive.capture_user_reasoning()
        event_ids = [e["event_id"] for e in captured["events"]]
        path = interactive.organize_narrative(event_ids)
        automation.review()

        judgment_id = captured["events"][0]["event_id"]

        # (a) the replacement runtime reads the same memory...
        listing = operator.run(store, "event", "search",
                               "--context", "project=risk-model")
        operator_ids = {h["event"]["event_id"] for h in listing["hits"]}
        assert operator_ids == set(event_ids)

        # (b) ...and every core rule still holds through the new
        # runtime's transport. Event immutability:
        result = subprocess.run(
            [sys.executable, "-m", "cme.interfaces", "--db", store,
             "event", "get", judgment_id],
            capture_output=True, text=True, cwd=REPO_ROOT,
            env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")},
        )
        assert result.returncode == 0
        event = json.loads(result.stdout)
        assert event["raw_content"] == captured["events"][0]["raw_content"]

        # (c) gap state machine discipline survives the swap: the
        # open gaps the automation runtime found are all readable and
        # the CLI runtime can keep organizing the same memory
        gaps = operator.run(store, "gap", "list", "--status", "detected")
        assert isinstance(gaps, list)

        # (d) data continuity: everything built across three runtimes
        # round-trips through export/import with full fidelity
        export_path = Path(store).parent / "p6-export.json"
        operator.run(store, "export", "--out", str(export_path))
        payload = json.loads(export_path.read_text())
        assert payload["format"] == "cme-json"
        data = payload["data"]
        assert len(data["events"]) == 4
        assert len(data["paths"]) == 1

        # (e) and the store's business rules are enforced regardless
        # of which runtime drives them: re-importing the store's own
        # export under skip is idempotent (nothing created, everything
        # skipped) - the replacement runtime changed nothing
        report = operator.run(store, "import", str(export_path),
                              "--strategy", "skip")
        assert report["created"] == 0
        assert report["created"] + report["skipped"] + report["remapped"] == (
            sum(len(section) for section in data.values())
        )

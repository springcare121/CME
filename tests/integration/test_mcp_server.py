"""P5.3 MCP Server tests: tools over the shared service layer.

Uses the in-memory transport from the mcp SDK - no real stdio process.
Every test runs one scenario inside a single event loop (the mcp
memory transport uses anyio task groups, which cannot cross
asyncio.run() boundaries).

Protocol-level assertions: tool discovery, JSON results, and the
shared error envelope surfaced through ToolError (isError tool
results carry the same ``error.code`` as CLI/HTTP).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from cme.interfaces.mcp_server import create_mcp_server

EXPECTED_TOOLS = {
    # spec 11.3 initial tool set
    "create_anchor", "search_anchors", "create_event", "get_event",
    "search_events", "create_path", "get_path", "update_path",
    "get_path_history", "detect_gaps", "export_data",
    # P5 review point 5: gap evidence + processing state, and import
    "get_gap", "update_gap_status", "import_data",
    # P6: explicit relation creation - discipline requires a tool
    "create_relation",
    # v1.0 confirmation boundary: human-only promotion step
    "confirm_relation",
}


def run_scenario(
    server,
    scenario: Callable[[object], Awaitable[object]],
):
    async def runner():
        async with create_connected_server_and_client_session(server) as client:
            return await scenario(client)
    return asyncio.run(runner())


async def tool_json(client, name: str, arguments: dict) -> dict:
    result = await client.call_tool(name, arguments)
    return json.loads(result.content[0].text)


async def tool_error(client, name: str, arguments: dict) -> dict:
    result = await client.call_tool(name, arguments)
    assert result.isError, f"expected an error result from {name}"
    text = result.content[0].text
    # the SDK prefixes ToolError messages with the tool name; the
    # shared error envelope is the JSON payload inside that message
    prefix = f"Error executing tool {name}: "
    if text.startswith(prefix):
        text = text[len(prefix):]
    return json.loads(text)


@pytest.fixture
def server(tmp_path):
    return create_mcp_server(str(tmp_path / "mcp.db"))


class TestToolCatalog:
    def test_expected_tools_are_listed(self, server):
        async def scenario(client):
            tools = await client.list_tools()
            return {t.name: t.description for t in tools.tools}
        docs = run_scenario(server, scenario)
        assert EXPECTED_TOOLS <= set(docs)

    def test_tool_docs_state_semantic_boundaries(self, server):
        async def scenario(client):
            tools = await client.list_tools()
            return {t.name: t.description for t in tools.tools}
        docs = run_scenario(server, scenario)
        # writing tools must tell the agent they write memory
        assert "WRITES memory" in docs["create_event"]
        assert "verbatim" in docs["create_event"]
        assert "WRITES memory" in docs["create_anchor"]
        assert "WRITES" in docs["update_gap_status"]
        # discovery tools must be marked read-only
        assert "read-only" in docs["search_events"]
        assert "read-only" in docs["get_gap"]
        # detect_gaps never claims the user solved anything
        assert "NOT the same" in docs["detect_gaps"]
        # deferred != resolved must be explicit
        assert "deferred != resolved" in docs["update_gap_status"]


class TestMemoryWritingTools:
    def test_create_event_and_discovery(self, server):
        async def scenario(client):
            anchor = await tool_json(client, "create_anchor", {
                "anchor_type": "topic", "name": "risk",
            })
            event = await tool_json(client, "create_event", {
                "event_type": "judgment",
                "raw_content": "sector caps are the first line of defense",
                "anchor_ids": [anchor["anchor_id"]],
                "context": {"project": "p1"},
            })
            fetched = await tool_json(client, "get_event", {
                "event_id": event["event_id"],
            })
            hits = await tool_json(client, "search_events", {
                "anchor_ids": [anchor["anchor_id"]],
            })
            return anchor, event, fetched, hits
        anchor, event, fetched, hits = run_scenario(server, scenario)
        assert anchor["anchor_id"].startswith("anc_")
        assert fetched == event
        assert [h["event"]["event_id"] for h in hits["hits"]] == [event["event_id"]]
        assert hits["hits"][0]["hit_dimensions"]

    def test_duplicate_anchor_returns_shared_envelope(self, server):
        async def scenario(client):
            await tool_json(client, "create_anchor", {
                "anchor_type": "topic", "name": "dup",
            })
            return await tool_error(client, "create_anchor", {
                "anchor_type": "topic", "name": "dup",
            })
        envelope = run_scenario(server, scenario)
        assert envelope["error"]["code"] == "duplicate"

    def test_search_anchors_finds_existing(self, server):
        async def scenario(client):
            await tool_json(client, "create_anchor", {
                "anchor_type": "topic", "name": "risk-modeling",
                "definition": "how we model risk",
            })
            return await tool_json(client, "search_anchors", {"query": "model"})
        found = run_scenario(server, scenario)
        assert any(a["name"] == "risk-modeling" for a in found)


class TestPathTools:
    def test_create_update_and_history(self, server):
        async def scenario(client):
            e1 = await tool_json(client, "create_event", {
                "event_type": "observation", "raw_content": "first",
            })
            e2 = await tool_json(client, "create_event", {
                "event_type": "observation", "raw_content": "second",
            })
            path = await tool_json(client, "create_path", {
                "name": "chain", "event_ids": [e1["event_id"]],
            })
            updated = await tool_json(client, "update_path", {
                "path_id": path["path_id"],
                "append_event_ids": [e2["event_id"]],
            })
            history = await tool_json(client, "get_path_history", {
                "path_id": path["path_id"],
            })
            v1 = await tool_json(client, "get_path", {
                "path_id": path["path_id"], "version": 1,
            })
            return path, updated, history, v1
        path, updated, history, v1 = run_scenario(server, scenario)
        assert path["current_version"] == 1
        assert updated["version"] == 2
        assert [v["version"] for v in history] == [1, 2]
        assert v1["version"]["version"] == 1

    def test_update_without_events_is_rejected(self, server):
        async def scenario(client):
            e1 = await tool_json(client, "create_event", {
                "event_type": "observation", "raw_content": "x",
            })
            path = await tool_json(client, "create_path", {
                "name": "p", "event_ids": [e1["event_id"]],
            })
            return await tool_error(client, "update_path", {
                "path_id": path["path_id"],
            })
        envelope = run_scenario(server, scenario)
        assert envelope["error"]["code"] == "validation_error"


class TestGapWorkflow:
    def test_detect_get_and_lifecycle(self, server):
        async def scenario(client):
            await tool_json(client, "create_event", {
                "event_type": "judgment", "raw_content": "old assumption",
            })
            question = await tool_json(client, "create_event", {
                "event_type": "question", "raw_content": "who owns it?",
            })
            report = await tool_json(client, "detect_gaps", {})
            gap = report["created"][0]
            fetched = await tool_json(client, "get_gap", {"gap_id": gap["gap_id"]})
            deferred = await tool_json(client, "update_gap_status", {
                "gap_id": gap["gap_id"], "status": "deferred",
                "annotation": "later",
            })
            again = await tool_json(client, "detect_gaps", {})
            answer = await tool_json(client, "create_event", {
                "event_type": "decision", "raw_content": "risk ops owns it",
            })
            resolved = await tool_json(client, "update_gap_status", {
                "gap_id": gap["gap_id"], "status": "resolved",
                "resolution_event_ids": [answer["event_id"]],
                "note": "owner answered",
            })
            final = await tool_json(client, "detect_gaps", {})
            return question, gap, fetched, deferred, again, resolved, final
        question, gap, fetched, deferred, again, resolved, final = run_scenario(server, scenario)
        assert gap["rule_id"] == "GAP-002"
        assert question["event_id"] in gap["source_event_ids"]
        assert fetched["gap_id"] == gap["gap_id"]
        assert deferred["status"] == "deferred"
        # deferred stays open: still present in the next recheck
        keys = {
            (g["rule_id"], g["rule_version"], g["trigger_signature"])
            for g in again["still_present"]
        }
        assert (gap["rule_id"], gap["rule_version"], gap["trigger_signature"]) in keys
        assert resolved["status"] == "resolved"
        # resolved gaps never reappear
        final_keys = {
            (g["rule_id"], g["rule_version"], g["trigger_signature"])
            for g in final["still_present"] + final["created"]
        }
        assert (gap["rule_id"], gap["rule_version"], gap["trigger_signature"]) not in final_keys

    def test_invalid_status_returns_shared_envelope(self, server):
        async def scenario(client):
            return await tool_error(client, "update_gap_status", {
                "gap_id": "gap_missing", "status": "bogus",
            })
        envelope = run_scenario(server, scenario)
        assert envelope["error"]["code"] == "validation_error"


class TestDataTools:
    def test_export_returns_cme_json_payload(self, server):
        async def scenario(client):
            await tool_json(client, "create_anchor", {
                "anchor_type": "topic", "name": "risk",
            })
            await tool_json(client, "create_event", {
                "event_type": "observation", "raw_content": "x",
            })
            return await tool_json(client, "export_data", {})
        payload = run_scenario(server, scenario)
        assert payload["format"] == "cme-json"
        assert payload["format_version"] == "1.0"
        assert payload["data"]["anchors"] and payload["data"]["events"]

    def test_get_missing_event_is_shared_envelope(self, server):
        async def scenario(client):
            return await tool_error(client, "get_event", {
                "event_id": "evt_missing",
            })
        envelope = run_scenario(server, scenario)
        assert envelope["error"]["code"] == "not_found"


class TestRelationTools:
    def test_relations_are_created_unconfirmed_and_confirm_is_a_human_step(self, server):
        async def scenario(client):
            e1 = await tool_json(client, "create_event", {
                "event_type": "observation", "raw_content": "A happened",
            })
            e2 = await tool_json(client, "create_event", {
                "event_type": "observation", "raw_content": "B happened",
            })
            # created candidates are ALWAYS unconfirmed; the tool has no
            # flag to shortcut this
            rel = await tool_json(client, "create_relation", {
                "relation_type": "responds_to",
                "from_event_id": e2["event_id"],
                "to_event_id": e1["event_id"],
            })
            assert rel["confirmation_status"] == "unconfirmed"
            assert rel["confirmed_by"] is None
            # causes without evidence is refused - temporal order is not
            # causation
            err = await client.call_tool("create_relation", {
                "relation_type": "causes",
                "from_event_id": e1["event_id"],
                "to_event_id": e2["event_id"],
            })
            assert err.isError and '"error"' in err.content[0].text
            # confirmation is a separate human-only step; it requires a
            # named confirmer - agent judgement does not count
            refused = await client.call_tool("confirm_relation", {
                "relation_id": rel["relation_id"], "confirmed_by": "  ",
            })
            assert refused.isError
            confirmed = await tool_json(client, "confirm_relation", {
                "relation_id": rel["relation_id"],
                "confirmed_by": "user:kaiven via chat",
                "note": "answer accepted",
            })
            assert confirmed["confirmation_status"] == "confirmed"
            assert confirmed["confirmed_by"] == "user:kaiven via chat"
            assert confirmed["confirmed_at"] is not None
            # double confirm is refused
            again = await client.call_tool("confirm_relation", {
                "relation_id": rel["relation_id"],
                "confirmed_by": "user:kaiven via chat",
            })
            assert again.isError
            # the causes candidate stays a candidate until a human
            # confirms it with evidence on record
            rel2 = await tool_json(client, "create_relation", {
                "relation_type": "causes",
                "from_event_id": e1["event_id"],
                "to_event_id": e2["event_id"],
                "evidence": ["user linked the mechanism explicitly"],
            })
            assert rel2["confirmation_status"] == "unconfirmed"

        run_scenario(server, scenario)

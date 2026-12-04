"""Interactive Agent Runtime example (P6).

A minimal scripted "conversational" agent that follows the CME Memory
Skill discipline while talking with a user. It connects to the real
MCP server over stdio - the exact transport a production Agent
Runtime would use - and demonstrates the five disciplines:

  1. record cognitive events with full context (verbatim, split into
     judgment / observation / assumption / question)
  2. discover related memory via SMAS and present candidates WITH
     evidence (never auto-confirm relations)
  3. organize a logical path with annotation discipline
  4. run a review: present gaps with evidence + confirmation questions
  5. handle a gap: user's answer becomes a new event; relation and
     status updates only after the user's explicit decision

Run it against a fresh database:

    python examples/interactive_agent.py --db /tmp/demo.db

This file is deliberately a *demonstration of the Skill*, not a
product: every call site is annotated with the discipline it follows
and the boundary it respects. Swap the scripted "user" for a real
LLM conversation loop and the discipline stays identical.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class CmeMcpClient:
    """Thin MCP client wrapper - the only memory interface this
    runtime is allowed to touch (Skill: interfaces via MCP only)."""

    def __init__(self, db_path: str):
        import os
        env = dict(os.environ)
        src = str(Path(__file__).resolve().parents[1] / "src")
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [env.get("PYTHONPATH"), src]))
        self._params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "cme.interfaces", "--db", db_path, "mcp"],
            env=env,
        )

    async def call(self, tool: str, **arguments) -> dict:
        async with stdio_client(self._params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool(tool, arguments)
                text = result.content[0].text
                if result.isError:
                    prefix = f"Error executing tool {tool}: "
                    if text.startswith(prefix):
                        text = text[len(prefix):]
                    envelope = json.loads(text)
                    raise RuntimeError(
                        f"{tool} failed: {envelope['error']['code']}: "
                        f"{envelope['error']['message']}",
                    )
                return json.loads(text)

    def __getattr__(self, tool: str):
        async def method(**kwargs):
            return await self.call(tool, **kwargs)
        return method


class InteractiveAgent:
    """Conversational runtime: listen -> pick a discipline -> act."""

    def __init__(self, cme: CmeMcpClient):
        self.cme = cme

    # -- discipline 1: capture with full context ----------------------
    async def capture_user_reasoning(self, speaker_name: str, utterance: dict) -> None:
        """The user's reasoning is split into the events that make up
        the reasoning: conclusion, evidence, boundary condition and
        open question. Verbatim, never summarized."""
        anchor = await self.cme.create_anchor(
            anchor_type="topic", name=utterance["topic"],
            definition=utterance["topic_definition"],
        )
        for event_type, content in utterance["events"]:
            await self.cme.create_event(
                event_type=event_type,
                raw_content=content,                     # verbatim
                anchor_ids=[anchor["anchor_id"]],
                context={"project": utterance["project"]},
                source_type="chat_message",
                source_id=speaker_name,
            )
        print(f"  [capture] {len(utterance['events'])} events recorded "
              f"under topic {utterance['topic']!r} (not just the conclusion)")

    # -- discipline 2: discover, present, never auto-confirm ----------
    async def discover_related(self, topic: str) -> None:
        anchor = await self.cme.search_anchors(query=topic)
        if not anchor:
            print(f"  [discover] no anchor matches {topic!r} - "
                  "telling the user; nothing to confirm")
            return
        anchor_id = anchor[0]["anchor_id"]
        hits = await self.cme.search_events(anchor_ids=[anchor_id])
        print(f"  [discover] {len(hits['hits'])} candidate(s), presented WITH "
              "hit_dimensions as evidence; relations stay unconfirmed "
              "until the user says so")

    # -- discipline 3: paths respect the three-order distinction ------
    async def organize_evolution(self, topic: str, event_ids: list[str]) -> str:
        path = await self.cme.create_path(
            name=f"{topic}-evolution", event_ids=event_ids,
            annotation="user's own narrative order, stated in conversation",
        )
        return path["path_id"]

    # -- discipline 4: review presents, never fills --------------------
    async def run_review(self) -> dict:
        report = await self.cme.detect_gaps()
        print(f"  [review] open gaps: the report presents them with evidence "
              f"and confirmation questions; created={len(report['created'])} "
              f"still_present={len(report['still_present'])}")
        return report

    # -- discipline 5: answers flow back as events ---------------------
    async def handle_gap_response(self, gap: dict, user_answer: str) -> None:
        answer = await self.cme.create_event(
            event_type="decision",
            raw_content=user_answer,                     # verbatim
            source_type="chat_message",
            source_id="user-confirmation",
        )
        await self.cme.update_gap_status(
            gap_id=gap["gap_id"], status="resolved",
            resolution_event_ids=[answer["event_id"]],
            note="user answered in conversation",
        )
        print(f"  [gap-handling] user's answer stored as {answer['event_id']}; "
              f"gap {gap['gap_id']} resolved with a traceable link")


async def demo(db_path: str) -> None:
    cme = CmeMcpClient(db_path)
    agent = InteractiveAgent(cme)

    # A conversation with a risk-modeling user (scripted for the demo).
    print("== Discipline 1: capture full reasoning, verbatim ==")
    await agent.capture_user_reasoning(
        speaker_name="conversation-001",
        utterance={
            "topic": "sector-caps",
            "topic_definition": "how sector concentration caps behave in stress",
            "project": "risk-model",
            "events": [
                ("judgment", "sector caps lead limit failure by roughly one quarter when liquidity tightens"),
                ("observation", "2013 and 2018 both followed that rhythm"),
                ("assumption", "the pattern may not hold in a low-rate environment"),
                ("question", "should we validate against the 2020 episode?"),
            ],
        },
    )

    print("== Discipline 2: discovery presents candidates, no auto-confirm ==")
    await agent.discover_related("sector-caps")

    print("== Discipline 3: organize the user's narrative as a path ==")
    events = await cme.search_events(anchor_ids=[
        (await cme.search_anchors(query="sector-caps"))[0]["anchor_id"],
    ])
    event_ids = [h["event"]["event_id"] for h in events["hits"]]
    await agent.organize_evolution("sector-caps", event_ids)

    print("== Discipline 4: review with evidence, help thinking ==")
    report = await agent.run_review()

    print("== Discipline 5: the user answers; the answer becomes memory ==")
    if report["created"]:
        await agent.handle_gap_response(
            report["created"][0],
            "yes - check 2020: it broke because of the solvency channel, "
            "the caps held; treat the rule as rate-regime dependent",
        )
    print("== done. The automation runtime picks up the same store next ==")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="cme-demo.db", help="store path")
    args = parser.parse_args()
    asyncio.run(demo(args.db))


if __name__ == "__main__":
    main()

"""Automation Agent Runtime example (P6).

A lightweight, cron-able runtime that runs the periodic review
workflow from the CME Memory Skill:

    1. detect_gaps (idempotent recheck - safe at any frequency)
    2. organize the open gaps by processing state
    3. render a review prompt (markdown) for the user
    4. print/push it - and touch NOTHING in the store

Discipline boundaries this runtime respects (references/workflows.md):
  - read-only + detect: it has no user present, so it is NOT
    authorized for any write (B-class operations need user consent)
  - auto_resolved is reported as "detection conditions changed",
    never as "the user solved it"
  - deferred gaps are reported as "user chose to defer", never as
    resolved

It talks to the HTTP API - a different transport than the
interactive runtime's MCP - over the same store, proving interface
replaceability.

Run (with the server up:  cme --db /tmp/demo.db serve --port 8000):

    python examples/automation_agent.py --base http://127.0.0.1:8000

Cron example (daily 09:00):

    0 9 * * * python examples/automation_agent.py --base http://... \
        >> /var/log/cme-review.log
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from datetime import datetime, timezone

BASE = "http://127.0.0.1:8000"


def call(base: str, method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        base + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def render_review_prompt(report: dict) -> str:
    """Skill discipline 4: every gap presented WITH evidence and its
    confirmation question; deferred marked as deferred; auto_resolved
    reported as condition changes, not as user victories."""
    lines = [
        "# CME review prompt",
        f"_generated {datetime.now(timezone.utc).isoformat()}_",
        "",
        f"Open cognitive gaps: **{report['total_open']}**",
        "",
    ]
    for gap in report["created"]:
        lines += [
            f"## NEW: {gap['gap_type']} — {gap['missing_item'] or gap['trigger_signature']}",
            f"- gap: `{gap['gap_id']}` (rule {gap['rule_id']} v{gap['rule_version']})",
            f"- evidence: {'; '.join(gap['evidence'])}",
            f"- question for you: {gap['confirmation_question']}",
            "",
        ]
    for gap in report["still_present"]:
        note = ""
        if gap["status"] == "deferred":
            note = "_(you chose to defer this earlier - deferred is NOT resolved)_"
        elif gap["status"] == "confirmed":
            note = "_(you confirmed this gap is real and worth handling)_"
        lines += [
            f"## STILL OPEN: {gap['gap_type']} — {gap['missing_item'] or gap['trigger_signature']} {note}",
            f"- gap: `{gap['gap_id']}` (status: {gap['status']})",
            f"- evidence: {'; '.join(gap['evidence'])}",
            f"- question for you: {gap['confirmation_question']}",
            "",
        ]
    if report["auto_resolved"]:
        lines += [
            "## Detection conditions changed",
            "The following gaps no longer trigger (this is a rule-level "
            "change - it does NOT mean you understood or solved them):",
            "",
        ]
        for gap in report["auto_resolved"]:
            lines += [f"- `{gap['gap_id']}` "
                      f"{gap['missing_item'] or gap['trigger_signature']} — "
                      f"{gap['resolution_note']}"]
        lines.append("")
    lines += [
        "---",
        "_This is a thinking aid. Nothing in the store was changed by "
        "this run; answer in your chat agent (or the CLI) and your "
        "answers will flow back as memory._",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default=BASE, help="CME HTTP API base url")
    args = parser.parse_args()

    health = call(args.base, "GET", "/health")
    print(f"[automation] connected to {health['db']} "
          f"(schema v{health['schema_version']})", file=sys.stderr)

    # idempotent recheck - never duplicates, safe at any frequency
    report = call(args.base, "POST", "/gaps/detect",
                  {"assumption_window_days": 30})

    # read-only from here on: this runtime performs NO writes
    print(render_review_prompt(report))


if __name__ == "__main__":
    main()

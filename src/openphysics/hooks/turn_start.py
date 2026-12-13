"""Main-thread turn-start hook — liveness ON (band 3).

Posts ``{session_id}`` to ``POST /session/turn-start`` when a main agent thread
begins a turn (Claude Code ``UserPromptSubmit``), so the daemon marks the thread
running and the dashboard agent-presence indicator lights up. Liveness is
best-effort: identity may still be unattributed until the thread's first
``workflow.get_status`` (the startup gap, accepted).

Hooks must not block the turn — exit 0 always.

Usage:

    python -P -m openphysics.hooks.turn_start --harness claude_code
"""

from __future__ import annotations

import argparse
import json
import sys

from ._post import post_to_daemon


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OpenPhysics turn-start hook.")
    parser.add_argument("--harness", required=True)
    parser.parse_args(argv)
    try:
        raw = json.load(sys.stdin) if not sys.stdin.isatty() else {}
    except json.JSONDecodeError:
        return 0
    if not isinstance(raw, dict):
        return 0

    session_id = raw.get("session_id")
    if not (isinstance(session_id, str) and session_id):
        return 0

    post_to_daemon(
        "/session/turn-start",
        {"session_id": session_id, "occurred_at": raw.get("timestamp")},
        cwd_hint=raw.get("cwd"),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

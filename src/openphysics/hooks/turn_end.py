"""Main-thread turn-end hook — liveness OFF (band 3).

Posts ``{session_id}`` to ``POST /session/turn-end`` when a main agent thread
finishes a turn (Claude Code ``Stop``), so the daemon clears the running marker.
Best-effort: a dropped post leaves the thread marked running until a fresh main
session binds the same role and supersedes it (``bind_main_session_role``); with no
such successor the stale presence dot persists, which is purely cosmetic.

Hooks must not block the turn — exit 0 always.

Usage:

    python -P -m openphysics.hooks.turn_end --harness claude_code
"""

from __future__ import annotations

import argparse
import json
import sys

from ._post import post_to_daemon


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OpenPhysics turn-end hook.")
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
        "/session/turn-end",
        {"session_id": session_id},
        cwd_hint=raw.get("cwd"),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

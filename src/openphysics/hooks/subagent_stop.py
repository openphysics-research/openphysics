"""SubagentStop hook entry point — advisory daemon notification.

Posts ``{subagent_session_id, occurred_at}`` to ``POST /subagent/stop`` so
the daemon can decide whether to transition the brief's target from
``inflight → complete``. The daemon owns the validation: this hook
never asserts a state change: the SubagentStop/session surface may notify
the daemon that a provider-side session ended, but the daemon validates
workflow transitions against DB state.

Subagent-session-id → brief routing is durable shared state on
``agent_sessions.brief_id`` (established at the subagent's
``comm.get_brief``), so a hook envelope carrying only
``subagent_session_id`` resolves correctly even when the daemon and MCP
server run in separate processes (the production topology — MCP server
independence). Explicit ``brief_id`` /
``target_id`` in the envelope still take precedence.

Hooks must not block the underlying SubagentStop — exit 0 always.

Usage:

    python -P -m openphysics.hooks.subagent_stop --harness claude_code
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from ..common import utc_now
from ._post import post_to_daemon


#: Envelope keys that name the *subagent*, most specific first. ``agentId`` is
#: the camelCase spelling of the same field: the sidechain transcript schema
#: already drifted between the two cases, so both are accepted here.
_SUBAGENT_ID_KEYS = ("agent_id", "agentId", "subagent_session_id")


def _extract_subagent_session_id(raw: dict[str, Any]) -> str | None:
    """Pull the subagent session id from a harness SubagentStop envelope.

    Claude Code 2.1.x fires SubagentStop on the parent thread: ``agent_id`` is
    the bare sidechain id and ``session_id`` names the *parent*. ``session_id``
    is therefore a last resort — the shape of a harness whose event fires on the
    subagent thread itself — and never overrides an explicit subagent key. The
    daemon refuses an id that names a main thread, so an envelope that carries
    only the parent fails loudly instead of attributing the stop to it.
    """
    for key in _SUBAGENT_ID_KEYS:
        value = raw.get(key)
        if isinstance(value, str) and value:
            return value
    value = raw.get("session_id")
    return value if isinstance(value, str) and value else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OpenPhysics SubagentStop hook.")
    parser.add_argument("--harness", required=True)
    parser.parse_args(argv)
    try:
        raw = json.load(sys.stdin) if not sys.stdin.isatty() else {}
    except json.JSONDecodeError:
        return 0
    if not isinstance(raw, dict):
        return 0

    subagent_session_id = _extract_subagent_session_id(raw)
    if subagent_session_id is None:
        return 0

    post_to_daemon(
        "/subagent/stop",
        {
            "subagent_session_id": subagent_session_id,
            "occurred_at": raw.get("timestamp") or utc_now(),
        },
        cwd_hint=raw.get("cwd"),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

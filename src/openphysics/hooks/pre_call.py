"""PreToolUse hook entry point — Layer 1 input injection.

On harnesses that expose a per-subagent identifier in the PreToolUse
envelope *and* support input modification, emit the augmented tool args
so the MCP tool receives ``subagent_session_id`` directly. The MCP tool
then keys its active-brief slot by that id, giving race-free attribution
under parallel subagent dispatch. Each translator module owns its harness's
wire-format quirks (e.g. Claude Code emits a rewrite-only
``hookSpecificOutput.updatedInput``; Codex additionally requires
``permissionDecision: "allow"`` alongside ``updatedInput``).

On a strictly-sequential harness without per-subagent envelope identifiers,
this hook is a no-op; the MCP server's id-less (``seq:``-keyed) binding slot
covers sequential dispatch on its own.

Usage:

    python -P -m openphysics.hooks.pre_call --harness claude_code

Reads the harness envelope from stdin, exits 0 always. Hooks must not
block the underlying tool call.
"""

from __future__ import annotations

import argparse
import json
import sys

from ._envelopes import load_translator_or_report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OpenPhysics PreToolUse hook.")
    parser.add_argument("--harness", required=True)
    args = parser.parse_args(argv)
    try:
        raw = json.load(sys.stdin) if not sys.stdin.isatty() else {}
    except json.JSONDecodeError:
        return 0
    if not isinstance(raw, dict):
        return 0

    translator = load_translator_or_report(args.harness)
    if translator is None:
        return 0
    try:
        envelope = translator.translate(raw)
    except ValueError:
        return 0
    if envelope.subagent_session_id is None:
        return 0

    strategy = translator.pre_call_strategy()
    if strategy != "updated_input":
        return 0
    # The session-identity tools take the calling thread's own id as
    # ``session_id`` (the serve-cursor key); the attribution tools take it as
    # ``subagent_session_id`` (the active-brief key). The matcher covers both
    # families; the tool name picks the parameter.
    param = (
        "session_id"
        if "workflow_get_status" in envelope.tool_name
        else "subagent_session_id"
    )
    payload = translator.pre_call_payload(
        envelope.tool_input, envelope.subagent_session_id, param=param
    )
    json.dump(payload, sys.stdout)
    sys.stdout.write("\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

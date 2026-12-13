"""Fresh-project session-start read reminder (UserPromptSubmit, band 3).

On a **fresh** project only, inject a one-line reminder to read the role/skill
files before acting. It is an observer/minor-enforcer, not a hard gate (a
PreToolUse block would over-enforce and false-positive on the wizard flow). The
reminder covers agents that otherwise take a first action before reading their
persona and skill files.

"Fresh" = the wizard's Step 2 has not committed (``research_question`` falsy in
config), OR the project has produced no work yet (no graph node AND no brief ever
written). The work signal is monotonic — a node or brief row persists through a
target-revision bump and exists for graph-only work with no formal targets — so it never
re-reads as fresh once real work has happened (unlike current target state, which
a bump would reset). The install repo (authoring mode) is never fresh.

Pure hook: it resolves the project root from the harness ``cwd``, reads config and
the node/brief counts directly (the ``log_write`` pattern), and injects via the
harness's context mechanism. Inert outside an OpenPhysics project. Must not block
the turn — exit 0 always.

Usage:

    python -P -m openphysics.hooks.session_read_reminder --harness claude_code
"""

from __future__ import annotations

import argparse
import json
import sys

_REMINDER = (
    "This looks like a fresh OpenPhysics project. Before acting, read your role "
    "and skill files (your persona, the dispatch/assistant skills) so you orient "
    "before your first action."
)


def is_fresh_project(paths: object) -> bool:
    """Whether the project is fresh — has not yet done any work.

    Fresh := the bootstrap wizard has not been finished (``wizard_active``, which
    Finish Setup flips false), OR the project has produced no work yet (no graph
    node AND no brief ever written). The work signal is monotonic — a node or brief
    row persists through a target-revision bump and exists for
    graph-only work with no formal targets — so, unlike current target state, it
    never re-reads as fresh once real work has happened.

    The wizard signal is ``wizard_active`` rather than ``research_question``-presence
    because Step-2 fields are written live during bootstrap: a value-derived signal
    would report the wizard finished the moment its first field landed.

    The authoring-mode install repo (the OpenPhysics source itself) is never fresh:
    it has no research project, and is short-circuited before any config read.

    Any read failure returns ``False`` — a reminder is a nicety; never fire on an
    uncertain project or block the turn.
    """
    try:
        if getattr(paths, "authoring_mode", False):
            return False
        config = paths.load_config()
    except Exception:
        return False
    if config.get("wizard_active", True):
        return True  # bootstrap not finished
    try:
        from ..logging import ProjectLogger
        from ..store import OpenPhysicsStore

        store = OpenPhysicsStore(paths, logger=ProjectLogger(paths, process="hook"))
        if store.count_nodes() > 0:
            return False
        if store.count_communications(kind="brief") > 0:
            return False
    except Exception:
        return False
    return True  # wizard done, but no node and no brief yet — no work has happened


def _emit_reminder() -> None:
    """Print the context-injection payload, in the `UserPromptSubmit`
    `hookSpecificOutput` shape every harness reads: Claude Code and Codex
    inject it directly, and the OpenCode shim reads `additionalContext` out of
    it as the text of the part it pushes onto `chat.message`."""
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "UserPromptSubmit",
                    "additionalContext": _REMINDER,
                }
            }
        )
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="OpenPhysics fresh-project session-start read reminder."
    )
    parser.add_argument("--harness", required=True)
    parser.parse_args(argv)
    try:
        raw = json.load(sys.stdin) if not sys.stdin.isatty() else {}
    except json.JSONDecodeError:
        return 0
    if not isinstance(raw, dict):
        return 0

    from ..project import ProjectPaths, find_project_root

    try:
        paths = ProjectPaths(find_project_root(raw.get("cwd")))
    except Exception:
        return 0
    if not paths.exists():
        return 0  # inert outside an OpenPhysics project

    if is_fresh_project(paths):
        _emit_reminder()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Re-export shim for Claude Code adapter symbols.

The Claude Code render contract — agent/skill files, the per-harness adapter-dir
target, and ``.claude/settings.json`` hook registration — lives entirely on the
provider adapter (``providers.claude_code.adapter.ClaudeCodeAdapter`` /
``providers.claude_code.hooks_settings``), which is the path both the daemon's
live compose and the ``openphysics adapters`` regen CLI now call. This module
keeps the historical ``openphysics.adapters.claude_code`` import surface alive
for the hook-registration tests and the cross-provider smoke test; it adds no
render behavior of its own.
"""

from __future__ import annotations

from openphysics.providers.claude_code.hooks_settings import (  # noqa: F401
    _PRE_TOOL_USE_MATCHER,
    _hook_command,
    _merged_hook_entries,
    pre_call_hook_registered as _pre_call_hook_registered,
    write_claude_hooks_settings as _write_claude_hooks_settings,
)


HARNESS_NAME = "claude_code"

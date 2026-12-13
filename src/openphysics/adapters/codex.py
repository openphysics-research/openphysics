"""Re-export shim for Codex adapter symbols.

The Codex render contract — agent/skill files, the per-harness adapter-dir
target, and ``~/.codex/config.toml`` hook registration — lives entirely on the
provider adapter (``providers.codex.CodexAdapter`` /
``providers.codex_hooks_settings``), which is the path both the daemon's live
compose and the ``openphysics adapters`` regen CLI now call. This module keeps
the historical ``openphysics.adapters.codex`` import surface alive for the
hook-registration tests and the cross-provider smoke test; it adds no render
behavior of its own.
"""

from __future__ import annotations

from openphysics.providers.codex_hooks_settings import (  # noqa: F401
    _MAIN_IDENTITY_MATCHER,
    _POST_TOOL_USE_MATCHER,
    _PRE_TOOL_USE_MATCHER,
    _STOP_MATCHER,
    _SUBAGENT_STOP_MATCHER,
    _USER_PROMPT_SUBMIT_MATCHER,
    _hook_command,
    advisory_hooks_registered as _advisory_hooks_registered,
    pre_call_hook_registered as _pre_call_hook_registered,
    write_codex_hooks_settings as _write_codex_hooks_settings,
)


HARNESS_NAME = "codex"

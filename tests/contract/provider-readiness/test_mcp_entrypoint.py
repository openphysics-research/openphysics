"""Contract: every provider adapter spawns the real MCP server module.

The single ``mcp__openphysics__*`` server lives at
``src/openphysics/mcp/server.py`` (``architecture.md`` §"Single MCP-server
topology"). Provider adapters render the harness-side spawn command for
that server. If a provider writes ``python -m <dotted.path>`` for a
module that no longer resolves, a freshly configured harness will fail
to start the server — a silent regression that surfaces only on a real
launch.

This contract asserts that whatever module path each provider's
``_mcp_server_command`` ends up writing is an importable Python module.
"""

from __future__ import annotations

import importlib
from pathlib import Path

from openphysics.providers.claude_code import ClaudeCodeAdapter
from openphysics.providers.codex import CodexAdapter


def _extract_module_path(args: list[str]) -> str:
    """Pull the ``-m <module>`` target from a spawn-command arg list."""
    for index, token in enumerate(args):
        if token == "-m" and index + 1 < len(args):
            return args[index + 1]
    raise AssertionError(
        f"provider spawn args do not include a '-m <module>' pair: {args!r}"
    )


def test_claude_code_mcp_command_targets_importable_module(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    _, args = adapter._mcp_server_command(tmp_path.resolve())
    module_path = _extract_module_path(args)
    importlib.import_module(module_path)


def test_codex_mcp_command_targets_importable_module(tmp_path: Path) -> None:
    adapter = CodexAdapter(codex_home=tmp_path / ".codex")
    _, args = adapter._mcp_server_command(tmp_path.resolve())
    module_path = _extract_module_path(args)
    importlib.import_module(module_path)

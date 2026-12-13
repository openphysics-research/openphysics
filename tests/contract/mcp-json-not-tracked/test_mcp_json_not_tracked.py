""".mcp.json is generated per-project provider wiring, never committed."""

from __future__ import annotations

import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_mcp_json_not_in_tracked_tree() -> None:
    result = subprocess.run(
        ["git", "ls-files", "*.mcp.json", ".mcp.json", "**/.mcp.json"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        check=True,
    )
    tracked = [line for line in result.stdout.splitlines() if line.strip()]
    assert not tracked, f".mcp.json must not be committed (S13); tracked: {tracked}"

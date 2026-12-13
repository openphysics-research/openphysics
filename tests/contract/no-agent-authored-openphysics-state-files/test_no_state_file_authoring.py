"""Role files must not instruct agents to write OpenPhysics state files."""

from __future__ import annotations

from pathlib import Path
import re

import pytest


SKILL_ROOT = Path(__file__).resolve().parents[3] / "src" / "openphysics" / "skill-source"
ROLE_DIRS = ("roles",)

# Lines that direct an agent to author/overwrite a state file.
PROHIBITED_PATTERNS = (
    re.compile(r"write\s+to\s+\.openphysics", re.IGNORECASE),
    re.compile(r"edit\s+\.openphysics", re.IGNORECASE),
    re.compile(r"author\s+config\.json", re.IGNORECASE),
    re.compile(r"create\s+\.openphysics/graph\.db", re.IGNORECASE),
    re.compile(r"overwrite\s+\.openphysics/", re.IGNORECASE),
)


def _role_files() -> list[Path]:
    files: list[Path] = []
    for subdir in ROLE_DIRS:
        directory = SKILL_ROOT / subdir
        if directory.exists():
            files.extend(sorted(directory.glob("*.md")))
    return files


@pytest.mark.parametrize("role_file", _role_files(), ids=lambda p: p.name)
def test_role_file_does_not_instruct_state_file_authoring(role_file: Path) -> None:
    text = role_file.read_text(encoding="utf-8")
    offenders: list[tuple[str, str]] = []
    for pattern in PROHIBITED_PATTERNS:
        for match in pattern.finditer(text):
            offenders.append((pattern.pattern, match.group(0)))
    assert not offenders, (
        f"{role_file.name} contains language instructing agents to "
        f"write OpenPhysics state files: {offenders}. Use MCP tools "
        "or daemon endpoints (M11)."
    )

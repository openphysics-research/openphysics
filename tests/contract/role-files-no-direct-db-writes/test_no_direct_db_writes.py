"""Role/main-agent files must not direct agents to bypass MCP/daemon tools."""

from __future__ import annotations

from pathlib import Path
import re

import pytest


SKILL_ROOT = Path(__file__).resolve().parents[3] / "src" / "openphysics" / "skill-source"
ROLE_DIRS = ("roles",)

# Patterns that flag instructions to mutate state outside the tool boundary.
# These implement both conjuncts of testing-strategy.md §
# "contract/role-files-no-direct-db-writes": no role file authorizes direct
# SQLite writes *or* direct openphysics-state-file writes.
FORBIDDEN_PATTERNS = (
    # (1) Direct SQLite / DB-write phrasings.
    re.compile(r"sqlite3?", re.IGNORECASE),
    re.compile(r"\bgraph\.db\b"),
    re.compile(r"directly edit (the )?database", re.IGNORECASE),
    re.compile(r"\binsert\s+into\b", re.IGNORECASE),
    # SQL UPDATE statement: require the `SET <col> =` assignment so prose like
    # "update the doc and set the status" does not false-positive.
    re.compile(r"\bupdate\s+[\w.\"'`\[\]]+\s+set\s+[\w.\"'`\[\]]+\s*=", re.IGNORECASE),
    # (2) Direct openphysics-state-file authoring: write/edit/author/overwrite
    # aimed at a `.openphysics` path or `config.json`.
    re.compile(r"\b(?:write|edit|author|overwrite)\b[^\n.]{0,40}\.openphysics\b", re.IGNORECASE),
    re.compile(r"\b(?:write|edit|author|overwrite)\b[^\n.]{0,40}\bconfig\.json\b", re.IGNORECASE),
)


def _role_files() -> list[Path]:
    files: list[Path] = []
    for subdir in ROLE_DIRS:
        directory = SKILL_ROOT / subdir
        if directory.exists():
            files.extend(sorted(directory.glob("*.md")))
    return files


@pytest.mark.parametrize("role_file", _role_files(), ids=lambda p: p.name)
def test_role_file_does_not_instruct_direct_db_writes(role_file: Path) -> None:
    text = role_file.read_text(encoding="utf-8")
    offenders: list[str] = []
    for pattern in FORBIDDEN_PATTERNS:
        offenders.extend(pattern.findall(text))
    assert not offenders, (
        f"{role_file.name} contains language suggesting direct DB writes: "
        f"{offenders}. State mutation must go through MCP tools or daemon "
        "endpoints (see principle D8 / M11)."
    )

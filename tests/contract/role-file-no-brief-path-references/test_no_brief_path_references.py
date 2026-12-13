"""Role/main-agent files must address briefs by id, not filesystem path."""

from __future__ import annotations

from pathlib import Path
import re

import pytest


SKILL_ROOT = Path(__file__).resolve().parents[3] / "src" / "openphysics" / "skill-source"
ROLE_DIRS = ("roles",)

# Patterns that must NOT appear in a role file body or frontmatter.
FORBIDDEN_PATTERNS = (
    re.compile(r"\.openphysics/briefs/"),
    re.compile(r"\.openphysics/communications/"),
    re.compile(r"briefs/[a-zA-Z0-9._-]+\.md"),
)


def _role_files() -> list[Path]:
    files: list[Path] = []
    for subdir in ROLE_DIRS:
        directory = SKILL_ROOT / subdir
        if directory.exists():
            files.extend(sorted(directory.glob("*.md")))
    assert files, "Expected role/main-agent files under skill-source/"
    return files


@pytest.mark.parametrize("role_file", _role_files(), ids=lambda p: p.name)
def test_role_file_contains_no_brief_filesystem_paths(role_file: Path) -> None:
    text = role_file.read_text(encoding="utf-8")
    offenders: list[str] = []
    for pattern in FORBIDDEN_PATTERNS:
        offenders.extend(pattern.findall(text))
    assert not offenders, (
        f"{role_file.name} references brief by filesystem path: {offenders}. "
        "Briefs are addressed by id via brief.get(); see M10."
    )

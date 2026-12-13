"""Role files stay small: each ``skill-source/roles/*.md`` ≤ 500 lines."""

from __future__ import annotations

from pathlib import Path

import pytest

ROLES_DIR = Path(__file__).resolve().parents[3] / "src" / "openphysics" / "skill-source" / "roles"
MAX_LINES = 500


def _role_files() -> list[Path]:
    return sorted(ROLES_DIR.glob("*.md"))


def test_roles_dir_present_and_nonempty() -> None:
    assert _role_files(), "skill-source/roles missing or empty; S7 contract no longer enforced"


@pytest.mark.parametrize("role_file", _role_files(), ids=lambda p: p.name)
def test_role_file_within_line_budget(role_file: Path) -> None:
    line_count = len(role_file.read_text(encoding="utf-8").splitlines())
    assert line_count <= MAX_LINES, (
        f"{role_file.name} is {line_count} lines (max {MAX_LINES}, S7). "
        "Move reusable content into fragments or the capability skill files."
    )

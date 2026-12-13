"""Role files must reference max_rounds, not a hardcoded ≤4 cap."""

from __future__ import annotations

from pathlib import Path
import re

import pytest


SKILL_ROOT = Path(__file__).resolve().parents[3] / "src" / "openphysics" / "skill-source"
ROLE_DIRS = ("roles", "fragments")

# The contract forbids language like "4 iterations", "max 4",
# "at most four iterations" — agents must defer to the project's
# max_rounds knob.
HARDCODED_PATTERNS = (
    re.compile(r"\b4\s+iterations?\b", re.IGNORECASE),
    re.compile(r"\bfour\s+iterations?\b", re.IGNORECASE),
    re.compile(r"\bmax\s+4\b", re.IGNORECASE),
    re.compile(r"\bmaximum\s+of\s+four\b", re.IGNORECASE),
    re.compile(r"\bup\s+to\s+4\s+(?:iterations?|rounds?|passes?)\b", re.IGNORECASE),
    re.compile(r"\b≤\s*4\s+(?:iterations?|rounds?)\b"),
)


def _scan_files() -> list[Path]:
    files: list[Path] = []
    for subdir in ROLE_DIRS:
        directory = SKILL_ROOT / subdir
        if not directory.exists():
            continue
        files.extend(sorted(directory.rglob("*.md")))
    return files


def test_role_dirs_are_present_and_nonempty() -> None:
    assert _scan_files(), (
        "skill-source/roles or fragments missing or renamed; "
        "S8 contract no longer enforced"
    )


@pytest.mark.parametrize("source_file", _scan_files(), ids=lambda p: p.name)
def test_source_file_has_no_hardcoded_iteration_cap(source_file: Path) -> None:
    text = source_file.read_text(encoding="utf-8")
    offenders: list[str] = []
    for pattern in HARDCODED_PATTERNS:
        offenders.extend(pattern.findall(text))
    assert not offenders, (
        f"{source_file.name} hard-codes an iteration cap: {offenders}. "
        "Iteration limits are governed by the `max_rounds` knob (S8)."
    )

"""Role files render through fragment composition.

A role file is a manifest of fragment references plus a small amount of
role-specific prose. The body must be short (≤80 lines) and the
frontmatter must reference fragments through the typed list fields rather
than carry the imperative prose inline.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml


SKILL_ROOT = Path(__file__).resolve().parents[3] / "src" / "openphysics" / "skill-source"
ROLE_DIRS = ("roles",)
BODY_LINE_LIMIT = 80


def _role_files() -> list[Path]:
    files: list[Path] = []
    for subdir in ROLE_DIRS:
        directory = SKILL_ROOT / subdir
        if directory.exists():
            files.extend(sorted(directory.glob("*.md")))
    return files


def _split_frontmatter(text: str) -> tuple[dict, str]:
    lines = text.splitlines(keepends=True)
    assert lines and lines[0].strip() == "---"
    closing = None
    for idx, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            closing = idx
            break
    assert closing is not None
    meta = yaml.safe_load("".join(lines[1:closing])) or {}
    body = "".join(lines[closing + 1 :])
    return meta, body


@pytest.mark.parametrize("role_file", _role_files(), ids=lambda p: p.name)
def test_role_body_is_short_and_fragment_lists_present(role_file: Path) -> None:
    meta, body = _split_frontmatter(role_file.read_text(encoding="utf-8"))

    # Body should be brief; the heavy lifting happens through fragment
    # composition rather than monolithic prose.
    body_lines = [ln for ln in body.splitlines() if ln.strip()]
    assert len(body_lines) <= BODY_LINE_LIMIT, (
        f"{role_file.name} body has {len(body_lines)} non-blank lines, "
        f"exceeding {BODY_LINE_LIMIT}. Shred into fragments rather than "
        "lifting monolithic prose."
    )

    # Every role must declare at least one fragment reference; otherwise
    # the role hasn't actually used the fragment system.
    fragment_fields = (
        "startup_contract",
        "behavior_rules",
        "durable_outputs",
        "failure_modes",
    )
    has_fragments = any(
        isinstance(meta.get(field), list) and meta[field]
        for field in fragment_fields
    )
    assert has_fragments, (
        f"{role_file.name} frontmatter declares no fragment references in "
        f"{fragment_fields}. Roles compose from fragments per D4."
    )


@pytest.mark.parametrize("role_file", _role_files(), ids=lambda p: p.name)
def test_role_file_under_500_lines(role_file: Path) -> None:
    """Every role file ≤ 500 lines."""
    text = role_file.read_text(encoding="utf-8")
    line_count = text.count("\n") + (0 if text.endswith("\n") else 1)
    assert line_count <= 500, (
        f"{role_file.name} has {line_count} lines, exceeding the 500-line "
        "limit; split it into composed predicate blocks."
    )

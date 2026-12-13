"""README carries no stale rebuild-in-progress language."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SHIPPED_DOCS = ("README.md", "QUICK-START.md")

STALE_PATTERNS = (
    re.compile(r"rebuild\s+(?:is\s+)?in\s+progress", re.IGNORECASE),
    re.compile(r"being\s+rebuilt", re.IGNORECASE),
    re.compile(r"under\s+reconstruction", re.IGNORECASE),
)


@pytest.mark.parametrize("doc", SHIPPED_DOCS)
def test_shipped_doc_has_no_rebuild_language(doc: str) -> None:
    path = REPO_ROOT / doc
    assert path.is_file(), f"shipped doc missing: {doc}"
    text = path.read_text(encoding="utf-8")
    hits = [pattern.pattern for pattern in STALE_PATTERNS if pattern.search(text)]
    assert not hits, f"{doc} contains stale rebuild-in-progress language: {hits}"

"""The shipped user guide has no unreachable page and no placeholder left.

The front page is the guide's only entrance: it is what the extension's
**Open the User Guide** command opens, and a page nothing links to from there
is a page the reader never arrives at. A `(later stage)` comment is a note the
writers left for themselves; it must not reach a reader.

Both rules read only the published tree, so a public clone runs them.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
DOCS = REPO_ROOT / "docs"
FRONT_PAGE = DOCS / "README.md"

#: Inline links and images, `[text](target)`, and reference definitions,
#: `[label]: target`. The target stops at whitespace, so `(path "title")`
#: yields the path alone.
#: The same three patterns as the private `tools/check-public-links.py`,
#: copied because a public clone has no `tools/` to import; change both.
INLINE_LINK = re.compile(r"!?\[[^\]]*\]\(\s*<?([^)\s>]+)>?")
REFERENCE_LINK = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*<?([^\s>]+)>?", re.MULTILINE)
SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")

PLACEHOLDER = re.compile(r"<!--.*?later stage.*?-->", re.IGNORECASE | re.DOTALL)


def _guide_pages() -> list[Path]:
    return sorted(page for page in DOCS.rglob("*.md") if page != FRONT_PAGE)


def _front_page_targets() -> set[Path]:
    text = FRONT_PAGE.read_text(encoding="utf-8")
    targets: set[Path] = set()
    for pattern in (INLINE_LINK, REFERENCE_LINK):
        for match in pattern.finditer(text):
            target = match.group(1)
            if SCHEME.match(target) or target.startswith("#"):
                continue
            path = target.split("#", 1)[0].split("?", 1)[0]
            if path:
                targets.add((DOCS / path).resolve())
    return targets


def test_front_page_exists() -> None:
    assert FRONT_PAGE.is_file(), "the guide has no front page"


def test_every_page_is_linked_from_the_front_page() -> None:
    targets = _front_page_targets()
    orphans = [
        str(page.relative_to(REPO_ROOT))
        for page in _guide_pages()
        if page.resolve() not in targets
    ]
    assert not orphans, f"pages the front page does not link: {orphans}"


@pytest.mark.parametrize(
    "document",
    [document.relative_to(REPO_ROOT) for document in _guide_pages()]
    + [Path("docs/README.md"), Path("QUICK-START.md")],
    ids=str,
)
def test_no_later_stage_placeholder(document: Path) -> None:
    text = (REPO_ROOT / document).read_text(encoding="utf-8")
    hits = PLACEHOLDER.findall(text)
    assert not hits, f"{document} still carries a placeholder: {hits}"

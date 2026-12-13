"""Shipped skill-source content must not reference maintainer-only docs or ids.

The maintainer's private doc tree is not shipped; `skill-source/`
content (canon, fragments, roles, capabilities) composes into the bundles
injected into agents at runtime. A shipped instruction that cites a path
into that private tree, an internal principle/decision/requirement id (`D8`,
`R28`, ...), a `§`-number, or a merge-prep tracker tag (`ANTI-RUBBER-XREF-1`)
points the agent at a doc tree it never has — a correctness/leakage defect, not
a style nit (principles §4.5).

Keep the rule self-contained in agent-facing prose; drop the maintainer id.

KNOWN LIMITATION — the principle-id pattern (`\\b[DBMR][0-9]{1,2}\\b`) is a
plain token match and CANNOT tell a leaked id from a legitimate physics token of
the same shape. `D4` is decision-id D4 *and* the dihedral/symmetry group D4;
`M2` is requirement M2 *and* an M2-brane; `B0`, `R2`, `D3` collide likewise. The
contracts genuinely use these id forms, so the pattern is deliberately
left broad and WILL false-positive if a canon/role/skill/capability file ever
mentions such a token in legitimate prose. If this test fails on a token that is
real physics (not a maintainer id), that is this limitation — reword the id
pattern below (e.g. anchor it to citation/label contexts like `(D8)` / `D8 —`)
rather than the legitimate content. The id pattern is also necessary-not-
sufficient: it misses the `T`/`S`/`G` id families and any lowercase tracker tag
(lowercasing the tracker pattern would collide with ordinary hyphenated-numbered
prose like `post-Phase-1`). The other three patterns are zero-collision.
"""

from __future__ import annotations

from pathlib import Path
import re

import pytest


SKILL_ROOT = Path(__file__).resolve().parents[3] / "src" / "openphysics" / "skill-source"
# Shipped subtrees that reach an agent at runtime.
SHIPPED_DIRS = ("canon", "fragments", "roles", "capabilities")

# Each pattern flags a maintainer-only reference that must not ship.
FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # The maintainer doc tree itself — hyphenated or spaced ("design" + sep + "docs").
    ("maintainer doc tree path", re.compile(r"design[- ]docs", re.IGNORECASE)),
    # Section-number cross-references: a literal "§", or "section 2.4" prose.
    ("section-number reference", re.compile(r"§|\bsection\s+[0-9]+\.[0-9]+", re.IGNORECASE)),
    # Internal principle / decision / requirement / behavior ids used as bare
    # labels: a letter from the D/B/M/R id families followed by 1-2 digits, as a
    # standalone token (e.g. "D8", "R28", "B6", "M10"). See the module docstring's
    # KNOWN LIMITATION — this collides with same-shape physics tokens and omits the
    # T/S/G families; left broad deliberately.
    ("internal principle/requirement id", re.compile(r"\b[DBMR][0-9]{1,2}\b")),
    # Merge-prep tracker tags: ALLCAPS hyphenated tokens ending in -<digit>
    # (e.g. "ANTI-RUBBER-XREF-1", "SMART-STAT-SPLIT-1"). Kept ALLCAPS — a
    # case-insensitive variant collides with ordinary prose ("post-Phase-1").
    ("merge-prep tracker tag", re.compile(r"\b[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+-[0-9]+\b")),
)


def _shipped_files() -> list[Path]:
    files: list[Path] = []
    for subdir in SHIPPED_DIRS:
        directory = SKILL_ROOT / subdir
        if directory.exists():
            files.extend(sorted(directory.rglob("*.md")))
    assert files, "Expected shipped content under skill-source/{canon,fragments,roles,capabilities}/"
    return files


@pytest.mark.parametrize("shipped_file", _shipped_files(), ids=lambda p: str(p.relative_to(SKILL_ROOT)))
def test_shipped_file_has_no_maintainer_id_leaks(shipped_file: Path) -> None:
    text = shipped_file.read_text(encoding="utf-8")
    offenders: list[str] = []
    for label, pattern in FORBIDDEN_PATTERNS:
        for match in pattern.findall(text):
            offenders.append(f"{label}: {match!r}")
    assert not offenders, (
        f"{shipped_file.relative_to(SKILL_ROOT)} leaks maintainer-only references "
        f"into shipped agent content: {offenders}. The maintainer doc tree is not "
        "shipped (principles §4.5); state the rule self-contained and drop the id."
    )

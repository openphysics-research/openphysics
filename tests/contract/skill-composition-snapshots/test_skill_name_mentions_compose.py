"""A skill name written into authored prose must name a skill that composes.

`skill-source/` prose points the agent — and through it, the user — at sibling
skills by bare name (`openphysics-derivation-walkthrough`, `openphysics-help`).
Nothing resolves those names at build time, so a mistyped one ships as an
instruction to invoke a skill that does not exist, and the agent relays the dead
name onward. `skill-source/guides/new_user.md` briefly carried
`openphyics-strategic-planning` — the *prefix* itself misspelled, which a scan
keyed on the literal `openphysics-` prefix never sees.

The scan therefore matches a broad `open<word>-<token>` family and requires each
hit to be exactly a composed standalone skill name; `test_scan_pattern_classifies`
pins that behaviour on the misspelling that motivated it. The valid set is
derived at test time from the loaded source library (guide ids, capability ids
and the main roles, whose bundles render as the persona skills, run through the
naming helper), so renaming a guide fails this test until the prose follows.
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import NamedTuple

import pytest

from openphysics.providers.claude_code.adapter import _capability_skill_name
from openphysics.skills.library import load_builtin_source_library


SKILL_ROOT = Path(__file__).resolve().parents[3] / "src" / "openphysics" / "skill-source"

# A skill-name-shaped token: `open<letters>-<lowercase-token>`. Broader than the
# literal `openphysics-` prefix so a misspelling of the prefix itself
# (`openphyics-...`) is matched and then rejected rather than skipped. The
# `[a-z]+` after `open` keeps ordinary hyphenated words (`open-source`) out, and
# the match is case-sensitive because composed names are lowercased — a
# case-insensitive variant collides with prose like `OpenPhysics-managed`.
SKILL_NAME_MENTION = re.compile(r"\bopen[a-z]+-[a-z0-9](?:[a-z0-9-]*[a-z0-9])?")


class Mention(NamedTuple):
    """One skill-name-shaped token found in authored prose."""

    path: Path
    line: int
    name: str

    @property
    def where(self) -> str:
        return f"{self.path.relative_to(SKILL_ROOT)}:{self.line}"


def _authored_files() -> list[Path]:
    files = sorted(SKILL_ROOT.rglob("*.md"))
    assert files, f"Expected authored prose under {SKILL_ROOT}"
    return files


def _mentions() -> list[Mention]:
    found: list[Mention] = []
    for path in _authored_files():
        lines = path.read_text(encoding="utf-8").splitlines()
        for lineno, line in enumerate(lines, start=1):
            found.extend(
                Mention(path, lineno, name) for name in SKILL_NAME_MENTION.findall(line)
            )
    return found


def _composed_skill_names() -> set[str]:
    """Every skill name that composes: one per guide id, capability id and main
    role — a main-slot staff bundle renders as the persona skill named for its
    role."""
    library = load_builtin_source_library()
    standalone_ids = [guide.guide_id for guide in library.list_guide_metadata()]
    standalone_ids += [cap.capability_id for cap in library.list_capability_metadata()]
    standalone_ids += [
        role.role_id for role in library.list_role_metadata() if role.must_be_main
    ]
    names = {_capability_skill_name(standalone_id) for standalone_id in standalone_ids}
    assert names, f"Source library at {SKILL_ROOT} exposed no guides or capabilities."
    return names


def test_scan_finds_authored_mentions() -> None:
    """Non-vacuity guard: authored prose does name sibling skills, so a pattern
    that matched nothing would sail through the per-mention cases below."""
    assert _mentions(), (
        f"{SKILL_NAME_MENTION.pattern!r} matched no skill name anywhere under "
        f"{SKILL_ROOT}. Authored prose names sibling skills, so a silent zero "
        "means the pattern broke, not that the prose is clean."
    )


@pytest.mark.parametrize(
    "mention", _mentions(), ids=lambda m: f"{m.where}:{m.name}"
)
def test_mentioned_skill_name_composes(mention: Mention) -> None:
    composed = _composed_skill_names()
    assert mention.name in composed, (
        f"{mention.where} names `{mention.name}`, which is not a skill that "
        f"composes. Composed standalone skills: {sorted(composed)}. Fix the "
        "spelling, or point the prose at a guide/capability that exists — an "
        "agent reading this line has no way to resolve the name."
    )


# (text, the scan matches it, the match is a composed skill name)
_PATTERN_CASES: tuple[tuple[str, bool, bool], ...] = (
    # The motivating bug: the prefix itself misspelled. The scan must both see
    # it and reject it — a pattern anchored on the literal `openphysics-` prefix
    # would not match it at all and would pass silently.
    ("openphyics-strategic-planning", True, False),
    # A misspelling after the prefix.
    ("openphysics-stratgic-planning", True, False),
    # The real name.
    ("openphysics-strategic-planning", True, True),
    # Ordinary hyphenated prose the scan leaves alone.
    ("open-source", False, False),
    ("open-ended", False, False),
    # Prose capitalisation of the product name, not a skill reference.
    ("OpenPhysics-managed", False, False),
)


@pytest.mark.parametrize(
    ("text", "matches", "composes"),
    _PATTERN_CASES,
    ids=[case[0] for case in _PATTERN_CASES],
)
def test_scan_pattern_classifies(text: str, matches: bool, composes: bool) -> None:
    """The scan flags a misspelled prefix and spares ordinary hyphenated prose."""
    found = SKILL_NAME_MENTION.findall(f"Mention the `{text}` skill.")
    assert bool(found) is matches, (
        f"{SKILL_NAME_MENTION.pattern!r} matched {found} in {text!r}; expected "
        f"{'a match' if matches else 'no match'}."
    )
    if matches:
        assert found == [text], f"Expected the whole token {text!r}, matched {found}."
        assert (text in _composed_skill_names()) is composes, (
            f"{text!r} should {'' if composes else 'not '}be a composed skill name."
        )

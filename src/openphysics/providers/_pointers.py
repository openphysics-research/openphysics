"""The pointer-target marker and the reader-set subtraction, once for every adapter.

Two rules were written once per harness adapter, differing only in the text they
render and the directory the harness discovers a skill in. What differs is
passed in; what does not lives here, so no adapter can quietly disagree with the
others about which comments are pointers, which ids one may name, or which of
our skills an agent is not a reader of.

:mod:`openphysics.providers._frontmatter` is the precedent for where a lifted
adapter helper goes.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from openphysics.common import standalone_skill_stem

#: ``<!-- pointer-target:<id> -->`` — the marker an authored fragment leaves
#: where a harness-specific reference to a standalone skill belongs.
POINTER_RE = re.compile(r"<!--\s*pointer-target:([a-z][a-z0-9_]*)\s*-->")


def substitute_pointers(body: str, render: Callable[[str], str]) -> str:
    """Replace every pointer marker in ``body`` with ``render(<id>)``."""
    return POINTER_RE.sub(lambda match: render(match.group(1)), body)


def pointer_skill_paths(
    bundle_set: Iterable[Any], skill_path: Callable[[str], Path]
) -> dict[str, Path]:
    """``<skill stem> -> rendered SKILL.md path`` for every id a pointer may name.

    Three bundle kinds render a standalone skill and therefore answer a pointer:
    a capability standalone, a guide standalone, and a main-slot staff bundle,
    which renders one persona skill per stem it carries. All three land at the
    harness's skill location, which ``skill_path`` names from a stem, so one
    index resolves every id — rather than each adapter resolving whichever kinds
    its own destination map happened to carry, which is how a pointer at a main
    role came to render nothing on Codex and a reference on Claude Code.

    Look an id up with :func:`pointer_skill_path`.
    """
    paths: dict[str, Path] = {}
    for bundle in bundle_set:
        kind = getattr(bundle, "bundle_kind", None)
        standalone_id: str | None = None
        if kind == "capability_standalone":
            standalone_id = getattr(bundle, "capability_id", None)
        elif kind == "guide_standalone":
            standalone_id = getattr(bundle, "guide_id", None)
        if standalone_id:
            stem = standalone_skill_stem(standalone_id)
            paths.setdefault(stem, skill_path(stem))
        for stem, _description in getattr(bundle, "main_skill_stems", ()) or ():
            paths.setdefault(stem, skill_path(stem))
    return paths


def pointer_skill_path(
    paths: Mapping[str, Path], pointer_id: str
) -> Path | None:
    """The rendered path the pointer id names, or ``None`` when nothing renders it."""
    return paths.get(standalone_skill_stem(pointer_id))


def pointer_reference(
    paths: Mapping[str, Path], pointer_id: str, markers: tuple[str, ...]
) -> str:
    """The sentence that replaces one pointer marker, or empty for an id nothing
    renders.

    The reference is the skill's own discovery path, cut back to the first of
    ``markers`` it contains so the agent reads a project-relative address rather
    than an absolute one. ``markers`` is the only harness-specific part: the
    harness's own skill root, then the staging root for anything that lands
    outside it. The cut is at the marker's last occurrence: the path ends
    ``<marker>…/<stem>/SKILL.md`` and a stem never holds a marker, so a project
    under a directory whose own path holds the marker still gets its
    project-relative address.
    """
    target = pointer_skill_path(paths, pointer_id)
    if target is None:
        return ""
    rel = target.as_posix()
    for marker in markers:
        if marker in rel:
            rel = rel[rel.rindex(marker) :]
            break
    return f"(See `{rel}` for full reference.)"


def skill_reader_sets(bundle_set: Iterable[Any]) -> list[tuple[str, tuple[str, ...]]]:
    """``(stem, readers)`` for every skill the reader-set subtraction covers.

    Every guide standalone, plus the persona skills the main-slot staff bundles
    render as — those carry the main roles as their reader set, so they are
    subtracted for every subagent the same way a guide is.
    """
    reader_sets: list[tuple[str, tuple[str, ...]]] = []
    for bundle in bundle_set:
        readers = tuple(getattr(bundle, "readers", ()) or ())
        if getattr(bundle, "bundle_kind", None) == "guide_standalone":
            guide_id = getattr(bundle, "guide_id", None)
            if guide_id:
                reader_sets.append((standalone_skill_stem(guide_id), readers))
        for stem, _description in getattr(bundle, "main_skill_stems", ()) or ():
            reader_sets.append((stem, readers))
    return reader_sets


def non_reader_guide_stems(
    bundle_set: Iterable[Any], member_roles: Iterable[str]
) -> list[str]:
    """Our skills this member's roles do not read, sorted and deduped.

    Only a skill that declares readers subtracts, and only our own stems are
    ever named, so the rows a harness writes from this can hide one of our
    guides or persona skills and can never reach a user-authored skill or
    enable anything.
    """
    roles = set(member_roles)
    return sorted(
        {
            stem
            for stem, readers in skill_reader_sets(bundle_set)
            if readers and not roles.intersection(readers)
        }
    )

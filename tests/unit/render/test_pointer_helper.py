"""The shared pointer helper, and the three adapters that render through it.

``<!-- pointer-target:<id> -->`` is the marker the compositor leaves where a
harness-specific reference to a standalone skill belongs. The regex, the
destination index and the reference sentence live once in
``providers/_pointers.py``; a harness supplies only the directory roots its
reference is cut back to.
"""

from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace

import pytest

from openphysics.adapters import regenerate
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers._pointers import (
    POINTER_RE,
    pointer_reference,
    pointer_skill_path,
    pointer_skill_paths,
    substitute_pointers,
)

_MARKERS = {
    "claude_code": (".claude/", ".openphysics/"),
    "codex": (".codex/", ".openphysics/"),
    "opencode": (".opencode/", ".openphysics/"),
}

_SKILL_DIRS = {
    "claude_code": ".claude/skills",
    "codex": ".codex/skills",
    "opencode": ".opencode/skill",
}


def _bundles() -> list[SimpleNamespace]:
    """One of each bundle kind that renders a standalone skill."""
    return [
        SimpleNamespace(
            bundle_kind="capability_standalone",
            capability_id="mathematica",
            main_skill_stems=(),
        ),
        SimpleNamespace(
            bundle_kind="guide_standalone", guide_id="relay", main_skill_stems=()
        ),
        SimpleNamespace(
            bundle_kind="staff",
            member_slot="main",
            main_skill_stems=(
                ("openphysics-orchestrator", "d"),
                ("openphysics", "d"),
            ),
        ),
        SimpleNamespace(
            bundle_kind="staff", member_slot="subagent", main_skill_stems=()
        ),
    ]


def _paths(harness: str) -> dict[str, Path]:
    root = Path("/w") / _SKILL_DIRS[harness]
    return pointer_skill_paths(_bundles(), lambda stem: root / stem / "SKILL.md")


def test_the_index_covers_every_kind_that_renders_a_skill() -> None:
    assert set(_paths("codex")) == {
        "openphysics-mathematica",
        "openphysics-relay",
        "openphysics-orchestrator",
        "openphysics",
    }


@pytest.mark.parametrize("harness", sorted(_MARKERS))
def test_a_capability_pointer_renders_the_harnesss_own_discovery_path(
    harness: str,
) -> None:
    assert pointer_reference(
        _paths(harness), "mathematica", _MARKERS[harness]
    ) == (
        f"(See `{_SKILL_DIRS[harness]}/openphysics-mathematica/SKILL.md` "
        "for full reference.)"
    )


@pytest.mark.parametrize("harness", sorted(_MARKERS))
def test_a_pointer_at_a_main_role_resolves_on_every_harness(harness: str) -> None:
    """The asymmetry the shared index closes: a main-slot bundle renders its
    persona skills at the same skill location a capability does, so a pointer
    naming a main role has an address on every harness rather than only on the
    one whose destination map happened to be built from the id."""
    assert pointer_reference(
        _paths(harness), "orchestrator", _MARKERS[harness]
    ) == (
        f"(See `{_SKILL_DIRS[harness]}/openphysics-orchestrator/SKILL.md` "
        "for full reference.)"
    )


def test_an_id_nothing_renders_yields_no_reference() -> None:
    paths = _paths("codex")
    assert pointer_skill_path(paths, "no_such_thing") is None
    assert pointer_reference(paths, "no_such_thing", _MARKERS["codex"]) == ""


def test_every_marker_in_a_body_is_replaced() -> None:
    body = "a <!-- pointer-target:one --> b <!--pointer-target:two--> c"
    assert substitute_pointers(body, lambda pid: f"[{pid}]") == "a [one] b [two] c"
    assert POINTER_RE.findall(body) == ["one", "two"]


@pytest.mark.parametrize("harness", sorted(_MARKERS))
def test_the_adapters_render_through_it(tmp_path: Path, harness: str) -> None:
    """End to end: the Calculator's composed body carries a Mathematica pointer,
    and each harness's agent definition resolves it to that harness's path."""
    config = copy.deepcopy(DEFAULT_CONFIG)
    staff = [m for m in config["staff"] if m.get("slot") == "main"] + [
        {
            "uid": "sub-calculator",
            "slot": "subagent",
            "enabled": True,
            "roles": ["calculator"],
            "model": None,
            "effort": None,
        }
    ]
    regenerate(
        tmp_path,
        staff=staff,
        capabilities=config["capabilities"],
        harnesses=(harness,),
    )
    written = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted(tmp_path.rglob("*openphysics-calculator*"))
        if path.is_file()
    )
    assert (
        f"(See `{_SKILL_DIRS[harness]}/openphysics-mathematica/SKILL.md` "
        "for full reference.)" in written
    )


@pytest.mark.parametrize("harness", sorted(_MARKERS))
def test_a_project_under_a_path_that_holds_the_marker_gets_its_own_address(
    harness: str,
) -> None:
    """The skill path ends ``<marker>…/<stem>/SKILL.md`` and a stem holds no
    marker, so the reference is cut at the marker's last occurrence."""
    marker = _MARKERS[harness][0]
    root = Path("/home/u") / marker / "jobs" / "project" / _SKILL_DIRS[harness]
    paths = pointer_skill_paths(_bundles(), lambda stem: root / stem / "SKILL.md")
    assert pointer_reference(paths, "mathematica", _MARKERS[harness]) == (
        f"(See `{_SKILL_DIRS[harness]}/openphysics-mathematica/SKILL.md` "
        "for full reference.)"
    )


@pytest.mark.parametrize("harness", sorted(_MARKERS))
def test_the_adapters_render_a_project_under_a_marker_path_through_it(
    tmp_path: Path, harness: str
) -> None:
    project = tmp_path / _MARKERS[harness][0].rstrip("/") / "jobs" / "project"
    project.mkdir(parents=True)
    config = copy.deepcopy(DEFAULT_CONFIG)
    staff = [m for m in config["staff"] if m.get("slot") == "main"] + [
        {
            "uid": "sub-calculator",
            "slot": "subagent",
            "enabled": True,
            "roles": ["calculator"],
            "model": None,
            "effort": None,
        }
    ]
    regenerate(
        project,
        staff=staff,
        capabilities=config["capabilities"],
        harnesses=(harness,),
    )
    written = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted(project.rglob("*openphysics-calculator*"))
        if path.is_file()
    )
    assert (
        f"(See `{_SKILL_DIRS[harness]}/openphysics-mathematica/SKILL.md` "
        "for full reference.)" in written
    )
    assert f"(See `{_MARKERS[harness][0]}jobs/" not in written

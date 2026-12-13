"""Audience-conditioned capability pointers and the bundle-shape compose key.

Every test builds its own on-disk library — a copy of the builtin skill-source
with synthetic pointer/override/fragment strings — so the assertions are
independent of the live prose and of whether the shipped wiring carries any
overrides.
"""

from __future__ import annotations

import copy
import shutil
from pathlib import Path

from openphysics.project import DEFAULT_CONFIG
from openphysics.skills import ComposeState, load_source_library
from openphysics.skills.compositor import compose_instruction_bundles
from openphysics.skills.fragments import load_fragments
from openphysics.skills.roots import skill_source_root


def _entry(uid: str, slot: str, roles: list[str]) -> dict:
    return {
        "uid": uid,
        "slot": slot,
        "enabled": True,
        "roles": roles,
        "model": None,
        "effort": None,
    }


def _capabilities() -> dict:
    return copy.deepcopy(DEFAULT_CONFIG)["capabilities"]


def _bundle_by_id(result, bundle_id: str):
    return {bundle.bundle_id: bundle for bundle in result.bundles}[bundle_id]


def _errors(result) -> list[str]:
    return [d.code for d in result.diagnostics if d.severity == "error"]


def _library_copy(tmp_path: Path) -> Path:
    dst = tmp_path / "skill-source"
    shutil.copytree(skill_source_root(), dst)
    return dst


def _replace_pointer_block(cap_md: Path, replacement: str) -> None:
    """Swap the pointer line and any shipped pointer_overrides block for
    ``replacement``, independent of the live prose."""
    text = cap_md.read_text(encoding="utf-8")
    assert "\npointer: " in text
    start = text.index("\npointer: ")
    tail = text.index("\nprovides_tools:")
    cap_md.write_text(text[: start + 1] + replacement + text[tail:], encoding="utf-8")


def _attach(role_md: Path, capability_id: str) -> None:
    """Idempotently attach a capability to a role's capability_skills list."""
    text = role_md.read_text(encoding="utf-8")
    if f"  - {capability_id}\n" in text:
        return
    if "capability_skills: []\n" in text:
        text = text.replace(
            "capability_skills: []\n",
            f"capability_skills:\n  - {capability_id}\n",
            1,
        )
    else:
        assert "capability_skills:\n" in text
        text = text.replace(
            "capability_skills:\n",
            f"capability_skills:\n  - {capability_id}\n",
            1,
        )
    role_md.write_text(text, encoding="utf-8")


def test_pointer_override_selects_by_bundle_shape_first_match_wins(
    tmp_path: Path,
) -> None:
    """The assistant-gated override renders in the split assistant and joint
    main bundles; the loop bundle and the split orchestrator (a main with no
    assistant role) keep the base; with two passing entries the first wins."""
    dst = _library_copy(tmp_path)
    _replace_pointer_block(
        dst / "capabilities" / "mathematica.md",
        'pointer: "BASE POINTER for loop roles."\n'
        "pointer_overrides:\n"
        '  - pointer: "ASSISTANT POINTER for sketch checks."\n'
        "    applies_when:\n"
        "      state.bundle_has_assistant: true\n"
        '  - pointer: "SECOND PASSING VARIANT never renders."\n'
        "    applies_when:\n"
        "      state.bundle_has_assistant: true\n",
    )
    _attach(dst / "roles" / "assistant.md", "mathematica")
    _attach(dst / "roles" / "orchestrator.md", "mathematica")

    library = load_source_library(dst)
    state = ComposeState(state={"state.mathematica_active": True})

    split = compose_instruction_bundles(
        library,
        [
            _entry("mo", "main", ["orchestrator"]),
            _entry("ma", "main", ["assistant"]),
            _entry("sub", "subagent", ["calculator", "curator"]),
        ],
        _capabilities(),
        compose_state=state,
    )
    assert split.ok is True, _errors(split)
    assistant = _bundle_by_id(split, "staff.assistant").body
    orchestrator = _bundle_by_id(split, "staff.orchestrator").body
    loop = _bundle_by_id(split, "staff.calculator--curator").body
    assert "ASSISTANT POINTER for sketch checks." in assistant
    assert "SECOND PASSING VARIANT" not in assistant
    assert "BASE POINTER for loop roles." not in assistant
    # Role-based, not slot-based: a main bundle without the assistant role
    # keeps the base wording.
    assert "BASE POINTER for loop roles." in orchestrator
    assert "ASSISTANT POINTER" not in orchestrator
    assert "BASE POINTER for loop roles." in loop

    joint = compose_instruction_bundles(
        library,
        [
            _entry("main", "main", ["orchestrator", "assistant"]),
            _entry("sub", "subagent", ["calculator", "curator"]),
        ],
        _capabilities(),
        compose_state=ComposeState(
            state={"state.mathematica_active": True, "state.merged_main": True}
        ),
    )
    assert joint.ok is True, _errors(joint)
    merged = _bundle_by_id(joint, "staff.orchestrator--assistant").body
    assert "ASSISTANT POINTER for sketch checks." in merged


def test_composed_child_pointer_overrides_select_like_a_parents(
    tmp_path: Path,
) -> None:
    """A composed child's pointer_overrides evaluate with the same member
    state as its parent's — an audience-gated child pointer flips per bundle."""
    dst = _library_copy(tmp_path)
    sympy_md = dst / "capabilities" / "sympy.md"
    text = sympy_md.read_text(encoding="utf-8")
    assert "\npointer: " in text
    start = text.index("\npointer: ")
    end = text.index("\n", start + 1)
    sympy_md.write_text(
        text[: start + 1]
        + 'pointer: "BASE SYMPY POINTER."\n'
        + "pointer_overrides:\n"
        + '  - pointer: "ASSISTANT SYMPY POINTER."\n'
        + "    applies_when:\n"
        + "      state.bundle_has_assistant: true\n"
        + text[end:],
        encoding="utf-8",
    )
    _attach(dst / "roles" / "assistant.md", "python")

    library = load_source_library(dst)
    result = compose_instruction_bundles(
        library,
        [
            _entry("ma", "main", ["assistant"]),
            _entry("mo", "main", ["orchestrator"]),
            _entry("sub", "subagent", ["calculator"]),
        ],
        _capabilities(),
        compose_state=ComposeState(
            state={"state.python_active": True, "state.sympy_active": True}
        ),
    )
    assert result.ok is True, _errors(result)
    assistant = _bundle_by_id(result, "staff.assistant").body
    calculator = _bundle_by_id(result, "staff.calculator").body
    assert "ASSISTANT SYMPY POINTER." in assistant
    assert "BASE SYMPY POINTER." not in assistant
    assert "BASE SYMPY POINTER." in calculator
    assert "ASSISTANT SYMPY POINTER." not in calculator


def test_bundle_shape_key_is_live_for_ordinary_fragment_predicates(
    tmp_path: Path,
) -> None:
    """state.bundle_has_assistant is an ordinary compose-time key: a
    reference-site override gating a behavior rule on it composes the rule
    into assistant-bearing bundles and omits it elsewhere — no silent-dead
    registry entry."""
    dst = _library_copy(tmp_path)
    (dst / "fragments" / "behavior_rule" / "bundle_shape_probe.md").write_text(
        "---\n"
        "fragment_id: behavior_rule.bundle_shape_probe\n"
        'display_name: "Bundle shape probe"\n'
        "---\n\n"
        "- BUNDLE SHAPE RULE SENTINEL.\n",
        encoding="utf-8",
    )
    for role in ("assistant.md", "orchestrator.md"):
        role_md = dst / "roles" / role
        text = role_md.read_text(encoding="utf-8")
        assert "behavior_rules:\n" in text
        role_md.write_text(
            text.replace(
                "behavior_rules:\n",
                "behavior_rules:\n"
                "  - { id: behavior_rule.bundle_shape_probe, applies_when: { state.bundle_has_assistant: true } }\n",
                1,
            ),
            encoding="utf-8",
        )

    library = load_source_library(dst)
    # The synthetic fragment lives in the copied tree, so the fragment
    # registry must load from there too (the default is the builtin one).
    registry, load_diagnostics = load_fragments(dst / "fragments")
    assert not [d for d in load_diagnostics if d.severity == "error"]
    result = compose_instruction_bundles(
        library,
        [
            _entry("ma", "main", ["assistant"]),
            _entry("mo", "main", ["orchestrator"]),
        ],
        _capabilities(),
        fragment_registry=registry,
        compose_state=ComposeState(state={"state.merged_main": False}),
    )
    assert result.ok is True, _errors(result)
    assert "BUNDLE SHAPE RULE SENTINEL." in _bundle_by_id(result, "staff.assistant").body
    assert (
        "BUNDLE SHAPE RULE SENTINEL."
        not in _bundle_by_id(result, "staff.orchestrator").body
    )

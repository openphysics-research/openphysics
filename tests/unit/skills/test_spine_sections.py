"""The spine's section machinery: `situations`, `boundaries`, `reference`.

Copied-tree tests with synthetic fragments — the shipped wiring carries none
of these sections yet, so the assertions pin the machinery alone.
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


def _capabilities() -> dict:
    return copy.deepcopy(DEFAULT_CONFIG)["capabilities"]


def _staff() -> list[dict]:
    return [
        {"uid": "m", "slot": "main", "enabled": True, "roles": ["assistant"],
         "model": None, "effort": None},
        {"uid": "s", "slot": "subagent", "enabled": True, "roles": ["calculator"],
         "model": None, "effort": None},
    ]


def _library_copy(tmp_path: Path) -> Path:
    dst = tmp_path / "skill-source"
    shutil.copytree(skill_source_root(), dst)
    return dst


def _wire(role_md: Path, key: str, fragment_id: str) -> None:
    """Add ``fragment_id`` under ``key`` in the role frontmatter — appending to
    the section's list when the role already carries it, creating the section
    otherwise."""
    text = role_md.read_text(encoding="utf-8")
    if f"{key}:\n" in text:
        text = text.replace(f"{key}:\n", f"{key}:\n  - {fragment_id}\n", 1)
    else:
        text = text.replace(
            "behavior_rules:\n",
            f"{key}:\n  - {fragment_id}\nbehavior_rules:\n",
            1,
        )
    role_md.write_text(text, encoding="utf-8")


def _compose(dst: Path):
    library = load_source_library(dst)
    registry, load_diagnostics = load_fragments(dst / "fragments")
    assert not [d for d in load_diagnostics if d.severity == "error"]
    return compose_instruction_bundles(
        library,
        _staff(),
        _capabilities(),
        fragment_registry=registry,
        compose_state=ComposeState(),
    )


def test_situation_fragments_render_under_how_sessions_run(tmp_path: Path) -> None:
    dst = _library_copy(tmp_path)
    (dst / "fragments" / "situation").mkdir(exist_ok=True)
    (dst / "fragments" / "situation" / "probe.md").write_text(
        "---\n"
        "fragment_id: situation.probe\n"
        'display_name: "Probe situation"\n'
        "---\n\nSITUATION ENTRY SENTINEL.\n",
        encoding="utf-8",
    )
    _wire(dst / "roles" / "assistant.md", "situations", "situation.probe")

    result = _compose(dst)
    assert result.ok is True, [d for d in result.diagnostics if d.severity == "error"]
    body = {b.bundle_id: b for b in result.bundles}["staff.assistant"].body
    assert "## How sessions run" in body
    assert "SITUATION ENTRY SENTINEL." in body


def test_failure_mode_wired_under_boundaries_renders_in_body(tmp_path: Path) -> None:
    """The failure_modes section captures its entries into the report
    checklist and drops them from the body; the boundaries section is the
    render path — the same fragment kind, wired there, reaches the agent in
    prose. This is the main-slot delivery mechanism the spine relies on."""
    dst = _library_copy(tmp_path)
    _wire(
        dst / "roles" / "assistant.md",
        "boundaries",
        "failure_mode.write_state_files_directly",
    )

    result = _compose(dst)
    assert result.ok is True, [d for d in result.diagnostics if d.severity == "error"]
    bundles = {b.bundle_id: b for b in result.bundles}
    assistant = bundles["staff.assistant"].body
    assert "## Boundaries" in assistant
    assert "DO NOT write to `.openphysics/`" in assistant
    # The calculator wires the same fragment under failure_modes: still
    # captured, never rendered.
    calculator = bundles["staff.calculator"].body
    assert "DO NOT write to `.openphysics/`" not in calculator


def test_reference_section_accepts_behavior_rules(tmp_path: Path) -> None:
    dst = _library_copy(tmp_path)
    _wire(
        dst / "roles" / "assistant.md",
        "reference",
        "behavior_rule.assistant_fill_helper",
    )
    result = _compose(dst)
    assert result.ok is True, [d for d in result.diagnostics if d.severity == "error"]
    body = {b.bundle_id: b for b in result.bundles}["staff.assistant"].body
    assert "## Reference" in body
    assert "fill-helper" in body

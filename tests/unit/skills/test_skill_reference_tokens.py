"""`{{skill:<id>}}` tokens: provider-correct references to standalone skills.

Each test copies the builtin skill-source and injects a synthetic token
reference, so the assertions do not depend on which shipped prose uses the
token.
"""

from __future__ import annotations

import copy
import shutil
from pathlib import Path

from openphysics.project import DEFAULT_CONFIG
from openphysics.skills import ComposeState, load_source_library
from openphysics.skills.compositor import compose_instruction_bundles
from openphysics.skills.roots import skill_source_root


def _capabilities() -> dict:
    return copy.deepcopy(DEFAULT_CONFIG)["capabilities"]

def _staff() -> list[dict]:
    return [
        {"uid": "m", "slot": "main", "enabled": True, "roles": ["assistant"],
         "model": None, "effort": None},
    ]


def _library_with_token(tmp_path: Path) -> Path:
    dst = tmp_path / "skill-source"
    shutil.copytree(skill_source_root(), dst)
    help_md = dst / "guides" / "help.md"
    help_md.write_text(
        help_md.read_text(encoding="utf-8")
        + "\nDeep dive: {{skill:performance}}.\n",
        encoding="utf-8",
    )
    return dst


def _help_body(result) -> str:
    return {b.bundle_id: b for b in result.bundles}["guide.help"].body


def test_skill_token_renders_name_plus_path_on_claude_code(tmp_path: Path) -> None:
    library = load_source_library(_library_with_token(tmp_path))
    result = compose_instruction_bundles(
        library, _staff(), _capabilities(),
        compose_state=ComposeState(state={"state.harness": "claude_code"}),
    )
    assert result.ok is True, [d for d in result.diagnostics if d.severity == "error"]
    assert (
        "the `openphysics-performance` skill "
        "(`.claude/skills/openphysics-performance/SKILL.md`)" in _help_body(result)
    )


def test_skill_token_renders_name_plus_path_on_codex(tmp_path: Path) -> None:
    """Codex agents reach a skill body through ``Read`` the way Claude Code's
    do, and Codex has its own discovery location."""
    library = load_source_library(_library_with_token(tmp_path))
    result = compose_instruction_bundles(
        library, _staff(), _capabilities(),
        compose_state=ComposeState(state={"state.harness": "codex"}),
    )
    assert result.ok is True, [d for d in result.diagnostics if d.severity == "error"]
    assert (
        "the `openphysics-performance` skill "
        "(`.codex/skills/openphysics-performance/SKILL.md`)" in _help_body(result)
    )


def test_skill_token_renders_name_plus_path_on_opencode(tmp_path: Path) -> None:
    library = load_source_library(_library_with_token(tmp_path))
    result = compose_instruction_bundles(
        library, _staff(), _capabilities(),
        compose_state=ComposeState(state={"state.harness": "opencode"}),
    )
    assert result.ok is True
    assert (
        "the `openphysics-performance` skill "
        "(`.opencode/skill/openphysics-performance/SKILL.md`)" in _help_body(result)
    )


def test_skill_token_renders_name_only_with_no_harness(tmp_path: Path) -> None:
    """Harness unset (fixture-style composes): there is no address to give."""
    library = load_source_library(_library_with_token(tmp_path))
    result = compose_instruction_bundles(
        library, _staff(), _capabilities(), compose_state=ComposeState()
    )
    assert result.ok is True
    body = _help_body(result)
    assert "the `openphysics-performance` skill." in body
    assert "SKILL.md" not in body


def test_skill_token_covers_separate_file_capabilities(tmp_path: Path) -> None:
    dst = tmp_path / "skill-source"
    shutil.copytree(skill_source_root(), dst)
    help_md = dst / "guides" / "help.md"
    help_md.write_text(
        help_md.read_text(encoding="utf-8") + "\nSee {{skill:mathematica}}.\n",
        encoding="utf-8",
    )
    library = load_source_library(dst)
    result = compose_instruction_bundles(
        library, _staff(), _capabilities(),
        compose_state=ComposeState(state={"state.harness": "codex"}),
    )
    assert result.ok is True
    assert "the `openphysics-mathematica` skill" in _help_body(result)


def test_cold_open_tokens_assign_the_role(tmp_path: Path) -> None:
    """`{{system:cold_open_assistant}}` / `_orchestrator` assign the role the
    cold-invoked agent does not yet know it holds and name that role's persona
    skill; under joint-AO both say one thread and the one merged skill. The
    invocation carries the harness's own skill character."""
    dst = tmp_path / "skill-source"
    shutil.copytree(skill_source_root(), dst)
    help_md = dst / "guides" / "help.md"
    help_md.write_text(
        help_md.read_text(encoding="utf-8")
        + "\nA: {{system:cold_open_assistant}}\nO: {{system:cold_open_orchestrator}}\n",
        encoding="utf-8",
    )
    library = load_source_library(dst)

    split = compose_instruction_bundles(
        library, _staff(), _capabilities(),
        compose_state=ComposeState(state={"state.merged_main": False}),
    )
    assert split.ok is True
    body = {b.bundle_id: b for b in split.bundles}["guide.help"].body
    assert (
        "A: If not already in context: you are the Assistant. Invoke "
        "`/openphysics-assistant` first, then call `workflow.get_status` "
        "before proceeding." in body
    )
    assert (
        "O: If not already in context: you are the Orchestrator. Invoke "
        "`/openphysics-orchestrator` first, then call `workflow.get_status` "
        "before proceeding." in body
    )

    joint = compose_instruction_bundles(
        library, _staff(), _capabilities(),
        compose_state=ComposeState(state={"state.merged_main": True}),
    )
    assert joint.ok is True
    body = {b.bundle_id: b for b in joint.bundles}["guide.help"].body
    # The help guide carries its own cold-open line; the two probes add two more.
    assert body.count("you are the Assistant-Orchestrator; you occupy both roles in this thread") == 3
    assert body.count("Invoke `/openphysics` first") == 3
    assert "openphysics-assistant` first" not in body

    codex = compose_instruction_bundles(
        library, _staff(), _capabilities(),
        compose_state=ComposeState(
            state={"state.merged_main": False, "state.harness": "codex"}
        ),
    )
    assert codex.ok is True
    body = {b.bundle_id: b for b in codex.bundles}["guide.help"].body
    assert "Invoke `$openphysics-assistant` first" in body
    assert "Invoke `$openphysics-orchestrator` first" in body
def test_model_candidates_token_reads_the_active_harness_catalog(tmp_path: Path) -> None:
    """`{{system:model_candidates}}` lists the staffing model ids the active
    harness's catalog offers (`providers/model_catalog.py`) with the effort
    levels each takes: per model under Codex, whose levels vary by model, one
    trailing clause under Claude Code; empty under OpenCode (no catalog by
    design) and when the harness is unset. The config guide references it;
    the probe rides a synthetic reference in the help guide."""
    from openphysics.providers.model_catalog import (
        CLAUDE_CODE_EFFORT_CANDIDATES,
        CLAUDE_CODE_MODEL_CANDIDATES,
        CODEX_MODEL_CANDIDATES,
        CODEX_MODEL_EFFORTS,
    )

    dst = tmp_path / "skill-source"
    shutil.copytree(skill_source_root(), dst)
    help_md = dst / "guides" / "help.md"
    help_md.write_text(
        help_md.read_text(encoding="utf-8") + "\nModels: [{{system:model_candidates}}]\n",
        encoding="utf-8",
    )
    library = load_source_library(dst)

    cc = compose_instruction_bundles(
        library, _staff(), _capabilities(),
        compose_state=ComposeState(state={"state.harness": "claude_code"}),
    )
    assert cc.ok is True
    expected = ", ".join(f"`{m}`" for m in CLAUDE_CODE_MODEL_CANDIDATES)
    expected += "; effort levels: " + ", ".join(CLAUDE_CODE_EFFORT_CANDIDATES)
    assert f"Models: [{expected}]" in _help_body(cc)

    codex = compose_instruction_bundles(
        library, _staff(), _capabilities(),
        compose_state=ComposeState(state={"state.harness": "codex"}),
    )
    assert codex.ok is True
    expected = ", ".join(
        f"`{m}` (effort: {', '.join(CODEX_MODEL_EFFORTS[m])})" for m in CODEX_MODEL_CANDIDATES
    )
    assert f"Models: [{expected}]" in _help_body(codex)
    # The rendered shape, pinned literally once so the guide's sentence reads.
    assert "`gpt-6-luna` (effort: low, medium, high, xhigh, max)" in _help_body(codex)

    for state in (
        ComposeState(state={"state.harness": "opencode"}),
        ComposeState(),
    ):
        result = compose_instruction_bundles(
            library, _staff(), _capabilities(), compose_state=state
        )
        assert result.ok is True
        assert "Models: []" in _help_body(result)


def test_staffing_presets_token_lists_the_active_harness_presets(tmp_path: Path) -> None:
    """`{{system:staffing_presets}}` renders the catalog's presets for the
    active harness, one line per preset with the roles grouped by assignment;
    empty where the harness offers none or is unset."""
    from openphysics.providers.model_catalog import (
        CLAUDE_CODE_STAFFING_PRESETS,
        CODEX_STAFFING_PRESETS,
    )

    dst = tmp_path / "skill-source"
    shutil.copytree(skill_source_root(), dst)
    help_md = dst / "guides" / "help.md"
    help_md.write_text(
        help_md.read_text(encoding="utf-8") + "\nPresets:\n{{system:staffing_presets}}\nEnd.\n",
        encoding="utf-8",
    )
    library = load_source_library(dst)

    codex = compose_instruction_bundles(
        library, _staff(), _capabilities(),
        compose_state=ComposeState(state={"state.harness": "codex"}),
    )
    assert codex.ok is True
    body = _help_body(codex)
    for preset in CODEX_STAFFING_PRESETS:
        assert f"- {preset['label']} (`{preset['id']}`):" in body
    assert "calculator, coder, reviewer on `gpt-6.2-sol` at high" in body

    claude = compose_instruction_bundles(
        library, _staff(), _capabilities(),
        compose_state=ComposeState(state={"state.harness": "claude_code"}),
    )
    assert claude.ok is True
    body = _help_body(claude)
    for preset in CLAUDE_CODE_STAFFING_PRESETS:
        assert f"- {preset['label']} (`{preset['id']}`):" in body
    assert "calculator, coder on `fable` at max" in body

    for state in (
        ComposeState(state={"state.harness": "opencode"}),
        ComposeState(),
    ):
        result = compose_instruction_bundles(
            library, _staff(), _capabilities(), compose_state=state
        )
        assert result.ok is True
        assert "Presets:\n\nEnd." in _help_body(result)


def test_report_checklist_bodies_expand_tokens(tmp_path: Path) -> None:
    """A failure mode reaches a subagent through the brief's seeded checklist,
    captured from the raw fragment body — so a `{{skill:…}}` reference there
    must be expanded at capture, or the brief would carry the raw token."""
    dst = tmp_path / "skill-source"
    shutil.copytree(skill_source_root(), dst)
    fm = dst / "fragments" / "failure_mode" / "write_state_files_directly.md"
    fm.write_text(
        fm.read_text(encoding="utf-8").rstrip("\n")
        + " Performance tuning belongs in {{skill:performance}}.\n",
        encoding="utf-8",
    )
    from openphysics.skills.fragments import load_fragments

    library = load_source_library(dst)
    registry, load_diagnostics = load_fragments(dst / "fragments")
    assert not [d for d in load_diagnostics if d.severity == "error"]
    staff = _staff() + [
        {"uid": "s", "slot": "subagent", "enabled": True, "roles": ["calculator"],
         "model": None, "effort": None},
    ]
    result = compose_instruction_bundles(
        library, staff, _capabilities(),
        fragment_registry=registry,
        compose_state=ComposeState(state={"state.harness": "claude_code"}),
    )
    assert result.ok is True, [d for d in result.diagnostics if d.severity == "error"]
    calculator = {b.bundle_id: b for b in result.bundles}["staff.calculator"]
    modes = "\n".join(calculator.report_checklist["failure_modes"])
    assert "{{" not in modes
    assert (
        "the `openphysics-performance` skill "
        "(`.claude/skills/openphysics-performance/SKILL.md`)" in modes
    )

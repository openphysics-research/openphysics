"""The ``guide`` artifact class: compose → AO-aware substitution → adapter render.

A guide is an authored, always-rendered standalone skill file, parallel to a
capability but without a host enable flag. The bootstrap wizard is the first
guide. These tests cover the slice that makes guides work end to end: the
compositor emits a ``guide_standalone`` bundle, the ``system:`` compose-context
substitution resolves the cold-open sentence per AO mode and harness, and every
provider adapter renders the bundle into its native skill surface.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.project import DEFAULT_CONFIG, ProjectPaths
from openphysics.providers.claude_code import ClaudeCodeAdapter
from openphysics.providers.codex import CodexAdapter
from openphysics.providers.opencode import OpenCodeAdapter
from openphysics.providers.registry import provider_adapter_classes
from openphysics.skills.compositor import ComposeState, compose_instruction_bundles
from openphysics.skills.fragments import load_builtin_fragment_registry
from openphysics.skills.library import (
    SourceBlock,
    SourceLibrary,
    load_builtin_source_library,
    validate_source_library,
)


def _compose(compose_state: ComposeState | None = None):
    library = load_builtin_source_library()
    fragments, _ = load_builtin_fragment_registry()
    return compose_instruction_bundles(
        library,
        DEFAULT_CONFIG["staff"],
        DEFAULT_CONFIG["capabilities"],
        fragment_registry=fragments,
        compose_state=compose_state or ComposeState(),
    )


def _wizard_bundle(result):
    return _guide_bundle(result, "wizard")


def _guide_bundle(result, guide_id):
    guides = [b for b in result.bundles if b.bundle_kind == "guide_standalone"]
    return next(b for b in guides if b.guide_id == guide_id)


def test_wizard_guide_composes_as_standalone_bundle() -> None:
    result = _compose()
    assert [d for d in result.diagnostics if d.severity == "error"] == []
    bundle = _wizard_bundle(result)
    assert bundle.bundle_id == "guide.wizard"
    assert bundle.guide_id == "wizard"
    # Guides carry no capability heading and surface a description.
    assert "# Capability" not in bundle.body
    assert bundle.skill_summary


def test_cold_open_token_names_the_persona_skill_per_main_staffing() -> None:
    # merged_main=True (joint-AO) → the one merged `openphysics` skill;
    # default/absent (split-AO) → the Assistant's own persona skill.
    joint = _wizard_bundle(
        _compose(ComposeState(state={"state.merged_main": True}))
    )
    split = _wizard_bundle(_compose(ComposeState()))
    assert "Invoke `/openphysics` first" in joint.body
    assert "Invoke `/openphysics-assistant` first" in split.body
    # The unexpanded token must not leak into the rendered body.
    assert "{{system:cold_open_assistant}}" not in joint.body


def test_cold_open_and_guide_bodies_take_the_harness_skill_character() -> None:
    """Guide bodies compose once for every harness, so the invocation character
    is substituted, never spelled."""
    for harness, prefix in (("claude_code", "/"), ("opencode", "/"), ("codex", "$")):
        result = _compose(ComposeState(state={"state.harness": harness}))
        assert (
            f"Invoke `{prefix}openphysics-assistant` first"
            in _wizard_bundle(result).body
        )
        entry = _guide_bundle(result, "openphysics").body
        assert f"`{prefix}openphysics-assistant`" in entry
        assert f"`{prefix}openphysics-orchestrator`" in entry
        assert "{{system:skill_prefix}}" not in entry


def test_adapter_skill_command_prefixes() -> None:
    # Human-facing surfaces localize the skill-invocation prefix per harness; the
    # adapter layer owns the character (agent-facing content stays bare). Every
    # registered adapter declares one — OpenCode registers each discovered skill
    # as a same-named slash command, so its prefix is `/` like Claude Code's.
    assert ClaudeCodeAdapter.skill_command_prefix == "/"
    assert CodexAdapter.skill_command_prefix == "$"
    assert OpenCodeAdapter.skill_command_prefix == "/"
    assert {
        name: cls.skill_command_prefix
        for name, cls in provider_adapter_classes().items()
    } == {"claude_code": "/", "codex": "$", "opencode": "/"}


def test_claude_adapter_renders_guide_skill_file(tmp_path: Path) -> None:
    result = _compose()
    ClaudeCodeAdapter(claude_home=tmp_path / "claude").render_skill_artifacts(
        result.bundles, ProjectPaths(tmp_path)
    )
    skill = tmp_path / ".claude" / "skills" / "openphysics-wizard" / "SKILL.md"
    assert skill.exists()
    text = skill.read_text(encoding="utf-8")
    assert "name: openphysics-wizard" in text
    # No `state.merged_main` overlaid → split-AO, so the Assistant's own skill.
    assert "Invoke `/openphysics-assistant` first" in text


def test_standalone_guides_compose_and_render(tmp_path: Path) -> None:
    """The standalone guides — the salvage/discard decision guide, the help guide,
    and the split-AO entry point — each compose as a standalone bundle and render
    to their kebab-cased Claude skill (guide_id `resolve_flag` ->
    openphysics-resolve-flag, the name the node inspector deep-links to)."""
    result = _compose()
    assert [d for d in result.diagnostics if d.severity == "error"] == []
    guide_ids = {b.guide_id for b in result.bundles if b.bundle_kind == "guide_standalone"}
    for gid in ("resolve_flag", "help", "openphysics"):
        assert gid in guide_ids, f"missing guide {gid}"

    ClaudeCodeAdapter(claude_home=tmp_path / "claude").render_skill_artifacts(
        result.bundles, ProjectPaths(tmp_path)
    )
    skills = tmp_path / ".claude" / "skills"
    for stem in ("openphysics-resolve-flag", "openphysics-help", "openphysics"):
        assert (skills / stem / "SKILL.md").exists(), f"missing {stem}"


# Each harness renders the persona skills into its own native skill location,
# and each carries its own independent copy of the rule that a stem a main
# bundle claims is the persona's, not the guide's.
_PERSONA_HARNESSES = {
    "claude_code": (
        lambda root: ClaudeCodeAdapter(claude_home=root / "claude-home"),
        lambda root: root / ".claude" / "skills",
    ),
    "codex": (
        lambda root: CodexAdapter(codex_home=root / "codex-home"),
        lambda root: root / ".codex" / "skills",
    ),
    "opencode": (
        lambda root: OpenCodeAdapter(probe_database=False),
        lambda root: root / ".opencode" / "skill",
    ),
}


@pytest.mark.parametrize("harness", sorted(_PERSONA_HARNESSES))
def test_the_persona_skills_render_under_both_ao_shapes(
    tmp_path: Path, harness: str
) -> None:
    """Joint-AO renders the merged bundle under all three stems; split-AO the two
    role stems, with `openphysics` left to the authored guide.

    Run against every adapter: the joint-AO case is a collision — the merged
    persona and the `openphysics` guide both want
    `<harness skill location>/openphysics` — and each adapter resolves it in
    its own code.
    """
    make_adapter, skills_dir_of = _PERSONA_HARNESSES[harness]
    joint_staff = [
        {"uid": "m", "slot": "main", "enabled": True,
         "roles": ["orchestrator", "assistant"], "model": None, "effort": None},
    ]
    split_staff = [
        {"uid": "o", "slot": "main", "enabled": True,
         "roles": ["orchestrator"], "model": None, "effort": None},
        {"uid": "a", "slot": "main", "enabled": True,
         "roles": ["assistant"], "model": None, "effort": None},
    ]
    library = load_builtin_source_library()
    fragments, _ = load_builtin_fragment_registry()
    for label, staff, merged in (("joint", joint_staff, True), ("split", split_staff, False)):
        result = compose_instruction_bundles(
            library,
            staff,
            DEFAULT_CONFIG["capabilities"],
            fragment_registry=fragments,
            compose_state=ComposeState(state={"state.merged_main": merged}),
        )
        assert [d for d in result.diagnostics if d.severity == "error"] == []
        mains = [
            b for b in result.bundles
            if b.bundle_kind == "staff" and b.member_slot == "main"
        ]
        stems = {stem for b in mains for stem, _ in b.main_skill_stems}
        if merged:
            assert stems == {
                "openphysics", "openphysics-assistant", "openphysics-orchestrator"
            }
        else:
            assert stems == {"openphysics-assistant", "openphysics-orchestrator"}
        # Every persona skill carries the bundle's main roles as its readers.
        for bundle in mains:
            assert bundle.readers == bundle.roles

        root = tmp_path / label
        make_adapter(root).render_skill_artifacts(result.bundles, ProjectPaths(root))
        skills = skills_dir_of(root)
        for stem in (
            "openphysics", "openphysics-assistant", "openphysics-orchestrator"
        ):
            assert (skills / stem / "SKILL.md").exists(), f"{label}: missing {stem}"
        # Under joint-AO the merged persona holds the `openphysics` stem; under
        # split-AO the authored guide does.
        entry = (skills / "openphysics" / "SKILL.md").read_text(encoding="utf-8")
        asks_the_user = "Ask the user which of the two this thread should be" in entry
        assert asks_the_user is not merged
        if harness == "claude_code":
            # Claude Code has no subtraction surface, so nothing is hidden there.
            agents = root / ".claude" / "agents"
            for agent in agents.glob("*.md") if agents.exists() else ():
                assert "openphysics-assistant" not in agent.read_text(encoding="utf-8")


def test_claude_stale_sweep_removes_deleted_guide(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / "claude")
    result = _compose()
    adapter.render_skill_artifacts(result.bundles, ProjectPaths(tmp_path))
    guide_dir = tmp_path / ".claude" / "skills" / "openphysics-wizard"
    assert guide_dir.exists()
    # Re-render with the guide removed -> the stale sweep drops its dir.
    pruned = [b for b in result.bundles if b.bundle_kind != "guide_standalone"]
    adapter.render_skill_artifacts(tuple(pruned), ProjectPaths(tmp_path))
    assert not guide_dir.exists()


def test_codex_adapter_renders_guide_skill_file(tmp_path: Path) -> None:
    result = _compose()
    CodexAdapter(codex_home=tmp_path / "codex").render_skill_artifacts(
        result.bundles, ProjectPaths(tmp_path)
    )
    skills_dir = tmp_path / ".openphysics" / "generated" / "codex" / "skills"
    assert any("wizard" in f.name for f in skills_dir.glob("*.md"))


def _block(kind: str, metadata: dict, body: str = "body") -> SourceBlock:
    return SourceBlock(
        block_id=metadata["block_id"],
        kind=kind,
        metadata=metadata,
        body=body,
        path=f"{metadata['block_id']}.md",
        relative_path=f"{kind}s/{metadata['block_id']}.md",
        raw_hash="",
    )


def test_guide_id_colliding_with_capability_is_rejected() -> None:
    capability = _block(
        "capability",
        {"block_id": "capability.wizard", "kind": "capability",
         "capability_id": "wizard", "display_name": "Wizard"},
    )
    guide = _block(
        "guide",
        {"block_id": "guide.wizard", "kind": "guide", "guide_id": "wizard",
         "display_name": "Wizard", "skill_summary": "s"},
    )
    library = SourceLibrary(root="t", blocks=(capability, guide))
    codes = {d.code for d in validate_source_library(library)}
    assert "guide_capability_id_collision" in codes


def test_guide_id_colliding_with_a_main_role_is_rejected() -> None:
    """A main role's persona skill claims `openphysics-<role_id>` on every
    harness and wins the stem, so a guide of that id would be dropped at render
    time with no diagnostic at all."""
    role = _block(
        "role",
        {"block_id": "role.assistant", "kind": "role", "role_id": "assistant",
         "display_name": "Assistant", "role_summary": "s",
         "delegation_summary": "d", "must_be_main": True,
         "skill_summary": "Take the Assistant role."},
    )
    guide = _block(
        "guide",
        {"block_id": "guide.assistant", "kind": "guide", "guide_id": "assistant",
         "display_name": "Assistant", "skill_summary": "s",
         "readers": ["assistant"]},
    )
    library = SourceLibrary(root="t", blocks=(role, guide))
    codes = {d.code for d in validate_source_library(library)}
    assert "main_role_id_collision" in codes


def test_guide_id_matching_a_subagent_role_is_accepted() -> None:
    """The collision is scoped to main roles: a subagent role renders no
    persona skill and claims no standalone stem."""
    role = _block(
        "role",
        {"block_id": "role.scout", "kind": "role", "role_id": "scout",
         "display_name": "Scout", "role_summary": "s",
         "delegation_summary": "d"},
    )
    guide = _block(
        "guide",
        {"block_id": "guide.scout", "kind": "guide", "guide_id": "scout",
         "display_name": "Scout", "skill_summary": "s", "readers": ["scout"]},
    )
    library = SourceLibrary(root="t", blocks=(role, guide))
    codes = {d.code for d in validate_source_library(library)}
    assert "main_role_id_collision" not in codes


def test_capability_id_colliding_with_a_main_role_is_rejected() -> None:
    """The other half of the shared stem namespace: a separate-file capability
    renders to the same `openphysics-<id>` path the persona claims."""
    role = _block(
        "role",
        {"block_id": "role.orchestrator", "kind": "role", "role_id": "orchestrator",
         "display_name": "Orchestrator", "role_summary": "s",
         "delegation_summary": "d", "must_be_main": True,
         "skill_summary": "Take the Orchestrator role."},
    )
    capability = _block(
        "capability",
        {"block_id": "capability.orchestrator", "kind": "capability",
         "capability_id": "orchestrator", "display_name": "Orchestrator"},
    )
    library = SourceLibrary(root="t", blocks=(role, capability))
    collisions = [
        d for d in validate_source_library(library)
        if d.code == "main_role_id_collision"
    ]
    assert collisions
    # Reported on the capability, which is the block that has to be renamed —
    # the two main roles are fixed. The guide-side pair points the same way.
    assert [d.block_id for d in collisions] == ["capability.orchestrator"]

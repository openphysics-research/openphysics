"""Adapter-generator contract."""

from __future__ import annotations

import copy
from pathlib import Path


from openphysics.adapters import (
    HARNESS_DIR_NAMES,
    check_idempotent,
    harness_agents_dir,
    regenerate,
)
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers.claude_code import (
    _agent_color,
    _check_role_color_collisions,
)
from openphysics.providers.registry import provider_names


def _main_only(staff: list[dict]) -> list[dict]:
    """The default roster now seeds the full author set; these fixtures build a
    deterministic small staff by appending onto the main bundle alone."""
    return [member for member in staff if member.get("slot") == "main"]


def _staff_with_subagents() -> tuple[list[dict], dict]:
    config = copy.deepcopy(DEFAULT_CONFIG)
    staff = _main_only(config["staff"]) + [
        {
            "uid": "sub-calculator",
            "slot": "subagent",
            "enabled": True,
            "roles": ["calculator"],
            "model": None,
            "effort": None,
        },
        {
            "uid": "sub-curator",
            "slot": "subagent",
            "enabled": True,
            "roles": ["curator"],
            "model": None,
            "effort": None,
        },
    ]
    return staff, config["capabilities"]


def test_regeneration_writes_per_harness_adapter_dirs(tmp_path: Path) -> None:
    staff, capabilities = _staff_with_subagents()
    result = regenerate(tmp_path, staff=staff, capabilities=capabilities)
    assert result.ok, result.composition.diagnostics

    for harness in HARNESS_DIR_NAMES:
        assert harness_agents_dir(harness, tmp_path).is_dir(), (
            f"per-harness adapter dir for {harness} should exist after "
            "regenerate (S27)."
        )
        per = result.per_harness[harness]
        # Every harness must report at least one rendered file.
        assert per.written_files, (
            f"harness {harness} wrote nothing; expected at least the "
            "main-agent bundle"
        )


def test_regenerate_is_idempotent(tmp_path: Path) -> None:
    """Two passes back-to-back must not change file contents."""
    staff, capabilities = _staff_with_subagents()
    # Should not raise.
    second = check_idempotent(tmp_path, staff=staff, capabilities=capabilities)
    assert second.ok


def test_each_role_has_a_distinct_claude_code_agent_filename(tmp_path: Path) -> None:
    staff, capabilities = _staff_with_subagents()
    result = regenerate(
        tmp_path,
        staff=staff,
        capabilities=capabilities,
        harnesses=("claude_code",),
    )
    assert result.ok

    canonical_root = tmp_path / ".openphysics" / "agents" / "claude_code"
    written = result.per_harness["claude_code"].written_files
    role_files = [
        Path(p).name
        for p in written
        if Path(p).suffix == ".md" and Path(p).parent == canonical_root
    ]
    assert role_files, (
        "expected at least one role file under "
        ".openphysics/agents/claude_code/openphysics-*.md"
    )
    assert len(role_files) == len(set(role_files)), (
        f"role-name collision in canonical adapter dir: duplicates in {role_files}"
    )


def test_dir_names_cover_every_registered_provider(tmp_path: Path) -> None:
    """Every registered adapter needs a generator dir name, and the two spellings
    are the same string.

    Deriving the expectation from the registry rather than from a literal is what
    makes ``harness_agents_dir`` and ``openphysics adapters --check`` follow a
    newly-registered provider instead of silently omitting it.
    """
    assert set(HARNESS_DIR_NAMES) == set(provider_names())
    for harness, dir_name in HARNESS_DIR_NAMES.items():
        assert harness == dir_name


def test_role_color_assignment_is_deterministic_and_advises_on_collision() -> None:
    """Assignments come from a documented palette; collisions advise.

    Collisions return an advisory string the caller surfaces through
    ``compatibility_notes``; they do not raise.
    """
    # Same input → same colour every time.
    assert _agent_color("calculator") == _agent_color("calculator")
    # Distinct roles get distinct colours in the curated subset.
    assert _agent_color("calculator") != _agent_color("digester")
    # Unknown role ids resolve to a palette member (no fallback magic value).
    from openphysics.providers.claude_code import _COLOR_PALETTE
    assert _agent_color("user-custom-role") in _COLOR_PALETTE
    # No-collision input returns no advisories.
    assert _check_role_color_collisions(["calculator", "digester", "writer"]) == []
    # Two distinct roles that map to the same colour return an advisory.
    advisories = _check_role_color_collisions(["coder", "editor"])
    assert len(advisories) == 1
    assert "coder" in advisories[0] and "editor" in advisories[0]


def test_default_staffing_renders_without_colour_collision(tmp_path: Path) -> None:
    """The default subagent roster used in adapter regeneration must not collide."""
    staff, capabilities = _staff_with_subagents()
    # Should not raise.
    result = regenerate(tmp_path, staff=staff, capabilities=capabilities)
    assert result.ok, result.composition.diagnostics

    canon = next(
        t
        for t in result.per_harness["claude_code"].targets
        if t.artifact_kind == "canon_project_instructions"
    )
    assert not any(
        "role-colour reuse" in note.lower() for note in canon.compatibility_notes
    )


_ALL_SUBAGENT_ROLES = (
    "calculator",
    "calculator-critic",
    "coder",
    "coder-critic",
    "digester",
    "digester-critic",
    "writer",
    "writer-critic",
    "editor",
    "reviewer",
    "curator",
    "scout",
    "cartographer",
    "analyst",
)


# The 10 author/utility subagent roles a user staffs directly. The 4 Critics
# are not staffed — the composer induces one critic staff member per author
# staff member (see compositor._induce_critic_staff / cleanup #58). Staffing
# all 10 single-role authors induces the 4 single-role critics, rendering all
# 14 subagent role files.
_STAFFABLE_SUBAGENT_ROLES = tuple(
    role for role in _ALL_SUBAGENT_ROLES if not role.endswith("-critic")
)


def _staff_with_full_subagent_roster() -> tuple[list[dict], dict]:
    config = copy.deepcopy(DEFAULT_CONFIG)
    staff = _main_only(config["staff"]) + [
        {
            "uid": f"sub-{role}",
            "slot": "subagent",
            "enabled": True,
            "roles": [role],
            "model": None,
            "effort": None,
        }
        for role in _STAFFABLE_SUBAGENT_ROLES
    ]
    return staff, config["capabilities"]


def test_full_14_subagent_roster_renders(tmp_path: Path) -> None:
    """Produced for all 14 subagent roles: staffing the 10 author/
    utility roles induces the 4 Critic staff members, so regenerate completes
    without raising and writes a role file per subagent — all 14 (the 14-role /
    8-colour palette overlap surfaces as a `Role-colour reuse` advisory on the
    canon bundle)."""
    staff, capabilities = _staff_with_full_subagent_roster()
    result = regenerate(tmp_path, staff=staff, capabilities=capabilities)
    assert result.ok, result.composition.diagnostics

    canonical_root = tmp_path / ".openphysics" / "agents" / "claude_code"
    written_subagents = sorted(
        Path(p).name
        for p in result.per_harness["claude_code"].written_files
        if Path(p).suffix == ".md" and Path(p).parent == canonical_root
    )
    assert len(written_subagents) == len(_ALL_SUBAGENT_ROLES)
    for role in _ALL_SUBAGENT_ROLES:
        assert f"openphysics-{role}.md" in written_subagents

    canon = next(
        t
        for t in result.per_harness["claude_code"].targets
        if t.artifact_kind == "canon_project_instructions"
    )
    assert any(
        "role-colour reuse" in note.lower() for note in canon.compatibility_notes
    )


def test_regenerate_installs_managed_claude_md_import(tmp_path: Path) -> None:
    """Installs managed `@` include lines: regenerate writes the
    managed import into the project-root CLAUDE.md so the generated
    bundle is reachable to Claude Code without a separate setup step."""
    staff, capabilities = _staff_with_subagents()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("claude_code",))
    claude_md = tmp_path / "CLAUDE.md"
    assert claude_md.exists()
    text = claude_md.read_text(encoding="utf-8")
    assert "@.openphysics/generated/claude_code/CLAUDE.md" in text


def test_regeneration_expands_canon_conditionals_per_harness(tmp_path: Path) -> None:
    staff, capabilities = _staff_with_subagents()
    result = regenerate(
        tmp_path,
        staff=staff,
        capabilities=capabilities,
        harnesses=("claude_code", "codex"),
    )
    assert result.ok, result.composition.diagnostics

    claude_canon = (
        tmp_path / ".openphysics" / "generated" / "claude_code" / "CLAUDE.md"
    ).read_text(encoding="utf-8")
    codex_canon = (
        tmp_path / ".openphysics" / "generated" / "codex" / "AGENTS.md"
    ).read_text(encoding="utf-8")

    assert "## Code Mode" not in claude_canon
    assert "## Code Mode" in codex_canon
    assert "applies_when" not in claude_canon
    assert "applies_when" not in codex_canon


def test_subagent_frontmatter_renders_mcp_allowlist(tmp_path: Path) -> None:
    """Renders the user's harness-specific MCP allowlist:
    every Claude Code subagent file lists ``tools:`` covering the
    composer's MCP tool ids translated to ``mcp__openphysics__<safe>``
    plus the documented harness built-ins."""
    staff, capabilities = _staff_with_subagents()
    result = regenerate(
        tmp_path,
        staff=staff,
        capabilities=capabilities,
        harnesses=("claude_code",),
    )
    assert result.ok, result.composition.diagnostics

    canonical_root = tmp_path / ".openphysics" / "agents" / "claude_code"
    calculator_file = canonical_root / "openphysics-calculator.md"
    assert calculator_file.exists()
    content = calculator_file.read_text(encoding="utf-8")

    tools_line = next(
        line for line in content.splitlines() if line.startswith("tools: ")
    )
    tools = {t.strip() for t in tools_line[len("tools: "):].split(",")}

    # Every subagent must receive the documented harness built-ins so it can
    # read/write the calculation directory and run shell tools.
    for builtin in ("Read", "Write", "Edit", "Bash", "Grep", "Glob"):
        assert builtin in tools, builtin

    # Composer-declared MCP tools surface as Claude Code MCP names. Calculator
    # owns prenode authoring + judgment and report writing, so at minimum
    # those tools must appear.
    expected_mcp_tools = {
        "mcp__openphysics__graph_store_prenode",
        "mcp__openphysics__comm_write_report",
    }
    assert expected_mcp_tools.issubset(tools), (
        f"missing MCP tools in calculator frontmatter: "
        f"{expected_mcp_tools - tools}"
    )

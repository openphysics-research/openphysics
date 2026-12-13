"""Roster: 14 subagent roles + 2 main agents, all under skill-source/roles/.

Every role file lives in ``roles/``; main agents are distinguished by the
``must_be_main`` flag, not by a separate folder. joint-AO is one main member
wearing both roles (a composed bundle), not a dedicated role file.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.skills import load_builtin_source_library


SKILL_ROOT = Path(__file__).resolve().parents[3] / "src" / "openphysics" / "skill-source"


SUBAGENT_ROLES = frozenset(
    {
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
    }
)
MAIN_AGENT_ROLES = frozenset({"orchestrator", "assistant"})


def test_roster_has_16_role_files() -> None:
    library = load_builtin_source_library()
    role_ids = {role.role_id for role in library.list_role_metadata()}
    assert role_ids == SUBAGENT_ROLES | MAIN_AGENT_ROLES
    assert len(role_ids) == 16


def test_main_agents_carry_must_be_main_flag() -> None:
    library = load_builtin_source_library()
    roles = {r.role_id: r for r in library.list_role_metadata()}
    for role_id in MAIN_AGENT_ROLES:
        assert roles[role_id].must_be_main is True, role_id
    for role_id in SUBAGENT_ROLES:
        assert roles[role_id].must_be_main is False, role_id


def test_all_role_files_live_in_roles_dir() -> None:
    """All role files (main + subagent) now live under skill-source/roles/."""
    roles_dir = SKILL_ROOT / "roles"
    file_role_ids = set()
    for role_file in roles_dir.glob("*.md"):
        # filenames may be kebab-case; map back via frontmatter.
        text = role_file.read_text(encoding="utf-8")
        for line in text.splitlines():
            if line.startswith("role_id:"):
                file_role_ids.add(line.split(":", 1)[1].strip())
                break
    assert file_role_ids == SUBAGENT_ROLES | MAIN_AGENT_ROLES


def test_main_agents_dir_was_removed() -> None:
    assert not (SKILL_ROOT / "main_agents").exists()

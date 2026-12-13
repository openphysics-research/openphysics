"""Codex-native skills under <project>/.codex/skills/<stem>/SKILL.md.

Skills physically live where Codex's loader discovers them (source map §2):
``<project>/.codex/skills/openphysics-<id>/SKILL.md`` with YAML frontmatter. The
``.openphysics/generated/codex/skills/`` tree stays a staging/diff/manifest
mirror. The main persona is a skill too: it renders under the stems the
compositor assigns its bundle, never under the bundle's own role-set key.
"""

from __future__ import annotations

import copy
from pathlib import Path

from openphysics.adapters import check_idempotent, regenerate
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers.codex import CodexAdapter, _format_codex_skill_md


def _staff() -> tuple[list[dict], dict]:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    staff = [
        {
            "uid": "main-1",
            "slot": "main",
            "enabled": True,
            "roles": ["orchestrator", "calculator"],
            "model": None,
            "effort": None,
        }
    ]
    return staff, cfg["capabilities"]


def test_skill_md_has_frontmatter_at_discovery_location(tmp_path: Path) -> None:
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))

    skill = tmp_path / ".codex" / "skills" / "openphysics-mathematica" / "SKILL.md"
    assert skill.is_file()
    text = skill.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    assert "name: openphysics-mathematica" in text
    assert "description:" in text

    # The staging copy mirrors the discovery copy byte-for-byte.
    staging = (
        tmp_path / ".openphysics" / "generated" / "codex" / "skills"
        / "openphysics-mathematica.md"
    )
    assert staging.read_text(encoding="utf-8") == text


def test_main_bundle_renders_as_the_persona_skill(tmp_path: Path) -> None:
    staff, capabilities = _staff()
    result = regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))
    target_ids = {t.target_id for t in result.per_harness["codex"].targets}

    # One skill per stem the compositor assigned the bundle; the role-set key
    # is never a stem, and the retired persona artifact is not written.
    assert "codex.main_skill.openphysics-orchestrator" in target_ids
    assert "codex.skill.staff.orchestrator--calculator" not in target_ids
    generated = tmp_path / ".openphysics" / "generated"
    assert not list(generated.glob("main_agent*.md"))
    assert not (tmp_path / ".codex" / "skills" / "openphysics-orchestrator--calculator").exists()
    skill = tmp_path / ".codex" / "skills" / "openphysics-orchestrator" / "SKILL.md"
    assert "Take the Orchestrator role" in skill.read_text(encoding="utf-8")


def test_format_codex_skill_md_quotes_yaml_special_chars() -> None:
    out = _format_codex_skill_md(
        name="openphysics-x", description="Tool: does things", body="b"
    )
    assert 'description: "Tool: does things"' in out
    assert out.rstrip().endswith("b")


def test_stale_skill_subdir_and_legacy_flat_file_removed(tmp_path: Path) -> None:
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))

    skills = tmp_path / ".codex" / "skills"
    ghost = skills / "openphysics-ghost"
    ghost.mkdir(parents=True)
    (ghost / "SKILL.md").write_text("stale\n", encoding="utf-8")
    (skills / "openphysics-legacy.md").write_text("old flat layout\n", encoding="utf-8")

    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))

    assert not ghost.exists()
    assert not (skills / "openphysics-legacy.md").exists()
    assert (skills / "openphysics-mathematica" / "SKILL.md").is_file()


def test_skills_render_is_idempotent(tmp_path: Path) -> None:
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))
    skill = tmp_path / ".codex" / "skills" / "openphysics-mathematica" / "SKILL.md"
    before = skill.read_text(encoding="utf-8")
    check_idempotent(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))
    assert skill.read_text(encoding="utf-8") == before


def test_skill_discovery_readiness(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    adapter = CodexAdapter(codex_home=tmp_path / "home")

    assert adapter._skill_discovery_check(project).status == "warning"

    skill_dir = project / ".codex" / "skills" / "openphysics-x"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: openphysics-x\n---\n\nbody\n", encoding="utf-8")
    row = adapter._skill_discovery_check(project)
    assert row.status == "ready"
    assert ".codex/skills/" in row.message

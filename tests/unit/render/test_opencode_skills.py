"""OpenCode-native skills under ``<project>/.opencode/skill/<stem>/SKILL.md``.

Skills live where OpenCode's loader discovers them. Frontmatter ``name`` is
required — a skill without one is dropped silently at load — and equals the
directory stem, so the listing, the ``skill`` tool's argument, and the
``permission.skill`` deny rows all name the same thing. The
``.openphysics/generated/opencode/skills/`` tree stays a staging/diff/manifest
mirror; the main persona is an agent definition and never a skill.
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from openphysics.adapters import check_idempotent, regenerate
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers.opencode import OpenCodeAdapter
from openphysics.providers.opencode.render import format_skill_md


def _staff() -> tuple[list[dict], dict]:
    config = copy.deepcopy(DEFAULT_CONFIG)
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
    return staff, config["capabilities"]


def test_skill_md_at_discovery_location_with_name_equal_to_stem(tmp_path: Path) -> None:
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))

    skill = tmp_path / ".opencode" / "skill" / "openphysics-mathematica" / "SKILL.md"
    assert skill.is_file()
    text = skill.read_text(encoding="utf-8")
    front = yaml.safe_load(text[4:].partition("\n---\n")[0])
    # `name` is what OpenCode keys the skill by; without it the file is dropped.
    assert front["name"] == "openphysics-mathematica"
    assert front["description"]

    staging = (
        tmp_path
        / ".openphysics"
        / "generated"
        / "opencode"
        / "skills"
        / "openphysics-mathematica.md"
    )
    assert staging.read_text(encoding="utf-8") == text


def test_every_guide_and_capability_becomes_a_skill(tmp_path: Path) -> None:
    from openphysics.skills import SkillCompositor, load_builtin_source_library
    from openphysics.skills.composer import known_tool_ids

    staff, capabilities = _staff()
    composition = SkillCompositor(
        load_builtin_source_library(), known_tool_ids=known_tool_ids()
    ).compose(staff, capabilities)
    from openphysics.common import standalone_skill_stem

    expected = {
        standalone_skill_stem(b.guide_id or b.capability_id)
        for b in composition.bundles
        if b.bundle_kind in ("capability_standalone", "guide_standalone")
    }
    # The main persona renders as skills too, under the stems the compositor
    # assigned its bundle.
    expected |= {
        stem
        for b in composition.bundles
        if b.bundle_kind == "staff" and b.member_slot == "main"
        for stem, _description in b.main_skill_stems
    }
    assert expected

    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))
    on_disk = {
        p.parent.name for p in (tmp_path / ".opencode" / "skill").glob("*/SKILL.md")
    }
    assert on_disk == expected


def test_the_skill_target_names_its_slash_command_and_who_it_answers_to(
    tmp_path: Path,
) -> None:
    """A rendered skill is reachable two ways, and only one is permission-gated.

    OpenCode registers every discovered skill as a slash command of the same
    name whose template inlines the body, so the `skill` tool's `permission.skill`
    check is never on that path. The render target says so, and no command file
    is written: OpenCode skips a skill whose name a command already holds, so one
    of ours would shadow the registration.
    """
    staff, capabilities = _staff()
    result = regenerate(
        tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",)
    )
    target = next(
        t
        for t in result.per_harness["opencode"].targets
        if t.bundle_id == "capability.mathematica"
    )
    notes = " ".join(target.compatibility_notes)
    assert "/openphysics-mathematica" in notes
    assert "permission.skill does not" in notes

    assert not (tmp_path / ".opencode" / "command").exists()
    assert not (tmp_path / ".opencode" / "commands").exists()


def test_the_staging_mirror_is_not_in_the_instructions_glob(tmp_path: Path) -> None:
    """The ``instructions`` entry globs ``.openphysics/generated/opencode/*.md``,
    which is non-recursive: a skill mirror one level down must not be loaded as
    root guidance."""
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))

    generated = tmp_path / ".openphysics" / "generated" / "opencode"
    top_level = {p.name for p in generated.glob("*.md")}
    assert top_level == {"root_guidance.md"}
    assert (generated / "skills").is_dir()


def test_main_bundle_renders_as_the_persona_skill(tmp_path: Path) -> None:
    staff, capabilities = _staff()
    result = regenerate(
        tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",)
    )
    target_ids = {t.target_id for t in result.per_harness["opencode"].targets}

    # One skill per assigned stem; the bundle's role-set key is never a stem,
    # and the retired persona artifact is not written.
    assert "opencode.main_skill.openphysics-orchestrator" in target_ids
    assert "opencode.skill.staff.orchestrator--calculator" not in target_ids
    generated = tmp_path / ".openphysics" / "generated"
    assert not list(generated.glob("main_agent*.md"))
    assert not (
        tmp_path / ".opencode" / "skill" / "openphysics-orchestrator--calculator"
    ).exists()


@pytest.mark.parametrize(
    "description",
    [
        "`backtick opens a guide reference.",
        "!tag",
        "@reserved",
        "- leading item",
        "yes",
        "null",
        "123",
        "2026-09-02",
        "multi\nline\n",
        "Tool: does things",
        # A one-line block literal's single trailing newline: lost on a plain
        # scalar, and enough to turn a magic word into a bool or a null.
        "Read before the first call\n",
        "true\n",
        "null\n",
        "123\n",
    ],
)
def test_skill_frontmatter_round_trips_an_adversarial_description(description: str) -> None:
    """A skill whose frontmatter fails to parse is dropped silently at load, and
    one whose `name` reads back as a non-string never keys the registry."""
    out = format_skill_md(name="openphysics-x", description=description, body="b")
    front = yaml.safe_load(out[4:].partition("\n---\n")[0])
    assert front["name"] == "openphysics-x"
    assert isinstance(front["description"], str)
    assert front["description"] == description


def test_format_skill_md_quotes_yaml_special_chars() -> None:
    out = format_skill_md(
        name="openphysics-x", description="Tool: does things", body="b"
    )
    assert 'description: "Tool: does things"' in out
    assert yaml.safe_load(out[4:].partition("\n---\n")[0]) == {
        "name": "openphysics-x",
        "description": "Tool: does things",
    }
    assert out.rstrip().endswith("b")


def test_standalone_render_is_the_bytes_the_writer_produces(tmp_path: Path) -> None:
    """``format_standalone_skill_content`` is what the upgrade drift guard reads;
    it has to be the same render path the write loop uses."""
    from openphysics.skills import SkillCompositor, load_builtin_source_library
    from openphysics.skills.composer import known_tool_ids

    from openphysics.adapters.generate import _compose_state_for_harness

    staff, capabilities = _staff()
    # The write loop composes with the render harness set; the skill-reference
    # tokens carry the on-disk path only under that state, so the comparison
    # bundle must be composed the same way.
    composition = SkillCompositor(
        load_builtin_source_library(), known_tool_ids=known_tool_ids()
    ).compose(
        staff, capabilities, compose_state=_compose_state_for_harness(None, "opencode")
    )
    bundle = next(
        b for b in composition.bundles if getattr(b, "capability_id", None) == "mathematica"
    )
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))

    written = (
        tmp_path / ".opencode" / "skill" / "openphysics-mathematica" / "SKILL.md"
    ).read_text(encoding="utf-8")
    assert OpenCodeAdapter().format_standalone_skill_content(bundle) == written


def test_a_staff_bundle_has_no_standalone_render() -> None:
    from openphysics.skills import SkillCompositor, load_builtin_source_library
    from openphysics.skills.composer import known_tool_ids

    staff, capabilities = _staff()
    composition = SkillCompositor(
        load_builtin_source_library(), known_tool_ids=known_tool_ids()
    ).compose(staff, capabilities)
    staff_bundle = next(b for b in composition.bundles if b.bundle_kind == "staff")
    assert OpenCodeAdapter().format_standalone_skill_content(staff_bundle) is None


def test_stale_skill_dirs_are_swept_and_user_skills_are_preserved(tmp_path: Path) -> None:
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))

    skills = tmp_path / ".opencode" / "skill"
    ghost = skills / "openphysics-ghost"
    ghost.mkdir(parents=True)
    (ghost / "SKILL.md").write_text("stale\n", encoding="utf-8")
    mine = skills / "my-own-skill"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text("mine\n", encoding="utf-8")

    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))

    assert not ghost.exists()
    assert (mine / "SKILL.md").is_file()
    assert (skills / "openphysics-mathematica" / "SKILL.md").is_file()


def test_a_stale_skill_dir_holding_a_subdirectory_keeps_it(tmp_path: Path) -> None:
    """A rendered skill directory holds one ``SKILL.md``, so anything else in one
    is a user's. The sweep unlinks the regular file — which is what stops
    OpenCode discovering the retired skill — leaves the rest, and leaves the
    directory, rather than swallowing the errors and reporting nothing."""
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))

    skills = tmp_path / ".opencode" / "skill"
    ghost = skills / "openphysics-ghost"
    nested = ghost / "notes"
    nested.mkdir(parents=True)
    (nested / "kept.md").write_text("mine\n", encoding="utf-8")
    (ghost / "SKILL.md").write_text("stale\n", encoding="utf-8")

    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))

    assert not (ghost / "SKILL.md").exists()
    assert (nested / "kept.md").read_text(encoding="utf-8") == "mine\n"
    assert ghost.is_dir()

    from openphysics.providers.opencode import readiness

    rows = readiness.readiness_checks(
        tmp_path, provider_name="opencode", env={"HOME": str(tmp_path), "PATH": ""}
    )
    skills_row = next(row for row in rows if row.id == "opencode_skills")
    assert skills_row.status == "warning"
    assert "openphysics-ghost" in skills_row.message


def test_skills_render_is_idempotent(tmp_path: Path) -> None:
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))
    skill = tmp_path / ".opencode" / "skill" / "openphysics-mathematica" / "SKILL.md"
    before = skill.read_text(encoding="utf-8")
    check_idempotent(
        tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",)
    )
    assert skill.read_text(encoding="utf-8") == before

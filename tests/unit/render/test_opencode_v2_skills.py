"""OpenCode 2 skills: the ``@`` mention in every note that names an invocation.

OpenCode 2 registers no slash command for a skill; a user loads one with
``@<skill-id>``, which ``permission.skill`` does not gate. The skill files
stay where they are on both majors (``.opencode/skill/`` stays discovered);
the notes and the prefix follow the major.
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from openphysics.adapters import regenerate
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers.opencode import OpenCodeAdapter


pytestmark = pytest.mark.opencode_major(2)


def _render(tmp_path: Path):
    config = copy.deepcopy(DEFAULT_CONFIG)
    result = regenerate(
        tmp_path,
        staff=config["staff"],
        capabilities=config["capabilities"],
        harnesses=("opencode",),
    )
    return result.per_harness["opencode"].targets


def test_the_prefix_is_the_mention() -> None:
    adapter = OpenCodeAdapter()
    assert adapter.skill_command_prefix == "@"
    assert adapter.capabilities().skill_command_prefix == "@"


def test_the_capability_note_names_the_mention() -> None:
    notes = OpenCodeAdapter().capabilities().notes
    visibility = next(note for note in notes if note.startswith("Role-scoped skill"))
    assert visibility.endswith(
        "The rows scope what an agent reaches on its own: a user who types "
        "@<stem> loads the skill as a mention, which permission.skill does not "
        "gate, so a user who names a guide gets it."
    )


def test_each_standalone_skill_note_names_its_mention(tmp_path: Path) -> None:
    targets = [
        t for t in _render(tmp_path)
        if t.target_id.startswith("opencode.skill.") and t.destination.endswith("SKILL.md")
    ]
    assert targets
    for target in targets:
        stem = Path(target.destination).parent.name
        assert (
            f"A user loads it as the mention @{stem} as well; the mention inlines "
            "this body instead of calling the skill tool, so permission.skill does "
            "not gate it."
        ) in target.compatibility_notes


def test_the_persona_skill_and_the_agents_carry_the_opencode_2_notes(tmp_path: Path) -> None:
    targets = _render(tmp_path)
    persona = [t for t in targets if t.target_id.startswith("opencode.main_skill.")]
    assert persona
    for target in persona:
        stem = target.target_id.removeprefix("opencode.main_skill.")
        assert target.compatibility_notes[0] == (
            f"OpenCode skill at .opencode/skill/{stem}/SKILL.md, and the mention "
            f"@{stem}; the main session invokes it to take its role."
        )
    agents = [t for t in targets if t.target_id.startswith("opencode.agent.")]
    notes = {note for t in agents for note in t.compatibility_notes}
    assert (
        "Selectable by name through the subagent tool; OpenCode 2 reloads agent "
        "files when they change, so a recompose applies to the next turn."
    ) in notes
    assert (
        "mode: primary is what makes the persona selectable; OpenCode 2 migrates "
        "the frontmatter and keeps it."
    ) in notes

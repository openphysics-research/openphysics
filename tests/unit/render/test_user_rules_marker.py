"""The USER RULES region in user-project root guidance files.

Both harness adapters seed a durable, user-owned USER RULES region when they
first create a project-root guidance file (CLAUDE.md for Claude Code, AGENTS.md
for Codex). The region sits OUTSIDE the adapter's managed block, so regeneration
never clobbers it and user rules placed there survive ``openphysics upgrade``
(portability.md §"User-Project AGENTS.md / CLAUDE.md").
"""

from __future__ import annotations

import copy
from pathlib import Path

from openphysics.adapters import regenerate
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers.root_guidance import (
    USER_RULES_MARKER,
    user_rules_seed,
)


def _staff_with_subagents() -> tuple[list[dict], dict]:
    config = copy.deepcopy(DEFAULT_CONFIG)
    main = [m for m in config["staff"] if m.get("slot") == "main"]
    staff = main + [
        {
            "uid": "sub-calculator",
            "slot": "subagent",
            "enabled": True,
            "roles": ["calculator"],
            "model": None,
            "effort": None,
        }
    ]
    return staff, config["capabilities"]


def test_user_rules_seed_carries_the_marker() -> None:
    seed = user_rules_seed()
    assert USER_RULES_MARKER in seed


def test_claude_md_seeds_user_rules_region(tmp_path: Path) -> None:
    staff, capabilities = _staff_with_subagents()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("claude_code",))

    text = (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")
    assert USER_RULES_MARKER in text
    # Seeded OUTSIDE the managed import block.
    assert "openphysics: managed import" in text
    assert text.index(USER_RULES_MARKER) < text.index("openphysics: managed import")


def test_codex_agents_md_seeds_user_rules_region(tmp_path: Path) -> None:
    staff, capabilities = _staff_with_subagents()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))

    text = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert USER_RULES_MARKER in text
    # Seeded OUTSIDE the managed guidance block.
    assert "openphysics: managed guidance" in text
    assert text.index(USER_RULES_MARKER) < text.index("openphysics: managed guidance")


def test_region_is_seeded_once_and_survives_claude_regeneration(tmp_path: Path) -> None:
    staff, capabilities = _staff_with_subagents()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("claude_code",))
    claude_md = tmp_path / "CLAUDE.md"

    user_rule = "Never delete calculations without review."
    seeded = claude_md.read_text(encoding="utf-8")
    claude_md.write_text(
        seeded.replace(USER_RULES_MARKER + "\n", USER_RULES_MARKER + "\n" + user_rule + "\n", 1),
        encoding="utf-8",
    )

    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("claude_code",))
    after = claude_md.read_text(encoding="utf-8")
    assert after.count(USER_RULES_MARKER) == 1  # not re-seeded
    assert user_rule in after  # user text preserved


def test_user_text_in_region_survives_codex_regeneration(tmp_path: Path) -> None:
    staff, capabilities = _staff_with_subagents()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))
    agents_md = tmp_path / "AGENTS.md"

    user_rule = "Prefer SI units in all reports."
    seeded = agents_md.read_text(encoding="utf-8")
    agents_md.write_text(
        seeded.replace(USER_RULES_MARKER + "\n", USER_RULES_MARKER + "\n" + user_rule + "\n", 1),
        encoding="utf-8",
    )

    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))
    after = agents_md.read_text(encoding="utf-8")
    assert after.count(USER_RULES_MARKER) == 1
    assert user_rule in after
    # The managed block still refreshed alongside the preserved user region.
    assert "openphysics: managed guidance" in after

"""The subagent skills block: the curated catalog a subagent acts from.

Runs against the shipped library — the `readers` declarations are authored
state, so the assertions double as wiring pins for the shipped reader sets.
"""

from __future__ import annotations

import copy

from openphysics.project import DEFAULT_CONFIG
from openphysics.skills import ComposeState, load_builtin_source_library
from openphysics.skills.compositor import compose_instruction_bundles


def _compose(state: ComposeState):
    staff = [
        {"uid": "m", "slot": "main", "enabled": True, "roles": ["assistant"],
         "model": None, "effort": None},
        {"uid": "c", "slot": "subagent", "enabled": True, "roles": ["coder"],
         "model": None, "effort": None},
        {"uid": "u", "slot": "subagent", "enabled": True, "roles": ["curator"],
         "model": None, "effort": None},
    ]
    result = compose_instruction_bundles(
        load_builtin_source_library(),
        staff,
        copy.deepcopy(DEFAULT_CONFIG)["capabilities"],
        compose_state=state,
    )
    assert result.ok is True, [
        d.message for d in result.diagnostics if d.severity == "error"
    ]
    return {b.bundle_id: b for b in result.bundles}


def test_subagent_bundles_carry_their_reader_set_guides() -> None:
    bundles = _compose(ComposeState())
    coder = bundles["staff.coder"].body
    assert "## Skills" in coder
    for stem in (
        "openphysics-performance",
        "openphysics-pde-solvers",
        "openphysics-parallel-codes",
        "openphysics-amplitudes-toolchain",
        "openphysics-wl-package",
        "openphysics-raise-flag",
    ):
        assert f"the `{stem}` skill" in coder
    # Summaries ride along as the when-to-read line.
    assert "read when a run's cost, not its correctness, is the problem" in coder

    # The curator reads only raise_flag; main-only guides never leak in.
    curator = bundles["staff.curator"].body
    assert "the `openphysics-raise-flag` skill" in curator
    assert "openphysics-performance" not in curator
    assert "openphysics-wizard" not in curator


def test_mains_carry_no_skills_block() -> None:
    bundles = _compose(ComposeState())
    assert "## Skills" not in bundles["staff.assistant"].body


def test_skills_block_addresses_follow_the_harness() -> None:
    bundles = _compose(ComposeState(state={"state.harness": "claude_code"}))
    coder = bundles["staff.coder"].body
    assert "(`.claude/skills/openphysics-performance/SKILL.md`)" in coder

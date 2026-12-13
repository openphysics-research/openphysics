"""Who reads the Critic's verdicts back, and who judges a file.

`comm.get_judgments` is the read half of the judgment channel: the four author
roles read their own target's standing verdicts, and the two mains read a
target they hold no brief for — which is where a blocked target's cause lives.
A Critic is not among them: its own worklist carries the same set, split into
what it must judge this round and what stands.

Pinned at the composed-bundle level (`composed_tool_ids`), the surface a role
actually sees.
"""

from __future__ import annotations

import pytest

from openphysics.skills import compose_instruction_bundles, load_builtin_source_library

READ_TOOL = "comm.get_judgments"
FILE_JUDGE_TOOL = "comm.judge_file"

#: The roles the read is granted to: the four authors and the two mains.
READERS = ("writer", "coder", "calculator", "digester", "orchestrator", "assistant")


def _entry(uid: str, slot: str, roles: list[str]) -> dict:
    return {"uid": uid, "slot": slot, "enabled": True, "roles": roles,
            "model": None, "effort": None}


def _bundle_tools(role_id: str) -> set[str]:
    library = load_builtin_source_library()
    meta = library.get_role_metadata(role_id)
    # A critic is induced by staffing its author (composer Rule 7).
    staffed = meta.reviews if (meta and meta.reviews) else role_id
    main = bool(meta and meta.must_be_main)
    staff: list[dict] = [_entry("main", "main", ["orchestrator"])]
    if main:
        if role_id != "orchestrator":
            staff.append(_entry(f"main-{role_id}", "main", [role_id]))
    else:
        staff.append(_entry(f"sub-{staffed}", "subagent", [staffed]))
    result = compose_instruction_bundles(library, staff, {}, running_server_tool_ids=None)
    bundle = next(
        b for b in result.bundles if b.bundle_kind == "staff" and b.role_id == role_id
    )
    return set(bundle.composed_tool_ids)


@pytest.mark.parametrize("role_id", READERS)
def test_the_readers_hold_the_judgment_read(role_id: str) -> None:
    assert READ_TOOL in _bundle_tools(role_id), (
        f"{role_id} must hold {READ_TOOL}: without it a compacted brief's "
        "verdicts reach no surface it can read"
    )


@pytest.mark.parametrize(
    "role_id",
    ("writer-critic", "coder-critic", "digester-critic", "calculator-critic",
     "curator"),
)
def test_a_critic_does_not_hold_the_judgment_read(role_id: str) -> None:
    assert READ_TOOL not in _bundle_tools(role_id)


def test_the_calculator_critic_can_judge_a_file(project_root=None) -> None:
    """A Calculator's stray write-up file is a product — the location table
    decides, not the role — so its Critic must be able to clear it."""
    assert FILE_JUDGE_TOOL in _bundle_tools("calculator-critic")

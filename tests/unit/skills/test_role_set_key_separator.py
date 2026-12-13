"""Role-set key separator invariant (#64).

Roles join into a role-set key with ``--`` (double hyphen). Role ids are
kebab-case with each ``-`` between alphanumerics — no ``--`` substring, no
leading/trailing ``-`` — so a composed key splits back into its roles
unambiguously on ``--``, even though the runtime resolves keys by opaque match
against the manifest. The separator is hyphen-only, so the key clears all three
charset-constrained surfaces it reaches: the on-disk adapter filename, the
Claude Code subagent name (which admits only lowercase letters and hyphens),
and the HTTP ``role`` query value.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openphysics.skills.compositor import StaffMember, role_set_key
from openphysics.skills.scaffolding import ScaffoldError, scaffold_capability, scaffold_role


def test_role_set_key_joins_roles_with_double_hyphen() -> None:
    # Single role: no separator.
    assert role_set_key(["calculator"]) == "calculator"
    # Composed: roles joined with '--', the single '-' inside each id untouched.
    assert role_set_key(["calculator", "coder"]) == "calculator--coder"
    assert (
        role_set_key(["calculator-critic", "coder-critic"])
        == "calculator-critic--coder-critic"
    )


def test_composed_key_splits_unambiguously_on_double_hyphen() -> None:
    # The reversibility the separator buys: a kebab id never contains '--', so a
    # split on '--' recovers the exact roles even when each id contains '-'.
    key = role_set_key(["calculator-critic", "coder-critic"])
    assert key.split("--") == ["calculator-critic", "coder-critic"]


def test_staff_member_name_and_bundle_id_carry_the_separator() -> None:
    member = StaffMember(
        uid="u1", slot="subagent", enabled=True, roles=("calculator", "coder")
    )
    assert member.role_set_key == "calculator--coder"
    assert member.bundle_id == "staff.calculator--coder"
    # The agent name (Claude Code subagent `name:`) is hyphen-only, so it is a
    # valid Claude Code subagent name.
    assert member.name == "openphysics-calculator--coder"


def test_scaffold_role_rejects_disallowed_role_ids(tmp_path: Path) -> None:
    # A '--' substring would make a composed key ambiguous, so it is forbidden in
    # role ids; '_' is reserved for the snake_case capability namespace.
    with pytest.raises(ScaffoldError):
        scaffold_role("calc--coder", source_root=tmp_path)
    with pytest.raises(ScaffoldError):
        scaffold_role("calc_coder", source_root=tmp_path)
    # A trailing '-' would also break the join boundary.
    with pytest.raises(ScaffoldError):
        scaffold_role("trailing-", source_root=tmp_path)
    # A well-formed kebab id scaffolds fine.
    written = scaffold_role("my-role", source_root=tmp_path)
    assert written.exists()


def test_scaffold_capability_still_allows_underscore(tmp_path: Path) -> None:
    # Capability ids are a distinct snake_case namespace, not part of a role-set
    # key, so '_' stays legal there.
    written = scaffold_capability("my_capability", source_root=tmp_path)
    assert written.exists()


def test_role_schema_pattern_forbids_double_hyphen_and_underscore() -> None:
    schema_path = (
        Path(__file__).resolve().parents[3]
        / "src"
        / "openphysics"
        / "skill-source"
        / "schemas"
        / "skill-block-role.schema.json"
    )
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    # Each '-' must sit between alphanumerics: no '--', no leading/trailing '-',
    # no '_'.
    assert schema["properties"]["role_id"]["pattern"] == "^[a-z]([a-z0-9]|-[a-z0-9])*$"
    assert (
        schema["properties"]["block_id"]["pattern"]
        == "^role\\.[a-z]([a-z0-9]|-[a-z0-9])*$"
    )

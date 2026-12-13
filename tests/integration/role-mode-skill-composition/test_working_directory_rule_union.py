"""`working_directory_discipline` reaches a composed member by role-set union.

The fragment asserts that every artifact a report cites lives in, and was run
from, the brief's `record_directory`. That is true only for roles holding a
`record_directory`, so it was removed from the four scratch-family role files
(analyst, reviewer, digester, digester-critic).

A composed `calculator--digester` still needs it: that member *does* hold the calc
working directories. Nothing gates the fragment for it — the compositor unions each
member's per-section fragment lists across its roles, so the rule arrives through
`calculator.md`. This test pins that mechanism, which the removal decision rests
on; without it the claim is reasoned rather than verified.
"""

from __future__ import annotations

from openphysics.skills import (
    compose_instruction_bundles,
    load_builtin_source_library,
)


# The rendered sentence, not the fragment id — the bundle carries composed prose.
_RULE = "Use the `shared_directory` and `record_directory` your brief assigns"


def _entry(uid: str, slot: str, roles: list[str]) -> dict:
    return {
        "uid": uid,
        "slot": slot,
        "enabled": True,
        "roles": roles,
        "model": None,
        "effort": None,
    }


def _bundle_for_roles(result, roles: set[str]):
    for bundle in result.bundles:
        if bundle.bundle_kind == "staff" and set(bundle.roles or ()) == roles:
            return bundle
    available = [
        sorted(b.roles or ()) for b in result.bundles if b.bundle_kind == "staff"
    ]
    raise AssertionError(f"No staff bundle for {sorted(roles)}; have {available}")


def _compose(*members: dict):
    library = load_builtin_source_library()
    return compose_instruction_bundles(library, list(members), {})


def test_composed_calculator_digester_keeps_the_working_directory_rule() -> None:
    result = _compose(
        _entry("main", "main", ["orchestrator"]),
        _entry("sub", "subagent", ["calculator", "digester"]),
    )
    bundle = _bundle_for_roles(result, {"calculator", "digester"})

    assert _RULE in bundle.body, (
        "a composed calculator--digester must keep the working-directory rule via "
        "its calculator role; the union is what makes removing it from digester.md safe"
    )


def test_bare_digester_does_not_carry_the_working_directory_rule() -> None:
    """The other half of the same decision: alone, the Digester is scratch-family."""
    result = _compose(
        _entry("main", "main", ["orchestrator"]),
        _entry("sub", "subagent", ["digester"]),
    )
    bundle = _bundle_for_roles(result, {"digester"})

    assert _RULE not in bundle.body

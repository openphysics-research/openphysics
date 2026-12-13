"""Three sentences the composed bundles carry, pinned where they compose.

The mains' Dispatching section opens by requiring the dispatch skill before a
brief is written: the brief tool's payload contract reads as a complete
specification of a brief, and the skill is what says what a brief should and
should not hold.

The judgment rule composes into all four Critics; one sentence of it, on where
a stronger result of the Critic's own goes, is true of the Calculator-Critic
alone and composes only into the bundles that hold it. The rule on Critic
feedback closes, in the bundles that hold the Calculator, on verifying such a
result before emitting it.
"""

from __future__ import annotations

import re

import pytest

from openphysics.skills import compose_instruction_bundles, load_builtin_source_library


def _entry(uid: str, slot: str, roles: list[str]) -> dict:
    return {"uid": uid, "slot": slot, "enabled": True, "roles": roles,
            "model": None, "effort": None}


_STAFF = [
    _entry("main-orchestrator", "main", ["orchestrator"]),
    _entry("main-assistant", "main", ["assistant"]),
    _entry("sub-calculator", "subagent", ["calculator"]),
    _entry("sub-coder", "subagent", ["coder"]),
    _entry("sub-writer", "subagent", ["writer"]),
    _entry("sub-digester", "subagent", ["digester"]),
]


@pytest.fixture(scope="module")
def bundles() -> dict[str, str]:
    library = load_builtin_source_library()
    result = compose_instruction_bundles(library, _STAFF, {}, running_server_tool_ids=None)
    return {
        bundle.role_id: str(bundle.body)
        for bundle in result.bundles
        if bundle.bundle_kind == "staff"
    }


_DISPATCH_FIRST_SENTENCES = re.compile(
    r"^You are required to read \S.* before you write a brief\. It covers how a "
    r"brief is written and how a target's loop runs, round by round\."
)


@pytest.mark.parametrize("role_id", ("orchestrator", "assistant"))
def test_the_dispatching_section_opens_by_requiring_the_skill(
    bundles: dict[str, str], role_id: str
) -> None:
    lines = bundles[role_id].splitlines()
    heading = lines.index("### Dispatching")
    first = next(line for line in lines[heading + 1:] if line.strip())
    assert _DISPATCH_FIRST_SENTENCES.match(first), first
    assert "dispatch-workflow" in first or "dispatch_workflow" in first


_STRONGER_RESULT = (
    "Where your own derivation gives a stronger result than the product "
    "states, put that result here with where its derivation is recorded, and "
    "name it in your report's summary."
)


def test_the_calculator_critic_is_told_where_a_stronger_result_goes(
    bundles: dict[str, str],
) -> None:
    """The sentence closes the `suggested_diff` bullet of the judgment rule."""
    assert (
        "deliverable by deliverable. " + _STRONGER_RESULT + "\n"
    ) in bundles["calculator-critic"]


@pytest.mark.parametrize("role_id", ("coder-critic", "writer-critic", "digester-critic"))
def test_no_other_critic_carries_the_stronger_result_sentence(
    bundles: dict[str, str], role_id: str
) -> None:
    body = bundles[role_id]
    assert "deliverable by deliverable.\n" in body
    assert "stronger result" not in body


# A staff with composed authors, each inducing a composed Critic: two of the
# induced Critics hold the Calculator-Critic, one does not.
_COMPOSED_STAFF = [
    *_STAFF,
    _entry("sub-calculator-coder", "subagent", ["calculator", "coder"]),
    _entry("sub-calculator-digester", "subagent", ["calculator", "digester"]),
    _entry("sub-coder-writer", "subagent", ["coder", "writer"]),
]


@pytest.fixture(scope="module")
def composed_bundles() -> dict[str, str]:
    """Staff bundles keyed by role-set key."""
    library = load_builtin_source_library()
    result = compose_instruction_bundles(
        library, _COMPOSED_STAFF, {}, running_server_tool_ids=None
    )
    return {
        "--".join(bundle.roles): str(bundle.body)
        for bundle in result.bundles
        if bundle.bundle_kind == "staff"
    }


@pytest.mark.parametrize(
    "key", ("calculator-critic--coder-critic", "calculator-critic--digester-critic")
)
def test_a_composed_critic_holding_the_calculator_critic_carries_the_sentence(
    composed_bundles: dict[str, str], key: str
) -> None:
    assert (
        "deliverable by deliverable. " + _STRONGER_RESULT + "\n"
    ) in composed_bundles[key]


def test_a_composed_critic_without_the_calculator_critic_does_not(
    composed_bundles: dict[str, str],
) -> None:
    body = composed_bundles["coder-critic--writer-critic"]
    assert "deliverable by deliverable.\n" in body
    assert "stronger result" not in body


_VERIFY_A_STRONGER_RESULT = (
    "Treat a stronger result the Critic derived the same way: verify it by "
    "your own derivation before you emit it."
)


def test_the_calculator_is_told_to_verify_a_stronger_result_of_the_critic(
    composed_bundles: dict[str, str],
) -> None:
    """The sentence closes the rule on Critic feedback, in the Calculator's
    bundle and in every composed author that holds the Calculator, and in no
    other staff bundle."""
    carriers = {
        key for key, body in composed_bundles.items()
        if _VERIFY_A_STRONGER_RESULT in body
    }
    assert carriers == {"calculator", "calculator--coder", "calculator--digester"}
    for key in carriers:
        assert (
            "Correctness outranks approval. " + _VERIFY_A_STRONGER_RESULT + "\n"
        ) in composed_bundles[key]
    for key in ("coder", "writer", "coder--writer"):
        assert "Correctness outranks approval.\n" in composed_bundles[key]

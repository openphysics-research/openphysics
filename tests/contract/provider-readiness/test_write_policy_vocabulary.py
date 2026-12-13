"""Every adapter-emitted ``write_policy`` is a declared ``WritePolicy`` member.

``portability.md`` § "Render Targets" enumerates exactly four values. A
render target carrying anything else is invalid for a consumer that switches
on the policy, and the ``Literal`` annotation does not enforce it at runtime.
"""

from __future__ import annotations

import ast
import typing
from pathlib import Path

from openphysics.providers.base import WritePolicy


_ADAPTER_SOURCES = (
    "src/openphysics/providers/codex.py",
    "src/openphysics/providers/claude_code/adapter.py",
)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def test_declared_write_policy_matches_the_contract() -> None:
    assert set(typing.get_args(WritePolicy)) == {
        "overwrite",
        "merge",
        "manual",
        "unavailable",
    }


def test_adapters_emit_only_declared_write_policies() -> None:
    allowed = set(typing.get_args(WritePolicy))
    offenders: list[str] = []

    for relative in _ADAPTER_SOURCES:
        path = _repo_root() / relative
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.keyword) or node.arg != "write_policy":
                continue
            value = node.value
            if not isinstance(value, ast.Constant) or not isinstance(value.value, str):
                continue
            if value.value not in allowed:
                offenders.append(f"{relative}:{value.lineno} {value.value!r}")

    assert not offenders, (
        "Render targets must carry a declared WritePolicy member; found "
        + ", ".join(offenders)
    )

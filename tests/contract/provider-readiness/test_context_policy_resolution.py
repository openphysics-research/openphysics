"""``resolve_context_policy`` is an adapter responsibility.

`architecture.md` § "Provider adapters" and `portability.md` § "Adapter
Responsibilities" both list it: map a provider-independent context policy to
provider-native spawn or prompt behavior. The declarative
``capabilities().context_policies`` map reports compatibility but performs no
mapping, so the resolver reads from it rather than restating it.
"""

from __future__ import annotations

import pytest

from openphysics.providers.base import (
    _CONTEXT_POLICY_LADDER,
    _degrade_context_policy,
)
from openphysics.providers.claude_code.adapter import ClaudeCodeAdapter
from openphysics.providers.codex import CodexAdapter


_GENERIC_POLICIES = ("fresh", "inherit_minimal", "inherit_full", "resume_existing")


def _adapters():
    return [ClaudeCodeAdapter(), CodexAdapter()]


@pytest.mark.parametrize("adapter", _adapters(), ids=lambda a: a.provider_name)
def test_every_generic_policy_resolves(adapter) -> None:
    declared = adapter.capabilities().context_policies
    for policy in _GENERIC_POLICIES:
        resolved = adapter.resolve_context_policy(policy)
        assert resolved["requested"] == policy
        # The resolver reports exactly what the adapter declares — one source
        # of truth, so the two surfaces cannot drift apart.
        assert resolved["status"] == declared[policy]
        assert resolved["effective"] in _GENERIC_POLICIES


@pytest.mark.parametrize("adapter", _adapters(), ids=lambda a: a.provider_name)
def test_exact_and_approximate_policies_run_as_requested(adapter) -> None:
    for policy in _GENERIC_POLICIES:
        resolved = adapter.resolve_context_policy(policy)
        if resolved["status"] in {"exact", "approximate"}:
            assert resolved["effective"] == policy
            assert resolved["notes"] == []


@pytest.mark.parametrize("adapter", _adapters(), ids=lambda a: a.provider_name)
def test_degraded_policy_names_what_actually_runs(adapter) -> None:
    """A policy the harness cannot express degrades to one it can, and says so."""
    for policy in _GENERIC_POLICIES:
        resolved = adapter.resolve_context_policy(policy)
        if resolved["status"] in {"exact", "approximate"}:
            continue
        assert resolved["effective"] is not None
        assert resolved["notes"], (
            f"{adapter.provider_name} degraded {policy!r} silently; the "
            "degradation must be surfaced."
        )


@pytest.mark.parametrize("adapter", _adapters(), ids=lambda a: a.provider_name)
def test_undeclared_policy_is_invalid(adapter) -> None:
    resolved = adapter.resolve_context_policy("no-such-policy")
    assert resolved["status"] == "invalid"
    assert resolved["effective"] is None


@pytest.mark.parametrize("adapter", _adapters(), ids=lambda a: a.provider_name)
def test_resume_existing_is_advisory_terminal(adapter) -> None:
    """`portability.md` § "Context Policy": `resume_existing` resolves to the
    continuation update-check protocol, not to a provider-side thread. Declared
    at any status it runs as itself — `advisory_only` is its fully-honored
    state, so it never degrades into the inherit family."""
    resolved = adapter.resolve_context_policy("resume_existing")
    assert resolved["status"] == adapter.capabilities().context_policies["resume_existing"]
    assert resolved["effective"] == "resume_existing"
    assert any("update-check protocol" in note for note in resolved["notes"]), resolved["notes"]


def test_no_policy_degrades_into_resume_existing() -> None:
    """`resume_existing` is not a degradation target either: an inherit-family
    request never substitutes thread continuity for the context it asked for."""
    declared = {
        "fresh": "exact",
        "inherit_minimal": "unsupported",
        "inherit_full": "unsupported",
        "resume_existing": "exact",
    }
    for policy in ("inherit_full", "inherit_minimal"):
        assert _degrade_context_policy(policy, declared) == "fresh"
    assert "resume_existing" not in _CONTEXT_POLICY_LADDER


def test_weak_inherit_full_still_degrades_down_the_inherit_ladder() -> None:
    """The inherit family's degradation is untouched by the `resume_existing`
    carve-out: `inherit_full` a harness cannot fork still lands on
    `inherit_minimal`."""
    declared = {
        "fresh": "exact",
        "inherit_minimal": "approximate",
        "inherit_full": "advisory_only",
        "resume_existing": "advisory_only",
    }
    assert _degrade_context_policy("inherit_full", declared) == "inherit_minimal"


@pytest.mark.parametrize("adapter", _adapters(), ids=lambda a: a.provider_name)
def test_fresh_always_has_an_effective_policy(adapter) -> None:
    """``fresh`` is the floor: starting on ambient instructions alone asks
    nothing of the harness, so it always resolves to something runnable."""
    assert adapter.resolve_context_policy("fresh")["effective"] == "fresh"

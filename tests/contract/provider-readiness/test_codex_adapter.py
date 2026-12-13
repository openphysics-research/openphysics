"""Contract tests for the Codex provider adapter.

Pins the per-bundle instruction-visibility ratings the composition diagnostic
reads via ``resolve_instruction_visibility``. Each rating follows the delivery
mechanism: a subagent role ships as ``.codex/agents/<name>.toml`` carrying
role-scoped ``developer_instructions``, and a capability ships as a natively
discovered ``.codex/skills`` SKILL.md — both ``exact``; the main bundle rides
the workspace-wide ``AGENTS.md`` managed block — ``advisory_only``.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.providers.codex import CodexAdapter


def test_resolve_visibility_staff_subagent_is_exact(tmp_path: Path) -> None:
    adapter = CodexAdapter(codex_home=tmp_path / "codex_home")

    class _FakeVis:
        bundle_id = "staff.curator"
        member_slot = "subagent"

    result = adapter.resolve_instruction_visibility(_FakeVis())
    assert result["status"] == "exact"


def test_resolve_visibility_staff_main_is_advisory(tmp_path: Path) -> None:
    adapter = CodexAdapter(codex_home=tmp_path / "codex_home")

    class _FakeVis:
        bundle_id = "staff.orchestrator"
        member_slot = "main"

    result = adapter.resolve_instruction_visibility(_FakeVis())
    assert result["status"] == "advisory_only"


def test_resolve_visibility_capability_is_exact(tmp_path: Path) -> None:
    adapter = CodexAdapter(codex_home=tmp_path / "codex_home")

    class _FakeVis:
        bundle_id = "capability.symbolic_algebra"
        member_slot = None

    result = adapter.resolve_instruction_visibility(_FakeVis())
    assert result["status"] == "exact"


def test_resolve_visibility_unknown_namespace_is_approximate(tmp_path: Path) -> None:
    adapter = CodexAdapter(codex_home=tmp_path / "codex_home")

    class _FakeVis:
        bundle_id = "mystery.thing"
        member_slot = None

    result = adapter.resolve_instruction_visibility(_FakeVis())
    assert result["status"] == "approximate"


# ── resolve_model_effort ─────────────────────────────────────────────────────


def _staffing() -> list[dict]:
    return [
        {"uid": "main-1", "slot": "main", "roles": ["orchestrator"], "model": None, "effort": None},
        {
            "uid": "sub-1",
            "slot": "subagent",
            "roles": ["calculator"],
            "model": "gpt-5.5",
            "effort": "high",
        },
    ]


def test_resolve_model_effort_subagent_is_exact(tmp_path: Path) -> None:
    """A subagent's model and effort are written into its custom-agent file
    (``model`` / ``model_reasoning_effort``), which Codex reads at spawn."""
    result = CodexAdapter(codex_home=tmp_path / "codex_home").resolve_model_effort(_staffing())
    assert result["sub-1"]["model"]["status"] == "exact"
    assert result["sub-1"]["model"]["requested"] == "gpt-5.5"
    assert result["sub-1"]["effort"]["status"] == "exact"
    assert result["sub-1"]["effort"]["requested"] == "high"


def test_resolve_model_effort_main_is_advisory(tmp_path: Path) -> None:
    """The main slot runs in the user's own Codex session; OpenPhysics sets
    neither its model nor its effort."""
    result = CodexAdapter(codex_home=tmp_path / "codex_home").resolve_model_effort(_staffing())
    assert result["main-1"]["model"]["status"] == "advisory_only"
    assert result["main-1"]["effort"]["status"] == "advisory_only"


def test_resolve_model_effort_tolerates_legacy_role_keyed_shape(tmp_path: Path) -> None:
    legacy = {
        "calculator": {"assignment": "subagent", "model": "gpt-5.5", "effort": "high"},
        "orchestrator": {"assignment": "main"},
    }
    result = CodexAdapter(codex_home=tmp_path / "codex_home").resolve_model_effort(legacy)
    assert result["calculator"]["slot"] == "subagent"
    assert result["calculator"]["model"]["status"] == "exact"
    assert result["orchestrator"]["model"]["status"] == "advisory_only"

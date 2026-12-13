"""Model-catalog invariants: the staffing dropdowns never betray a pick.

`openphysics.providers.model_catalog` is the authoritative location for
every hand-maintained model list. These tests pin the internal consistency
between what a catalog offers and what its adapter renders — the failure
class where a dropdown candidate silently degrades on its way into the
agent definition.
"""

from __future__ import annotations

from pathlib import Path

import tomllib

from openphysics.providers.claude_code.adapter import ClaudeCodeAdapter, _resolve_model
from openphysics.providers.codex import (
    CodexAdapter,
    _render_codex_agent_toml,
    _resolve_model as _resolve_codex_model,
)
from openphysics.providers.model_catalog import (
    CATALOGS,
    CLAUDE_CODE_EFFORT_CANDIDATES,
    CLAUDE_CODE_MODEL_ALIASES,
    CLAUDE_CODE_MODEL_CANDIDATES,
    CLAUDE_CODE_STAFFING_PRESETS,
    CODEX_EFFORT_CANDIDATES,
    CODEX_MODEL_CANDIDATES,
    CODEX_MODEL_EFFORTS,
    CODEX_STAFFING_PRESETS,
)
from openphysics.skills import load_source_library
from openphysics.skills.roots import skill_source_root


def test_every_claude_candidate_survives_resolution() -> None:
    """A dropdown pick must reach the agent frontmatter as a real model.

    `inherit` is reserved for the panel's empty/default option; a candidate
    resolving to it means the offered value is silently discarded — the
    desync this suite exists to catch.
    """
    for candidate in CLAUDE_CODE_MODEL_CANDIDATES:
        resolved = _resolve_model(candidate)
        assert resolved != "inherit", (
            f"catalog candidate {candidate!r} degrades to 'inherit'"
        )
        assert resolved == CLAUDE_CODE_MODEL_ALIASES.get(candidate.lower(), candidate)


def test_alias_values_are_resolution_fixed_points() -> None:
    """Alias targets must themselves be final Claude Code model strings."""
    for source, target in CLAUDE_CODE_MODEL_ALIASES.items():
        assert _resolve_model(target) == target, (
            f"alias {source!r} -> {target!r} is not fixed under resolution"
        )


def test_claude_adapter_capabilities_pin_to_catalog(tmp_path: Path) -> None:
    adapter = ClaudeCodeAdapter(claude_home=tmp_path / ".claude")
    caps = adapter.capabilities()
    assert caps.model_candidates == list(CLAUDE_CODE_MODEL_CANDIDATES)
    assert caps.effort_candidates == list(CLAUDE_CODE_EFFORT_CANDIDATES)
    assert caps.effort_candidates_by_model == {}


def test_claude_candidate_order_is_strongest_first() -> None:
    """``staffing_presets._rank`` reads the candidate order as model strength,
    so an alias ordered below a weaker one makes a multi-role member take the
    wrong assignment. Pin the ladder the presets are written against."""
    aliases = [c for c in CLAUDE_CODE_MODEL_CANDIDATES if not c.startswith("claude-")]
    assert aliases == ["fable", "opus", "sonnet", "haiku"]


def test_claude_presets_name_only_pairs_claude_code_accepts() -> None:
    """Every preset model is a catalog candidate and every effort one Claude
    Code offers — the levels do not vary by model, so one list covers all."""
    ids = [p["id"] for p in CLAUDE_CODE_STAFFING_PRESETS]
    assert ids == ["economy", "balanced", "high_end"]
    assert CATALOGS["claude_code"]["presets"] is CLAUDE_CODE_STAFFING_PRESETS
    assert CATALOGS["claude_code"]["default_preset"] == "balanced"
    for preset in CLAUDE_CODE_STAFFING_PRESETS:
        assert preset["label"] and preset["description"]
        for role, fields in preset["assignments"].items():
            assert fields["model"] in CLAUDE_CODE_MODEL_CANDIDATES, (preset["id"], role)
            assert fields["effort"] in CLAUDE_CODE_EFFORT_CANDIDATES, (preset["id"], role)


def test_claude_presets_name_only_library_roles() -> None:
    library = load_source_library(skill_source_root())
    known = {meta.role_id for meta in library.list_role_metadata()}
    for preset in CLAUDE_CODE_STAFFING_PRESETS:
        unknown = set(preset["assignments"]) - known
        assert not unknown, f"preset {preset['id']!r} assigns unknown roles {sorted(unknown)}"
        assert preset["assignments"], preset["id"]


def test_claude_adapter_capabilities_carry_the_presets(tmp_path: Path) -> None:
    """Without this the daemon offers no presets and seeds nothing: both
    ``seed_default_staffing`` and the preset match read the capabilities."""
    caps = ClaudeCodeAdapter(claude_home=tmp_path / ".claude").capabilities()
    assert [p["id"] for p in caps.staffing_presets] == [
        p["id"] for p in CLAUDE_CODE_STAFFING_PRESETS
    ]
    assert caps.staffing_presets[1]["assignments"]["calculator"] == dict(
        CLAUDE_CODE_STAFFING_PRESETS[1]["assignments"]["calculator"]
    )


def test_catalogs_aggregate_matches_per_harness_constants() -> None:
    """The release tooling fingerprints `CATALOGS`; it must cover the lists."""
    assert CATALOGS["claude_code"]["candidates"] is CLAUDE_CODE_MODEL_CANDIDATES
    assert CATALOGS["claude_code"]["aliases"] is CLAUDE_CODE_MODEL_ALIASES
    assert CATALOGS["claude_code"]["efforts"] is CLAUDE_CODE_EFFORT_CANDIDATES
    assert CATALOGS["codex"]["candidates"] is CODEX_MODEL_CANDIDATES
    assert CATALOGS["codex"]["efforts"] is CODEX_EFFORT_CANDIDATES
    assert CATALOGS["codex"]["efforts_by_model"] is CODEX_MODEL_EFFORTS


def test_every_codex_candidate_and_custom_model_reaches_the_role_file() -> None:
    """A Codex dropdown pick must land verbatim in the role file's ``model``
    key: there is no alias map, so any transformation on the way is a desync."""
    # Removing retired convenience entries must not invalidate saved choices:
    # API-key sessions can still use GPT-5.5, and custom gateways own their IDs.
    for candidate in (*CODEX_MODEL_CANDIDATES, "gpt-5.5", "gpt-5.3-codex-spark", "custom-model"):
        assert _resolve_codex_model(candidate) == candidate
        rendered = _render_codex_agent_toml(
            name="openphysics-x",
            description="d",
            developer_instructions="body",
            model=candidate,
            effort=None,
            enabled_tools=["comm.get_brief"],
            mcp_command="/usr/bin/python3",
            mcp_args=["-m", "openphysics.mcp.server", "--project-root", "/tmp/p"],
            auto_whitelist=True,
        )
        assert tomllib.loads(rendered)["model"] == candidate


def test_codex_empty_model_is_the_inherit_choice() -> None:
    """Empty is the panel's default: the key is omitted, never written empty."""
    assert _resolve_codex_model(None) is None
    assert _resolve_codex_model("") is None


def test_codex_adapter_capabilities_pin_to_catalog(tmp_path: Path) -> None:
    caps = CodexAdapter(codex_home=tmp_path / "codex_home").capabilities()
    assert caps.model_candidates == list(CODEX_MODEL_CANDIDATES)
    assert caps.model_candidates, "Codex offers a model dropdown"
    assert caps.effort_candidates == list(CODEX_EFFORT_CANDIDATES)
    assert caps.effort_candidates, "Codex offers an effort dropdown"
    assert caps.effort_candidates_by_model == {
        model: list(levels) for model, levels in CODEX_MODEL_EFFORTS.items()
    }


def test_codex_effort_matrix_covers_every_candidate() -> None:
    """Every offered model carries its own effort list, and the list offered
    while the model is inherited is one every listed model takes — Codex
    refuses a spawn whose effort its model does not support, so an offered
    pair must never be one it refuses."""
    assert tuple(CODEX_MODEL_EFFORTS) == CODEX_MODEL_CANDIDATES
    for model, levels in CODEX_MODEL_EFFORTS.items():
        assert levels, f"{model!r} offers no effort levels"
        assert len(set(levels)) == len(levels), f"{model!r} repeats a level"
    assert CODEX_EFFORT_CANDIDATES, "no inherit-safe effort level"
    for level in CODEX_EFFORT_CANDIDATES:
        for model, levels in CODEX_MODEL_EFFORTS.items():
            assert level in levels, f"inherit-safe {level!r} is refused by {model!r}"


def test_codex_presets_name_only_pairs_codex_accepts() -> None:
    """A preset must never hand the panel a pair the spawn would refuse:
    every model is a candidate and every effort is one its model takes."""
    ids = [p["id"] for p in CODEX_STAFFING_PRESETS]
    assert len(set(ids)) == len(ids)
    assert CATALOGS["codex"]["presets"] is CODEX_STAFFING_PRESETS
    for preset in CODEX_STAFFING_PRESETS:
        assert preset["label"] and preset["description"]
        for role, fields in preset["assignments"].items():
            assert fields["model"] in CODEX_MODEL_CANDIDATES, (preset["id"], role)
            assert fields["effort"] in CODEX_MODEL_EFFORTS[fields["model"]], (preset["id"], role)


def test_codex_presets_name_only_library_roles() -> None:
    """The role ids a preset assigns are the skill library's, so a renamed or
    retired role cannot leave a preset pointing at nothing."""
    library = load_source_library(skill_source_root())
    known = {meta.role_id for meta in library.list_role_metadata()}
    for preset in CODEX_STAFFING_PRESETS:
        unknown = set(preset["assignments"]) - known
        assert not unknown, f"preset {preset['id']!r} assigns unknown roles {sorted(unknown)}"
        assert preset["assignments"], preset["id"]


def test_codex_adapter_capabilities_carry_the_presets(tmp_path: Path) -> None:
    caps = CodexAdapter(codex_home=tmp_path / "codex_home").capabilities()
    assert [p["id"] for p in caps.staffing_presets] == [p["id"] for p in CODEX_STAFFING_PRESETS]
    assert caps.staffing_presets[0]["assignments"]["calculator"] == dict(
        CODEX_STAFFING_PRESETS[0]["assignments"]["calculator"]
    )


def test_opencode_grades_a_bare_model_invalid() -> None:
    """OpenCode splits the value on `/`; a bare id names a provider with an
    empty model, which is how a Claude Code alias arrives after a switch."""
    from openphysics.providers.opencode.adapter import OpenCodeAdapter

    resolution = OpenCodeAdapter().resolve_model_effort([
        {"uid": "a", "slot": "subagent", "roles": ["scout"], "model": "opus"},
        {"uid": "b", "slot": "subagent", "roles": ["coder"], "model": "anthropic/opus"},
        {"uid": "c", "slot": "subagent", "roles": ["writer"], "model": None},
    ])
    assert resolution["a"]["model"]["status"] == "invalid"
    assert resolution["b"]["model"]["status"] == "exact"
    assert resolution["c"]["model"]["status"] == "exact"

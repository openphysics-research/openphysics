"""Tests for the v2 magic-substitution machinery."""

from __future__ import annotations

import copy
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import threading
from types import SimpleNamespace

import pytest

from openphysics.project import DEFAULT_CONFIG
from openphysics.skills import (
    compose_instruction_bundles as _compose,
    load_builtin_source_library,
    load_source_library,
)


def compose_instruction_bundles(library, staffing, capabilities, **kwargs):
    """Test wrapper: accept legacy role-keyed staffing dicts, translate to
    the v2 staff list. Orchestrator (or first 'main' role) keeps the main
    slot; every other 'main' role is demoted to a subagent so the per-role
    bundle remains addressable as ``staff.<role_id>`` in the test body."""
    if isinstance(staffing, dict):
        main_roles = sorted(
            r
            for r, c in staffing.items()
            if isinstance(c, dict) and c.get("assignment") == "main"
        )
        sub_roles = sorted(
            r
            for r, c in staffing.items()
            if isinstance(c, dict) and c.get("assignment") == "subagent"
        )
        members: list[dict] = []
        primary = None
        if main_roles:
            primary = "orchestrator" if "orchestrator" in main_roles else main_roles[0]
            members.append(
                {
                    "uid": "test-main",
                    "slot": "main",
                    "enabled": True,
                    "roles": [primary],
                    "model": staffing.get(primary, {}).get("model"),
                    "effort": staffing.get(primary, {}).get("effort"),
                }
            )
        for r in main_roles:
            if r == primary:
                continue
            cfg = staffing.get(r, {})
            members.append(
                {
                    "uid": f"test-promoted-sub-{r}",
                    "slot": "subagent",
                    "enabled": True,
                    "roles": [r],
                    "model": cfg.get("model"),
                    "effort": cfg.get("effort"),
                }
            )
        for r in sub_roles:
            cfg = staffing.get(r, {})
            members.append(
                {
                    "uid": f"test-sub-{r}",
                    "slot": "subagent",
                    "enabled": True,
                    "roles": [r],
                    "model": cfg.get("model"),
                    "effort": cfg.get("effort"),
                }
            )
        staffing = members
    return _compose(library, staffing, capabilities, **kwargs)


def _config() -> tuple[dict, dict]:
    config = copy.deepcopy(DEFAULT_CONFIG)
    # Tests in this file are written against the legacy role-keyed staffing
    # shape; the wrapper above translates at call time. Synthesize a
    # legacy-shaped dict that mirrors the v2 default seed.
    legacy = {
        "orchestrator": {"assignment": "main", "model": None, "effort": None},
        "calculator": {"assignment": "main", "model": None, "effort": None},
        "curator": {"assignment": "disabled", "model": None, "effort": None},
        "reviewer": {"assignment": "disabled", "model": None, "effort": None},
    }
    return legacy, config["capabilities"]


def _bundle_by_id(result, bundle_id: str):
    return next(b for b in result.bundles if b.bundle_id == bundle_id)


def _diagnostic_codes(result) -> list[str]:
    return [d.code for d in result.diagnostics]


def _write_minimal_v2_library(root: Path) -> None:
    """Author a minimal v2 library where roles' bodies vary by test."""
    (root / "roles").mkdir(parents=True)
    (root / "capabilities").mkdir(parents=True)
    (root / "canon").mkdir(parents=True)


def _role_block(*, body: str, capability_skills: list[str] | None = None) -> str:
    cap_lines = "\n".join(f"  - {c}" for c in (capability_skills or []))
    return (
        "---\n"
        "block_id: role.test\n"
        "kind: role\n"
        "role_id: test\n"
        "display_name: Test\n"
        'role_summary: "Test role."\n'
        'delegation_summary: "Delegate test."\n'
        "capability_skills:\n"
        f"{cap_lines}\n"
        "startup_contract:\n"
        "  - startup_step.call_comm_get_brief\n"
        "startup_state_subscription:\n"
        "  - state_subscription.target_state\n"
        "primary_tools:\n"
        "  - get_context\n"
        "caller_passes:\n"
        "  - handoff_slot.unresolved_blockers\n"
        "role_returns:\n"
        "  - handoff_slot.completed_report\n"
        "max_words: 500\n"
        "---\n"
        f"{body}\n"
    )


def _capability_block(
    *,
    capability_id: str,
    display_name: str,
    body: str = "Capability body.",
) -> str:
    return (
        "---\n"
        f"block_id: capability.{capability_id}\n"
        "kind: capability\n"
        f"capability_id: {capability_id}\n"
        f"display_name: {display_name}\n"
        "render_as_separate_skill_file: false\n"
        "max_words: 500\n"
        "---\n"
        f"{body}\n"
    )


def test_capabilities_token_expands_in_role_body(tmp_path: Path) -> None:
    _write_minimal_v2_library(tmp_path)
    (tmp_path / "capabilities" / "alpha.md").write_text(
        _capability_block(capability_id="alpha", display_name="Alpha"),
        encoding="utf-8",
    )
    (tmp_path / "capabilities" / "beta.md").write_text(
        _capability_block(capability_id="beta", display_name="Beta"),
        encoding="utf-8",
    )
    (tmp_path / "roles" / "test.md").write_text(
        _role_block(
            body="The agent has these capabilities: {{capabilities}}.",
            capability_skills=["alpha", "beta"],
        ),
        encoding="utf-8",
    )

    library = load_source_library(tmp_path)
    staffing = {
        "orchestrator": {"assignment": "main", "model": None, "effort": None},
        "test": {"assignment": "main", "model": None, "effort": None},
    }
    capabilities = {
        "alpha": {"enabled": True},
        "beta": {"enabled": True},
    }
    # Provide an orchestrator role so staffing normalizes; reuse the test role.
    (tmp_path / "roles" / "orchestrator.md").write_text(
        _role_block(
            body="Orchestrator body.",
            capability_skills=[],
        )
        .replace("role.test", "role.orchestrator")
        .replace("role_id: test", "role_id: orchestrator"),
        encoding="utf-8",
    )
    library = load_source_library(tmp_path)

    result = compose_instruction_bundles(library, staffing, capabilities)

    assert result.ok is True, _diagnostic_codes(result)
    bundle = _bundle_by_id(result, "staff.test")
    assert "The agent has these capabilities: Alpha, Beta." in bundle.body


def test_capabilities_token_expands_to_empty_string_when_none_attached(
    tmp_path: Path,
) -> None:
    _write_minimal_v2_library(tmp_path)
    (tmp_path / "roles" / "test.md").write_text(
        _role_block(body="Caps: {{capabilities}}.", capability_skills=[]),
        encoding="utf-8",
    )
    (tmp_path / "roles" / "orchestrator.md").write_text(
        _role_block(body="Orchestrator body.", capability_skills=[])
        .replace("role.test", "role.orchestrator")
        .replace("role_id: test", "role_id: orchestrator"),
        encoding="utf-8",
    )

    library = load_source_library(tmp_path)
    staffing = {
        "orchestrator": {"assignment": "main", "model": None, "effort": None},
        "test": {"assignment": "main", "model": None, "effort": None},
    }
    result = compose_instruction_bundles(library, staffing, {})

    assert result.ok is True, _diagnostic_codes(result)
    bundle = _bundle_by_id(result, "staff.test")
    assert "Caps: ." in bundle.body


def test_unknown_substitution_token_is_hard_error(tmp_path: Path) -> None:
    _write_minimal_v2_library(tmp_path)
    (tmp_path / "roles" / "test.md").write_text(
        _role_block(body="Mystery: {{not_a_real_token}}.", capability_skills=[]),
        encoding="utf-8",
    )
    (tmp_path / "roles" / "orchestrator.md").write_text(
        _role_block(body="OK.", capability_skills=[])
        .replace("role.test", "role.orchestrator")
        .replace("role_id: test", "role_id: orchestrator"),
        encoding="utf-8",
    )

    library = load_source_library(tmp_path)
    staffing = {
        "orchestrator": {"assignment": "main", "model": None, "effort": None},
        "test": {"assignment": "main", "model": None, "effort": None},
    }
    result = compose_instruction_bundles(library, staffing, {})

    assert "unknown_substitution_token" in _diagnostic_codes(result)
    assert result.ok is False


def test_literal_open_braces_are_escaped(tmp_path: Path) -> None:
    """The escape sequence `{{ {{ }}` must round-trip to a literal `{{`."""
    _write_minimal_v2_library(tmp_path)
    (tmp_path / "roles" / "test.md").write_text(
        _role_block(
            body="Literal braces look like {{ {{ }}braces}}.",
            capability_skills=[],
        ),
        encoding="utf-8",
    )
    (tmp_path / "roles" / "orchestrator.md").write_text(
        _role_block(body="OK.", capability_skills=[])
        .replace("role.test", "role.orchestrator")
        .replace("role_id: test", "role_id: orchestrator"),
        encoding="utf-8",
    )

    library = load_source_library(tmp_path)
    staffing = {
        "orchestrator": {"assignment": "main", "model": None, "effort": None},
        "test": {"assignment": "main", "model": None, "effort": None},
    }
    result = compose_instruction_bundles(library, staffing, {})

    assert result.ok is True, _diagnostic_codes(result)
    bundle = _bundle_by_id(result, "staff.test")
    assert "{{braces}}" in bundle.body


def test_substitutions_apply_to_capability_standalone_bundle(monkeypatch) -> None:
    """Standalone capability bodies get their substitution tokens expanded."""
    from openphysics.capabilities import mathematica as mathematica_module

    monkeypatch.setattr(
        mathematica_module,
        "list_libraries",
        lambda: [{"id": "DemoLib", "display_name": "DemoLib", "context": "DemoLib`"}],
    )
    monkeypatch.setattr(
        mathematica_module,
        "get_version",
        lambda: {"version": "14.0.0", "raw": "Wolfram Language 14.0.0 for Linux"},
    )

    staffing, capabilities = _config()
    library = load_builtin_source_library()
    # The standalone mathematica bundle body carries live `{{mathematica:version}}`
    # and `{{mathematica:libraries}}` tokens; confirm they resolve in place.
    result = compose_instruction_bundles(library, staffing, capabilities)
    assert result.ok is True, _diagnostic_codes(result)
    body = _bundle_by_id(result, "capability.mathematica").body
    assert "Mathematica 14.0.0." in body
    assert "**DemoLib**" in body
    assert "{{mathematica:version}}" not in body
    assert "{{mathematica:libraries}}" not in body


# ---------------------------------------------------------------------------
# Capability-supplied substitution-source contract.
# ---------------------------------------------------------------------------


def _capability_block_with_sub(
    *,
    capability_id: str,
    display_name: str,
    token: str,
    source_callable: str,
    formatter: str | None = None,
    render_as_separate: bool = False,
    body: str = "Capability body.",
) -> str:
    fmt_line = f"    formatter: {formatter}\n" if formatter else ""
    summary_pointer_lines = ""
    if render_as_separate:
        summary_pointer_lines = (
            f'skill_summary: "{display_name} test capability."\n'
            f'pointer: "Pointer for {display_name}."\n'
        )
    return (
        "---\n"
        f"block_id: capability.{capability_id}\n"
        "kind: capability\n"
        f"capability_id: {capability_id}\n"
        f"display_name: {display_name}\n"
        f"render_as_separate_skill_file: {str(render_as_separate).lower()}\n"
        f"{summary_pointer_lines}"
        "provides_substitutions:\n"
        f"  - token: {token}\n"
        f"    source_callable: {source_callable}\n"
        f"{fmt_line}"
        "max_words: 500\n"
        "---\n"
        f"{body}\n"
    )


def _orchestrator_md(*, body: str = "Orchestrator body.") -> str:
    return (
        _role_block(body=body, capability_skills=[])
        .replace("role.test", "role.orchestrator")
        .replace("role_id: test", "role_id: orchestrator")
    )


# Test fixtures referenced as dotted paths.
def _stub_libraries() -> list[dict]:
    return [
        {"id": "FeynCalc", "display_name": "FeynCalc", "context": "FeynCalc`"},
        {"id": "xAct", "display_name": "xAct", "context": "xAct`"},
    ]


def _stub_libraries_format(rows: list[dict]) -> str:
    return "; ".join(row["display_name"] for row in rows)


def _raising_source() -> list[dict]:
    raise RuntimeError("boom from source")


_COUNTING_SOURCE_CALLS = 0
_COUNTING_RAISING_SOURCE_CALLS = 0


def _counting_source() -> list[dict]:
    global _COUNTING_SOURCE_CALLS
    _COUNTING_SOURCE_CALLS += 1
    return [{"id": "Once", "display_name": "Once", "context": "Once`"}]


def _counting_raising_source() -> list[dict]:
    global _COUNTING_RAISING_SOURCE_CALLS
    _COUNTING_RAISING_SOURCE_CALLS += 1
    raise RuntimeError("boom once")


def test_capability_substitution_registers_token(tmp_path: Path) -> None:
    _write_minimal_v2_library(tmp_path)
    (tmp_path / "capabilities" / "demo.md").write_text(
        _capability_block_with_sub(
            capability_id="demo",
            display_name="Demo",
            token="demo:rows",
            source_callable=f"{__name__}._stub_libraries",
            formatter=f"{__name__}._stub_libraries_format",
        ),
        encoding="utf-8",
    )
    (tmp_path / "roles" / "test.md").write_text(
        _role_block(
            body="Rows: {{demo:rows}}.",
            capability_skills=["demo"],
        ),
        encoding="utf-8",
    )
    (tmp_path / "roles" / "orchestrator.md").write_text(
        _orchestrator_md(), encoding="utf-8"
    )

    library = load_source_library(tmp_path)
    staffing = {
        "orchestrator": {"assignment": "main", "model": None, "effort": None},
        "test": {"assignment": "main", "model": None, "effort": None},
    }
    capabilities = {"demo": {"enabled": True}}
    result = compose_instruction_bundles(library, staffing, capabilities)
    assert result.ok is True, _diagnostic_codes(result)
    bundle = _bundle_by_id(result, "staff.test")
    assert "Rows: FeynCalc; xAct." in bundle.body


def test_duplicate_substitution_token_is_hard_error(tmp_path: Path) -> None:
    _write_minimal_v2_library(tmp_path)
    for cap_id in ("alpha", "beta"):
        (tmp_path / "capabilities" / f"{cap_id}.md").write_text(
            _capability_block_with_sub(
                capability_id=cap_id,
                display_name=cap_id.title(),
                token="shared:value",
                source_callable=f"{__name__}._stub_libraries",
                formatter=f"{__name__}._stub_libraries_format",
            ),
            encoding="utf-8",
        )
    (tmp_path / "roles" / "test.md").write_text(
        _role_block(
            body="Use {{shared:value}}.",
            capability_skills=["alpha", "beta"],
        ),
        encoding="utf-8",
    )
    (tmp_path / "roles" / "orchestrator.md").write_text(
        _orchestrator_md(), encoding="utf-8"
    )

    library = load_source_library(tmp_path)
    staffing = {
        "orchestrator": {"assignment": "main", "model": None, "effort": None},
        "test": {"assignment": "main", "model": None, "effort": None},
    }
    result = compose_instruction_bundles(
        library,
        staffing,
        {"alpha": {"enabled": True}, "beta": {"enabled": True}},
    )
    assert "duplicate_substitution_token" in _diagnostic_codes(result)
    assert result.ok is False


def test_missing_source_callable_diagnoses_at_validation(tmp_path: Path) -> None:
    _write_minimal_v2_library(tmp_path)
    (tmp_path / "capabilities" / "demo.md").write_text(
        _capability_block_with_sub(
            capability_id="demo",
            display_name="Demo",
            token="demo:value",
            source_callable="nonexistent_module.does_not_exist",
        ),
        encoding="utf-8",
    )
    (tmp_path / "roles" / "test.md").write_text(
        _role_block(body="No reference.", capability_skills=["demo"]),
        encoding="utf-8",
    )
    (tmp_path / "roles" / "orchestrator.md").write_text(
        _orchestrator_md(), encoding="utf-8"
    )

    library = load_source_library(tmp_path)
    staffing = {
        "orchestrator": {"assignment": "main", "model": None, "effort": None},
        "test": {"assignment": "main", "model": None, "effort": None},
    }
    result = compose_instruction_bundles(library, staffing, {"demo": {"enabled": True}})
    assert "unresolved_substitution_callable" in _diagnostic_codes(result)
    assert result.ok is False


def test_source_callable_runtime_error_diagnoses_at_compose(tmp_path: Path) -> None:
    _write_minimal_v2_library(tmp_path)
    (tmp_path / "capabilities" / "demo.md").write_text(
        _capability_block_with_sub(
            capability_id="demo",
            display_name="Demo",
            token="demo:value",
            source_callable=f"{__name__}._raising_source",
        ),
        encoding="utf-8",
    )
    (tmp_path / "roles" / "test.md").write_text(
        _role_block(body="Value: {{demo:value}}.", capability_skills=["demo"]),
        encoding="utf-8",
    )
    (tmp_path / "roles" / "orchestrator.md").write_text(
        _orchestrator_md(), encoding="utf-8"
    )

    library = load_source_library(tmp_path)
    staffing = {
        "orchestrator": {"assignment": "main", "model": None, "effort": None},
        "test": {"assignment": "main", "model": None, "effort": None},
    }
    result = compose_instruction_bundles(library, staffing, {"demo": {"enabled": True}})
    codes = _diagnostic_codes(result)
    assert "substitution_source_error" in codes
    # Reference site also reports unknown_substitution_token because the token
    # was omitted from the resolved tokens.
    assert "unknown_substitution_token" in codes
    assert result.ok is False


def test_known_substitution_token_missing_from_role_explains_capability_scope(
    tmp_path: Path,
) -> None:
    _write_minimal_v2_library(tmp_path)
    (tmp_path / "capabilities" / "demo.md").write_text(
        _capability_block_with_sub(
            capability_id="demo",
            display_name="Demo",
            token="demo:value",
            source_callable=f"{__name__}._stub_libraries",
            formatter=f"{__name__}._stub_libraries_format",
        ),
        encoding="utf-8",
    )
    (tmp_path / "roles" / "test.md").write_text(
        _role_block(body="Value: {{demo:value}}.", capability_skills=[]),
        encoding="utf-8",
    )
    (tmp_path / "roles" / "orchestrator.md").write_text(
        _orchestrator_md(), encoding="utf-8"
    )

    library = load_source_library(tmp_path)
    staffing = {
        "orchestrator": {"assignment": "main", "model": None, "effort": None},
        "test": {"assignment": "main", "model": None, "effort": None},
    }
    result = compose_instruction_bundles(library, staffing, {"demo": {"enabled": True}})

    diagnostic = next(
        d
        for d in result.diagnostics
        if d.code == "unknown_substitution_token" and "{{demo:value}}" in d.message
    )
    assert "provided by capability 'demo'" in diagnostic.message
    assert "not attached to this bundle" in diagnostic.message
    assert result.ok is False


def test_substitution_source_is_called_once_per_compose_across_bundles(
    tmp_path: Path,
) -> None:
    global _COUNTING_SOURCE_CALLS
    _COUNTING_SOURCE_CALLS = 0
    _write_minimal_v2_library(tmp_path)
    (tmp_path / "capabilities" / "demo.md").write_text(
        _capability_block_with_sub(
            capability_id="demo",
            display_name="Demo",
            token="demo:value",
            source_callable=f"{__name__}._counting_source",
            formatter=f"{__name__}._stub_libraries_format",
            render_as_separate=True,
            body="Capability value: {{demo:value}}.\n\n## Pointer\nUse Demo.",
        ),
        encoding="utf-8",
    )
    (tmp_path / "roles" / "test.md").write_text(
        _role_block(body="Role value: {{demo:value}}.", capability_skills=["demo"]),
        encoding="utf-8",
    )
    (tmp_path / "roles" / "orchestrator.md").write_text(
        _orchestrator_md(), encoding="utf-8"
    )

    library = load_source_library(tmp_path)
    staffing = {
        "orchestrator": {"assignment": "main", "model": None, "effort": None},
        "test": {"assignment": "main", "model": None, "effort": None},
    }
    result = compose_instruction_bundles(library, staffing, {"demo": {"enabled": True}})

    assert result.ok is True, _diagnostic_codes(result)
    assert _COUNTING_SOURCE_CALLS == 1
    assert "Role value: Once." in _bundle_by_id(result, "staff.test").body
    assert "Capability value: Once." in _bundle_by_id(result, "capability.demo").body


def test_substitution_source_failure_is_cached_across_bundles(tmp_path: Path) -> None:
    global _COUNTING_RAISING_SOURCE_CALLS
    _COUNTING_RAISING_SOURCE_CALLS = 0
    _write_minimal_v2_library(tmp_path)
    (tmp_path / "capabilities" / "demo.md").write_text(
        _capability_block_with_sub(
            capability_id="demo",
            display_name="Demo",
            token="demo:value",
            source_callable=f"{__name__}._counting_raising_source",
            render_as_separate=True,
            body="Capability value: {{demo:value}}.\n\n## Pointer\nUse Demo.",
        ),
        encoding="utf-8",
    )
    (tmp_path / "roles" / "test.md").write_text(
        _role_block(body="Role value: {{demo:value}}.", capability_skills=["demo"]),
        encoding="utf-8",
    )
    (tmp_path / "roles" / "orchestrator.md").write_text(
        _orchestrator_md(), encoding="utf-8"
    )

    library = load_source_library(tmp_path)
    staffing = {
        "orchestrator": {"assignment": "main", "model": None, "effort": None},
        "test": {"assignment": "main", "model": None, "effort": None},
    }
    result = compose_instruction_bundles(library, staffing, {"demo": {"enabled": True}})

    codes = _diagnostic_codes(result)
    assert _COUNTING_RAISING_SOURCE_CALLS == 1
    assert codes.count("substitution_source_error") >= 2
    assert codes.count("unknown_substitution_token") >= 2
    assert result.ok is False


@pytest.mark.skipif(os.name != "posix", reason="POSIX account lookup")
def test_library_substitutions_survive_an_unknown_home_account(monkeypatch) -> None:
    from openphysics.capabilities import maple, mathematica

    monkeypatch.setenv("HOME", "~openphysics-no-such-user-21091/home")
    assert maple.list_libraries() == []
    assert mathematica.list_libraries() == []


def test_mathematica_libraries_token_renders(tmp_path: Path, monkeypatch) -> None:
    """Compose a fixture role with the real mathematica capability source,
    monkeypatching the sync `list_libraries` to return deterministic rows."""
    from openphysics.capabilities import mathematica as mathematica_module
    from openphysics.skills import load_builtin_source_library

    deterministic = [
        {"id": "DemoLib", "display_name": "DemoLib", "context": "DemoLib`"},
    ]
    monkeypatch.setattr(mathematica_module, "list_libraries", lambda: deterministic)
    monkeypatch.setattr(
        mathematica_module, "get_version", lambda: {"version": "14.0.0", "raw": ""}
    )

    library = load_builtin_source_library()
    staffing, capabilities = _config()
    result = compose_instruction_bundles(library, staffing, capabilities)
    assert result.ok is True, _diagnostic_codes(result)
    cap_bundle = _bundle_by_id(result, "capability.mathematica")
    assert "**DemoLib**" in cap_bundle.body
    assert "context `DemoLib``" in cap_bundle.body


def test_mathematica_version_token_renders(tmp_path: Path, monkeypatch) -> None:
    """Bundle body interpolates `{{mathematica:version}}` with the formatted
    version string produced by `get_version`."""
    from openphysics.capabilities import mathematica as mathematica_module
    from openphysics.skills import load_builtin_source_library

    monkeypatch.setattr(mathematica_module, "list_libraries", lambda: [])
    monkeypatch.setattr(
        mathematica_module,
        "get_version",
        lambda: {"version": "14.2.1", "raw": "Wolfram Language 14.2.1 for Linux"},
    )

    library = load_builtin_source_library()
    staffing, capabilities = _config()
    result = compose_instruction_bundles(library, staffing, capabilities)
    assert result.ok is True, _diagnostic_codes(result)
    cap_bundle = _bundle_by_id(result, "capability.mathematica")
    assert "Mathematica 14.2.1." in cap_bundle.body


def test_mathematica_version_token_renders_version_unknown_when_probe_returns_none(
    tmp_path: Path, monkeypatch
) -> None:
    from openphysics.capabilities import mathematica as mathematica_module
    from openphysics.skills import load_builtin_source_library

    monkeypatch.setattr(mathematica_module, "list_libraries", lambda: [])
    monkeypatch.setattr(mathematica_module, "get_version", lambda: None)

    library = load_builtin_source_library()
    staffing, capabilities = _config()
    result = compose_instruction_bundles(library, staffing, capabilities)
    assert result.ok is True, _diagnostic_codes(result)
    cap_bundle = _bundle_by_id(result, "capability.mathematica")
    assert "Mathematica (version unknown)." in cap_bundle.body
    assert "unavailable" not in cap_bundle.body


def test_format_version_for_skill_handles_missing_data() -> None:
    from openphysics.capabilities.mathematica import format_version_for_skill

    assert format_version_for_skill(None) == "(version unknown)"
    assert format_version_for_skill({}) == "(version unknown)"
    assert format_version_for_skill({"version": ""}) == "(version unknown)"
    assert format_version_for_skill({"version": "14.0.0"}) == "14.0.0"


@pytest.mark.parametrize(
    ("capability_id", "version"), [("mathematica", "14.0.0"), ("maple", "2026.1")]
)
def test_the_upgrade_guard_takes_a_compose_with_a_version_and_one_without(
    capability_id: str, version: str, monkeypatch
) -> None:
    """A compute kernel's version token is rendered into its skill file's
    ``description:``. A run that reads the version and one that does not must
    differ only inside the token's span, so the summary without a version stays
    a plain YAML scalar, as the sentinel render the guard reads as its template
    is."""
    import importlib

    from openphysics.adapters import compose_with_substitution_sentinels
    from openphysics.adapters.drift import differs_only_in_substitutions
    from openphysics.adapters.generate import _compose_state_for_harness
    from openphysics.providers._frontmatter import yaml_scalar
    from openphysics.providers.registry import provider_adapter_classes

    module = importlib.import_module(f"openphysics.capabilities.{capability_id}")
    monkeypatch.setattr(module, "list_libraries", lambda *args, **kwargs: [])
    staff = copy.deepcopy(DEFAULT_CONFIG["staff"])
    capabilities = copy.deepcopy(DEFAULT_CONFIG["capabilities"])
    adapter = provider_adapter_classes()["claude_code"]()
    bundle_id = f"capability.{capability_id}"

    def rendered(payload: dict | None) -> str:
        monkeypatch.setattr(module, "get_version", lambda *args, **kwargs: payload)
        result = _compose(
            load_builtin_source_library(),
            staff,
            capabilities,
            compose_state=_compose_state_for_harness(None, "claude_code"),
        )
        assert result.ok is True, _diagnostic_codes(result)
        return adapter.format_standalone_skill_content(_bundle_by_id(result, bundle_id))

    with_version = rendered({"version": version, "raw": version})
    without_version = rendered(None)

    description = next(
        line for line in without_version.splitlines() if line.startswith("description: ")
    )
    summary = description.removeprefix("description: ")
    assert "(version unknown)" in summary
    assert yaml_scalar(summary) == summary

    composition, sentinels = compose_with_substitution_sentinels(
        staff=staff, capabilities=capabilities, harness="claude_code"
    )
    template = adapter.format_standalone_skill_content(
        _bundle_by_id(composition, bundle_id)
    )
    assert differs_only_in_substitutions(
        template_source=template.encode("utf-8"),
        sentinels=[sentinel.encode("utf-8") for sentinel in sentinels.values()],
        before=with_version.encode("utf-8"),
        after=without_version.encode("utf-8"),
    )


def test_parse_wolfram_version_extracts_dotted_numeric() -> None:
    from openphysics.capabilities.mathematica import _parse_wolfram_version

    assert _parse_wolfram_version("Wolfram Language 14.0.0 for Linux") == "14.0.0"
    assert _parse_wolfram_version("Wolfram Language 13.3 for Mac") == "13.3"
    assert _parse_wolfram_version("no version here") is None


def test_get_version_returns_none_when_executable_unresolved(monkeypatch) -> None:
    from openphysics.capabilities import mathematica as mathematica_module

    monkeypatch.setattr(
        mathematica_module, "resolve_wolframscript_path", lambda override: None
    )
    assert mathematica_module.get_version() is None


def test_get_version_reports_kernel_not_launcher_version(monkeypatch) -> None:
    from openphysics.capabilities import mathematica as mathematica_module

    monkeypatch.setattr(
        mathematica_module,
        "resolve_wolframscript_path",
        lambda override: "/usr/local/bin/wolframscript",
    )

    captured: dict[str, object] = {}
    kernel_identity = {
        "version": "15.0.1 for Linux x86 (64-bit) (July 31, 2024)",
        "version_number": 15.0,
        "release_number": 1,
        "system_id": "Linux-x86-64",
        "kernel_command_path": "/opt/Wolfram/15.0/Executables/WolframKernel",
    }

    def _fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return SimpleNamespace(
            returncode=0,
            stdout=(
                "WolframScript 1.14.0\n"
                f"{mathematica_module._KERNEL_IDENTITY_MARKER}"
                f"{json.dumps(kernel_identity)}\n"
                "WolframScript launcher completed\n"
            ),
            stderr="activation diagnostic with a sensitive serial number",
        )

    monkeypatch.setattr(mathematica_module._compute_children, "run", _fake_run)
    payload = mathematica_module.get_version()
    assert payload == {
        "version": "15.0.1",
        "raw": kernel_identity["version"],
        "version_number": 15.0,
        "release_number": 1,
        "system_id": "Linux-x86-64",
        "kernel_command_path": "/opt/Wolfram/15.0/Executables/WolframKernel",
        "fallback_used": False,
    }
    assert captured["command"][:2] == ["/usr/local/bin/wolframscript", "-code"]
    assert "$VersionNumber" in captured["command"][2]
    assert (
        captured["kwargs"]["timeout"] == mathematica_module._KERNEL_IDENTITY_TIMEOUT_S
    )
    assert captured["kwargs"]["grace_seconds"] == mathematica_module._POOL_STOP_GRACE_S
    assert "activation diagnostic" not in str(payload)


@pytest.mark.parametrize(
    ("version", "number", "release"),
    [("١٣.٢.١", "١٣.٢", "١"), ("１３.２.１", "１３.２", "１"), ("𝟏𝟑.𝟐.𝟏", "𝟏𝟑.𝟐", "𝟏")],
    ids=["arabic-indic", "fullwidth", "mathematical-bold"],
)
def test_get_version_reads_no_version_of_other_digits_from_the_probe(
    monkeypatch, version: str, number: str, release: str
) -> None:
    """Only the digits ``0`` to ``9`` make a version, in the probe's text and
    in its numbers written as text."""
    from openphysics.capabilities import mathematica as mathematica_module

    monkeypatch.setattr(
        mathematica_module, "resolve_wolframscript_path", lambda override: "/x/wolframscript"
    )
    output = mathematica_module._KERNEL_IDENTITY_MARKER + json.dumps(
        {
            "version": f"{version} for Linux x86 (64-bit)",
            "version_number": number,
            "release_number": release,
            "system_id": "Linux-x86-64",
            "kernel_command_path": "/opt/Wolfram/WolframKernel",
        },
        ensure_ascii=False,
    )
    monkeypatch.setattr(
        mathematica_module._compute_children,
        "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=output, stderr=""),
    )

    identity = mathematica_module._kernel_identity_from_output(output)
    assert identity is not None
    assert mathematica_module._kernel_version_from_identity(identity) is None
    assert mathematica_module._shaped_kernel_identity(identity) is None
    assert mathematica_module.get_version() is None


def test_get_version_honors_script_routing_command_tail(monkeypatch) -> None:
    from openphysics.capabilities import mathematica as mathematica_module

    config = mathematica_module.MathematicaConfig(
        operating_mode="script",
        wolframscript_command=[
            "/usr/local/bin/wolfram-route",
            "research-host",
            "--kernel",
        ],
    )
    monkeypatch.setattr(
        mathematica_module,
        "resolve_with_override",
        lambda **kwargs: "/resolved/wolfram-route",
    )
    captured: dict[str, object] = {}

    def _fake_run(command, **kwargs):
        captured["command"] = command
        return SimpleNamespace(
            returncode=0,
            stdout=(
                f"{mathematica_module._KERNEL_IDENTITY_MARKER}"
                '{"version":"15.0.1 for Linux","version_number":15.0,'
                '"release_number":1,"system_id":"Linux-x86-64",'
                '"kernel_command_path":"/remote/WolframKernel"}'
            ),
            stderr="",
        )

    monkeypatch.setattr(mathematica_module._compute_children, "run", _fake_run)

    assert mathematica_module.get_version(config=config)["version"] == "15.0.1"
    assert captured["command"][:5] == [
        "/resolved/wolfram-route",
        "research-host",
        "--kernel",
        "-code",
        mathematica_module._KERNEL_IDENTITY_PROBE,
    ]


def test_get_version_honors_the_compose_context_binary_route(monkeypatch) -> None:
    """The skill token probes the project's explicit binary rather than auto."""
    from openphysics.capabilities import mathematica as mathematica_module
    from openphysics.skills.compositor import ComposeContext

    monkeypatch.setattr(
        mathematica_module,
        "resolve_wolframscript_path",
        lambda override: f"/resolved/{Path(str(override)).name}",
    )
    monkeypatch.setattr(
        mathematica_module,
        "_persistent_kernel_pin",
        lambda environment: (None, ("/no-config", None, None, False)),
    )
    captured: dict[str, object] = {}

    def _fake_run(command, **kwargs):
        captured["command"] = command
        return SimpleNamespace(
            returncode=0,
            stdout=(
                f"{mathematica_module._KERNEL_IDENTITY_MARKER}"
                '{"version":"15.0.1 for Linux","version_number":15.0,'
                '"release_number":1,"system_id":"Linux-x86-64",'
                '"kernel_command_path":"/kernels/15/WolframKernel"}'
            ),
            stderr="",
        )

    monkeypatch.setattr(mathematica_module._compute_children, "run", _fake_run)
    context = ComposeContext(
        capabilities={
            "mathematica": {
                "enabled": True,
                "operating_mode": "binary",
                "wolframscript_path": "/opt/wolfram/15/wolframscript",
            }
        }
    )

    assert mathematica_module.get_version(context)["version"] == "15.0.1"
    assert captured["command"][0] == "/resolved/wolframscript"


def test_get_version_returns_none_on_timeout_or_activation_failure(monkeypatch) -> None:
    from openphysics.capabilities import mathematica as mathematica_module

    monkeypatch.setattr(
        mathematica_module,
        "resolve_wolframscript_path",
        lambda override: "/x/wolframscript",
    )
    captured: dict[str, object] = {}

    def _timed_out(*args, **kwargs):
        captured["timeout"] = kwargs["timeout"]
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(mathematica_module._compute_children, "run", _timed_out)
    assert mathematica_module.get_version() is None
    assert captured["timeout"] == mathematica_module._KERNEL_IDENTITY_TIMEOUT_S

    mathematica_module._reset_substitution_route_cache_for_tests()
    monkeypatch.setattr(
        mathematica_module._compute_children,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=255,
            stdout="WolframScript 1.14.0",
            stderr="activation diagnostic with a sensitive serial number",
        ),
    )
    assert mathematica_module.get_version() is None


def _substitution_test_route(
    mathematica_module,
    *,
    version: str = "15.0.1",
    candidate_topology=None,
):
    return mathematica_module._ResolvedWolframRoute(
        command=("/test/wolframscript",),
        identity={
            "raw": f"Wolfram Language {version}",
            "version_number": version,
            "release_number": 1,
            "system_id": "Test-x86-64",
            "kernel_command_path": "/test/WolframKernel",
        },
        fallback_used=candidate_topology is not None,
        explicit=False,
        candidate_topology=candidate_topology,
    )


_CONCURRENCY_TEST_TIMEOUT_S = 10.0


class _DistinctWaiterEvent:
    """Event double that observes distinct threads joining one flight."""

    def __init__(self, expected_waiters: int) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._expected_waiters = expected_waiters
        self.waiters_arrived = threading.Event()
        self.waiter_thread_ids: set[int] = set()

    def wait(self) -> bool:
        with self._lock:
            self.waiter_thread_ids.add(threading.get_ident())
            if len(self.waiter_thread_ids) == self._expected_waiters:
                self.waiters_arrived.set()
        return self._event.wait(timeout=_CONCURRENCY_TEST_TIMEOUT_S)

    def set(self) -> None:
        self._event.set()


def test_mathematica_substitution_fallback_cache_validates_candidate_topology(
    monkeypatch,
) -> None:
    from openphysics.capabilities import mathematica as mathematica_module

    signature = ("fallback-topology",)
    inputs = mathematica_module._WolframRouteInputs(
        launcher_command=("/test/wolframscript",),
        signature=signature,
        explicit=False,
    )
    topology = [("kernel-15",)]
    routes = [
        _substitution_test_route(
            mathematica_module, candidate_topology=tuple(topology)
        ),
        _substitution_test_route(
            mathematica_module,
            version="16.0.0",
            candidate_topology=(("kernel-16",),),
        ),
    ]
    resolutions = []
    topology_checks = []
    monkeypatch.setattr(mathematica_module, "_route_inputs", lambda config: inputs)

    def resolve(config, *, inputs):
        resolutions.append(inputs.signature)
        return routes[len(resolutions) - 1]

    def candidates():
        snapshot = tuple(topology)
        topology_checks.append(snapshot)
        return (), snapshot

    monkeypatch.setattr(mathematica_module, "_resolve_wolfram_route", resolve)
    monkeypatch.setattr(mathematica_module, "_candidate_topology", candidates)
    config = mathematica_module.MathematicaConfig()

    assert mathematica_module._resolve_substitution_route(config) is routes[0]
    assert mathematica_module._resolve_substitution_route(config) is routes[0]
    topology[:] = [("kernel-16",)]
    assert mathematica_module._resolve_substitution_route(config) is routes[1]
    assert resolutions == [signature, signature]
    assert topology_checks == [(("kernel-15",),), (("kernel-16",),)]


@pytest.mark.parametrize("failure_stage", ["resolution", "classification"])
def test_mathematica_failed_fallback_refresh_discards_stale_completion(
    monkeypatch, failure_stage: str
) -> None:
    from openphysics.capabilities import mathematica as mathematica_module

    signature = ("failed-fallback-refresh", failure_stage)
    inputs = mathematica_module._WolframRouteInputs(
        launcher_command=("/test/wolframscript",),
        signature=signature,
        explicit=False,
    )
    topology = [("kernel-old",)]
    cached_route = _substitution_test_route(
        mathematica_module,
        version="15.0.1",
        candidate_topology=tuple(topology),
    )
    failed_refresh_route = _substitution_test_route(
        mathematica_module,
        version="16.0.0",
        candidate_topology=(("kernel-new",),),
    )
    fresh_route = _substitution_test_route(mathematica_module, version="17.0.0")
    resolutions = []
    monkeypatch.setattr(mathematica_module, "_route_inputs", lambda config: inputs)
    monkeypatch.setattr(
        mathematica_module,
        "_candidate_topology",
        lambda: ((), tuple(topology)),
    )

    def resolve(config, *, inputs):
        resolutions.append(inputs.signature)
        if len(resolutions) == 1:
            return cached_route
        if len(resolutions) == 2:
            if failure_stage == "resolution":
                raise RuntimeError("refresh resolution failed")
            return failed_refresh_route
        return fresh_route

    monkeypatch.setattr(mathematica_module, "_resolve_wolfram_route", resolve)
    real_classify = mathematica_module._substitution_route_has_usable_version

    def classify(route):
        if failure_stage == "classification" and len(resolutions) == 2:
            raise RuntimeError("refresh classification failed")
        return real_classify(route)

    monkeypatch.setattr(
        mathematica_module, "_substitution_route_has_usable_version", classify
    )
    config = mathematica_module.MathematicaConfig()

    assert mathematica_module._resolve_substitution_route(config) is cached_route
    assert signature in mathematica_module._SUBSTITUTION_ROUTE_COMPLETED
    topology[:] = [("kernel-new",)]
    with pytest.raises(RuntimeError, match=f"refresh {failure_stage} failed"):
        mathematica_module._resolve_substitution_route(config)
    assert signature not in mathematica_module._SUBSTITUTION_ROUTE_COMPLETED
    assert signature not in mathematica_module._SUBSTITUTION_ROUTE_IN_FLIGHT

    # If the failed refresh had left the old completion behind, restoring its
    # topology would make this call silently reuse cached_route.
    topology[:] = [("kernel-old",)]
    assert mathematica_module._resolve_substitution_route(config) is fresh_route
    assert resolutions == [signature, signature, signature]


def test_mathematica_substitution_topology_check_does_not_block_other_keys(
    monkeypatch,
) -> None:
    from openphysics.capabilities import mathematica as mathematica_module

    inputs = {
        name: mathematica_module._WolframRouteInputs(
            launcher_command=(f"/test/{name}/wolframscript",),
            signature=(name,),
            explicit=False,
        )
        for name in ("fallback", "independent")
    }
    fallback_route = _substitution_test_route(
        mathematica_module, candidate_topology=(("kernel-15",),)
    )
    independent_route = _substitution_test_route(mathematica_module)
    topology_started = threading.Event()
    release_topology = threading.Event()
    monkeypatch.setattr(
        mathematica_module,
        "_route_inputs",
        lambda config: inputs[config.wolframscript_path],
    )
    monkeypatch.setattr(
        mathematica_module,
        "_resolve_wolfram_route",
        lambda config, *, inputs: (
            fallback_route if inputs.signature == ("fallback",) else independent_route
        ),
    )

    def candidates():
        topology_started.set()
        assert release_topology.wait(timeout=_CONCURRENCY_TEST_TIMEOUT_S)
        return (), (("kernel-15",),)

    monkeypatch.setattr(mathematica_module, "_candidate_topology", candidates)
    fallback_config = mathematica_module.MathematicaConfig(
        wolframscript_path="fallback"
    )
    independent_config = mathematica_module.MathematicaConfig(
        wolframscript_path="independent"
    )
    assert (
        mathematica_module._resolve_substitution_route(fallback_config)
        is fallback_route
    )

    with ThreadPoolExecutor(max_workers=2) as executor:
        topology_owner = executor.submit(
            mathematica_module._resolve_substitution_route, fallback_config
        )
        assert topology_started.wait(timeout=_CONCURRENCY_TEST_TIMEOUT_S)
        independent = executor.submit(
            mathematica_module._resolve_substitution_route, independent_config
        )
        assert (
            independent.result(timeout=_CONCURRENCY_TEST_TIMEOUT_S) is independent_route
        )
        release_topology.set()
        assert (
            topology_owner.result(timeout=_CONCURRENCY_TEST_TIMEOUT_S) is fallback_route
        )


def test_mathematica_substitution_cold_probe_does_not_block_other_keys(
    monkeypatch,
) -> None:
    from openphysics.capabilities import mathematica as mathematica_module

    inputs = {
        name: mathematica_module._WolframRouteInputs(
            launcher_command=(f"/test/{name}/wolframscript",),
            signature=(name,),
            explicit=True,
        )
        for name in ("blocked-a", "route-b")
    }
    identities = {
        "blocked-a": _substitution_test_route(
            mathematica_module, version="15.0.1"
        ).identity,
        "route-b": _substitution_test_route(
            mathematica_module, version="16.0.0"
        ).identity,
    }
    route_a_started = threading.Event()
    release_route_a = threading.Event()
    monkeypatch.setattr(
        mathematica_module,
        "_route_inputs",
        lambda config: inputs[config.wolframscript_path],
    )

    def probe(command, **kwargs):
        key = Path(command[0]).parts[-2]
        if key == "blocked-a":
            route_a_started.set()
            assert release_route_a.wait(timeout=_CONCURRENCY_TEST_TIMEOUT_S)
        return identities[key]

    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    config_a = mathematica_module.MathematicaConfig(wolframscript_path="blocked-a")
    config_b = mathematica_module.MathematicaConfig(wolframscript_path="route-b")

    with ThreadPoolExecutor(max_workers=2) as executor:
        route_a = executor.submit(
            mathematica_module._resolve_substitution_route, config_a
        )
        assert route_a_started.wait(timeout=_CONCURRENCY_TEST_TIMEOUT_S)
        route_b = executor.submit(
            mathematica_module._resolve_substitution_route, config_b
        )
        route_b_result = route_b.result(timeout=_CONCURRENCY_TEST_TIMEOUT_S)
        assert route_b_result is not None
        assert route_b_result.command == ("/test/route-b/wolframscript",)
        assert route_b_result.identity == identities["route-b"]
        release_route_a.set()
        route_a_result = route_a.result(timeout=_CONCURRENCY_TEST_TIMEOUT_S)
        assert route_a_result is not None
        assert route_a_result.command == ("/test/blocked-a/wolframscript",)
        assert route_a_result.identity == identities["blocked-a"]


def test_mathematica_negative_auto_exhaustion_invalidates_on_topology_change(
    monkeypatch,
) -> None:
    from openphysics.capabilities import mathematica as mathematica_module

    signature = ("negative-auto-exhaustion",)
    inputs = mathematica_module._WolframRouteInputs(
        launcher_command=("/test/wolframscript",),
        signature=signature,
        explicit=False,
    )
    candidates = [
        SimpleNamespace(
            path=Path("/kernels/15/WolframKernel"),
            product="Mathematica",
            version_text="15.0",
            version=(15, 0),
        )
    ]
    recovered_identity = _substitution_test_route(
        mathematica_module, version="16.0.0"
    ).identity
    probes = []
    monkeypatch.setattr(mathematica_module, "_route_inputs", lambda config: inputs)
    monkeypatch.setattr(
        mathematica_module,
        "discover_wolfram_kernel_candidates",
        lambda **kwargs: candidates,
    )

    def probe(command, **kwargs):
        probes.append(command)
        if command[-1] == "/kernels/16/WolframKernel":
            return recovered_identity
        return None

    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    config = mathematica_module.MathematicaConfig()

    exhausted = mathematica_module._resolve_substitution_route(config)
    assert exhausted is not None
    assert exhausted.identity is None
    assert exhausted.candidate_topology is not None
    assert mathematica_module._resolve_substitution_route(config) is exhausted
    assert probes == [
        ("/test/wolframscript",),
        ("/test/wolframscript", "-local", "/kernels/15/WolframKernel"),
    ]

    candidates[:] = [
        SimpleNamespace(
            path=Path("/kernels/16/WolframKernel"),
            product="Mathematica",
            version_text="16.0",
            version=(16, 0),
        )
    ]
    recovered = mathematica_module._resolve_substitution_route(config)
    assert recovered is not None
    assert recovered.identity == recovered_identity
    assert recovered.command == (
        "/test/wolframscript",
        "-local",
        "/kernels/16/WolframKernel",
    )
    assert probes == [
        ("/test/wolframscript",),
        ("/test/wolframscript", "-local", "/kernels/15/WolframKernel"),
        ("/test/wolframscript",),
        ("/test/wolframscript", "-local", "/kernels/16/WolframKernel"),
    ]


def test_mathematica_substitution_route_cache_is_completion_fifo(monkeypatch) -> None:
    from openphysics.capabilities import mathematica as mathematica_module

    monkeypatch.setattr(
        mathematica_module,
        "_route_inputs",
        lambda config: mathematica_module._WolframRouteInputs(
            launcher_command=("/test/wolframscript",),
            signature=(config.wolframscript_path,),
            explicit=False,
        ),
    )
    route = _substitution_test_route(mathematica_module)
    resolutions = []

    def resolve(config, *, inputs):
        resolutions.append(inputs.signature)
        return route

    monkeypatch.setattr(mathematica_module, "_resolve_wolfram_route", resolve)
    configs = [
        mathematica_module.MathematicaConfig(wolframscript_path=str(index))
        for index in range(33)
    ]

    for config in configs[:32]:
        mathematica_module._resolve_substitution_route(config)
    # A hit does not promote the oldest completion as it would in an LRU.
    mathematica_module._resolve_substitution_route(configs[0])
    mathematica_module._resolve_substitution_route(configs[32])

    assert len(mathematica_module._SUBSTITUTION_ROUTE_COMPLETED) == 32
    assert list(mathematica_module._SUBSTITUTION_ROUTE_COMPLETED) == [
        (str(index),) for index in range(1, 33)
    ]
    assert len(resolutions) == 33


def test_mathematica_substitution_route_is_single_flight_per_signature(
    monkeypatch,
) -> None:
    from openphysics.capabilities import mathematica as mathematica_module

    signature = ("single-flight",)
    inputs = mathematica_module._WolframRouteInputs(
        launcher_command=("/test/wolframscript",),
        signature=signature,
        explicit=False,
    )
    route = _substitution_test_route(mathematica_module)
    owner_started = threading.Event()
    release_owner = threading.Event()
    calls = []
    monkeypatch.setattr(mathematica_module, "_route_inputs", lambda config: inputs)

    def resolve(config, *, inputs):
        calls.append(inputs.signature)
        owner_started.set()
        assert release_owner.wait(timeout=_CONCURRENCY_TEST_TIMEOUT_S)
        return route

    monkeypatch.setattr(mathematica_module, "_resolve_wolfram_route", resolve)

    config = mathematica_module.MathematicaConfig()
    with ThreadPoolExecutor(max_workers=3) as executor:
        owner = executor.submit(mathematica_module._resolve_substitution_route, config)
        assert owner_started.wait(timeout=_CONCURRENCY_TEST_TIMEOUT_S)
        with mathematica_module._SUBSTITUTION_ROUTE_CACHE_LOCK:
            flight = mathematica_module._SUBSTITUTION_ROUTE_IN_FLIGHT[signature]
            recording_event = _DistinctWaiterEvent(expected_waiters=2)
            flight.event = recording_event
        waiters = [
            executor.submit(mathematica_module._resolve_substitution_route, config)
            for _ in range(2)
        ]
        assert recording_event.waiters_arrived.wait(timeout=_CONCURRENCY_TEST_TIMEOUT_S)
        assert len(recording_event.waiter_thread_ids) == 2
        release_owner.set()
        assert owner.result(timeout=_CONCURRENCY_TEST_TIMEOUT_S) is route
        assert [
            future.result(timeout=_CONCURRENCY_TEST_TIMEOUT_S) for future in waiters
        ] == [route, route]

    assert calls == [signature]


def test_mathematica_substitution_route_owner_exception_reaches_current_waiters(
    monkeypatch,
) -> None:
    from openphysics.capabilities import mathematica as mathematica_module

    signature = ("owner-error",)
    inputs = mathematica_module._WolframRouteInputs(
        launcher_command=("/test/wolframscript",),
        signature=signature,
        explicit=False,
    )
    route = _substitution_test_route(mathematica_module)
    owner_started = threading.Event()
    release_failure = threading.Event()
    failure = RuntimeError("unexpected route failure")
    calls = []
    monkeypatch.setattr(mathematica_module, "_route_inputs", lambda config: inputs)

    def resolve(config, *, inputs):
        calls.append(inputs.signature)
        if len(calls) == 1:
            owner_started.set()
            assert release_failure.wait(timeout=_CONCURRENCY_TEST_TIMEOUT_S)
            raise failure
        return route

    monkeypatch.setattr(mathematica_module, "_resolve_wolfram_route", resolve)

    config = mathematica_module.MathematicaConfig()
    with ThreadPoolExecutor(max_workers=3) as executor:
        owner = executor.submit(mathematica_module._resolve_substitution_route, config)
        assert owner_started.wait(timeout=_CONCURRENCY_TEST_TIMEOUT_S)
        with mathematica_module._SUBSTITUTION_ROUTE_CACHE_LOCK:
            flight = mathematica_module._SUBSTITUTION_ROUTE_IN_FLIGHT[signature]
            recording_event = _DistinctWaiterEvent(expected_waiters=2)
            flight.event = recording_event
        waiters = [
            executor.submit(mathematica_module._resolve_substitution_route, config)
            for _ in range(2)
        ]
        assert recording_event.waiters_arrived.wait(timeout=_CONCURRENCY_TEST_TIMEOUT_S)
        assert len(recording_event.waiter_thread_ids) == 2
        release_failure.set()
        observed = []
        for future in [owner, *waiters]:
            with pytest.raises(RuntimeError, match="unexpected route failure") as exc:
                future.result(timeout=_CONCURRENCY_TEST_TIMEOUT_S)
            observed.append(exc.value)

    assert observed == [failure, failure, failure]
    assert calls == [signature]
    assert not mathematica_module._SUBSTITUTION_ROUTE_IN_FLIGHT
    assert signature not in mathematica_module._SUBSTITUTION_ROUTE_COMPLETED

    # The failed flight is gone and did not poison completed state. A later,
    # independent caller owns a clean retry and can publish success.
    assert mathematica_module._resolve_substitution_route(config) is route
    assert calls == [signature, signature]


def test_mathematica_substitution_route_reset_requires_quiescence() -> None:
    from openphysics.capabilities import mathematica as mathematica_module

    signature = ("active-test-flight",)
    with mathematica_module._SUBSTITUTION_ROUTE_CACHE_LOCK:
        mathematica_module._SUBSTITUTION_ROUTE_IN_FLIGHT[signature] = (
            mathematica_module._SubstitutionRouteFlight()
        )
    try:
        with pytest.raises(RuntimeError, match="while route resolutions are in flight"):
            mathematica_module._reset_substitution_route_cache_for_tests()
    finally:
        with mathematica_module._SUBSTITUTION_ROUTE_CACHE_LOCK:
            del mathematica_module._SUBSTITUTION_ROUTE_IN_FLIGHT[signature]


# ---------------------------------- Interpreter config + name resolution ----

# A context-aware substitution source echoes the compose context's project key,
# so a cache that fails to key per-project would leak one project's value into
# the next.
_CONTEXT_SOURCE_CALLS = 0


def _context_key_source(context) -> dict:
    global _CONTEXT_SOURCE_CALLS
    _CONTEXT_SOURCE_CALLS += 1
    return {"key": context.project_key}


def _context_key_format(payload: dict) -> str:
    return payload["key"]


class _FakeSubOwner:
    capability_id = "demo"

    def __init__(self, provides_substitutions) -> None:
        self.provides_substitutions = provides_substitutions


def test_python_get_version_names_the_project_environment(
    monkeypatch, tmp_path
) -> None:
    """The `{{python:version}}` token names the project venv's interpreter by
    absolute path — the environment Install puts packages into, and a path the
    agent's `Bash` can invoke. The interpreter override is not consulted: it is
    the venv's build input, not a run-time interpreter."""
    from openphysics.capabilities import python as py
    from openphysics.project import ProjectPaths
    from openphysics.skills.compositor import ComposeContext

    venv_python = tmp_path / ".venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("#!/bin/sh\n")
    monkeypatch.setattr(py, "probe_executable_version", lambda exe: "Python 3.12.1")
    ctx = ComposeContext(
        capabilities={"python": {"interpreter": "/opt/python3.12"}},
        paths=ProjectPaths(tmp_path),
    )

    payload = py.get_version(ctx)
    assert payload is not None
    assert payload["path"] == str(venv_python)
    assert payload["command"] == str(venv_python)
    assert py.format_version_for_skill(payload) == f"{venv_python} (Python 3.12.1)"


def test_python_get_version_is_absent_without_a_project_environment(
    monkeypatch, tmp_path
) -> None:
    """No venv, no interpreter. There is deliberately no fallback: a project with
    no environment would otherwise read as ready, and the daemon's own
    `sys.executable` would point the agent at OpenPhysics's runtime."""
    from openphysics.capabilities import python as py
    from openphysics.project import ProjectPaths
    from openphysics.skills.compositor import ComposeContext

    monkeypatch.setattr(py, "probe_executable_version", lambda exe: "Python 3.12.1")
    assert py.get_version() is None  # a bare zero-context call has no root
    ctx = ComposeContext(
        capabilities={"python": {"interpreter": "/opt/python3.12"}},
        paths=ProjectPaths(tmp_path),
    )
    assert py.get_version(ctx) is None
    assert py.format_version_for_skill(None) == "unavailable"


def test_julia_get_version_honors_interpreter_override(monkeypatch) -> None:
    from openphysics.capabilities import julia as jl
    from openphysics.skills.compositor import ComposeContext

    monkeypatch.setattr(jl, "find_executable", lambda name: f"/opt/{name}")
    monkeypatch.setattr(
        jl, "probe_executable_version", lambda exe: "julia version 1.10.4"
    )
    ctx = ComposeContext(capabilities={"julia": {"interpreter": "julia-1.10"}})

    payload = jl.get_version(ctx)
    assert payload is not None
    assert payload["interpreter"] == "julia-1.10"
    assert jl.format_version_for_skill(payload) == "julia-1.10 1.10.4"


def test_context_aware_substitution_cache_is_per_project() -> None:
    """A context-aware value keys per project, so a shared cache never
    serves one scoped project's value to another; the source still runs once
    per project."""
    from openphysics.skills.compositor import (
        ComposeContext,
        _resolve_substitution_sources,
    )
    from openphysics.skills.library import SubstitutionSource

    global _CONTEXT_SOURCE_CALLS
    _CONTEXT_SOURCE_CALLS = 0
    owner = _FakeSubOwner(
        (
            SubstitutionSource(
                token="demo:key",
                source_callable=f"{__name__}._context_key_source",
                formatter=f"{__name__}._context_key_format",
            ),
        )
    )
    cache: dict = {}

    def _resolve(project_key: str) -> str:
        tokens, diags = _resolve_substitution_sources(
            [owner],
            source_path=None,
            bundle_id="b",
            cache=cache,
            compose_context=ComposeContext(project_key=project_key),
        )
        assert not [d for d in diags if d.severity == "error"]
        return tokens["demo:key"]

    assert _resolve("/proj/a") == "/proj/a"
    assert _resolve("/proj/b") == "/proj/b"  # not the stale "/proj/a"
    # Re-resolving project A hits the cache (no third source call).
    assert _resolve("/proj/a") == "/proj/a"
    assert _CONTEXT_SOURCE_CALLS == 2  # once per distinct project, cached within


def test_zero_arg_substitution_callable_is_project_independent() -> None:
    """A zero-arg source keeps the plain cache key (no project discriminator):
    the value is computed once and shared across projects."""
    global _COUNTING_SOURCE_CALLS
    from openphysics.skills.compositor import (
        ComposeContext,
        _resolve_substitution_sources,
    )
    from openphysics.skills.library import SubstitutionSource

    _COUNTING_SOURCE_CALLS = 0
    owner = _FakeSubOwner(
        (
            SubstitutionSource(
                token="demo:value",
                source_callable=f"{__name__}._counting_source",
                formatter=f"{__name__}._stub_libraries_format",
            ),
        )
    )
    cache: dict = {}
    for project_key in ("/proj/a", "/proj/b"):
        _resolve_substitution_sources(
            [owner],
            source_path=None,
            bundle_id="b",
            cache=cache,
            compose_context=ComposeContext(project_key=project_key),
        )
    assert _COUNTING_SOURCE_CALLS == 1  # shared across projects


def test_format_timeout_for_skill_renders_seconds_or_none() -> None:
    from openphysics.capabilities import maple as maple_module
    from openphysics.capabilities import mathematica as mathematica_module

    for module in (mathematica_module, maple_module):
        assert module.format_timeout_for_skill(60) == "60 s"
        assert module.format_timeout_for_skill(None) == "none"
        assert module.format_timeout_for_skill(0) == "none"


def test_timeout_source_reads_the_compose_context_settings() -> None:
    from openphysics.capabilities import mathematica as mathematica_module
    from openphysics.skills.compositor import ComposeContext

    context = ComposeContext(capabilities={"mathematica": {"timeout_seconds": 120}})
    assert mathematica_module.get_timeout_seconds(context) == 120
    # An unset value is the project default, not the dataclass default.
    from openphysics.project import DEFAULT_CONFIG

    unset = ComposeContext(capabilities={"mathematica": {}})
    assert mathematica_module.get_timeout_seconds(unset) == (
        DEFAULT_CONFIG["capabilities"]["mathematica"]["timeout_seconds"]
    )


def test_mathematica_timeout_token_renders_the_project_value(monkeypatch) -> None:
    """The standalone Mathematica skill states the project's per-call bound."""
    from openphysics.capabilities import mathematica as mathematica_module
    from openphysics.skills import load_builtin_source_library

    monkeypatch.setattr(mathematica_module, "get_version", lambda *a, **k: None)
    monkeypatch.setattr(mathematica_module, "list_libraries", lambda *a, **k: [])

    library = load_builtin_source_library()
    staffing, capabilities = _config()
    capabilities = copy.deepcopy(capabilities)
    capabilities["mathematica"]["enabled"] = True
    capabilities["mathematica"]["timeout_seconds"] = 120
    result = compose_instruction_bundles(library, staffing, capabilities)
    assert result.ok is True, _diagnostic_codes(result)
    cap_bundle = _bundle_by_id(result, "capability.mathematica")
    assert "currently 120 s)" in cap_bundle.body
    assert "{{mathematica:timeout}}" not in cap_bundle.body

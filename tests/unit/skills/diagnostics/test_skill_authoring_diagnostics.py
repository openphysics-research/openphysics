"""Validator-agreement tests for the skill-authoring diagnostic pipeline.

The TypeScript extension's ``validateSkillSource`` and the Python
``compute_canonical_diagnostics`` helper must surface the same diagnostic
*classes* on the same source inputs. Class names are pinned in
``schemas/diagnostic-classes.json``. Per-class fixtures under
``tests/fixtures/skill_diagnostics/<class>/`` carry an ``input.md`` and an
``expected.json`` that both validators run against.

The TypeScript side of this contract lives in
``openphysics-extension/src/test/diagnosticsAgreement.test.ts``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openphysics.skills.diagnostics import (
    compute_canonical_diagnostics,
    detect_unresolved_id,
)


REPO_ROOT = Path(__file__).resolve().parents[4]
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures" / "skill_diagnostics"
CLASSES_FILE = (
    REPO_ROOT / "src" / "openphysics" / "skill-source" / "schemas" / "diagnostic-classes.json"
)


def _classes() -> list[str]:
    return list(json.loads(CLASSES_FILE.read_text())["classes"])


def test_diagnostic_classes_file_exists_and_is_nonempty() -> None:
    classes = _classes()
    assert classes, "diagnostic-classes.json must list at least one class"


def test_every_class_has_a_fixture() -> None:
    for cls in _classes():
        directory = FIXTURES_DIR / cls
        assert directory.is_dir(), f"missing fixture directory for class {cls}"
        assert (directory / "input.md").is_file()
        assert (directory / "expected.json").is_file()


def test_no_orphan_fixture_directories() -> None:
    classes = set(_classes())
    for entry in FIXTURES_DIR.iterdir():
        if not entry.is_dir():
            continue
        assert entry.name in classes, (
            f"fixture directory '{entry.name}' is not in diagnostic-classes.json"
        )


@pytest.mark.parametrize("klass", sorted(_classes()))
def test_python_validator_emits_canonical_class(klass: str) -> None:
    fixture_dir = FIXTURES_DIR / klass
    expected = json.loads((fixture_dir / "expected.json").read_text())
    raw = (fixture_dir / "input.md").read_text()
    rel_path = expected["source_relative_path"]

    diagnostics = list(compute_canonical_diagnostics(raw, rel_path))
    if klass in {"unresolved_fragment_id", "unresolved_tool_id"}:
        # Resolution requires the live registry / tool catalog.
        from openphysics.skills import load_builtin_fragment_registry
        from openphysics.mcp.server import build_registry as build_mcp_registry

        registry, _ = load_builtin_fragment_registry()
        known_fragments = {f.fragment_id for f in registry.fragments}
        known_tools = set(build_mcp_registry().keys())
        diagnostics.extend(
            detect_unresolved_id(
                raw,
                rel_path,
                known_fragment_ids=known_fragments,
                known_tool_ids=known_tools,
                expected_class=klass,  # type: ignore[arg-type]
            )
        )

    matching = [d for d in diagnostics if d.class_name == klass]
    assert matching, (
        f"expected a {klass} diagnostic, got: "
        f"{[d.class_name for d in diagnostics] or '<none>'}"
    )
    diag = matching[0]
    assert diag.severity == expected["severity"]
    if expected.get("field"):
        assert diag.field == expected["field"], (
            f"field mismatch on {klass}: got '{diag.field}'"
        )
    if expected.get("value"):
        assert diag.value == expected["value"], (
            f"value mismatch on {klass}: got '{diag.value}'"
        )

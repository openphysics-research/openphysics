"""Scaffolding: the package-data gate and the starter role's shape."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from openphysics.skills.scaffolding import (
    ScaffoldError,
    scaffold_capability,
    scaffold_role,
)
from openphysics.skills.sections import get_builtin_section_registry


def test_scaffold_writes_into_checkout_root(tmp_path: Path) -> None:
    path = scaffold_role("demo-role", source_root=tmp_path)
    assert path == tmp_path / "roles" / "demo-role.md"
    assert path.is_file()


def test_scaffold_refuses_package_data_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Installed-wheel shape: the resolved builtin root is package data.
    monkeypatch.setattr(
        "openphysics.skills.roots.builtin_root",
        lambda name, **kwargs: (tmp_path / "site-packages" / "openphysics" / name, "package"),
    )
    with pytest.raises(ScaffoldError, match="source checkout"):
        scaffold_role("demo-role")
    with pytest.raises(ScaffoldError, match="source checkout"):
        scaffold_capability("demo_capability")


def test_explicit_source_root_bypasses_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An explicit target (authoring fixtures, tests) is the caller's choice;
    # the gate only guards the default resolved root.
    monkeypatch.setattr(
        "openphysics.skills.roots.builtin_root",
        lambda name, **kwargs: (tmp_path / "site-packages" / "openphysics" / name, "package"),
    )
    path = scaffold_capability("demo_capability", source_root=tmp_path)
    assert path.is_file()


# --- the starter role follows the documented shape (skill-authoring §3.2) ---


def _scaffolded(tmp_path: Path) -> str:
    return scaffold_role("demo-role", source_root=tmp_path).read_text(encoding="utf-8")


def _frontmatter(text: str) -> dict:
    """Parse the frontmatter block. A naive ``split('---')`` will not do: the
    documented group headers are ``# --- Metadata ---`` comment lines."""
    lines = text.splitlines(keepends=True)
    assert lines[0].strip() == "---"
    closing = next(
        index for index, line in enumerate(lines[1:], start=1) if line.strip() == "---"
    )
    return yaml.safe_load("".join(lines[1:closing]))


def test_starter_role_carries_the_four_group_headers_in_order(tmp_path: Path) -> None:
    text = _scaffolded(tmp_path)
    positions = [
        text.index(header)
        for header in (
            "# --- Metadata ---",
            "# --- Tools ---",
            "# --- Data subscriptions ---",
            "# --- Fragments ---",
        )
    ]
    assert positions == sorted(positions)


def test_starter_role_groups_every_field_under_its_own_header(tmp_path: Path) -> None:
    text = _scaffolded(tmp_path)
    sections = get_builtin_section_registry().in_z_order()
    tool_fields = {s.id for s in sections if s.render == "tools"}
    fragment_fields = {s.id for s in sections if s.render != "tools"}

    def group_of(field: str) -> str:
        prefix = text[: text.index(f"\n{field}:")]
        return prefix.rsplit("# --- ", 1)[1].split(" ---", 1)[0]

    for field in (
        "block_id",
        "kind",
        "role_id",
        "display_name",
        "role_summary",
        "delegation_summary",
        "display_order",
        "must_be_main",
        "can_orchestrate",
        "capability_skills",
        "max_words",
    ):
        assert group_of(field) == "Metadata", field
    for field in {"primary_tools"} | tool_fields:
        assert group_of(field) == "Tools", field
    assert group_of("startup_state_subscription") == "Data subscriptions"
    for field in fragment_fields:
        assert group_of(field) == "Fragments", field


def test_starter_role_offers_every_declared_section(tmp_path: Path) -> None:
    """Including `caller_passes`, which the flat template omitted."""
    metadata = _frontmatter(_scaffolded(tmp_path))
    declared = {section.id for section in get_builtin_section_registry().sections}
    assert declared <= set(metadata)
    assert "caller_passes" in metadata


def test_starter_role_frontmatter_parses(tmp_path: Path) -> None:
    metadata = _frontmatter(_scaffolded(tmp_path))
    assert metadata["block_id"] == "role.demo-role"
    assert metadata["kind"] == "role"
    assert metadata["role_id"] == "demo-role"

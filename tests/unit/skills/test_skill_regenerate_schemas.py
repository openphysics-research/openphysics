"""Tests for the per-kind skill-block schema regenerator."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

from openphysics.skills import (
    load_builtin_fragment_registry,
    load_builtin_source_library,
)
from openphysics.skills.regenerate_schemas import (
    apply_schema_updates,
    build_schema_updates,
)


_REPO_SCHEMAS_DIR = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "openphysics"
    / "skill-source"
    / "schemas"
)


def _seed_schemas_dir(target: Path, *, strip_enums: bool = False) -> None:
    """Seed a temporary schemas/ dir from the repo's checked-in schemas.

    With ``strip_enums=True``, every enum (top-level on ``items`` or
    nested inside an ``oneOf`` string-form) is removed so the regenerator
    sees the schemas as out-of-date and writes fresh ones.
    """
    target.mkdir(parents=True, exist_ok=True)
    for filename in (
        "skill-block-role.schema.json",
        "skill-block-capability.schema.json",
    ):
        source = _REPO_SCHEMAS_DIR / filename
        if not strip_enums:
            shutil.copy(source, target / filename)
            continue
        schema = json.loads(source.read_text(encoding="utf-8"))
        for prop in (schema.get("properties") or {}).values():
            items = prop.get("items") if isinstance(prop, dict) else None
            if not isinstance(items, dict):
                continue
            items.pop("enum", None)
            for branch in items.get("oneOf", []) or []:
                if isinstance(branch, dict):
                    branch.pop("enum", None)
                    nested_items = branch.get("properties", {}).get("id", {})
                    if isinstance(nested_items, dict):
                        nested_items.pop("enum", None)
        (target / filename).write_text(
            json.dumps(schema, indent=2) + "\n", encoding="utf-8"
        )


def test_build_schema_updates_writes_fragment_id_enums(tmp_path: Path) -> None:
    _seed_schemas_dir(tmp_path)
    registry, _ = load_builtin_fragment_registry()
    library = load_builtin_source_library()

    updates = build_schema_updates(
        fragment_registry=registry,
        library=library,
        schemas_dir=tmp_path,
    )

    role_update = next(u for u in updates if u.path.name.endswith("role.schema.json"))
    role_schema = json.loads(role_update.new_text)
    # Each section accepts either a bare string or a {id, applies_when} mapping.
    items = role_schema["properties"]["startup_contract"]["items"]
    assert "oneOf" in items
    string_form = next(o for o in items["oneOf"] if o.get("type") == "string")
    startup_enum = string_form["enum"]
    assert "startup_step.call_comm_get_brief" in startup_enum
    # Sorted, deterministic.
    assert startup_enum == sorted(startup_enum)

    cap_update = next(
        u for u in updates if u.path.name.endswith("capability.schema.json")
    )
    cap_schema = json.loads(cap_update.new_text)
    # contributes_state_subscriptions was dropped — state subscriptions are
    # not a section in sections.yaml. Authors place them in role
    # startup_state_subscription only.
    assert "contributes_state_subscriptions" not in cap_schema["properties"]
    # The startup_state_subscription enum on the role schema is populated
    # from the operational-state catalog instead.
    role_subs = role_schema["properties"]["startup_state_subscription"][
        "items"
    ].get("enum", [])
    assert all(item.startswith("state_subscription.") for item in role_subs)
    assert role_subs == sorted(role_subs)


def test_capability_skills_enum_is_populated_from_library(tmp_path: Path) -> None:
    _seed_schemas_dir(tmp_path)
    registry, _ = load_builtin_fragment_registry()
    library = load_builtin_source_library()

    updates = build_schema_updates(
        fragment_registry=registry,
        library=library,
        schemas_dir=tmp_path,
    )
    role_update = next(u for u in updates if u.path.name.endswith("role.schema.json"))
    role_schema = json.loads(role_update.new_text)
    cap_skills_enum = role_schema["properties"]["capability_skills"]["items"]["enum"]
    assert "mathematica" in cap_skills_enum


def test_apply_schema_updates_writes_only_changed_files(tmp_path: Path) -> None:
    _seed_schemas_dir(tmp_path, strip_enums=True)
    registry, _ = load_builtin_fragment_registry()
    library = load_builtin_source_library()

    # First pass: apply, expect both schema files to change (seeds had no enums).
    first_updates = build_schema_updates(
        fragment_registry=registry,
        library=library,
        schemas_dir=tmp_path,
    )
    written = apply_schema_updates(first_updates)
    assert {p.name for p in written} == {
        "skill-block-role.schema.json",
        "skill-block-capability.schema.json",
    }

    # Second pass: nothing should change.
    second_updates = build_schema_updates(
        fragment_registry=registry,
        library=library,
        schemas_dir=tmp_path,
    )
    assert all(not u.changed for u in second_updates)
    assert apply_schema_updates(second_updates) == []


def test_check_mode_passes_when_repo_schemas_are_in_sync() -> None:
    """The repo's checked-in schemas must already be regenerated."""
    result = subprocess.run(
        [sys.executable, "-m", "openphysics.skills.regenerate_schemas", "--check"],
        capture_output=True,
        text=True,
        cwd=Path(__file__).resolve().parents[1],
    )
    assert result.returncode == 0, result.stderr


def test_schema_updates_preserve_unrelated_fields(tmp_path: Path) -> None:
    _seed_schemas_dir(tmp_path)
    registry, _ = load_builtin_fragment_registry()
    library = load_builtin_source_library()

    updates = build_schema_updates(
        fragment_registry=registry,
        library=library,
        schemas_dir=tmp_path,
    )
    role_update = next(u for u in updates if u.path.name.endswith("role.schema.json"))
    role_schema = json.loads(role_update.new_text)

    # Untouched structural fields persist.
    assert role_schema["properties"]["block_id"]["pattern"] == "^role\\.[a-z]([a-z0-9]|-[a-z0-9])*$"
    assert role_schema["properties"]["display_name"]["minLength"] == 1
    assert role_schema["additionalProperties"] is False

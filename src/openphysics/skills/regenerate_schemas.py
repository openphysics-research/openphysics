"""Regenerate fragment-id enums in the per-kind skill-block JSON schemas.

The per-kind skill-block schemas (``schemas/skill-block-*.schema.json``)
declare the shape of role/capability/guide frontmatter. The role and
capability schemas have one fragment-id-bearing field per section
declared in ``sections.yaml``; this module rewrites those fields'
``items`` blocks (``pattern``, ``enum``) from the current section
registry plus the live fragment / capability id catalog so authors get
id autocomplete and inline validation in the YAML extension.

Programmatic entry: :func:`build_schema_updates`,
:func:`apply_schema_updates`. CLI entry: ``python -m
openphysics.skills.regenerate_schemas [--check]``.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

from openphysics.skills.fragments import (
    FragmentRegistry,
    load_builtin_fragment_registry,
)
from openphysics.skills.library import SourceLibrary, load_builtin_source_library
from openphysics.skills.sections import (
    Section,
    SectionRegistry,
    get_builtin_section_registry,
    section_kind_pattern,
)
from openphysics.skills.state_subscriptions import known_state_subscription_ids


@dataclass(frozen=True, slots=True)
class SchemaUpdate:
    """One per-kind schema file's regenerated content."""

    path: Path
    new_text: str
    changed: bool


def build_schema_updates(
    *,
    fragment_registry: FragmentRegistry,
    library: SourceLibrary,
    schemas_dir: Path,
    section_registry: SectionRegistry | None = None,
) -> list[SchemaUpdate]:
    """Build updated schema texts. Read existing schemas, splice fresh enums.

    Returns one :class:`SchemaUpdate` per per-kind schema file. ``changed`` is
    ``True`` when the on-disk content differs from the regenerated content.
    """
    sections = section_registry or get_builtin_section_registry()
    capability_ids = sorted(
        cap.capability_id for cap in library.list_capability_metadata(section_registry=sections)
    )
    # Enumerated from the disk walk, not from a fixed kind list: a kind is a
    # folder under ``skill-source/fragments/``, so a newly-created one is
    # discovered here. A kind declared in
    # ``sections.yaml`` whose folder is still empty simply contributes no enum
    # members — ``_section_field_definition`` omits ``enum`` in that case, and
    # the kind-prefix ``pattern`` still constrains the field.
    fragment_ids_by_kind: dict[str, list[str]] = {
        kind.value: sorted(fragment_registry.ids_for_kind(kind))
        for kind in fragment_registry.kinds()
    }
    state_subscription_ids = sorted(known_state_subscription_ids())

    updates: list[SchemaUpdate] = []
    role_path = schemas_dir / "skill-block-role.schema.json"
    role_text = role_path.read_text(encoding="utf-8")
    role_schema = json.loads(role_text)
    _regenerate_role_schema(
        role_schema,
        sections=sections,
        fragment_ids_by_kind=fragment_ids_by_kind,
        capability_ids=capability_ids,
        state_subscription_ids=state_subscription_ids,
    )
    role_new = json.dumps(role_schema, indent=2, sort_keys=False) + "\n"
    updates.append(SchemaUpdate(path=role_path, new_text=role_new, changed=role_new != role_text))

    cap_path = schemas_dir / "skill-block-capability.schema.json"
    cap_text = cap_path.read_text(encoding="utf-8")
    cap_schema = json.loads(cap_text)
    _regenerate_capability_schema(
        cap_schema,
        sections=sections,
        fragment_ids_by_kind=fragment_ids_by_kind,
    )
    cap_new = json.dumps(cap_schema, indent=2, sort_keys=False) + "\n"
    updates.append(SchemaUpdate(path=cap_path, new_text=cap_new, changed=cap_new != cap_text))
    return updates


def apply_schema_updates(updates: list[SchemaUpdate]) -> list[Path]:
    """Write changed schema texts to disk. Returns the paths that changed."""
    changed: list[Path] = []
    for update in updates:
        if not update.changed:
            continue
        update.path.write_text(update.new_text, encoding="utf-8")
        changed.append(update.path)
    return changed


def _regenerate_role_schema(
    schema: dict,
    *,
    sections: SectionRegistry,
    fragment_ids_by_kind: dict[str, list[str]],
    capability_ids: list[str],
    state_subscription_ids: list[str],
) -> None:
    properties = schema.setdefault("properties", {})

    # Strip stale section-shaped properties (e.g. pre-rename
    # ``optional_tool_groups``) so the regen result matches sections.yaml
    # exactly. Only properties carrying the generated-field marker are
    # stripped; hand-authored frontmatter fields survive regardless of shape.
    for key in list(properties.keys()):
        if _is_generated_section_field(properties[key]):
            properties.pop(key, None)

    # capability_skills enum (each id allowed bare or with `^` preload prefix)
    cap_field = properties.get("capability_skills")
    if isinstance(cap_field, dict):
        items = cap_field.get("items")
        if isinstance(items, dict):
            if capability_ids:
                items["enum"] = [
                    entry
                    for cap_id in capability_ids
                    for entry in (cap_id, f"^{cap_id}")
                ]
            else:
                items.pop("enum", None)
            # The pattern must also admit the optional `^` preload prefix.
            items["pattern"] = "^\\^?[a-z][a-z0-9_]*$"

    # startup_state_subscription enum (state subscriptions are not a section)
    sub_field = properties.get("startup_state_subscription")
    if isinstance(sub_field, dict):
        items = sub_field.get("items")
        if isinstance(items, dict):
            if state_subscription_ids:
                items["enum"] = list(state_subscription_ids)
            else:
                items.pop("enum", None)

    # status_instructions enum (serve-delivered declarations; not a section —
    # the field's base shape is hand-authored, only the id enums regenerate).
    instruction_ids = fragment_ids_by_kind.get("status_instruction", [])
    instruction_field = properties.get("status_instructions")
    if isinstance(instruction_field, dict):
        for variant in (instruction_field.get("items") or {}).get("oneOf", []):
            target = (
                variant.get("properties", {}).get("id")
                if variant.get("type") == "object"
                else variant
            )
            if not isinstance(target, dict):
                continue
            if instruction_ids:
                target["enum"] = list(instruction_ids)
            else:
                target.pop("enum", None)

    # Per-section fields: rewrite items.pattern and items.enum from sections.yaml.
    for section in sections.sections:
        field_definition = _section_field_definition(section, fragment_ids_by_kind)
        properties[section.id] = field_definition


def _regenerate_capability_schema(
    schema: dict,
    *,
    sections: SectionRegistry,
    fragment_ids_by_kind: dict[str, list[str]],
) -> None:
    properties = schema.setdefault("properties", {})
    capability_sections = [s for s in sections.sections if s.render != "tools"]
    # Strip the retired ``contributes_*`` spelling and every generated
    # section field (by marker, never by shape — a hand-authored static
    # array property survives); capability section fields use the bare
    # section ids, same vocabulary as roles, rebuilt from sections.yaml.
    # The tools-render section is excluded: tool routing is provides_tools'
    # job (flat aliases + ``tool_group.*`` refs).
    for key in list(properties):
        if key.startswith("contributes_") or _is_generated_section_field(
            properties[key]
        ):
            properties.pop(key, None)
    for section in capability_sections:
        properties[section.id] = _section_field_definition(
            section, fragment_ids_by_kind
        )


def _section_field_definition(
    section: Section, fragment_ids_by_kind: dict[str, list[str]]
) -> dict:
    """Build the JSON Schema for one section's role/capability list field.

    Each entry may be a bare fragment id (string) or a mapping of the form
    ``{id: <fragment_id>, applies_when: {<predicate>}}``. The pattern and
    optional enum constrain accepted fragment kinds based on
    ``sections.yaml``.
    """
    enum_ids: list[str] = []
    for kind in section.accepts_kinds:
        enum_ids.extend(fragment_ids_by_kind.get(kind, []))
    enum_ids = sorted(set(enum_ids))
    pattern = section_kind_pattern(section.accepts_kinds)
    string_form: dict = {
        "type": "string",
        "pattern": pattern,
    }
    if enum_ids:
        string_form["enum"] = enum_ids
    mapping_id_schema: dict = {
        "type": "string",
        "pattern": pattern,
    }
    if enum_ids:
        mapping_id_schema["enum"] = enum_ids
    mapping_form: dict = {
        "type": "object",
        "required": ["id"],
        "properties": {
            "id": mapping_id_schema,
            "applies_when": {
                "type": "object",
                "additionalProperties": True,
            },
        },
        "additionalProperties": False,
    }
    return {
        "type": "array",
        # Generated-field marker: the regen strips section fields by this
        # stamp (never by array shape), so a hand-authored static array
        # property can never be clobbered. Draft-7 ignores unknown keywords.
        "x-openphysics-generated": "section-field",
        "items": {"oneOf": [string_form, mapping_form]},
    }


def _is_generated_section_field(value: object) -> bool:
    return (
        isinstance(value, dict)
        and value.get("x-openphysics-generated") == "section-field"
    )


def _default_schemas_dir() -> Path:
    """The built-in ``schemas/`` directory."""
    from .roots import schemas_root

    return schemas_root()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Regenerate fragment-id enums in the per-kind skill-block JSON schemas."
        )
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help=(
            "Exit non-zero if the on-disk schemas would change. Useful in CI to "
            "catch authors who edit a fragment without re-running the regenerator."
        ),
    )
    parser.add_argument(
        "--schemas-dir",
        type=Path,
        default=None,
        help="Override the schemas/ directory (defaults to repo-relative).",
    )
    args = parser.parse_args(argv)

    schemas_dir = args.schemas_dir or _default_schemas_dir()
    fragment_registry, _ = load_builtin_fragment_registry()
    library = load_builtin_source_library()
    sections = get_builtin_section_registry()
    updates = build_schema_updates(
        fragment_registry=fragment_registry,
        library=library,
        schemas_dir=schemas_dir,
        section_registry=sections,
    )
    changed_updates = [u for u in updates if u.changed]

    if args.check:
        if changed_updates:
            print(
                "skill-block schemas are out of date. Files needing regeneration:",
                file=sys.stderr,
            )
            for update in changed_updates:
                print(f"  {update.path}", file=sys.stderr)
            print(
                "Run: python -P -m openphysics.skills.regenerate_schemas",
                file=sys.stderr,
            )
            return 1
        return 0

    if not changed_updates:
        print("skill-block schemas already up to date.")
        return 0
    written = apply_schema_updates(updates)
    print(f"Updated {len(written)} schema file(s):")
    for path in written:
        print(f"  {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

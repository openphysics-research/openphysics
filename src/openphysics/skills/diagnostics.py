"""Canonical-class diagnostic helper for the validator-agreement gate.

The TypeScript extension's ``validateSkillSource`` and this Python helper
both consume the per-class fixtures under ``tests/fixtures/skill_diagnostics/``
and must emit matching diagnostics. The class enum lives in
``schemas/diagnostic-classes.json``.

This module is intentionally separate from ``validate_source_library``:
the daemon's live validator uses ad-hoc rule checks tuned for the
existing skill source tree, and we don't want adding JSON-Schema
validation here to start failing the live tree on schema-shape issues
the daemon historically tolerated. ``compute_canonical_diagnostics`` is
parity-only; the agreement test in
``tests/test_skill_authoring_diagnostics.py`` is its only consumer today.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml as _yaml


DiagnosticClass = Literal[
    "yaml_parse_error",
    "schema_violation",
    "required_field_missing",
    "type_mismatch",
    "unresolved_fragment_id",
    "unresolved_tool_id",
    "duplicate_in_list",
]

DiagnosticSeverity = Literal["error", "warning"]


@dataclass(frozen=True, slots=True)
class CanonicalDiagnostic:
    class_name: DiagnosticClass
    severity: DiagnosticSeverity
    field: str
    value: str
    message: str


_SEVERITY: dict[str, DiagnosticSeverity] = {
    "yaml_parse_error": "error",
    "schema_violation": "error",
    "required_field_missing": "error",
    "type_mismatch": "error",
    "unresolved_fragment_id": "error",
    "unresolved_tool_id": "error",
    "duplicate_in_list": "warning",
}


# --- path classification (mirrors TS classifySkillSourcePath) ---


def _classify(source_relative_path: str) -> tuple[str, str | None] | None:
    parts = Path(source_relative_path).as_posix().split("/")
    try:
        idx = parts.index("skill-source")
    except ValueError:
        return None
    if idx + 1 >= len(parts):
        return None
    dir_name = parts[idx + 1]
    if dir_name == "roles":
        return ("role", None)
    if dir_name == "capabilities":
        return ("capability", None)
    if dir_name == "canon":
        return ("canon", None)
    if dir_name == "guides":
        return ("guide", None)
    if dir_name == "fragments":
        if idx + 2 >= len(parts):
            return None
        return ("fragment", parts[idx + 2])
    return None


_BLOCK_SCHEMA_FILES: dict[str, str] = {
    "role": "skill-block-role.schema.json",
    "capability": "skill-block-capability.schema.json",
    "guide": "skill-block-guide.schema.json",
    "canon": "skill-block-canon.schema.json",
}

# Fragment kinds are an open set (a folder under ``fragments/`` declares one),
# so the per-kind schema is resolved by name convention rather than a fixed
# table. A kind with no file of its own falls back to the universal fragment
# schema.
_UNIVERSAL_FRAGMENT_SCHEMA = "fragment.schema.json"


def _fragment_schema_names(fragment_kind: str) -> list[str]:
    return [
        f"fragment-{fragment_kind.replace('_', '-')}.schema.json",
        _UNIVERSAL_FRAGMENT_SCHEMA,
    ]


def _schema_root() -> Path:
    from .roots import schemas_root

    return schemas_root()


def _load_schema(classification: tuple[str, str | None]) -> dict[str, Any] | None:
    block_kind, fragment_kind = classification
    if block_kind == "fragment":
        if not fragment_kind:
            return None
        names = _fragment_schema_names(fragment_kind)
    else:
        name = _BLOCK_SCHEMA_FILES.get(block_kind)
        if name is None:
            return None
        names = [name]
    root = _schema_root()
    for name in names:
        candidate = root / name
        if not candidate.is_file():
            continue
        try:
            return json.loads(candidate.read_text())
        except (OSError, json.JSONDecodeError):
            return None
    return None


def _classify_jsonschema_error(keyword: str) -> DiagnosticClass:
    if keyword == "required":
        return "required_field_missing"
    if keyword in {"type", "enum"}:
        return "type_mismatch"
    return "schema_violation"


def compute_canonical_diagnostics(
    raw: str, source_relative_path: str
) -> list[CanonicalDiagnostic]:
    """Run the canonical-class diagnostic pipeline on a single skill source
    document.

    Pipeline:
    1. Parse frontmatter as YAML; report ``yaml_parse_error`` on failure.
    2. Validate the parsed metadata against the per-kind JSON Schema in
       ``schemas/`` (using ``jsonschema.Draft7Validator``); map ajv-
       style keyword to canonical class.
    3. Walk every list field; report a ``duplicate_in_list`` warning
       for the second occurrence of any item.
    """
    out: list[CanonicalDiagnostic] = []

    lines = raw.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        # No frontmatter at all is itself a parse-style error for skill source.
        out.append(
            CanonicalDiagnostic(
                class_name="yaml_parse_error",
                severity=_SEVERITY["yaml_parse_error"],
                field="",
                value="",
                message="Source block must start with YAML front matter delimited by '---'.",
            )
        )
        return out
    closing = None
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            closing = index
            break
    if closing is None:
        out.append(
            CanonicalDiagnostic(
                class_name="yaml_parse_error",
                severity=_SEVERITY["yaml_parse_error"],
                field="",
                value="",
                message="Front matter is missing a closing '---' delimiter.",
            )
        )
        return out
    metadata_text = "".join(lines[1:closing])
    try:
        metadata = _yaml.safe_load(metadata_text) or {}
    except _yaml.YAMLError as exc:
        out.append(
            CanonicalDiagnostic(
                class_name="yaml_parse_error",
                severity=_SEVERITY["yaml_parse_error"],
                field="",
                value="",
                message=f"YAML parse error: {exc}",
            )
        )
        return out
    if not isinstance(metadata, dict):
        out.append(
            CanonicalDiagnostic(
                class_name="yaml_parse_error",
                severity=_SEVERITY["yaml_parse_error"],
                field="",
                value="",
                message="Front matter must be a YAML mapping.",
            )
        )
        return out

    classification = _classify(source_relative_path)
    if classification is None:
        return out

    schema = _load_schema(classification)
    if schema is not None:
        from jsonschema import Draft7Validator

        validator = Draft7Validator(schema)
        for error in validator.iter_errors(metadata):
            cls = _classify_jsonschema_error(error.validator)
            field = ""
            value = ""
            if error.absolute_path:
                field = str(list(error.absolute_path)[0])
            if cls == "required_field_missing":
                missing = error.message.split("'")
                if len(missing) >= 2:
                    value = missing[1]
            out.append(
                CanonicalDiagnostic(
                    class_name=cls,
                    severity=_SEVERITY[cls],
                    field=field,
                    value=value,
                    message=error.message,
                )
            )

    # Duplicate-within-list pass.
    for field_name, field_value in metadata.items():
        if not isinstance(field_value, list):
            continue
        seen: set[str] = set()
        for item in field_value:
            if not isinstance(item, str):
                continue
            if item in seen:
                out.append(
                    CanonicalDiagnostic(
                        class_name="duplicate_in_list",
                        severity=_SEVERITY["duplicate_in_list"],
                        field=str(field_name),
                        value=item,
                        message=f"Duplicate '{item}' in {field_name}",
                    )
                )
                continue
            seen.add(item)

    return out


def _build_field_map() -> dict[tuple[str, str], str]:
    """Derive the (block_kind, field_name) → fragment_kind map from sections.yaml.

    ``startup_state_subscription`` is excluded: it doesn't take fragment ids
    (state subscriptions have their own catalog) and is validated by a
    dedicated path with its own ``unresolved_state_subscription`` diagnostic.
    """
    from openphysics.skills.sections import get_builtin_section_registry

    out: dict[tuple[str, str], str] = {}
    registry = get_builtin_section_registry()
    for section in registry.sections:
        # The diagnostics agreement gate is keyed on a single fragment kind per
        # field, so we record the first declared kind per section. Multi-kind
        # sections still validate via the live registry — the agreement test
        # only needs a representative kind to look up the catalog.
        kind = section.accepts_kinds[0] if section.accepts_kinds else ""
        if not kind:
            continue
        out[("role", section.id)] = kind
        if section.render != "tools":
            out[("capability", section.id)] = kind
    return out


def detect_unresolved_id(
    raw: str,
    source_relative_path: str,
    *,
    known_fragment_ids: set[str],
    known_tool_ids: set[str],
    expected_class: DiagnosticClass,
) -> list[CanonicalDiagnostic]:
    """Companion pass for ``unresolved_fragment_id`` / ``unresolved_tool_id``.

    Kept separate from :func:`compute_canonical_diagnostics` because
    resolution requires the live registry / tool catalog; the schema +
    duplicate-list pipeline does not. The agreement test invokes this
    only for the two unresolved-id classes.
    """
    out: list[CanonicalDiagnostic] = []
    classification = _classify(source_relative_path)
    if classification is None:
        return out

    lines = raw.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return out
    closing = None
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            closing = index
            break
    if closing is None:
        return out
    metadata_text = "".join(lines[1:closing])
    try:
        metadata = _yaml.safe_load(metadata_text) or {}
    except _yaml.YAMLError:
        return out
    if not isinstance(metadata, dict):
        return out

    # Field-to-catalog map (mirrors TS fieldMap.ts).
    fragment_fields: dict[tuple[str, str], str] = _build_field_map()
    tool_fields: set[tuple[str, str]] = {
        ("role", "primary_tools"),
        ("capability", "provides_tools"),
        ("guide", "provides_tools"),
        ("fragment", "tool_ids"),
    }

    block_kind = classification[0]
    for field_name, field_value in metadata.items():
        if not isinstance(field_value, list):
            continue
        if expected_class == "unresolved_fragment_id":
            kind_key = fragment_fields.get((block_kind, str(field_name)))
            if kind_key is None:
                continue
            for item in field_value:
                if not isinstance(item, str):
                    continue
                if item not in known_fragment_ids:
                    out.append(
                        CanonicalDiagnostic(
                            class_name="unresolved_fragment_id",
                            severity=_SEVERITY["unresolved_fragment_id"],
                            field=str(field_name),
                            value=item,
                            message=f"Unresolved fragment id '{item}' in {field_name}",
                        )
                    )
        elif expected_class == "unresolved_tool_id":
            tool_key = (block_kind, str(field_name))
            if classification[0] == "fragment":
                tool_key = ("fragment", str(field_name))
            if tool_key not in tool_fields:
                continue
            for item in field_value:
                if not isinstance(item, str):
                    continue
                if item not in known_tool_ids:
                    out.append(
                        CanonicalDiagnostic(
                            class_name="unresolved_tool_id",
                            severity=_SEVERITY["unresolved_tool_id"],
                            field=str(field_name),
                            value=item,
                            message=f"Unresolved tool id '{item}' in {field_name}",
                        )
                    )
    return out

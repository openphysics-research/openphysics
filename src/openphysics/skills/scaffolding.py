"""Scaffold starter role/capability files under skill-source/.

Both scaffolds refuse to overwrite an existing file; the human owns the
file thereafter.
"""

from __future__ import annotations

import re
from pathlib import Path


# Capability ids are snake_case (e.g. ``mathematica``); role ids are kebab-case
# with each ``-`` between alphanumerics — no ``--`` substring, no leading/trailing
# ``-`` — so the ``--`` role-set key separator (`calculator-critic--coder-critic`)
# splits a composed key back into its roles unambiguously.
_VALID_ID_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
_VALID_ROLE_ID_RE = re.compile(r"^[a-z]([a-z0-9]|-[a-z0-9])*$")


class ScaffoldError(ValueError):
    """Raised when the requested id is malformed."""


def scaffold_role(role_id: str, *, source_root: Path | None = None) -> Path:
    """Write a starter role file. Raises FileExistsError when present."""
    if not _VALID_ROLE_ID_RE.match(role_id):
        raise ScaffoldError(
            f"Invalid role id '{role_id}'. Use lowercase letters, digits, and '-'."
        )
    root = _authoring_root(source_root)
    roles_dir = root / "roles"
    roles_dir.mkdir(parents=True, exist_ok=True)
    target = roles_dir / f"{role_id}.md"
    if target.exists():
        raise FileExistsError(f"Role file already exists: {target}")
    target.write_text(_role_template(role_id), encoding="utf-8")
    return target


def scaffold_capability(
    capability_id: str, *, source_root: Path | None = None
) -> Path:
    """Write a starter capability file. Raises FileExistsError when present."""
    if not _VALID_ID_RE.match(capability_id):
        raise ScaffoldError(
            f"Invalid capability id '{capability_id}'. "
            "Use lowercase letters, digits, '_', and '-'."
        )
    root = _authoring_root(source_root)
    caps_dir = root / "capabilities"
    caps_dir.mkdir(parents=True, exist_ok=True)
    target = caps_dir / f"{capability_id}.md"
    if target.exists():
        raise FileExistsError(f"Capability file already exists: {target}")
    target.write_text(_capability_template(capability_id), encoding="utf-8")
    return target


def _authoring_root(source_root: Path | None) -> Path:
    """Resolve the skill-source root to author into, refusing package data.

    Scaffolding must never write into an installed wheel's bundled skill-source
    (read-only, and overwritten on update). The gate applies to the resolved
    root whether it comes from the default resolution or an explicit override.
    """
    from .roots import builtin_root

    bundled_root, provenance = builtin_root("skill-source")
    if source_root is not None:
        if provenance == "package" and source_root.resolve() == bundled_root.resolve():
            raise ScaffoldError(
                "Skill authoring requires a source checkout; the installed "
                "package's bundled skill-source is read-only."
            )
        return source_root
    if provenance == "package":
        raise ScaffoldError(
            "Skill authoring requires a source checkout; the installed "
            "package's bundled skill-source is read-only."
        )
    return bundled_root


def _role_template(role_id: str) -> str:
    """A starter role file in the documented shape.

    Role frontmatter is grouped into
    Metadata / Tools / Data subscriptions / Fragments, in that order, with a
    comment header per group. The Fragments group is enumerated from
    ``sections.yaml`` in z-order rather than hardcoded, so a scaffolded role
    always offers exactly the sections the library declares — the ``tools``
    section belongs to the Tools group and is emitted there.
    """
    from .sections import get_builtin_section_registry

    display = role_id.replace("-", " ").replace("_", " ").title()
    sections = get_builtin_section_registry().in_z_order()
    fragment_fields = "".join(
        f"{section.id}: []\n" for section in sections if section.render != "tools"
    )
    tool_group_fields = "".join(
        f"{section.id}: []\n" for section in sections if section.render == "tools"
    )
    return (
        "---\n"
        "# yaml-language-server: $schema=../../schemas/skill-block-role.schema.json\n"
        "\n"
        "# --- Metadata ---\n"
        f"block_id: role.{role_id}\n"
        "kind: role\n"
        f"role_id: {role_id}\n"
        f"display_name: {display}\n"
        f'role_summary: "TODO: one-sentence summary of {role_id}."\n'
        f'delegation_summary: "TODO: when to delegate to {role_id}."\n'
        "display_order: 100\n"
        "must_be_main: false\n"
        "can_orchestrate: false\n"
        "capability_skills: []\n"
        "max_words: 500\n"
        "\n"
        "# --- Tools ---\n"
        "primary_tools: []\n"
        f"{tool_group_fields}"
        "\n"
        "# --- Data subscriptions ---\n"
        "startup_state_subscription: []\n"
        "\n"
        "# --- Fragments ---\n"
        f"{fragment_fields}"
        "---\n"
        f"\nTODO: starter prose for the {display} role.\n"
    )


def _capability_template(capability_id: str) -> str:
    display = capability_id.replace("-", " ").replace("_", " ").title()
    return (
        "---\n"
        f"# yaml-language-server: $schema=../../schemas/skill-block-capability.schema.json\n"
        f"block_id: capability.{capability_id}\n"
        "kind: capability\n"
        f"capability_id: {capability_id}\n"
        f"display_name: {display}\n"
        "render_as_separate_skill_file: false\n"
        "render_when_unattached: false\n"
        "provides_tools: []\n"
        "max_words: 500\n"
        "---\n"
        f"\nTODO: starter prose for the {display} capability.\n"
    )

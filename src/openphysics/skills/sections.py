"""Section registry loaded from ``skill-source/sections.yaml``.

Sections declare what fragment-bearing fields appear in a role bundle,
their heading text, z-order, accepted fragment kinds, and render mode.
The registry is the single source of truth: role validation,
compositor rendering, capability section-contribution derivation,
and schema regeneration all read from it.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ._source_cache import cached_by_source_signature
from typing import Iterable, Literal

import yaml


RenderMode = Literal["bullet_list", "named_bullet_list", "prose", "tools"]
RENDER_MODES: tuple[RenderMode, ...] = (
    "bullet_list",
    "named_bullet_list",
    "prose",
    "tools",
)


@dataclass(frozen=True, slots=True)
class Section:
    """One declared role-bundle section."""

    id: str
    display: str
    z_order: int
    accepts_kinds: tuple[str, ...]
    render: RenderMode


@dataclass(frozen=True, slots=True)
class SectionRegistry:
    """Ordered list of role-bundle sections."""

    sections: tuple[Section, ...]

    def by_id(self, section_id: str) -> Section | None:
        for section in self.sections:
            if section.id == section_id:
                return section
        return None

    def ids(self) -> tuple[str, ...]:
        return tuple(section.id for section in self.sections)

    def in_z_order(self) -> tuple[Section, ...]:
        return tuple(sorted(self.sections, key=lambda s: (s.z_order, s.id)))


def load_section_registry(path: str | Path) -> SectionRegistry:
    """Load a section registry from an explicit sections.yaml path."""
    return _parse_sections(Path(path).read_text(encoding="utf-8"))


def load_builtin_section_registry() -> SectionRegistry:
    """Load the built-in section registry (checkout or package data)."""
    from .roots import skill_source_root

    return load_section_registry(skill_source_root() / "sections.yaml")


def get_builtin_section_registry() -> SectionRegistry:
    """Cached accessor for the builtin section registry.

    Recomputed only when the ``skill-source`` tree changes (see
    :func:`openphysics.skills._source_cache.cached_by_source_signature`).
    """
    return cached_by_source_signature(
        "section_registry", load_builtin_section_registry
    )


def _parse_sections(text: str) -> SectionRegistry:
    raw = yaml.safe_load(text) or []
    if not isinstance(raw, list):
        raise ValueError("sections.yaml must be a YAML list at the top level.")
    seen_ids: set[str] = set()
    sections: list[Section] = []
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise ValueError(f"sections.yaml entry at index {index} must be a mapping.")
        try:
            section_id = str(entry["id"]).strip()
            display = str(entry["display"]).strip()
            z_order = int(entry["z_order"])
            accepts_raw = entry["accepts_kinds"]
            render = str(entry["render"]).strip()
        except KeyError as missing:
            raise ValueError(
                f"sections.yaml entry at index {index} is missing required key {missing}."
            ) from missing
        if not section_id:
            raise ValueError(f"sections.yaml entry at index {index} has empty id.")
        if section_id in seen_ids:
            raise ValueError(f"sections.yaml entry at index {index} duplicates id '{section_id}'.")
        seen_ids.add(section_id)
        if not isinstance(accepts_raw, list) or not accepts_raw:
            raise ValueError(
                f"sections.yaml entry '{section_id}' must declare a non-empty 'accepts_kinds' list."
            )
        accepts = tuple(str(kind).strip() for kind in accepts_raw)
        if render not in RENDER_MODES:
            raise ValueError(
                f"sections.yaml entry '{section_id}' has unknown render mode '{render}'. "
                f"Expected one of {sorted(RENDER_MODES)}."
            )
        sections.append(
            Section(
                id=section_id,
                display=display,
                z_order=z_order,
                accepts_kinds=accepts,
                render=render,  # type: ignore[arg-type]
            )
        )
    return SectionRegistry(sections=tuple(sections))


def section_kind_pattern(accepts_kinds: Iterable[str]) -> str:
    """Build a JSON Schema ``pattern`` matching any of the listed kind prefixes."""
    parts = [f"{kind}\\." for kind in accepts_kinds]
    if len(parts) == 1:
        return f"^{parts[0]}[a-z][a-z0-9_]*$"
    alt = "|".join(parts)
    return f"^({alt})[a-z][a-z0-9_]*$"

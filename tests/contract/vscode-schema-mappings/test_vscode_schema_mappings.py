"""Every per-kind fragment schema carries a `yaml.schemas` mapping.

Authored fragments each carry a `# yaml-language-server: $schema=` modeline, and
that modeline is what drives validation in the editor. The workspace map in
`.vscode/settings.json` is the layer beneath it: it catches a file whose modeline
is missing or wrong, and it applies without depending on per-file text. A fragment
kind absent from the map therefore validates only as well as its authors remember
the modeline.

The map was already short of two kinds before the authored trees moved, so the
gap survived a wholesale path update unnoticed. These tests make the next added
kind fail here instead.

Two schema files are deliberately unmapped and pinned as such below:
`fragment.schema.json` is the universal fallback a kind uses when it declares no
per-kind schema, so mapping it needs a `fragments/**/*.md` glob that collides with
every per-kind entry; `diagnostic-classes.json` is an enum list rather than a
block schema and validates no file directly.
"""

from __future__ import annotations

import json
from pathlib import Path

PUBLIC_ROOT = Path(__file__).resolve().parents[3]
SETTINGS = PUBLIC_ROOT / ".vscode" / "settings.json"
SKILL_SOURCE = PUBLIC_ROOT / "src" / "openphysics" / "skill-source"
SCHEMAS = SKILL_SOURCE / "schemas"

#: Schema files that validate no authored file directly. See the module docstring.
UNMAPPED_BY_DESIGN = {
    "fragment.schema.json",
    "diagnostic-classes.json",
}


def _mappings() -> dict[str, str]:
    return json.loads(SETTINGS.read_text(encoding="utf-8"))["yaml.schemas"]


def _rel(path: Path) -> str:
    return path.relative_to(PUBLIC_ROOT).as_posix()


def test_every_fragment_kind_directory_is_mapped() -> None:
    """A kind is a `fragments/` subdirectory name; each needs its own glob."""
    mapped_globs = set(_mappings().values())
    kinds = sorted(p.name for p in (SKILL_SOURCE / "fragments").iterdir() if p.is_dir())
    missing = [
        kind
        for kind in kinds
        if f"src/openphysics/skill-source/fragments/{kind}/**/*.md" not in mapped_globs
    ]
    assert not missing, (
        "fragment kinds with no .vscode/settings.json yaml.schemas mapping: "
        f"{missing}. Add one entry per kind, pointing at "
        "schemas/fragment-<kind-with-dashes>.schema.json."
    )


def test_every_schema_file_is_mapped_or_pinned_as_unmapped() -> None:
    """The count reconciles: schemas on disk == mapped + deliberately unmapped."""
    mapped_schemas = set(_mappings())
    on_disk = {p.name for p in SCHEMAS.iterdir() if p.suffix == ".json"}
    unmapped = {name for name in on_disk if _rel(SCHEMAS / name) not in mapped_schemas}
    assert unmapped == UNMAPPED_BY_DESIGN, (
        "schemas/ and the yaml.schemas map disagree. Newly unmapped: "
        f"{sorted(unmapped - UNMAPPED_BY_DESIGN)}; no longer unmapped: "
        f"{sorted(UNMAPPED_BY_DESIGN - unmapped)}. Either add a mapping or record "
        "the file in UNMAPPED_BY_DESIGN with the reason in the docstring."
    )


def test_mapped_schemas_and_globs_resolve() -> None:
    """A mapping naming a file that does not exist validates nothing, silently."""
    dangling_schemas = [
        schema for schema in _mappings() if not (PUBLIC_ROOT / schema).is_file()
    ]
    assert not dangling_schemas, f"yaml.schemas keys with no file: {dangling_schemas}"

    dangling_targets = [
        glob
        for glob in _mappings().values()
        if not list(PUBLIC_ROOT.glob(glob))
    ]
    assert not dangling_targets, (
        f"yaml.schemas globs matching no authored file: {dangling_targets}"
    )

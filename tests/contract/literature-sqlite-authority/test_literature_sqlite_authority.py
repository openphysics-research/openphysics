"""SQLite is the catalog authority for literature metadata (half 2).

The literature authority rule:
"Catalog metadata indexed in literature metadata tables,
outside the dependency graph." The migration deliberately did not move the
legacy YAML catalog skeleton into the runtime — the SQLite tables are the
single source of truth.

This contract test pins two related guarantees:

1. The runtime literature surface never reads from a YAML / JSON
   catalog file under `.openphysics/` or anywhere else under the
   project root. The only catalog reads go through
   `LiteratureCatalog` which is backed by SQLite.
2. No code under `src/openphysics/capabilities/literature/`
   imports a YAML parser to read a catalog file (per-paper
   `bibtex` / `notes` files are markdown, not YAML).
"""

from __future__ import annotations

from pathlib import Path

import openphysics.capabilities.literature as literature


REPO_ROOT = Path(__file__).resolve().parents[3]
LITERATURE_PKG = REPO_ROOT / "src" / "openphysics" / "capabilities" / "literature"


def test_literature_module_does_not_import_yaml() -> None:
    """No literature client module imports a YAML parser.

    Importing YAML inside the literature client would mean some path
    is treating an on-disk YAML file as catalog input — that would
    violate the SQLite-as-authority rule even if the wired-up tests
    never exercise the path. We grep the source instead of relying
    on import-time introspection because some YAML-using paths might
    be defer-imported."""
    for py_file in LITERATURE_PKG.rglob("*.py"):
        source = py_file.read_text(encoding="utf-8")
        # Allow yaml in this file's docstring; only flag actual import statements.
        for line in source.splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            assert not (
                stripped.startswith("import yaml")
                or stripped.startswith("from yaml ")
                or stripped.startswith("from ruamel.yaml ")
                or stripped.startswith("import ruamel.yaml")
            ), (
                f"S24: {py_file.relative_to(REPO_ROOT)} imports a YAML parser. "
                "SQLite is the catalog authority; YAML must not enter the "
                "runtime literature surface."
            )


def test_literature_package_source_never_references_a_catalog_file() -> None:
    """The package source never references a YAML/JSON catalog file
    path as authoritative."""
    catalog_path_strings = ("catalog.yaml", "catalog.yml", "catalog.json")
    for py_file in LITERATURE_PKG.rglob("*.py"):
        source = py_file.read_text(encoding="utf-8")
        for marker in catalog_path_strings:
            assert marker not in source, (
                f"S24: {py_file.relative_to(REPO_ROOT)} references {marker!r}, "
                "suggesting a YAML/JSON catalog file path is treated as "
                "authoritative. SQLite is the catalog authority."
            )


def test_literature_facade_exposes_only_sqlite_backed_catalog() -> None:
    """The package re-exports `LiteratureCatalog` whose storage is
    `OpenPhysicsStore` (SQLite). The package surface must not export
    any YAML-backed catalog class."""
    public_names = set(getattr(literature, "__all__", dir(literature)))
    forbidden = {"YamlCatalog", "FileCatalog", "JSONCatalog"}
    assert public_names.isdisjoint(forbidden), (
        f"S24: literature package exports forbidden catalog backends: "
        f"{public_names & forbidden}"
    )
    assert "LiteratureCatalog" in public_names, (
        "LiteratureCatalog must be exported as the SQLite-backed catalog facade."
    )

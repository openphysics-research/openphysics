"""Built-in resource root resolution (``skill-source/`` and ``schemas/``).

The authored trees are package data, so a root is always ``pkg_root / name``
— identical in a source checkout, an editable install, and an installed
wheel. Nothing is layered and nothing is staged.

Provenance is a separate question the resolved path cannot answer, and it is
load-bearing: the extension refuses to activate an installed backend that
reports anything but ``"package"``, and scaffolding refuses to write into a
``"package"`` tree. It is derived from the environment — the authoring marker
two levels above the package root. A source checkout has the marker at its
repo root (``src/openphysics/`` → repo root); an editable install resolves
the package root inside that same checkout, so the marker covers it too. An
installed wheel puts the package root under ``site-packages/``, whose
grandparent is the interpreter's library directory and carries no marker.
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path
from typing import Literal

Provenance = Literal["checkout", "package"]


def _package_root() -> Path:
    pkg_init = resources.files("openphysics").joinpath("__init__.py")
    return Path(str(pkg_init)).parent


def provenance_for(package_root: Path) -> Provenance:
    """Whether ``package_root`` sits inside an OpenPhysics source checkout."""
    from ..authoring_mode import detect_authoring_mode

    return "checkout" if detect_authoring_mode(package_root.parent.parent) else "package"


def builtin_root(
    name: str, *, package_root: Path | None = None
) -> tuple[Path, Provenance]:
    """Resolve the built-in root for ``name`` with its provenance.

    ``package_root`` is injectable for testing either provenance without
    installing anything.
    """
    pkg_root = package_root if package_root is not None else _package_root()
    return pkg_root / name, provenance_for(pkg_root)


def skill_source_root() -> Path:
    """The built-in ``skill-source/`` tree."""
    return builtin_root("skill-source")[0]


def schemas_root() -> Path:
    """The built-in ``schemas/`` tree, nested inside ``skill-source/``."""
    return builtin_root("skill-source")[0] / "schemas"

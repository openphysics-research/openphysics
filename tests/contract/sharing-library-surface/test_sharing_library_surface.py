"""No module reads a private name of a module of the sharing library.

``sharing.md`` § Library API: the names it lists are what the library's own
modules and the code outside it call across module boundaries, and a module's
private helpers are its own. A module of the library is ``openphysics.sharing``
or one whose dotted name begins ``openphysics.sharing.``. The gate walks the
syntax tree of every module of the package and holds that none reads, from a
module of the library other than itself, a name that starts with one
underscore, by either of these forms:

- an imported name, absolute or relative (``from .origin import _key``,
  ``from openphysics.sharing.origin import _key``, ``from .families import
  _rows``);
- an attribute of a name bound to such a module, by any import form
  (``origin_module._key`` after ``from . import origin as origin_module``,
  ``openphysics.sharing.origin._key`` after ``import openphysics.sharing.origin``).

The one read let through is of a private module of the reader's own package:
the family serializers' ``from . import _rows``. A private name of a sibling
module is refused, and so is a private module of another package.

What escapes it: a private method or attribute read on an object (a store's
``_connect``, a handle's helper), since an object's type is not read from the
syntax; a ``getattr`` with the name as text; a name bound to the module in
another way than an import; and the tests, which read private names to stand
in for them. A parameter or local variable with an imported module's name can
be flagged as a read of that module.

The scan holds to a sentinel, a read it must see (``discovery.py``'s of
``origin.file_key``), so a scan that resolved no relative import would fail
rather than pass; and its forms are its cases below.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import NamedTuple

import pytest

import openphysics

_PACKAGE = Path(openphysics.__file__).resolve().parent

_LIBRARY = "openphysics.sharing"

#: A read the scan must see: `discovery.py`'s of `origin.file_key`.
_SENTINEL = ("openphysics.sharing.discovery", "openphysics.sharing.origin", "file_key")


class _Read(NamedTuple):
    """One read of a name of another module: its line, the module read, and
    the name."""

    line: int
    module: str
    name: str


def _modules() -> dict[str, bool]:
    """Every module of the package by its dotted name, and whether it is a
    package."""
    found: dict[str, bool] = {}
    for path in _PACKAGE.rglob("*.py"):
        parts = path.relative_to(_PACKAGE.parent).with_suffix("").parts
        if parts[-1] == "__init__":
            found[".".join(parts[:-1])] = True
        else:
            found[".".join(parts)] = False
    return found


def _dotted(path: Path) -> str:
    parts = path.relative_to(_PACKAGE.parent).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _package_of(module: str, is_package: bool) -> str:
    return module if is_package else module.rpartition(".")[0]


def _in_library(module: str) -> bool:
    return module == _LIBRARY or module.startswith(_LIBRARY + ".")


def _is_private(name: str) -> bool:
    return name.startswith("_") and not name.startswith("__")


def _reads(source: str, module: str, modules: dict[str, bool]) -> list[_Read]:
    """Every read in ``source`` of a name of another module of the package: an
    imported name, and an attribute of a name an import bound to a module."""
    package = _package_of(module, modules.get(module, False))
    tree = ast.parse(source)
    reads: list[_Read] = []
    bound: dict[str, str] = {}

    def absolute(node: ast.ImportFrom) -> str:
        if not node.level:
            return node.module or ""
        base = package.split(".")
        base = base[: len(base) - (node.level - 1)]
        return ".".join([*base, *([node.module] if node.module else [])])

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    bound[alias.asname] = alias.name
                else:
                    head = alias.name.partition(".")[0]
                    bound[head] = head
        elif isinstance(node, ast.ImportFrom):
            source_module = absolute(node)
            for alias in node.names:
                reads.append(_Read(node.lineno, source_module, alias.name))
                if f"{source_module}.{alias.name}" in modules:
                    bound[alias.asname or alias.name] = f"{source_module}.{alias.name}"

    def chain(node: ast.expr) -> str | None:
        """The dotted name an attribute chain of bound names spells."""
        if isinstance(node, ast.Name):
            return bound.get(node.id)
        if isinstance(node, ast.Attribute):
            head = chain(node.value)
            return None if head is None else f"{head}.{node.attr}"
        return None

    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            held = chain(node.value)
            if held is not None and held in modules:
                reads.append(_Read(node.lineno, held, node.attr))
    return [read for read in reads if read.module != module]


def _refused(read: _Read, module: str, modules: dict[str, bool]) -> bool:
    """Whether ``read`` is of a private name of a module of the library, other
    than a private module of the reader's own package."""
    if not _in_library(read.module) or not _is_private(read.name):
        return False
    own = _package_of(module, modules.get(module, False))
    return not (read.module == own and f"{read.module}.{read.name}" in modules)


def _private_reads(source: str, module: str, modules: dict[str, bool]) -> list[int]:
    return sorted({
        read.line for read in _reads(source, module, modules) if _refused(read, module, modules)
    })


#: A made-up module of the library, its package's private module and a
#: sibling, beside the package's own modules.
_READER = "openphysics.sharing.reader"
_FAMILY = "openphysics.sharing.families.node"
_MADE_UP = {
    _READER: False,
    _FAMILY: False,
    "openphysics.sharing.families._rows": False,
}

#: Each form, the line it is on marked ``# here``, read from ``_READER`` or,
#: where the key says so, from ``_FAMILY``.
_CAUGHT = {
    "a relative imported name": "from .origin import _key  # here\n",
    "an absolute imported name": "from openphysics.sharing.origin import _key  # here\n",
    "an imported name of the library's package": "from openphysics.sharing import _helper  # here\n",
    "an imported private module of another package": "from .families import _rows  # here\n",
    "an attribute of a module imported relatively": (
        "from . import origin as origin_module\norigin_module._key(1)  # here\n"
    ),
    "an attribute of a module imported by its name": (
        "from openphysics.sharing import origin\norigin._key(1)  # here\n"
    ),
    "an attribute of a module imported under another name": (
        "import openphysics.sharing.origin as o\no._key(1)  # here\n"
    ),
    "an attribute of a dotted import": (
        "import openphysics.sharing.origin\nopenphysics.sharing.origin._key(1)  # here\n"
    ),
    "an attribute of a submodule of an imported package": (
        "from openphysics import sharing\nsharing.origin._key(1)  # here\n"
    ),
    "family: a private name of a sibling module": "from .research_file import _helper  # here\n",
    "family: a private name of the package's private module": (
        "from ._rows import _helper  # here\n"
    ),
    "family: a private name of a module above": "from ..origin import _key  # here\n",
}

_PASSING = {
    "a listed name": "from .origin import file_key\n",
    "an attribute that is a listed name": (
        "from . import origin as origin_module\norigin_module.file_key(1)\n"
    ),
    "a private name of a module outside the library": "from ..store import _internal\n",
    "an attribute of a module outside the library": (
        "from ..store import _internal\n_internal._INSTALL_WAIT_SECONDS\n"
    ),
    "a private method of an object": "store._connect()\n",
    "a private attribute of the module's own": "self._lock\n",
    "a name held as text": "getattr(origin_module, '_key')\n",
    "a dunder name": "from .origin import __all__\n",
    "family: the package's private module": "from . import _rows\n",
    "family: a listed name of the package's private module": "from ._rows import helper\n",
    "family: an attribute of the package's private module": (
        "from . import _rows\n_rows.helper(1)\n"
    ),
}


def _reader_of(label: str) -> str:
    return _FAMILY if label.startswith("family:") else _READER


@pytest.mark.parametrize(("label", "source"), list(_CAUGHT.items()), ids=list(_CAUGHT))
def test_the_scan_catches_each_form(label: str, source: str) -> None:
    modules = {**_modules(), **_MADE_UP}
    marked = [number for number, line in enumerate(source.splitlines(), 1) if line.endswith("# here")]
    assert _private_reads(source, _reader_of(label), modules) == marked, source


@pytest.mark.parametrize(("label", "source"), list(_PASSING.items()), ids=list(_PASSING))
def test_the_scan_passes_what_reads_no_private_name_of_another_module(
    label: str, source: str
) -> None:
    modules = {**_modules(), **_MADE_UP}
    assert _private_reads(source, _reader_of(label), modules) == [], source


def test_no_module_reads_a_private_name_of_a_module_of_the_library() -> None:
    modules = _modules()
    seen: set[tuple[str, str, str]] = set()
    refused: list[str] = []
    for path in sorted(_PACKAGE.rglob("*.py")):
        module = _dotted(path)
        for read in _reads(path.read_text(encoding="utf-8"), module, modules):
            seen.add((module, read.module, read.name))
            if _refused(read, module, modules):
                refused.append(
                    f"{path.relative_to(_PACKAGE).as_posix()}:{read.line} {read.module}.{read.name}"
                )

    refused.sort()
    assert refused == [], (
        "read the names sharing.md § Library API lists, or list the name there: "
        + ", ".join(refused)
    )
    assert _SENTINEL in seen, "the scan no longer sees discovery.py's read of origin.file_key"

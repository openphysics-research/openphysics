"""One module of ``src/`` parses TOML: ``providers/codex_toml.py``.

``tomllib`` spends memory and time that grow with the square of a key's dotted
parts, so a small file a project supplies can exhaust the host. The module named
by ``_READER`` reads TOML behind a guard that refuses such a file before the
parser sees it (``read_toml_file``, ``parse_toml_text``); every other module
reads TOML through it. The gate scans each module's syntax tree for these
references to a parser (``tomllib``, ``tomli``, ``toml``, ``tomlkit``,
``rtoml``, ``pytomlpp``) outside the reader:

- an import of a parser under any component of a dotted path
  (``import pip._vendor.tomli``, ``from x.tomllib import loads``) or as an
  imported name (``from pkg import tomli``);
- a call with a constant string in either the first positional argument or
  the ``name`` keyword, even when both arguments are present. After leading
  dots, the string must be a dotted path of identifiers with a parser name
  among its components. A final ``toml`` counts only on its own, so a call
  with ``'toml'`` is flagged and calls with ``'config.toml'`` or
  ``'openphysics-*.toml'`` pass. The callable's syntax is unrestricted,
  including a wrapper or the result of ``getattr``;
- a subscript on an attribute or name spelled ``modules``, with a constant
  string key containing a parser name as a dot-separated component.
  ``sys.modules['pkg.toml']`` is flagged;
- any attribute named ``tomllib``, of whatever object.

The reader declares ``__all__``, which names no parser and nothing the module
lacks, so a star import of the reader brings no parser in.

The scan does not resolve bindings or evaluate expressions. Subscripts on
module dictionaries held under other names, names supplied through variables
or computed strings, and strings in later positional arguments, other
keywords, or unpacked arguments fall outside those checks. So do reflective
attribute reads such as ``getattr(reader, 'tomllib')`` and code embedded in
strings. The tree-wide scan is a guard, and the source snippets below exercise
its syntax rules.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import openphysics

_PACKAGE = Path(openphysics.__file__).resolve().parent

#: The one module that may import a TOML parser.
_READER = "providers/codex_toml.py"

_PARSERS = frozenset({"tomllib", "tomli", "toml", "tomlkit", "rtoml", "pytomlpp"})


def _names_a_parser(dotted: str) -> bool:
    """Check each dot-separated component for a parser name."""
    return any(part in _PARSERS for part in dotted.split("."))


def _call_argument_names_a_parser(text: str) -> bool:
    """Check a call's literal argument, with an exception for dotted paths ending in toml."""
    parts = text.lstrip(".").split(".")
    if not all(part.isidentifier() for part in parts):
        return False
    return any(
        part in _PARSERS and not (part == "toml" and place == len(parts) - 1 and len(parts) > 1)
        for place, part in enumerate(parts)
    )


def _constant_text(node: ast.expr) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _is_modules(node: ast.expr) -> bool:
    """Check for an attribute or name spelled ``modules``."""
    return (isinstance(node, ast.Attribute) and node.attr == "modules") or (
        isinstance(node, ast.Name) and node.id == "modules"
    )


def _parser_reads(source: str) -> list[int]:
    """Return the lines matching the scan's parser-reference rules."""
    tree = ast.parse(source)
    lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(_names_a_parser(alias.name) for alias in node.names):
                lines.add(node.lineno)
        elif isinstance(node, ast.ImportFrom):
            if (node.module and _names_a_parser(node.module)) or any(
                alias.name in _PARSERS for alias in node.names
            ):
                lines.add(node.lineno)
        elif isinstance(node, ast.Call):
            arguments = node.args[:1] + [
                keyword.value for keyword in node.keywords if keyword.arg == "name"
            ]
            if any(
                (text := _constant_text(argument)) is not None
                and _call_argument_names_a_parser(text)
                for argument in arguments
            ):
                lines.add(node.lineno)
        elif isinstance(node, ast.Subscript) and _is_modules(node.value):
            text = _constant_text(node.slice)
            if text is not None and _names_a_parser(text):
                lines.add(node.lineno)
        elif isinstance(node, ast.Attribute) and node.attr == "tomllib":
            lines.add(node.lineno)
    return sorted(lines)


#: Each form, the line it is on marked ``# here``.
_CAUGHT = {
    "an import": "import tomllib  # here\n",
    "an import of another parser": "import tomlkit  # here\n",
    "an import as another name": "import tomli as parser  # here\n",
    "a component of a dotted path": "import pip._vendor.tomli  # here\n",
    "a module imported from": "from tomllib import loads  # here\n",
    "a component of a module imported from": "from pip._vendor.tomli import loads  # here\n",
    "an imported name": "from pip._vendor import tomli  # here\n",
    "a relative imported name": "from . import toml  # here\n",
    "a guarded import": "try:\n    import tomllib  # here\nexcept ImportError:\n    tomllib = None\n",
    "an import for type checking": "if TYPE_CHECKING:\n    import tomllib  # here\n",
    "importlib.import_module": "import importlib\nimportlib.import_module('tomllib')  # here\n",
    "import_module imported from importlib": (
        "from importlib import import_module\nimport_module('tomli')  # here\n"
    ),
    "import_module under another name": (
        "from importlib import import_module as load\nload('tomllib')  # here\n"
    ),
    "import_module of importlib under another name": (
        "import importlib as il\nil.import_module('rtoml')  # here\n"
    ),
    "import_module by keyword": "importlib.import_module(name='pytomlpp')  # here\n",
    "name after a positional context": "load(context, name='tomllib')  # here\n",
    "a parser as the first positional argument beside a keyword name": (
        "load('tomllib', name='different')  # here\n"
    ),
    "a dotted name to import_module": "importlib.import_module('pip._vendor.tomli')  # here\n",
    "__import__": "__import__('tomllib')  # here\n",
    "builtins.__import__": "import builtins\nbuiltins.__import__('tomllib')  # here\n",
    "sys.modules by subscript": "import sys\nsys.modules['tomllib']  # here\n",
    "sys.modules by get": "import sys\nsys.modules.get('tomllib')  # here\n",
    "modules imported from sys": "from sys import modules\nmodules['tomllib']  # here\n",
    "an attribute tomllib": "import pip._vendor\npip._vendor.tomllib.loads('')  # here\n",
    "a submodule of a parser to import_module": (
        "importlib.import_module('tomllib._parser')  # here\n"
    ),
    "a relative name to import_module": (
        "importlib.import_module('.tomllib', 'pip._vendor')  # here\n"
    ),
    "a name two levels up": "importlib.import_module('..tomli', 'pkg')  # here\n",
    "__import__ with a fromlist": "__import__('tomllib', fromlist=['loads'])  # here\n",
    "sys.modules by subscript of a dotted name": "sys.modules['pip._vendor.tomli']  # here\n",
    "sys.modules by subscript of a name ending in toml": "sys.modules['pkg.toml']  # here\n",
    "runpy.run_module": "import runpy\nrunpy.run_module('tomllib')  # here\n",
    "a wrapper of our own round import_module": (
        "def load(name):\n    return importlib.import_module(name)\nload('tomllib')  # here\n"
    ),
    "a component below toml": "importlib.import_module('pkg.toml._x')  # here\n",
    "a bare toml to any call": "load('toml')  # here\n",
}

_PASSING = {
    "the guarded reader": "from openphysics.providers.codex_toml import read_toml_file\n",
    "the parser's name in text": "message = 'tomllib refused the file'\n",
    "a writer": "import tomli_w\n",
    "another module to import_module": "importlib.import_module('json')\n",
    "another key of sys.modules": "sys.modules['json']\n",
    "a key of another mapping": "settings['toml']\n",
    "another attribute": "paths.toml_file\n",
    "a file's name": "Path('config.toml')\n",
    "a file of a project": "open('pyproject.toml')\n",
    "a pattern": "root.glob('openphysics-*.toml')\n",
    "a vendored path ending in toml": "importlib.import_module('pkg.toml')\n",
    "a keyword other than name": "runpy.run_module(mod_name='tomllib')\n",
    "sys.modules under another name": "mods = sys.modules\nmods['tomllib']\n",
}


@pytest.mark.parametrize("source", list(_CAUGHT.values()), ids=list(_CAUGHT))
def test_the_scan_catches_each_form(source: str) -> None:
    marked = [number for number, line in enumerate(source.splitlines(), 1) if line.endswith("# here")]
    assert _parser_reads(source) == marked, source


@pytest.mark.parametrize("source", list(_PASSING.values()), ids=list(_PASSING))
def test_the_scan_passes_forms_outside_its_rules(source: str) -> None:
    assert _parser_reads(source) == [], source


def test_no_module_but_the_reader_reaches_a_toml_parser() -> None:
    reaching = {
        path.relative_to(_PACKAGE).as_posix(): lines
        for path in sorted(_PACKAGE.rglob("*.py"))
        if (lines := _parser_reads(path.read_text(encoding="utf-8")))
    }

    assert _READER in reaching, "the scan no longer finds the reader's own import"
    others = {module: lines for module, lines in reaching.items() if module != _READER}
    assert others == {}, (
        "read TOML through providers/codex_toml.py (read_toml_file, parse_toml_text): "
        + ", ".join(f"{module}:{lines}" for module, lines in others.items())
    )


def test_the_readers_public_names_name_no_parser_and_nothing_it_lacks() -> None:
    """A star import of the reader brings exactly ``__all__``, so it brings
    no parser in."""
    from openphysics.providers import codex_toml

    names = codex_toml.__all__
    assert not {name.lower() for name in names} & _PARSERS
    assert [name for name in names if not hasattr(codex_toml, name)] == []
    namespace: dict[str, object] = {}
    exec("from openphysics.providers.codex_toml import *", namespace)
    assert not set(namespace) & _PARSERS

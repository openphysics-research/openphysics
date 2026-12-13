"""The package expands user paths with ``oscompat.expand_user``.

The scan also checks filesystem lookups under ``capabilities/``, in
``oscompat/executables.py`` and ``mcp/comm_tools.py``, and in the onboarding
count and copy and the product reference resolver. Those sites use
``os.path.realpath``, the ``os.path`` tests and ``path_kind``.

A path a capability reads from configuration or from an agent's argument can
name an unknown user's ``~``, for which ``Path.expanduser`` raises; it can lie
under a directory the process may not search, or have a name too long, for
which the four ``Path`` tests raise on some Pythons the package supports; and
it can run through a loop of links, for which ``Path.resolve`` raises on some
of them. The gate reads three rules:

- in the package, every call of an attribute named ``expanduser`` fails it but
  ``os.path.expanduser``, which ``expand_user`` is built on;
- in the filesystem lookup scope, every call of ``exists``, ``is_file``, ``is_dir`` or
  ``is_symlink``, whatever its arguments, fails it but where the receiver is
  ``os.path``, or the attribute is ``exists`` and the receiver a name or an
  attribute ``paths`` (``ProjectPaths.exists``, the project's test of itself);
- in that same scope, every call of ``resolve`` that passes no positional
  argument fails it, and every one whose receiver is ``Path``, however
  spelled.

The gate reads names. It cannot see a method handed over as a value, a call
through an alias or ``getattr``, a ``resolve`` handed ``strict`` by position,
or the other reads of the file system (``stat``, ``samefile``, the listings).
The Settings check of a picked executable (``BackendService.validate_executable``
in ``service.py``) lies outside the files it reads; it tests its path once,
with ``path_kind``, and its own test holds each of that answer's outcomes.
"""

from __future__ import annotations

import ast
from pathlib import Path

import openphysics

_PACKAGE = Path(openphysics.__file__).resolve().parent

_PRESENCE_TESTS = frozenset({"exists", "is_file", "is_dir", "is_symlink"})


def _scanned_files() -> list[Path]:
    return [
        *sorted((_PACKAGE / "capabilities").rglob("*.py")),
        _PACKAGE / "oscompat" / "executables.py",
        _PACKAGE / "mcp" / "comm_tools.py",
    ]


_SCANNED_FUNCTIONS = {
    "service.py": {"_count_onboard_files", "_copy_onboard_paths"},
    "store/product_judgments.py": {"project_relative"},
}


def _is_os_path(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "path"
        and isinstance(node.value, ast.Name)
        and node.value.id == "os"
    )


def _is_project_paths(node: ast.expr) -> bool:
    return (isinstance(node, ast.Name) and node.id == "paths") or (
        isinstance(node, ast.Attribute) and node.attr == "paths"
    )


def _is_path_class(node: ast.expr) -> bool:
    return (isinstance(node, ast.Name) and node.id == "Path") or (
        isinstance(node, ast.Attribute) and node.attr == "Path"
    )


def _attribute_calls(source: str | ast.AST) -> list[tuple[ast.Call, ast.Attribute]]:
    tree = ast.parse(source) if isinstance(source, str) else source
    return [
        (node, node.func)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    ]


def _expanduser_calls(source: str) -> list[int]:
    """The line of every call of an ``expanduser`` attribute but
    ``os.path.expanduser``."""
    return [
        node.lineno
        for node, func in _attribute_calls(source)
        if func.attr == "expanduser" and not _is_os_path(func.value)
    ]


def _presence_test_calls(source: str | ast.AST) -> list[int]:
    """The line of every call of ``exists``, ``is_file``, ``is_dir`` or
    ``is_symlink`` but on ``os.path``, and but ``exists`` on ``paths``."""
    return [
        node.lineno
        for node, func in _attribute_calls(source)
        if func.attr in _PRESENCE_TESTS
        and not _is_os_path(func.value)
        and not (func.attr == "exists" and _is_project_paths(func.value))
    ]


def _resolve_calls(source: str | ast.AST) -> list[int]:
    """The line of every call of ``resolve`` with no positional argument, and
    of every call of ``resolve`` on ``Path``."""
    return [
        node.lineno
        for node, func in _attribute_calls(source)
        if func.attr == "resolve" and (not node.args or _is_path_class(func.value))
    ]


def _lookup_tree(path: Path) -> ast.Module:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    relative = path.relative_to(_PACKAGE).as_posix()
    names = _SCANNED_FUNCTIONS.get(relative)
    if names is not None:
        selected = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name in names
        ]
        assert {node.name for node in selected} == names
        return ast.Module(body=selected, type_ignores=[])
    if relative == "mcp/comm_tools.py":
        # The record counter's presence tests are on scandir entries.
        tree.body = [
            node for node in tree.body
            if not (isinstance(node, ast.FunctionDef) and node.name == "_count_record_files")
        ]
    return tree


def _offenders(rule, files, read=lambda path: path.read_text(encoding="utf-8")) -> list[str]:
    return [
        f"{path.relative_to(_PACKAGE).as_posix()}:{line}"
        for path in files
        for line in rule(read(path))
    ]


def test_the_gate_reads_the_shapes_of_the_call() -> None:
    assert _expanduser_calls("Path(raw).expanduser()\n") == [1]
    assert _expanduser_calls("x = 1\ncandidate.expanduser().resolve()\n") == [2]
    assert _expanduser_calls("pathlib.Path(raw).expanduser()\n") == [1]
    assert _expanduser_calls("os.path.expanduser(raw)\n") == []
    assert _expanduser_calls("expand_user(raw)\n") == []


def test_the_gate_reads_the_shapes_of_a_test_of_a_path() -> None:
    for caught in (
        "p.is_file()",
        "Path(x).exists()",
        "(a / b).is_dir()",
        "p.exists(follow_symlinks=False)",
        "Path.exists(p)",
        "p.is_symlink()",
        "paths.is_file()",
    ):
        assert _presence_test_calls(caught + "\n") == [1], caught
    for passing in (
        "os.path.isfile(p)",
        "os.path.exists(p)",
        "self.paths.exists()",
        "paths.exists()",
        "backend.paths.exists()",
        "kind.is_file",
        "path_kind(p).exists",
    ):
        assert _presence_test_calls(passing + "\n") == [], passing


def test_the_gate_reads_the_shapes_of_a_resolution() -> None:
    for caught in (
        "p.resolve()",
        "p.resolve(strict=False)",
        "Path.resolve(p)",
        "pathlib.Path.resolve(p)",
    ):
        assert _resolve_calls(caught + "\n") == [1], caught
    for passing in (
        "Path(os.path.realpath(p))",
        "inspire.resolve(identifier)",
    ):
        assert _resolve_calls(passing + "\n") == [], passing


def test_the_gate_reads_the_modules_that_test_or_expand_a_users_path() -> None:
    scanned = {path.relative_to(_PACKAGE).as_posix() for path in _scanned_files()}

    assert {
        "capabilities/mathematica.py",
        "capabilities/mathematica_paths.py",
        "capabilities/maple.py",
        "capabilities/maple_paths.py",
        "capabilities/literature/capability.py",
        "oscompat/executables.py",
        "capabilities/git.py",
        "capabilities/julia.py",
        "capabilities/latex/version.py",
        "capabilities/literature/arxiv.py",
        "capabilities/literature/catalog.py",
        "capabilities/literature/citations.py",
        "capabilities/literature/latex.py",
        "capabilities/literature/plain_tex_probe.py",
        "mcp/comm_tools.py",
    } <= scanned


def test_no_package_module_expands_a_path_with_path_expanduser() -> None:
    offenders = _offenders(_expanduser_calls, sorted(_PACKAGE.rglob("*.py")))

    assert offenders == []


def test_no_capability_module_tests_a_path_with_a_path_method() -> None:
    files = [*_scanned_files(), *(_PACKAGE / path for path in _SCANNED_FUNCTIONS)]
    assert _offenders(_presence_test_calls, files, _lookup_tree) == []


def test_no_capability_module_resolves_a_path_with_path_resolve() -> None:
    files = [*_scanned_files(), *(_PACKAGE / path for path in _SCANNED_FUNCTIONS)]
    assert _offenders(_resolve_calls, files, _lookup_tree) == []

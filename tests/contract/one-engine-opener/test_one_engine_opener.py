"""Engine requests use the opener in ``daemon_runtime.py``.

The scan flags the standard-library opener and connection names in imports,
attributes and name expressions. It checks spelling without resolving bindings
or reflective lookups. The literature and import clients use other libraries
to reach other hosts and are outside this guard.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import openphysics

_SOURCE = Path(openphysics.__file__).resolve().parent
_OPENER = "daemon_runtime.py"
_NAMES = {
    "urlopen", "build_opener", "install_opener", "urlretrieve", "OpenerDirector",
    "HTTPConnection", "HTTPSConnection",
}


def _opener_references(source: str) -> list[int]:
    lines = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute) and node.attr in _NAMES:
            lines.add(node.lineno)
        elif isinstance(node, ast.Name) and node.id in _NAMES:
            lines.add(node.lineno)
        elif isinstance(node, (ast.Import, ast.ImportFrom)) and any(
            name.name.rsplit(".", 1)[-1] in _NAMES for name in node.names
        ):
            lines.add(node.lineno)
    return sorted(lines)


@pytest.mark.parametrize(
    "source",
    [
        "urllib.request.urlopen(url)",
        "from urllib.request import urlopen as get",
        "request.build_opener()",
        "request.install_opener(opener)",
        "request.urlretrieve(url)",
        "OpenerDirector()",
        "http.client.HTTPConnection(host)",
        "from http.client import HTTPSConnection as connect",
        "import urllib.request\nurllib.request.OpenerDirector()",
    ],
)
def test_the_scan_flags_opener_and_connection_names(source: str) -> None:
    assert _opener_references(source) == [len(source.splitlines())]


@pytest.mark.parametrize(
    "source",
    [
        "urllib.request.Request(url)",
        "from http.client import HTTPException",
        "engine_opener().open(request)",
        "httpx.get(url)",
        "requests.get(url)",
        "getattr(urllib.request, 'urlopen')(url)",
    ],
)
def test_the_scan_passes_other_forms(source: str) -> None:
    assert _opener_references(source) == []


def test_only_daemon_runtime_reaches_an_engine_opener() -> None:
    reaching = {
        path.relative_to(_SOURCE).as_posix(): lines
        for path in sorted(_SOURCE.rglob("*.py"))
        if (lines := _opener_references(path.read_text(encoding="utf-8")))
    }
    assert set(reaching) == {_OPENER}, reaching

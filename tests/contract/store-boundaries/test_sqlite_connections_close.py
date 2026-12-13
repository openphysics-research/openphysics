"""A direct SQLite connection used in a ``with`` statement is closed by it.

``sqlite3.Connection``'s context manager commits or rolls back and does not
close, so a connection opened as ``with sqlite3.connect(...) as conn``, or bound
to a name and then used as ``with conn:``, stays open until the cyclic collector
runs, holding the database's WAL and shared-memory files with it. The scan
follows the three import spellings (``import sqlite3``, ``import sqlite3 as
<name>``, ``from sqlite3 import connect`` with or without ``as``) and refuses a
connect call anywhere in a ``with`` item's context expression unless it is the
direct argument of ``closing(...)``, and a name bound from a connect call in a
function that the same function uses as a ``with`` item.

The scan does not decide whether a connection bound to a name, or returned by a
factory to its callers, is closed on every path; the unit tests of the sites
that open one hold their closes, as the backup target's below does.
"""

from __future__ import annotations

import ast
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from openphysics.service import BackendService

PACKAGE = Path(__file__).resolve().parents[3] / "src" / "openphysics"


class _Spellings:
    """How a module names ``sqlite3`` and its ``connect``."""

    def __init__(self, tree: ast.Module) -> None:
        self.modules: set[str] = set()
        self.connects: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "sqlite3":
                        self.modules.add(alias.asname or "sqlite3")
            elif isinstance(node, ast.ImportFrom) and node.module == "sqlite3":
                for alias in node.names:
                    if alias.name == "connect":
                        self.connects.add(alias.asname or "connect")

    def is_connect(self, node: ast.AST) -> bool:
        if not isinstance(node, ast.Call):
            return False
        func = node.func
        if isinstance(func, ast.Attribute):
            return (
                func.attr == "connect"
                and isinstance(func.value, ast.Name)
                and func.value.id in self.modules
            )
        return isinstance(func, ast.Name) and func.id in self.connects


def _is_closing(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr == "closing"
    return isinstance(func, ast.Name) and func.id == "closing"


def _connects_outside_closing(expression: ast.expr, spellings: _Spellings) -> list[int]:
    """The lines of connect calls in ``expression`` that are not the direct
    argument of ``closing(...)``."""
    closed = {
        id(node.args[0])
        for node in ast.walk(expression)
        if _is_closing(node) and len(node.args) == 1
    }
    return [
        node.lineno
        for node in ast.walk(expression)
        if spellings.is_connect(node) and id(node) not in closed
    ]


def _with_items(scope: ast.AST) -> list[ast.withitem]:
    return [
        item
        for node in ast.walk(scope)
        if isinstance(node, (ast.With, ast.AsyncWith))
        for item in node.items
    ]


def _unclosed_connections(source: str, filename: str) -> list[int]:
    tree = ast.parse(source, filename=filename)
    spellings = _Spellings(tree)
    lines: list[int] = []
    for item in _with_items(tree):
        lines.extend(_connects_outside_closing(item.context_expr, spellings))
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        bound = {
            target.id
            for node in ast.walk(function)
            if isinstance(node, (ast.Assign, ast.AnnAssign))
            and node.value is not None
            and spellings.is_connect(node.value)
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
            if isinstance(target, ast.Name)
        }
        lines.extend(
            item.context_expr.lineno
            for item in _with_items(function)
            if isinstance(item.context_expr, ast.Name) and item.context_expr.id in bound
        )
    return sorted(lines)


def test_no_direct_connection_is_left_open_by_a_with_statement() -> None:
    found = [
        f"{path.relative_to(PACKAGE)}:{line}"
        for path in sorted(PACKAGE.rglob("*.py"))
        for line in _unclosed_connections(path.read_text(encoding="utf-8"), str(path))
    ]
    assert found == [], (
        "a direct connection used in a `with` statement is left open; pass "
        f"sqlite3.connect(...) to contextlib.closing: {found}"
    )


@pytest.mark.parametrize(
    "source",
    [
        "import sqlite3\nwith sqlite3.connect(p) as c:\n    pass\n",
        "import sqlite3 as sq\nwith sq.connect(p) as c:\n    pass\n",
        "from sqlite3 import connect\nwith connect(p) as c:\n    pass\n",
        "from sqlite3 import connect as open_db\nwith open_db(p) as c:\n    pass\n",
        "import sqlite3\nwith open(q) as h, sqlite3.connect(p) as c:\n    pass\n",
        "import sqlite3\nwith (open(q) as h,\n      sqlite3.connect(p) as c):\n    pass\n",
        "import sqlite3\nfrom contextlib import nullcontext\n"
        "with nullcontext(sqlite3.connect(p)) as c:\n    pass\n",
        "import sqlite3\nasync def f(p):\n    async with sqlite3.connect(p) as c:\n        pass\n",
        "import sqlite3\ndef f(p):\n    conn = sqlite3.connect(p)\n    with conn:\n        pass\n",
    ],
    ids=[
        "plain",
        "alias",
        "from-import",
        "from-import-as",
        "second-item",
        "parenthesized-item",
        "other-wrapper",
        "async-with",
        "bound-name-as-with-item",
    ],
)
def test_the_scan_refuses_each_form_that_leaves_a_connection_open(source: str) -> None:
    assert len(_unclosed_connections(source, "<example>")) == 1


@pytest.mark.parametrize(
    "source",
    [
        "import sqlite3\nfrom contextlib import closing\n"
        "with closing(sqlite3.connect(p)) as c:\n    pass\n",
        "import sqlite3 as sq\nfrom contextlib import closing\n"
        "with closing(sq.connect(p)) as c:\n    pass\n",
        "from sqlite3 import connect\nfrom contextlib import closing\n"
        "with closing(connect(p)) as c:\n    pass\n",
        "import contextlib, sqlite3\n"
        "with open(q) as h, contextlib.closing(sqlite3.connect(p)) as c:\n    pass\n",
        "import sqlite3\ndef f(p):\n    conn = sqlite3.connect(p)\n    try:\n"
        "        conn.execute('SELECT 1')\n    finally:\n        conn.close()\n",
    ],
    ids=["closing", "closing-alias", "closing-from-import", "contextlib-closing", "finally-close"],
)
def test_the_scan_passes_each_form_that_closes(source: str) -> None:
    assert _unclosed_connections(source, "<example>") == []


class _Recorded(sqlite3.Connection):
    closed = False

    def close(self) -> None:
        self.closed = True
        super().close()


def test_the_backup_target_is_closed_when_the_backup_returns(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    target = tmp_path / "staging" / "graph.db"
    target.parent.mkdir()
    opened: list[_Recorded] = []
    real_connect = sqlite3.connect

    def connect(database: Any, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        if Path(str(database)) != target:
            return real_connect(database, *args, **kwargs)
        connection = real_connect(database, *args, factory=_Recorded, **kwargs)
        opened.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, "connect", connect)

    assert service.store.backup_database(target) == target

    [backup] = opened
    assert backup.closed

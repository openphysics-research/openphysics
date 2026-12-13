"""Guard the boundary between the live flag read and its SQLite representation."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[3] / "src" / "openphysics"
_FLAG_READER = "store/flag_state.py"
_SCHEMA = {"store/migration.py", "store/migrations.py"}
_COLUMNS = {"flagged", "flag_reason", "flag_source_node_id"}
_COLUMN = re.compile(r"\b(?:flagged|flag_reason|flag_source_node_id)\b", re.I)
_SQL_READ = re.compile(
    r"\b(?:SELECT|WHERE|HAVING|RETURNING|GROUP\s+BY|ORDER\s+BY|JOIN)\b", re.I
)
_SQL_PREDICATE = re.compile(r"^(?:AND|OR)\s", re.I)
_SQL_LITERAL = re.compile(r"(?P<qualified>\.\s*)?'(?:''|[^'])*'")
_UPDATE_SET = re.compile(r"\bUPDATE\b[^;]*?\bSET\b", re.I)
_ASSIGNMENT_TARGET = re.compile(r"(^|,)\s*[\"\x60\[]?\w+[\"\x60\]]?\s*=")


def _reads_flag_in_sql(text: str) -> bool:
    # SQLite accepts a single-quoted identifier after a qualifier. An
    # unqualified string literal such as action = 'flagged' is just a value.
    sql = _SQL_LITERAL.sub(lambda match: match[0] if match["qualified"] else "''", text).strip()
    update = _UPDATE_SET.match(sql)
    if update:
        # Ignore assignment destinations, but scan both the assigned expressions
        # and the trailing clauses for reads.
        return bool(_COLUMN.search(_ASSIGNMENT_TARGET.sub(r"\1", sql[update.end():])))
    read = _SQL_READ.search(sql) or _SQL_PREDICATE.match(sql)
    return bool(read and _COLUMN.search(sql, read.start()))


class _RowReads(ast.NodeVisitor):
    """Track local aliases of SQLite results and literal row keys."""

    def __init__(self) -> None:
        self.rows: set[str] = set()
        self.keys: dict[str, str] = {}
        self.reads: list[tuple[int, str]] = []

    def _row(self, expr: ast.expr) -> bool:
        if isinstance(expr, ast.Name):
            return expr.id in self.rows
        if isinstance(expr, ast.Subscript):
            return self._row(expr.value)
        if isinstance(expr, ast.Call):
            if isinstance(expr.func, ast.Attribute):
                name = expr.func.attr
                return name in {"execute", "_get_node_row"} or (
                    name in {"fetchone", "fetchall", "fetchmany"} and self._row(expr.func.value)
                )
            if isinstance(expr.func, ast.Name) and expr.func.id in {"dict", "list", "tuple", "iter", "next"}:
                return bool(expr.args) and self._row(expr.args[0])
        return False

    def _key(self, expr: ast.expr) -> str | None:
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            return expr.value
        return self.keys.get(expr.id) if isinstance(expr, ast.Name) else None

    def _bind(self, name: str, value: ast.expr) -> None:
        key = self._key(value)
        is_row = self._row(value)
        self.keys.pop(name, None)
        self.rows.discard(name)
        if key is not None:
            self.keys[name] = key
        if is_row:
            self.rows.add(name)

    def _record(self, expr: ast.expr, key: ast.expr, lineno: int) -> None:
        column = self._key(key)
        if column in _COLUMNS and self._row(expr):
            self.reads.append((lineno, column))

    def visit_Assign(self, node: ast.Assign) -> None:
        self.generic_visit(node)
        for target in node.targets:
            if isinstance(target, ast.Name):
                self._bind(target.id, node.value)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.generic_visit(node)
        if isinstance(node.target, ast.Name) and node.value is not None:
            self._bind(node.target.id, node.value)

    def visit_For(self, node: ast.For) -> None:
        if isinstance(node.target, ast.Name):
            self._bind(node.target.id, node.iter)
        self.generic_visit(node)

    def visit_Subscript(self, node: ast.Subscript) -> None:
        if isinstance(node.ctx, ast.Load):
            self._record(node.value, node.slice, node.lineno)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Attribute) and node.func.attr == "get" and node.args:
            self._record(node.func.value, node.args[0], node.lineno)
        if isinstance(node.func, ast.Lambda):
            old_rows, old_keys = self.rows.copy(), self.keys.copy()
            for arg, value in zip(node.func.args.posonlyargs + node.func.args.args, node.args):
                self._bind(arg.arg, value)
            self.visit(node.func.body)
            self.rows, self.keys = old_rows, old_keys
            for arg in node.args:
                self.visit(arg)
        else:
            self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        old_rows, old_keys = self.rows.copy(), self.keys.copy()
        for arg in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
            self.rows.discard(arg.arg)
            self.keys.pop(arg.arg, None)
            if arg.annotation and any(
                isinstance(part, ast.Attribute)
                and part.attr == "Row"
                and isinstance(part.value, ast.Name)
                and part.value.id == "sqlite3"
                for part in ast.walk(arg.annotation)
            ):
                self.rows.add(arg.arg)
        self.generic_visit(node)
        self.rows, self.keys = old_rows, old_keys

    visit_AsyncFunctionDef = visit_FunctionDef


def _raw_reads(tree: ast.AST):
    row_reads = _RowReads()
    row_reads.visit(tree)
    yield from row_reads.reads
    docstrings = {
        node.body[0].value
        for node in ast.walk(tree)
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        and node.body
        and isinstance(node.body[0], ast.Expr)
    }
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant) and isinstance(node.value, str)
            and node not in docstrings and _reads_flag_in_sql(node.value)
        ):
            yield node.lineno, node.value.strip().splitlines()[0]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('db.execute("SELECT flagged FROM nodes").fetchone()[0]', True),
        ('db.execute("SELECT * FROM nodes").fetchone()["flagged"]', True),
        ('dict(db.execute("SELECT * FROM nodes").fetchone()).get("flag_reason")', True),
        ('''db.execute("SELECT n.'flagged' FROM nodes n").fetchone()[0]''', True),
        ('''db.execute('SELECT n."flagged" FROM nodes n')''', True),
        ('''db.execute("UPDATE nodes SET flag_reason = CASE WHEN flagged THEN 'used' END WHERE rowid=1")''', True),
        ('''(lambda key: db.execute("SELECT * FROM nodes").fetchone()[key])("flagged")''', True),
        ('''key = "flagged"\nrow = db.execute("SELECT * FROM nodes").fetchone()\nrow[key]''', True),
        ('''{"flagged": True}["flagged"]''', False),
        ('''key = "flag_reason"\npayload = dict(flag_reason="own")\npayload.get(key)''', False),
        ('''db.execute("UPDATE nodes SET flagged = 1, flag_reason = ? WHERE node_id = ?")''', False),
        ('''db.execute("SELECT node_id FROM flag_history WHERE action = 'flagged'")''', False),
    ],
)
def test_guard_distinguishes_raw_flag_reads_from_payloads_and_writes(source, expected) -> None:
    assert bool(list(_raw_reads(ast.parse(source)))) == expected


def test_live_flag_reads_go_through_flag_state() -> None:
    violations = []
    for path in sorted(SRC.rglob("*.py")):
        relative = path.relative_to(SRC).as_posix()
        if relative == _FLAG_READER or relative in _SCHEMA:
            continue
        source = path.read_text(encoding="utf-8")
        violations.extend(
            f"{relative}:{lineno}: names the retired source column"
            for lineno, line in enumerate(source.splitlines(), start=1)
            if "flag_source_node_id" in line
        )
        violations.extend(
            f"{relative}:{lineno}: reads {read}"
            for lineno, read in _raw_reads(ast.parse(source))
        )
    assert not violations, "Read live flags through store/flag_state.py\n" + "\n".join(violations)

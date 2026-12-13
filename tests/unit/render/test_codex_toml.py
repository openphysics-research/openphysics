"""The Codex ``config.toml`` editor (``providers/codex_toml.py``).

Generated corpora are seeded. Files the operations are tested on are
assembled from labelled pieces, the user's, ours and, in a file with the
entry, a person's key of the entry, and what a result must hold is read from
those labels: every piece of the user's, byte for byte and in order, every
piece of a person's where setting the entry keeps it, the intended document,
and of ours only the fresh text. Nothing
here reads the editor's own spans to decide what is expected. Every file a
test touches lies under its ``tmp_path``.
"""

from __future__ import annotations

import json
import math
import os
import random
import re
import stat
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from openphysics.providers import _harness_files
from openphysics.providers import codex_toml as ct
from openphysics.providers.codex_toml import CodexTomlRefused


# --- shared helpers ------------------------------------------------------------

_LINE = re.compile(r"[^\n]*\n|[^\n]+\Z")


def every_line_spans(text: str) -> list[tuple[int, int]]:
    """The oracle splitter: from each statement's first line, a parse
    attempted at every line until the chunk parses."""
    bounds = [(match.start(), match.end()) for match in _LINE.finditer(text)]
    spans = []
    index = 0
    while index < len(bounds):
        last = index
        while True:
            try:
                tomllib.loads(text[bounds[index][0] : bounds[last][1]])
                break
            except tomllib.TOMLDecodeError:
                last += 1
        spans.append((bounds[index][0], bounds[last][1]))
        index = last + 1
    return spans


def same(left: Any, right: Any) -> bool:
    """Parsed values equal with their types kept apart and NaN equal to NaN."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(same(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(same(a, b) for a, b in zip(left, right))
    if isinstance(left, float) and math.isnan(left):
        return math.isnan(right)
    return left == right


def without_empty(document: dict[str, Any], *paths: tuple[str, ...]) -> dict[str, Any]:
    """A copy of ``document`` with an empty table or array at each path gone."""
    result = _copy(document)
    for path in paths:
        node = result
        for key in path[:-1]:
            node = node.get(key) if isinstance(node, dict) else None
            if node is None:
                break
        else:
            if isinstance(node, dict) and path[-1] in node:
                value = node[path[-1]]
                if isinstance(value, (dict, list)) and not value:
                    del node[path[-1]]
    return result


def _copy(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _copy(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_copy(item) for item in value]
    return value


def refusal(call, *args, **kwargs) -> CodexTomlRefused:
    with pytest.raises(CodexTomlRefused) as caught:
        call(*args, **kwargs)
    return caught.value


ENTRY = {
    "command": "/opt/op/bin/python",
    "args": ["-m", "openphysics.mcp.server", "--project-root", "/home/u/proj"],
    "default_tools_approval_mode": "approve",
}

MARKERS = [".git", ".openphysics"]


def hook_command(module: str, interpreter: str = "/opt/op/bin/python") -> str:
    return f"{interpreter} -m openphysics.hooks.{module} --harness codex"


def intended_hooks(interpreter: str = "/opt/op/bin/python") -> list[tuple[str, str, str]]:
    return [
        ("PreToolUse", "^(mcp__openphysics__comm_get_brief)$", hook_command("pre_call", interpreter)),
        (
            "PreToolUse",
            "^mcp__openphysics__workflow_get_status$",
            hook_command("main_identity", interpreter),
        ),
        ("PostToolUse", "^(Write|Edit|NotebookEdit)$", hook_command("log_write", interpreter)),
        ("UserPromptSubmit", "", hook_command("turn_start", interpreter)),
        ("Stop", "", hook_command("turn_end", interpreter)),
        ("SubagentStop", "", hook_command("subagent_stop", interpreter)),
    ]


def block(event: str, matcher: str, command: str, nl: str = "\n") -> str:
    """A hook block as a person writes it, from its labelled values."""
    return (
        f"[[hooks.{event}]]\nmatcher = {json.dumps(matcher)}\n\n"
        f'[[hooks.{event}.hooks]]\ntype = "command"\ncommand = {json.dumps(command)}\n'
    ).replace("\n", nl)


def handler_table(event: str, command: str, nl: str = "\n") -> str:
    return (
        f'[[hooks.{event}.hooks]]\ntype = "command"\ncommand = {json.dumps(command)}\n'
    ).replace("\n", nl)


def entry_table(entry: dict[str, Any], nl: str = "\n") -> str:
    lines = ["[mcp_servers.openphysics]"]
    for key, value in entry.items():
        lines.append(f"{key} = {json.dumps(value)}" if not isinstance(value, bool) else f"{key} = {str(value).lower()}")
    return ("\n".join(lines) + "\n").replace("\n", nl)


def markers_line(markers: list[str], nl: str = "\n") -> str:
    return f"project_root_markers = {json.dumps(markers)}{nl}"


def handlers_of(document: dict[str, Any]) -> list[tuple[str, int, int, Any, str]]:
    """Every handler with a string command: (event, group, handler, matcher, command)."""
    found = []
    for event, groups in (document.get("hooks") or {}).items():
        if not isinstance(groups, list):
            continue
        for index, group in enumerate(groups):
            for position, handler in enumerate(group.get("hooks") or []):
                if isinstance(handler, dict) and isinstance(handler.get("command"), str):
                    found.append((event, index, position, group.get("matcher"), handler["command"]))
    return found


def ours_of(document: dict[str, Any]) -> list[tuple[str, int, int, Any, str]]:
    return [h for h in handlers_of(document) if "-m openphysics.hooks." in h[4]]


# --- the splitter ----------------------------------------------------------------


@dataclass
class _Piece:
    text: str
    kind: str
    key: tuple[str, ...] | None = None


_KEYS = [
    ("k{n}", ("k{n}",)),
    ("a{n}.b", ("a{n}", "b")),
    ('d{n} . "sp ace"', ("d{n}", "sp ace")),
    ('"q{n}=x"', ("q{n}=x",)),
    ("'lit{n}=k'", ("lit{n}=k",)),
    ('"t{n}\\"\\"\\"u"', ('t{n}"""u',)),
    ('"h{n}#x"', ("h{n}#x",)),
    ("\tk{n}tab", ("k{n}tab",)),
]


def _value(rnd: random.Random, nl: str) -> str:
    choice = rnd.randrange(18)
    if choice == 0:
        return '"plain ] } \\"\\"\\" \\\\ end"'
    if choice == 1:
        return "'literal ] } \"\"\"'"
    if choice == 2:
        body = nl.join(
            rnd.choice(
                [
                    "[mcp_servers.openphysics]",
                    "[[hooks.PreToolUse]]",
                    "- [ ] todo ]",
                    "{ x = 1 }",
                    "'''",
                    'two "" quotes',
                    "k = 1",
                    "# not a comment",
                    "u\u2028v\u0085w\u2029x",
                ]
            )
            for _ in range(rnd.randint(0, 5))
        )
        closing = rnd.choice(['"""', '""""', '"""""'])
        return '"""' + rnd.choice(["", nl]) + body + closing
    if choice == 3:
        body = nl.join(
            rnd.choice(["[t]", '"""', "] }", "x\u2028y", "back\\slash", "[[a.b]]"])
            for _ in range(rnd.randint(0, 5))
        )
        return "'''" + rnd.choice(["", nl]) + body + "'''"
    if choice == 4:
        return '"""line \\' + nl + "   continued ] }" + nl + '"""'
    if choice == 5:
        return "[" + nl + "  1," + nl + "  [2, 3], # c ] }" + nl + "  [[4], [5, [6]]]," + nl + "]"
    if choice == 6:
        return '{ x = 1, y = "]", z = { w = [1, 2] } }'
    if choice == 7:
        return "[" + nl + '  """a ]' + nl + '  b }""",' + nl + "  { p = 'q' }," + nl + "]"
    if choice == 8:
        return "nan"
    if choice == 9:
        return rnd.choice(["inf", "-inf", "+nan", "1979-05-27T07:32:00Z", "1.5e3", "0x1F", "true"])
    if choice == 10:
        return '"x\u2028y\u0085z\u2029"'
    if choice == 11:
        return "[ [ 1, 2 ], [ 'a', \"b\" ] ]"
    if choice == 12:
        return "[]"
    if choice == 13:
        return "{}"
    return str(rnd.randint(0, 999))


def _document(rnd: random.Random) -> tuple[str, list[_Piece]]:
    mode = rnd.randrange(3)
    global_nl = "\n" if mode == 0 else "\r\n"
    counter = iter(range(10_000))

    def nl() -> str:
        return rnd.choice(["\n", "\r\n"]) if mode == 2 else global_nl

    def pair() -> _Piece:
        n = next(counter)
        written, key = rnd.choice(_KEYS)
        ending = nl()
        text = f"{written.format(n=n)} = {_value(rnd, ending)}"
        if rnd.random() < 0.2:
            text += "  # tail ] } \"\"\""
        return _Piece(text + ending, "pair", tuple(part.format(n=n) for part in key))

    def filler() -> _Piece:
        if rnd.random() < 0.5:
            return _Piece(rnd.choice(["", "   ", "\t"]) + nl(), "blank")
        comment = rnd.choice(
            ["# comment ] } \"\"\" '''", "  # indented [x]", "#\u2028\u0085\u2029", "\t# tab"]
        )
        return _Piece(comment + nl(), "comment")

    pieces: list[_Piece] = []
    for _ in range(rnd.randint(0, 4)):
        pieces.append(pair() if rnd.random() < 0.6 else filler())
    aot_seen: list[str] = []
    for _ in range(rnd.randint(0, 4)):
        n = next(counter)
        roll = rnd.random()
        if roll < 0.4:
            header = rnd.choice([f"[t{n}]", f'[ s{n} . "q.k" ]', f"\t[tab{n}]"])
            kind = "table"
        elif roll < 0.7 or not aot_seen:
            name = f"arr{n}"
            aot_seen.append(name)
            header = f"[[{name}]]"
            kind = "array_table"
        else:
            parent = rnd.choice(aot_seen)
            header = rnd.choice([f"[[{parent}]]", f"[[{parent}.sub]]", f"[{parent}.t{n}]"])
            kind = "array_table" if header.startswith("[[") else "table"
        if rnd.random() < 0.2:
            header += " # header comment ]"
        pieces.append(_Piece(header + nl(), kind))
        for _ in range(rnd.randint(0, 3)):
            pieces.append(pair() if rnd.random() < 0.7 else filler())
    if pieces and rnd.random() < 0.25:
        last = pieces[-1]
        stripped = last.text[:-2] if last.text.endswith("\r\n") else last.text[:-1]
        if stripped.strip(" \t"):
            pieces[-1] = _Piece(stripped, last.kind, last.key)
        else:
            pieces.pop()
    return "".join(piece.text for piece in pieces), pieces


def _corpus(seed: int, count: int) -> list[tuple[str, list[_Piece]]]:
    rnd = random.Random(seed)
    corpus = []
    while len(corpus) < count:
        text, pieces = _document(rnd)
        try:
            tomllib.loads(text)
        except (tomllib.TOMLDecodeError, ValueError):
            continue
        corpus.append((text, pieces))
    return corpus


@pytest.mark.parametrize("seed", [11, 12, 13])
def test_the_splitter_agrees_with_an_every_line_splitter_and_with_the_labels(seed: int) -> None:
    for text, pieces in _corpus(seed, 150):
        statements = ct.split(text)
        assert [(s.start, s.end) for s in statements] == every_line_spans(text), text
        offset = 0
        expected = []
        for piece in pieces:
            expected.append((offset, offset + len(piece.text), piece.kind, piece.key))
            offset += len(piece.text)
        assert [(s.start, s.end, s.kind, s.key) for s in statements] == expected, text


def test_every_statement_parses_as_the_split_says_and_the_pairs_rebuild_the_document() -> None:
    for text, _pieces in _corpus(21, 100):
        statements = ct.split(text)
        assert "".join(text[s.start : s.end] for s in statements) == text
        for statement in statements:
            assert same(tomllib.loads(text[statement.start : statement.end]), statement.parsed)
            if statement.kind == "pair":
                node: Any = statement.parsed
                for key in statement.key:
                    node = node[key]
                for leaf in statement.leaves:
                    assert leaf[: len(statement.table)] == statement.table


def test_a_header_like_line_inside_a_string_is_part_of_the_string() -> None:
    text = 'note = """\n[mcp_servers.openphysics]\ncommand = "x"\n"""\n[t]\na = 1\n'
    statements = ct.split(text)
    assert [s.kind for s in statements] == ["pair", "table", "pair"]
    assert text[statements[0].start : statements[0].end].count("\n") == 4


@pytest.mark.parametrize(
    "text",
    ["", "   ", "\n\n", " \t\r\n", "a = 1", "a = 1\r\nb = 2", "a = nan\n", "#\u2028c\n"],
)
def test_small_and_empty_texts_split_whole(text: str) -> None:
    statements = ct.split(text)
    assert "".join(text[s.start : s.end] for s in statements) == text
    assert [(s.start, s.end) for s in statements] == every_line_spans(text)


def test_the_key_device_reads_quoted_keys_that_hold_an_equals_sign() -> None:
    statements = ct.split('"a=b" . "c = d" = 1\n\'x=y\' = { z = 2 }\n')
    assert statements[0].key == ("a=b", "c = d")
    assert statements[1].key == ("x=y",)
    assert statements[1].leaves == (("x=y", "z"),)


def test_an_empty_table_is_a_leaf() -> None:
    (statement,) = ct.split("mcp_servers = {}\n")
    assert statement.leaves == (("mcp_servers",),)


# --- the work budget ---------------------------------------------------------------


def _patch_budget(monkeypatch: pytest.MonkeyPatch, factor: int = 1, constant: int = 0) -> None:
    monkeypatch.setattr(ct, "BUDGET_FACTOR", factor)
    monkeypatch.setattr(ct, "BUDGET_CONSTANT", constant)


def test_a_small_array_of_inline_table_lines_spends_a_patched_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_budget(monkeypatch)
    text = "servers = [\n" + "".join(f'  {{ name = "s{n}", port = {n} }},\n' for n in range(30)) + "]\n"
    budget = ct.WorkBudget(text)
    error = refusal(ct.split, text, budget=budget)
    assert error.reason == "too_long"
    assert budget.limit < budget.count <= budget.limit + len(text) + len(" = 0")


def test_a_quoted_key_holding_many_equals_signs_spends_a_patched_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_budget(monkeypatch)
    text = '"' + "=" * 400 + '" = 1\n'
    budget = ct.WorkBudget(text)
    assert refusal(ct.split, text, budget=budget).reason == "too_long"
    assert budget.limit < budget.count <= budget.limit + len(text) + len(" = 0")


def test_a_patched_budget_refuses_an_operation_as_too_long_with_its_hand_edit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_budget(monkeypatch)
    text = "servers = [\n" + "".join(f"  {{ n = {n} }},\n" for n in range(40)) + "]\n"
    error = refusal(ct.set_mcp_entry, text, ENTRY)
    assert error.reason == "too_long"
    assert error.hand_edit.startswith("Replace the mcp_servers.openphysics entry with:\n")
    # Made by hand, the edit lifts the refusal: nothing is left to do, and
    # nothing to do comes before the split.
    edited = text + "\n" + error.hand_edit.split("\n", 1)[1] + "\n"
    assert ct.set_mcp_entry(edited, ENTRY) == edited
    # An up-to-date file is never refused for the budget.
    current = markers_line(MARKERS) + text
    assert ct.set_project_root_markers(current, MARKERS) == current


def _ordinary_config(rnd: random.Random, size: int) -> str:
    parts = ['model = "gpt-6-astra"\n', 'approval_policy = "on-request"\n', markers_line(MARKERS), "\n"]
    n = 0
    while sum(map(len, parts)) < size:
        n += 1
        roll = rnd.randrange(5)
        if roll == 0:
            parts.append(f'[projects."/home/u/work/project-{n}"]\ntrust_level = "trusted"\n\n')
        elif roll == 1:
            parts.append(
                f"[mcp_servers.server{n}]\ncommand = \"/usr/bin/node\"\n"
                f'args = ["/opt/server{n}/index.js", "--port", "{4000 + n}"]\n'
                f'env = {{ TOKEN = "t{n}", MODE = "prod" }}\n\n'
            )
        elif roll == 2:
            parts.append(
                block("PreToolUse", f"^Tool{n}$", f"/usr/local/bin/audit --rule {n}") + "\n"
            )
        elif roll == 3:
            parts.append(
                f"[profiles.p{n}]\nmodel = \"o{n}\"\nmodel_reasoning_effort = \"high\"\n"
                f"# profile {n} for the long runs\n\n"
            )
        else:
            parts.append(
                f'[hooks.state."/home/u/.codex/config.toml:pre_tool_use:{n}:0"]\n'
                f'trusted_hash = "sha256:{n:064x}"\n\n'
            )
    return "".join(parts)


def test_an_ordinary_config_hands_tomllib_at_most_twice_its_size() -> None:
    text = _ordinary_config(random.Random(40), 40_000)
    budget = ct.WorkBudget(text)
    ct.split(text, budget=budget)
    assert 40_000 <= budget.size
    assert budget.count <= 2 * budget.size


class _CountingTomllib:
    TOMLDecodeError = tomllib.TOMLDecodeError

    def __init__(self) -> None:
        self.chunks: list[str] = []

    def loads(self, text: str) -> dict[str, Any]:
        self.chunks.append(text)
        return tomllib.loads(text)


def test_a_thousand_line_string_with_a_closer_on_each_line_costs_two_parses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = "".join(f"- [ ] item {n} [link](http://x/{n}) {{}}\n" for n in range(1000))
    text = f'instructions = """\n{body}"""\nmodel = "o"\n'
    counting = _CountingTomllib()
    monkeypatch.setattr(ct, "tomllib", counting)
    statements = ct.split(text)
    assert [s.kind for s in statements] == ["pair", "pair"]
    parses = [
        chunk
        for chunk in counting.chunks
        if chunk.startswith('instructions = """') and not chunk.endswith(" = 0")
    ]
    assert len(parses) == 2


# --- refusals of a file --------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "a = \n",
        "a = 1\rb = 2\n",
        'a = "x\x00"\n',
        "a = " + "[" * 1000 + "]" * 1000 + "\n",
        "a = " + "1" * 5000 + "\n",
        "a = { b = 1,\n  c = 2 }\n",
    ],
    ids=["invalid", "lone-cr", "nul", "nesting", "long-integer", "multi-line-inline-table"],
)
def test_a_text_tomllib_does_not_read_is_refused_by_every_operation(text: str) -> None:
    for call in (
        lambda: ct.set_mcp_entry(text, ENTRY),
        lambda: ct.remove_mcp_entry(text),
        lambda: ct.set_project_root_markers(text, MARKERS),
        lambda: ct.set_hook_tables(text, intended_hooks()),
    ):
        error = refusal(call)
        assert error.reason == "invalid"
        assert error.hand_edit is None
        assert str(error).startswith("config.toml is not valid TOML (")


def test_a_byte_order_mark_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_bytes(b"\xef\xbb\xbfmodel = 'o'\n")
    error = refusal(ct.apply, path, ct.bind(ct.set_mcp_entry, ENTRY))
    assert error.reason == "byte_order_mark"
    assert str(error) == f"{path} starts with a byte-order mark, which OpenPhysics does not read"
    assert error.hand_edit is None
    assert path.read_bytes() == b"\xef\xbb\xbfmodel = 'o'\n"


def test_a_file_that_is_not_utf8_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_bytes(b"model = '\xe9'\n")
    error = refusal(ct.apply, path, ct.bind(ct.set_project_root_markers, MARKERS))
    assert (error.reason, str(error), error.hand_edit) == (
        "not_utf8",
        f"{path} is not UTF-8 text",
        None,
    )
    assert error.path == path


def test_a_file_over_the_size_cap_is_refused_unread(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "config.toml"
    path.write_bytes(b"\xff" * (ct.SIZE_LIMIT + 1))
    real_read = Path.read_bytes
    real_module_read = _harness_files.read_bytes

    def read_bytes(self: Path) -> bytes:
        if self.name == "config.toml":
            raise AssertionError("an oversized file is read")
        return real_read(self)

    def module_read_bytes(target: Path) -> bytes | _harness_files.Cannot:
        if Path(target).name == "config.toml":
            raise AssertionError("an oversized file is read")
        return real_module_read(target)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    # The editor reads through the harness-file module.
    monkeypatch.setattr(_harness_files, "read_bytes", module_read_bytes)
    error = refusal(ct.apply, path, ct.bind(ct.set_project_root_markers, MARKERS))
    assert error.__cause__ is None
    assert error.reason == "too_large"
    assert str(error) == f"{path} is larger than 1 MiB, the largest file OpenPhysics edits"
    assert error.hand_edit is None
    assert ct.can_apply(path, ct.bind(ct.set_project_root_markers, MARKERS)).hand_edit is None


def test_a_file_of_exactly_the_size_cap_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    text = 'model = "o"\n'
    monkeypatch.setattr(ct, "SIZE_LIMIT", len(text))
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    assert ct.apply(path, ct.bind(ct.remove_mcp_entry)) == (False, text)
    path.write_text(text + " ", encoding="utf-8")
    assert refusal(ct.apply, path, ct.bind(ct.remove_mcp_entry)).reason == "too_large"


def test_a_file_that_grows_past_the_cap_after_its_size_was_read_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    path.write_text('model = "o"\n', encoding="utf-8")
    real_read = _harness_files.read_bytes

    def read_bytes(target: Path) -> bytes | _harness_files.Cannot:
        data = real_read(target)
        if isinstance(data, bytes) and Path(target).name == "config.toml":
            return data + b"#" * ct.SIZE_LIMIT
        return data

    # The editor reads through the harness-file module.
    monkeypatch.setattr(_harness_files, "read_bytes", read_bytes)
    error = refusal(ct.apply, path, _SET_ENTRY_EARLY)
    assert (error.reason, error.hand_edit) == ("too_large", None)


def test_an_unreadable_path_is_refused(tmp_path: Path) -> None:
    directory = tmp_path / "config.toml"
    directory.mkdir()
    error = refusal(ct.apply, directory, ct.bind(ct.remove_mcp_entry))
    assert error.reason == "unreadable"
    assert str(error).startswith(f"{directory} could not be read (")
    assert error.hand_edit is None


# --- unexpected shapes --------------------------------------------------------------


_SET_ENTRY_EARLY = ct.bind(ct.set_mcp_entry, ENTRY)

_ODD_MCP = ["mcp_servers = 5\n", 'mcp_servers = ["x"]\n', "[[mcp_servers]]\nname = 'x'\n"]
_ODD_HOOKS = ["hooks = 5\n", 'hooks = ["x"]\n']


@pytest.mark.parametrize("text", _ODD_MCP)
def test_an_mcp_servers_that_is_not_a_table_is_a_shape_where_it_is_read(text: str) -> None:
    error = refusal(ct.set_mcp_entry, text, ENTRY)
    assert (error.reason, error.hand_edit) == ("shape", None)
    assert str(error) == "config.toml holds mcp_servers in a form OpenPhysics does not edit"
    # It holds no entry to remove, and the other two operations do not read it.
    assert ct.remove_mcp_entry(text) == text
    marked = ct.set_project_root_markers(text, MARKERS)
    assert tomllib.loads(marked)["project_root_markers"] == MARKERS
    hooked = ct.set_hook_tables(text, intended_hooks())
    assert len(ours_of(tomllib.loads(hooked))) == 6


@pytest.mark.parametrize(
    "text, key",
    [
        ("hooks = 5\n", "hooks"),
        ('hooks = ["x"]\n', "hooks"),
        ("[[hooks]]\nx = 1\n", "hooks"),
        ('[[hooks.Stop]]\nmatcher = ""\nhooks = [5]\n', "hooks.Stop.hooks"),
        ('[[hooks.Stop]]\nmatcher = ""\nhooks = 5\n', "hooks.Stop.hooks"),
        ('[[hooks.Stop]]\nmatcher = ""\n[[hooks.Stop.hooks]]\ntype = "command"\ncommand = 5\n', "hooks.Stop.hooks.command"),
        ("hooks.Stop = [5]\n", "hooks.Stop"),
    ],
)
def test_a_hooks_value_of_another_kind_is_a_shape_where_it_is_read(text: str, key: str) -> None:
    error = refusal(ct.set_hook_tables, text, intended_hooks())
    assert (error.reason, error.hand_edit) == ("shape", None)
    assert str(error) == f"config.toml holds {key} in a form OpenPhysics does not edit"
    entered = ct.set_mcp_entry(text, ENTRY)
    assert tomllib.loads(entered)["mcp_servers"]["openphysics"] == ENTRY
    assert ct.remove_mcp_entry(text) == text
    assert tomllib.loads(ct.set_project_root_markers(text, MARKERS))["project_root_markers"] == MARKERS


@pytest.mark.parametrize(
    "text",
    ["hooks = {}\n", 'hooks = { state = { a = { trusted_hash = "x" } } }\n'],
)
def test_hooks_declared_as_one_inline_value_is_a_shape_when_something_has_to_change(
    text: str,
) -> None:
    error = refusal(ct.set_hook_tables, text, intended_hooks())
    assert (error.reason, error.hand_edit) == ("shape", None)
    assert "holds hooks in a form" in str(error)


def test_an_inline_hooks_that_holds_every_intended_hook_needs_no_change() -> None:
    groups: dict[str, list[str]] = {}
    for event, matcher, command in intended_hooks():
        groups.setdefault(event, []).append(
            f'{{ matcher = {json.dumps(matcher)}, hooks = [{{ type = "command", command = {json.dumps(command)} }}] }}'
        )
    text = "hooks = { " + ", ".join(f"{event} = [{', '.join(items)}]" for event, items in groups.items()) + " }\n"
    assert ct.set_hook_tables(text, intended_hooks()) == text


@pytest.mark.parametrize("value", ["5", '{ matcher = "x" }'])
def test_one_of_our_events_as_a_number_or_a_table_is_a_hooks_form(value: str) -> None:
    text = f"[hooks]\nStop = {value}\n"
    error = refusal(ct.set_hook_tables, text, intended_hooks())
    assert error.reason == "hooks_form"
    assert str(error) == "config.toml declares hooks.Stop in a form other than [[hooks.Stop]] tables"


def test_project_root_markers_as_a_number_is_replaced() -> None:
    result = ct.set_project_root_markers("a = 1\nproject_root_markers = 5\n[t]\n", MARKERS)
    assert result == "a = 1\n" + markers_line(MARKERS) + "[t]\n"


_ODD_CORPUS = [
    *_ODD_MCP,
    *_ODD_HOOKS,
    "hooks = {}\n",
    "[hooks.Stop]\nx = 1\n",
    "hooks.Stop = [{ matcher = 1, hooks = [{ command = 2 }] }]\n",
    "[[hooks.Stop]]\nhooks = [{}]\n",
    "[[hooks.Stop]]\n[[hooks.Stop.hooks]]\n",
    "[[hooks.Stop]]\n[[hooks.Stop.hooks]]\ncommand = '-m openphysics.hooks.turn_end'\n[hooks.Stop.hooks.x]\n",
    "project_root_markers = { a = 1 }\n",
    "[project_root_markers]\na = 1\n",
    "mcp_servers.openphysics = 5\n",
    "[[mcp_servers.openphysics]]\na = 1\n",
    "[mcp_servers.openphysics]\nenv = { A = nan }\n",
    "a = " + "[" * 990 + "]" * 990 + "\n",
]


_INTENDED_EARLY = intended_hooks("/new/python")


@pytest.mark.parametrize("text", _ODD_CORPUS)
def test_nothing_but_a_refusal_leaves_an_operation(text: str) -> None:
    for call in (
        lambda: ct.set_mcp_entry(text, ENTRY),
        lambda: ct.remove_mcp_entry(text),
        lambda: ct.set_project_root_markers(text, MARKERS),
        lambda: ct.set_hook_tables(text, intended_hooks()),
    ):
        try:
            result = call()
        except CodexTomlRefused as error:
            assert error.reason in ct.REASONS
            # A refusal made from an exception the module did not expect
            # carries it; the refusals of a malformed file carry none.
            assert error.__cause__ is None, error.__cause__
        else:
            assert isinstance(result, str)
            tomllib.loads(result)


@pytest.mark.parametrize(
    "users",
    [
        '[[hooks.PreToolUse]]\nmatcher = "^Mine$"\n',
        '[[hooks.PreToolUse]]\nmatcher = "^Mine$"\n\n[[hooks.PreToolUse.hooks]]\ntype = "prompt"\nprompt = "check"\n',
        '[[hooks.PreToolUse]]\n\n[[hooks.PreToolUse.hooks]]\ntype = "command"\ncommand = "/usr/bin/a"\n',
    ],
    ids=["no-handler", "handler-without-command", "group-without-matcher"],
)
def test_a_users_group_of_another_shape_is_kept_as_blocks_are_written(users: str) -> None:
    result = ct.set_hook_tables(users, _INTENDED_EARLY)
    assert result == users + "\n" + "\n".join(block(*hook) for hook in _INTENDED_EARLY)


# --- files assembled from labelled pieces ---------------------------------------------
#
# A file is a list of pieces, each one or more whole statements with one fate:
# the user's, or ours; in a file with the entry, also a person's key of the
# entry, which setting the entry keeps and removing it takes. What an
# operation must make of it is computed here from the labels alone, by the
# rules of spans and blank lines the editor follows: ours is deleted span by
# span, the blank lines between two statements of a span go when nothing else
# stands between them, a span nothing replaces takes the blank lines that
# directly follow it, the fresh text goes where its span's first statement
# stood, and appended text is set off by one blank line. An entry that holds a
# person's key is merged instead: ours goes with no blank line, and the fresh
# lines go in together where the rules of the merge put them.


@dataclass
class Assembled:
    """A file made of pieces: ``(owner, text, unit)``."""

    pieces: list[tuple[str, str, Any]] = field(default_factory=list)

    def add(self, owner: str, text: str, unit: Any = None) -> int:
        self.pieces.append((owner, text, unit))
        return len(self.pieces) - 1

    @property
    def text(self) -> str:
        return "".join(text for _owner, text, _unit in self.pieces)

    @property
    def user_text(self) -> str:
        return "".join(text for owner, text, _unit in self.pieces if owner == "user")

    def ours(self) -> list[int]:
        return [i for i, (owner, _t, _u) in enumerate(self.pieces) if owner == "ours"]

    def owned_by(self, *owners: str) -> list[int]:
        return [i for i, (owner, _t, _u) in enumerate(self.pieces) if owner in owners]

    def drop_final_newline(self) -> None:
        while self.pieces:
            owner, text, unit = self.pieces[-1]
            stripped = text[:-2] if text.endswith("\r\n") else text[:-1] if text.endswith("\n") else text
            if stripped.strip(" \t\r\n"):
                self.pieces[-1] = (owner, stripped, unit)
                return
            self.pieces.pop()


def newline_of(text: str) -> str:
    index = text.find("\n")
    return "\r\n" if index > 0 and text[index - 1] == "\r" else "\n"


def _piece_kind(text: str) -> str:
    if not text.strip(" \t\r\n"):
        return "blank"
    return "comment" if text.lstrip(" \t").startswith("#") else "statement"


def _runs_of(file: Assembled, ours: list[int]) -> list[list[int]]:
    """The pieces of ours in runs that only blank and comment pieces part."""
    runs: list[list[int]] = []
    current: list[int] = []
    wanted = set(ours)
    for index, (_owner, text, _unit) in enumerate(file.pieces):
        if index in wanted:
            current.append(index)
        elif _piece_kind(text) == "statement" and current:
            runs.append(current)
            current = []
    return runs + ([current] if current else [])


def expected_text(
    file: Assembled,
    spans: list[tuple[list[int], str | None]],
    appended: list[str] = (),
    before_first: str | None = None,
) -> str:
    """What the editor must make of ``file``: each span deleted with its
    blank lines, its replacement where its first piece stood; ``before_first``
    put in ahead of everything; ``appended`` at the end."""
    nl = newline_of(file.text)
    kinds = [_piece_kind(text) for _o, text, _u in file.pieces]
    gone: set[int] = set()
    put: dict[int, str] = {}
    for indices, replacement in spans:
        ordered = sorted(indices)
        gone.update(ordered)
        for left, right in zip(ordered, ordered[1:]):
            if all(kinds[k] == "blank" for k in range(left + 1, right)):
                gone.update(range(left + 1, right))
        if replacement is None:
            k = ordered[-1] + 1
            while k < len(kinds) and kinds[k] == "blank":
                gone.add(k)
                k += 1
        else:
            put[ordered[0]] = replacement.replace("\n", nl)
    out = [before_first.replace("\n", nl)] if before_first is not None else []
    for index, (_owner, text, _unit) in enumerate(file.pieces):
        out.append(put.get(index, ""))
        if index not in gone:
            out.append(text)
    return with_appended("".join(out), nl, appended)


def with_appended(body: str, nl: str, appended) -> str:
    """``body`` with ``appended`` at its end, set off by one blank line."""
    if appended:
        if body and not body.endswith("\n"):
            body += nl
        last = body[: -len("\n")].rstrip("\r").rsplit("\n", 1)[-1] if body else ""
        if body and last.strip(" \t"):
            body += nl
        body += "\n".join(appended).replace("\n", nl)
    return body


def _nl_chooser(rnd: random.Random):
    mode = rnd.randrange(3)
    fixed = "\n" if mode == 0 else "\r\n"
    return (lambda: rnd.choice(["\n", "\r\n"])) if mode == 2 else (lambda: fixed)


def _filler(rnd: random.Random, file: Assembled, nl) -> None:
    roll = rnd.random()
    if roll < 0.25:
        file.add("user", rnd.choice(["", "   ", "\t"]) + nl())
    elif roll < 0.4:
        file.add("user", f"# a note of the user's ] }} {rnd.randrange(1000)}{nl()}")


def _entry_file(rnd: random.Random) -> tuple[Assembled, str]:
    """A config with the entry in one of the forms OpenPhysics reads. Pieces
    of ours are the statements of the owned keys and the entry's header;
    pieces of a person's (``person``) are the entry's other statements. The
    ``[mcp_servers.openphysics]`` header has the unit ``header``, a pair of
    ours under it whose key is an owned key alone the unit ``plain``, and the
    lines of the keys meant, where they already stand, the unit ``meant``."""
    nl = _nl_chooser(rnd)
    file = Assembled()
    form = rnd.choice(
        [
            "none", "table", "quoted", "subtables", "dotted_root", "under_header_inline",
            "under_header_dotted", "inline_member", "split_root", "sub_only", "url",
            "header_last",
        ]
    )
    counter = iter(range(1000))

    def user_root() -> None:
        n = next(counter)
        file.add(
            "user",
            rnd.choice(
                [
                    f'model{n} = "o"',
                    f'note{n} = """{nl()}[mcp_servers.openphysics]{nl()}command = "x"{nl()}"""',
                    f"matrix{n} = [{nl()}  [1, 2],{nl()}]",
                ]
            )
            + nl(),
        )
        _filler(rnd, file, nl)

    for _ in range(rnd.randint(0, 3)):
        user_root()
    if form in ("dotted_root", "split_root") or (form == "sub_only" and rnd.random() < 0.5):
        file.add("ours", f'mcp_servers.openphysics.command = "/old/python"{nl()}')
        _filler(rnd, file, nl)
    if form in ("dotted_root", "split_root"):
        if form == "split_root":
            user_root()
        file.add("ours", f'mcp_servers.openphysics.args = ["-m"]{nl()}')
        _filler(rnd, file, nl)
    if form == "inline_member":
        file.add("ours", f'mcp_servers = {{ openphysics = {{ command = "/old/python" }} }}{nl()}')
        _filler(rnd, file, nl)
    tables: list[list[tuple[str, str, Any]]] = []
    for _ in range(rnd.randint(0, 3)):
        n = next(counter)
        user_table = rnd.choice(
            [
                f'[profiles.p{n}]{nl()}model = "x"{nl()}',
                f'[mcp_servers.user{n}]{nl()}command = "node"{nl()}',
                f'[mcp_servers.openphysics_dev{n}]{nl()}command = "dev"{nl()}',
                f'[mcp_servers."openphysics.dev{n}"]{nl()}command = "dev"{nl()}',
            ]
        )
        if form == "inline_member" and user_table.startswith("[mcp_servers"):
            user_table = f'[profiles.q{n}]{nl()}model = "y"{nl()}'
        tables.append([("user", user_table, None)])
    if form in ("table", "quoted", "subtables"):
        header = "[mcp_servers.openphysics]" if form != "quoted" else '[mcp_servers."openphysics"]'
        body = [("ours", f'command = "/old/python"{nl()}', "plain")]
        if rnd.random() < 0.5:
            body.append(("user", f"# about args{nl()}", None))
        if rnd.random() < 0.3:
            body.append(("user", rnd.choice(["", "  "]) + nl(), None))
        if rnd.random() < 0.3:
            # An owned key as a sub-table of its own, which a table of the
            # user's or a person's may follow.
            tables.insert(
                rnd.randint(0, len(tables)),
                [("ours", f"[mcp_servers.openphysics.args]{nl()}", None), ("ours", f"x = 1{nl()}", None)],
            )
        else:
            body.append(("ours", f'args = ["-m"]{nl()}', "plain"))
        if rnd.random() < 0.5:
            # Before, between or after the lines of ours; a person's key may
            # begin as an owned key does.
            key = rnd.choice(["users_own_key = 1", "args_extra = 1", "command_timeout = 5"])
            body.insert(rnd.randint(0, len(body)), ("person", f"{key}{nl()}", None))
        ours = [("ours", header + nl(), "header"), *body]
        env = [("person", f"[mcp_servers.openphysics.env]{nl()}", None), ("person", f'TOKEN = "t"{nl()}', None)]
        if form == "subtables" and rnd.random() < 0.5:
            if rnd.random() < 0.5:
                ours.append(("user", nl(), None))
            ours += env
        elif form == "subtables":
            # The sub-table as a table of its own, before or after the header.
            tables.insert(rnd.randint(0, len(tables)), env)
        tables.insert(rnd.randint(0, len(tables)), ours)
    if form == "url":
        # A person's url is a key like any other of theirs.
        entry = [("ours", f"[mcp_servers.openphysics]{nl()}", "header")]
        if rnd.random() < 0.5:
            # Every key meant stands beside the url.
            entry += [("ours", line + nl(), "meant") for line in entry_lines(ENTRY).rstrip("\n").split("\n")]
        else:
            entry.append(("ours", f'command = "/old/python"{nl()}', "plain"))
        entry.append(("person", rnd.choice(['url = "http://x/mcp"', 'url = ""', "url = 5"]) + nl(), None))
        if rnd.random() < 0.5:
            entry.append(("person", f"startup_timeout_sec = 30{nl()}", None))
        tables.insert(rnd.randint(0, len(tables)), entry)
    if form in ("sub_only", "header_last"):
        tables.insert(
            rnd.randint(0, len(tables)),
            [("person", f"[mcp_servers.openphysics.env]{nl()}", None), ("person", f'TOKEN = "t"{nl()}', None)],
        )
    if form.startswith("under_header"):
        under = [("user", f"[mcp_servers]{nl()}", None), ("user", f'someone = {{ command = "x" }}{nl()}', None)]
        if form == "under_header_inline":
            under.append(("ours", f'openphysics = {{ command = "/old/python", args = [] }}{nl()}', None))
        else:
            under.append(("ours", f'openphysics.command = "/old/python"{nl()}', None))
            if rnd.random() < 0.5:
                under.append(("person", f"openphysics.env.A = 1{nl()}", None))
        tables.insert(rnd.randint(0, len(tables)), under)
    for table in tables:
        for owner, text, unit in table:
            file.add(owner, text, unit)
        _filler(rnd, file, nl)
    if form == "header_last":
        # The header is the file's last statement, after a person's sub-table.
        file.add("ours", f"[mcp_servers.openphysics]{nl()}", "header")
    if rnd.random() < 0.25:
        file.drop_final_newline()
    return file, form


def _valid(*texts: str) -> bool:
    try:
        for text in texts:
            tomllib.loads(text)
    except (tomllib.TOMLDecodeError, ValueError):
        return False
    return True


def _expected_entry(file: Assembled, *, removing: bool) -> str:
    taken = file.owned_by("ours", "person") if removing else file.ours()
    runs = _runs_of(file, taken)
    header = next((i for i in taken if file.pieces[i][2] == "header"), None)
    if removing:
        return expected_text(file, [(run, None) for run in runs]) if runs else file.text
    fresh = entry_table(ENTRY)
    spans = [(run, fresh if header is not None and run[0] <= header <= run[-1] else None) for run in runs]
    return expected_text(file, spans, [] if header is not None else [fresh])


def entry_lines(entry: dict[str, Any]) -> str:
    """The lines of the entry's keys, as its table holds them, LF-terminated."""
    return entry_table(entry).split("\n", 1)[1]


def _expected_merge(file: Assembled, entry: dict[str, Any] = ENTRY) -> str:
    """The merge, read from the labels: every piece of ours but the header
    goes, no blank line with it; the lines of the keys go in together at the
    first ``plain`` piece, else before the piece after the header, else,
    with the header last, appended, and with no header the table appended."""
    nl = newline_of(file.text)
    header = next((i for i, piece in enumerate(file.pieces) if piece[2] == "header"), None)
    gone = {i for i in file.ours() if i != header}
    plain = next((i for i in sorted(gone) if file.pieces[i][2] == "plain"), None)
    if plain is not None:
        at: int | None = plain
    elif header is not None and header + 1 < len(file.pieces):
        at = header + 1
    else:
        at = None
    out = []
    for index, (_owner, text, _unit) in enumerate(file.pieces):
        if index == at:
            out.append(entry_lines(entry).replace("\n", nl))
        if index not in gone:
            out.append(text)
    body = "".join(out)
    if at is None:
        body = with_appended(body, nl, [entry_lines(entry) if header is not None else entry_table(entry)])
    return body


def keys_hand_edit(entry: dict[str, Any], removed: tuple[str, ...] = ()) -> str:
    """The hand edit of an entry that holds a person's key."""
    return "\n".join(
        [
            "Set these keys of the mcp_servers.openphysics entry:",
            *entry_lines(entry).rstrip("\n").split("\n"),
            *(f"Also remove its {key} key." for key in removed),
        ]
    )


def with_owned_keys(document: dict[str, Any], entry: dict[str, Any], owned=tuple(ENTRY)) -> dict[str, Any]:
    """``document`` with the owned keys of its entry set as ``entry`` has them."""
    result = _copy(document)
    current = result["mcp_servers"]["openphysics"]
    for key in owned:
        if key in entry:
            current[key] = entry[key]
        else:
            current.pop(key, None)
    return result


def _uniform_endings(text: str) -> bool:
    return "\r\n" not in text or "\n" not in text.replace("\r\n", "")


_WITHDRAWN = {key: value for key, value in ENTRY.items() if key != "default_tools_approval_mode"}


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_set_mcp_entry_over_labelled_files(seed: int) -> None:
    rnd = random.Random(seed)
    done = 0
    while done < 70:
        file, form = _entry_file(rnd)
        if not _valid(file.text, file.user_text):
            continue
        done += 1
        persons = file.owned_by("person")
        if persons and form == "under_header_dotted":
            # The person's key stands by a dotted key under [mcp_servers].
            error = refusal(ct.set_mcp_entry, file.text, ENTRY)
            assert (error.reason, error.hand_edit) == ("shape", keys_hand_edit(ENTRY)), file.text
            continue
        result = ct.set_mcp_entry(file.text, ENTRY)
        if any(piece[2] == "meant" for piece in file.pieces):
            # The keys meant stand beside a person's: nothing to do.
            assert result == file.text
            expected = tomllib.loads(file.text)
        elif persons:
            assert result == _expected_merge(file), file.text
            expected = with_owned_keys(tomllib.loads(file.text), ENTRY)
        else:
            assert result == _expected_entry(file, removing=False), file.text
            expected = tomllib.loads(file.user_text)
            expected.setdefault("mcp_servers", {})["openphysics"] = ENTRY
        assert same(tomllib.loads(result), expected), (file.text, result)
        assert ct.set_mcp_entry(result, ENTRY) == result
        if persons and _uniform_endings(file.text):
            withdrawn = ct.set_mcp_entry(result, _WITHDRAWN, tuple(ENTRY))
            assert ct.set_mcp_entry(withdrawn, ENTRY, tuple(ENTRY)) == result, file.text


@pytest.mark.parametrize("seed", [4, 5, 6])
def test_remove_mcp_entry_over_labelled_files(seed: int) -> None:
    rnd = random.Random(seed)
    done = 0
    while done < 70:
        file, _form = _entry_file(rnd)
        if not _valid(file.text, file.user_text):
            continue
        done += 1
        # The person's pieces go with the entry.
        result = ct.remove_mcp_entry(file.text)
        assert result == _expected_entry(file, removing=True), file.text
        expected = without_empty(tomllib.loads(file.user_text), ("mcp_servers",))
        assert same(without_empty(tomllib.loads(result), ("mcp_servers",)), expected), (file.text, result)
        assert ct.remove_mcp_entry(result) == result


def _markers_file(rnd: random.Random) -> tuple[Assembled, str]:
    """Pieces of ours are root pairs (unit ``root``) or the tables and pairs
    under a ``[project_root_markers…]`` header."""
    nl = _nl_chooser(rnd)
    file = Assembled()
    form = rnd.choice(["none", "line", "multi", "number", "equal", "inline_table", "dotted", "split", "table"])
    pieces: list[tuple[str, str, Any]] = []
    for n in range(rnd.randint(0, 4)):
        pieces.append(
            (
                "user",
                rnd.choice(
                    [
                        f'model{n} = "o"',
                        f"matrix{n} = [{nl()}  [1, 2],{nl()}  [3],{nl()}]",
                        f'text{n} = """{nl()}project_root_markers = ["x"]{nl()}"""',
                        f"# a note ] {n}",
                    ]
                )
                + nl(),
                None,
            )
        )
    def at(piece: tuple[str, str, Any]) -> None:
        pieces.insert(rnd.randint(0, len(pieces)), piece)

    if form == "line":
        at(("ours", f'project_root_markers = [".git"]{nl()}', "root"))
    elif form == "multi":
        at(("ours", f'project_root_markers = [{nl()}  ".git", # the default{nl()}  ".hg",{nl()}]{nl()}', "root"))
    elif form == "number":
        at(("ours", f"project_root_markers = 5{nl()}", "root"))
    elif form == "inline_table":
        at(("ours", f"project_root_markers = {{ a = 1 }}{nl()}", "root"))
    elif form == "equal":
        at(("user", markers_line(MARKERS, nl()), None))
    elif form in ("dotted", "split"):
        position = rnd.randint(0, len(pieces))
        second = [("ours", f"project_root_markers.b = [2]{nl()}", "root")]
        if form == "split":
            second = [("user", f'between = "x"{nl()}', None)] + second
        pieces[position:position] = [("ours", f"project_root_markers.a = 1{nl()}", "root")] + second
    for owner, text, unit in pieces:
        file.add(owner, text, unit)
        _filler(rnd, file, nl)
    tables = [[("user", f"[t{n}]{nl()}project_root_markers = [\"nested\"]{nl()}", None)] for n in range(rnd.randint(0, 2))]
    if form == "table":
        tables.insert(
            rnd.randint(0, len(tables)),
            [("ours", f"[project_root_markers]{nl()}", None), ("ours", f"a = 1{nl()}", None)],
        )
    for table in tables:
        for owner, text, unit in table:
            file.add(owner, text, unit)
        _filler(rnd, file, nl)
    if rnd.random() < 0.25:
        file.drop_final_newline()
    return file, form


def _expected_markers(file: Assembled, form: str) -> str:
    if form == "equal":
        return file.text
    line = markers_line(MARKERS)
    ours = file.ours()
    root = next((i for i in ours if file.pieces[i][2] == "root"), None)
    spans = [(run, line if root is not None and run[0] <= root <= run[-1] else None) for run in _runs_of(file, ours)]
    if root is not None:
        return expected_text(file, spans)
    if not file.pieces:
        return expected_text(file, [], [line])
    return expected_text(file, spans, before_first=line)


@pytest.mark.parametrize("seed", [7, 8])
def test_set_project_root_markers_over_labelled_files(seed: int) -> None:
    rnd = random.Random(seed)
    done = 0
    while done < 70:
        file, form = _markers_file(rnd)
        if not _valid(file.text, file.user_text):
            continue
        done += 1
        result = ct.set_project_root_markers(file.text, MARKERS)
        assert result == _expected_markers(file, form), file.text
        expected = tomllib.loads(file.user_text)
        expected["project_root_markers"] = MARKERS
        assert same(tomllib.loads(result), expected), (file.text, result)
        assert ct.set_project_root_markers(result, MARKERS) == result


_NEW = "/new/python"
_OLD = "/old/python"
_INTENDED = intended_hooks(_NEW)


@dataclass
class _LabelledHandler:
    command: str
    pieces: list[int]
    inline: bool = False


@dataclass
class _LabelledGroup:
    event: str
    matcher: str
    pieces: list[int]
    handlers: list[_LabelledHandler]


def _hooks_file(rnd: random.Random) -> tuple[Assembled, list[_LabelledGroup]]:
    """A config with hook groups of the user's, of ours, and mixed; each
    group is recorded with the pieces that hold it."""
    nl = _nl_chooser(rnd)
    file = Assembled()
    groups: list[_LabelledGroup] = []
    counter = iter(range(1000))
    for _ in range(rnd.randint(0, 2)):
        file.add("user", f'model{next(counter)} = "o"{nl()}')
    if rnd.random() < 0.3:
        file.add(
            "user",
            'hooks.SessionStart = [{ matcher = "", hooks = [{ type = "command", command = "/usr/bin/s" }] }]'
            + nl(),
        )
    for _ in range(rnd.randint(1, 9)):
        n = next(counter)
        roll = rnd.randrange(9)
        event, matcher, new_command = rnd.choice(_INTENDED)
        old_command = new_command.replace(_NEW, _OLD)
        if roll == 0:
            file.add("user", f'[profiles.p{n}]{nl()}model = "x"{nl()}')
        elif roll == 1:
            file.add("user", f'[hooks.state."/c/config.toml:stop:{n}:0"]{nl()}trusted_hash = "sha256:{n}"{nl()}')
        elif roll == 2:
            head = file.add("user", f'[[hooks.{event}]]{nl()}matcher = "^user-{n}$"{nl()}')
            file.add("user", nl())
            table = file.add("user", handler_table(event, f"/usr/bin/user-{n}", nl()))
            groups.append(_LabelledGroup(event, f"^user-{n}$", [head], [_LabelledHandler(f"/usr/bin/user-{n}", [table])]))
        elif roll == 3:
            head = file.add(
                "user",
                f'[[hooks.{event}]]{nl()}matcher = "^inline-{n}$"{nl()}'
                f'hooks = [{{ type = "command", command = "/usr/bin/inline-{n}" }}]{nl()}',
            )
            groups.append(
                _LabelledGroup(event, f"^inline-{n}$", [head], [_LabelledHandler(f"/usr/bin/inline-{n}", [head], True)])
            )
        elif roll == 4:
            group_matcher = rnd.choice([matcher, f"^mixed-{n}$"])
            commands = [("user", f"/usr/bin/mixed-{n}"), ("ours", rnd.choice([old_command, new_command]))]
            rnd.shuffle(commands)
            head = file.add("user", f"[[hooks.{event}]] # mixed {n}{nl()}matcher = {json.dumps(group_matcher)}{nl()}")
            file.add("user", nl())
            first = file.add(commands[0][0], handler_table(event, commands[0][1], nl()))
            file.add("user", nl())
            second = file.add(commands[1][0], handler_table(event, commands[1][1], nl()))
            groups.append(
                _LabelledGroup(
                    event, group_matcher, [head],
                    [_LabelledHandler(commands[0][1], [first]), _LabelledHandler(commands[1][1], [second])],
                )
            )
        else:
            variant = rnd.choice(["standing", "stale", "other_matcher", "other_event", "retired", "stale"])
            group_event, group_matcher, command = event, matcher, old_command
            if variant == "standing":
                command = new_command
            elif variant == "other_matcher":
                group_matcher, command = f"^other-{n}$", rnd.choice([old_command, new_command])
            elif variant == "other_event":
                group_event = "PermissionRequest"
            elif variant == "retired":
                command = hook_command(f"retired_{n}", _OLD)
            piece = file.add("ours", block(group_event, group_matcher, command, nl()))
            groups.append(_LabelledGroup(group_event, group_matcher, [piece], [_LabelledHandler(command, [])]))
        _filler(rnd, file, nl)
        if rnd.random() < 0.5:
            file.add("user", nl())
    if rnd.random() < 0.25:
        file.drop_final_newline()
    return file, groups


def _labelled_module(command: str) -> str | None:
    found = re.search(r"-m (openphysics\.hooks\.[^ ]*)", command)
    return found.group(1) if found else None


def _expected_hooks(file: Assembled, groups: list[_LabelledGroup], hooks: list[tuple[str, str, str]]) -> str:
    """The handler-level rule, read from the labels."""
    ours = [(g, h) for g, group in enumerate(groups) for h, handler in enumerate(group.handlers) if _labelled_module(handler.command)]
    def group_is_ours(group: _LabelledGroup) -> bool:
        modules = {_labelled_module(handler.command) for handler in group.handlers}
        return bool(group.handlers) and None not in modules and len(modules) == 1

    kept: set[tuple[int, int]] = set()
    replaced_groups: dict[int, tuple[str, str, str]] = {}
    replaced_handlers: dict[tuple[int, int], tuple[str, str, str]] = {}
    appended: list[tuple[str, str, str]] = []
    for hook in hooks:
        event, matcher, command = hook
        standing = next(
            ((g, h) for g, group in enumerate(groups) if group.event == event and group.matcher == matcher
             for h, handler in enumerate(group.handlers) if handler.command == command),
            None,
        )
        if standing is not None:
            kept.add(standing)
            continue
        module = _labelled_module(command)
        own = next(
            (g for g, group in enumerate(groups) if group.event == event and g not in replaced_groups
             and group_is_ours(group) and _labelled_module(group.handlers[0].command) == module),
            None,
        )
        if own is not None:
            replaced_groups[own] = hook
            continue
        table = next(
            ((g, h) for g, group in enumerate(groups) if group.event == event and not group_is_ours(group)
             and group.matcher == matcher for h, handler in enumerate(group.handlers)
             if not handler.inline and _labelled_module(handler.command) == module and (g, h) not in replaced_handlers),
            None,
        )
        if table is not None:
            replaced_handlers[table] = hook
            continue
        appended.append(hook)
    going = [(g, h) for g, h in ours if (g, h) not in kept and g not in replaced_groups and (g, h) not in replaced_handlers]
    spans: list[tuple[list[int], str | None]] = []

    def every_piece(group: _LabelledGroup) -> list[int]:
        return group.pieces + [p for handler in group.handlers for p in handler.pieces]

    for g, hook in replaced_groups.items():
        spans.append((every_piece(groups[g]), block(*hook)))
    for (g, h), hook in replaced_handlers.items():
        spans.append((groups[g].handlers[h].pieces, handler_table(hook[0], hook[2])))
    for g in {g for g, _ in going}:
        group = groups[g]
        if all((g, h) in going for h in range(len(group.handlers))):
            spans.append((every_piece(group), None))
        else:
            spans.extend((group.handlers[h].pieces, None) for gg, h in going if gg == g)
    return expected_text(file, spans, [block(*hook) for hook in appended])


def _user_handlers(document: dict[str, Any]) -> dict[str, list[tuple[Any, str]]]:
    found: dict[str, list[tuple[Any, str]]] = {}
    for event, _index, _position, matcher, command in handlers_of(document):
        if "-m openphysics.hooks." not in command:
            found.setdefault(event, []).append((matcher, command))
    return found


def _check_hooks_result(file: Assembled, result: str) -> None:
    document = tomllib.loads(result)
    user_only = tomllib.loads(file.user_text)
    ours = ours_of(document)
    assert len(ours) == len(_INTENDED), result
    for event, matcher, command in _INTENDED:
        assert [o for o in ours if o[4] == command and o[0] == event and o[3] == matcher], (command, result)
    assert _user_handlers(document) == _user_handlers(user_only)
    rest = {key: value for key, value in document.items() if key != "hooks"}
    assert same(rest, {key: value for key, value in user_only.items() if key != "hooks"})
    for key in ("state", "SessionStart"):
        assert same((document.get("hooks") or {}).get(key), (user_only.get("hooks") or {}).get(key))


@pytest.mark.parametrize("seed", [9, 10, 11])
def test_set_hook_tables_over_labelled_files(seed: int) -> None:
    rnd = random.Random(seed)
    done = 0
    while done < 40:
        file, groups = _hooks_file(rnd)
        if not _valid(file.text, file.user_text):
            continue
        done += 1
        result = ct.set_hook_tables(file.text, _INTENDED)
        assert result == _expected_hooks(file, groups, _INTENDED), file.text
        _check_hooks_result(file, result)
        assert ct.set_hook_tables(result, _INTENDED) == result


@pytest.mark.parametrize(
    "call, text",
    [
        (lambda t: ct.bind(ct.set_mcp_entry, ENTRY), 'mcp_servers = { other = { command = "x" } }\n'),
        (lambda t: ct.bind(ct.remove_mcp_entry), 'mcp_servers = { openphysics = {}, other = {} }\n'),
        (lambda t: ct.bind(ct.set_project_root_markers, MARKERS), 'note = """\n'),
        (lambda t: ct.bind(ct.set_hook_tables, _INTENDED), "hooks = {}\n"),
    ],
)
def test_a_refused_operation_writes_nothing(tmp_path: Path, call, text: str) -> None:
    path = tmp_path / "config.toml"
    path.write_bytes(text.encode())
    operation = call(text)
    assert ct.can_apply(path, operation) is not None
    with pytest.raises(CodexTomlRefused):
        ct.apply(path, operation)
    assert path.read_bytes() == text.encode()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["config.toml"]


# --- comment lines and blank lines -------------------------------------------------------


def test_a_comment_line_between_two_root_pairs_of_ours_stays_beside_the_users_pair() -> None:
    pieces = [
        ("ours", 'mcp_servers.openphysics.command = "/old"\n'),
        ("user", "# about the args below\n"),
        ("ours", 'mcp_servers.openphysics.args = []\n'),
        ("user", 'model = "o"\n'),
    ]
    text = "".join(t for _, t in pieces)
    assert ct.set_mcp_entry(text, ENTRY) == '# about the args below\nmodel = "o"\n\n' + entry_table(ENTRY)


def test_a_comment_line_inside_our_table_stays_after_the_fresh_table() -> None:
    text = '[mcp_servers.openphysics]\ncommand = "/old"\n# about args\nargs = []\n\n[t]\n'
    assert ct.set_mcp_entry(text, ENTRY) == entry_table(ENTRY) + "# about args\n\n[t]\n"


def test_a_comment_line_inside_our_hook_block_stays_after_the_fresh_block() -> None:
    event, matcher, command = _INTENDED[4]
    old = command.replace(_NEW, _OLD)
    text = (
        f'[[hooks.{event}]]\nmatcher = ""\n# the user\'s note\n\n'
        + handler_table(event, old)
        + "\n[profiles.x]\na = 1\n"
    )
    hooks = [_INTENDED[4]]
    # The blank lines beside the comment line stay, and so does the one after
    # the span, since the fresh block takes the span's place.
    assert ct.set_hook_tables(text, hooks) == (
        block(event, matcher, command) + "# the user's note\n\n\n[profiles.x]\na = 1\n"
    )


@pytest.mark.parametrize(
    "sub_table, kept",
    [
        # An owned key as a sub-table: the entry holds no key of a person's and
        # is replaced whole, its span the sub-table and the table.
        ('[mcp_servers.openphysics.args]\nA = "1"\n', ""),
        # A person's sub-table stays, and the keys of ours are set in the table.
        ('[mcp_servers.openphysics.env]\nA = "1"\n', '[mcp_servers.openphysics.env]\nA = "1"\n'),
    ],
    ids=["replaced-whole", "merged"],
)
def test_a_comment_line_above_our_header_inside_the_entrys_span_stays(sub_table: str, kept: str) -> None:
    text = 'model = "o"\n\n' + sub_table + '# keep me\n[mcp_servers.openphysics]\ncommand = "/old"\n\n[t]\n'
    if kept:
        expected = 'model = "o"\n\n' + kept + "# keep me\n" + entry_table(ENTRY) + "\n[t]\n"
    else:
        expected = 'model = "o"\n\n' + entry_table(ENTRY) + "# keep me\n\n[t]\n"
    assert ct.set_mcp_entry(text, ENTRY) == expected


def test_a_comment_line_and_a_blank_line_after_our_last_handler_table_stay() -> None:
    user_head = 'model = "o"\n\n'
    retired = block("Stop", "", hook_command("retired", _OLD))
    user_tail = "# the user's comment\n\n[profiles.x]\na = 1\n"
    hooks = [_INTENDED[2]]
    result = ct.set_hook_tables(user_head + retired + user_tail, hooks)
    assert result == user_head + user_tail + "\n" + block(*hooks[0])


def test_a_group_of_ours_that_ends_the_file_is_replaced_and_followed_by_one_blank_line_and_the_block() -> None:
    first, second = _INTENDED[0], _INTENDED[2]
    stale = block(first[0], first[1], first[2].replace(_NEW, _OLD))
    result = ct.set_hook_tables('model = "o"\n\n' + stale, [first, second])
    assert result == 'model = "o"\n\n' + block(*first) + "\n" + block(*second)


def test_several_appended_blocks_are_separated_by_one_blank_line() -> None:
    result = ct.set_hook_tables('model = "o"', _INTENDED[:3])
    assert result == 'model = "o"\n\n' + "\n".join(block(*hook) for hook in _INTENDED[:3])


# --- repeated rewrites ---------------------------------------------------------------------


def _blank_runs(text: str) -> list[int]:
    """The lengths of the runs of blank lines, in order."""
    runs, current = [], 0
    for line in text.split("\n")[:-1]:
        if line.strip(" \t\r"):
            if current:
                runs.append(current)
            current = 0
        else:
            current += 1
    return runs + ([current] if current else [])


#: What the hooks writer that preceded this editor left in a global config
#: that held one group of the user's: its six blocks appended, each set off by
#: one blank line.
_PRESENT_WRITERS_FILE = '[[hooks.PreToolUse]]\nmatcher = "^Mine$"\n\n[[hooks.PreToolUse.hooks]]\ntype = "command"\ncommand = "/usr/bin/audit"\n\n[[hooks.PreToolUse]]\nmatcher = "^(mcp__openphysics__comm_get_brief|mcp__openphysics__comm_write_report|mcp__openphysics__comm_judge_prenode|mcp__openphysics__comm_judge_file|mcp__openphysics__comm_judge_target_completion|mcp__openphysics__comm_get_judgments|mcp__openphysics__graph_store_prenode|mcp__openphysics__graph_store_prenodes_batch|mcp__openphysics__graph_delete_prenode|mcp__openphysics__graph_get_my_prenodes|mcp__openphysics__graph_judge_node|mcp__openphysics__graph_flag_node|mcp__openphysics__graph_propose_node_edit|mcp__openphysics__graph_store_node|mcp__openphysics__graph_store_nodes_batch|mcp__openphysics__graph_delete_node|mcp__openphysics__graph_mark_draft_resolved|mcp__openphysics__workflow_record_papercut|mcp__openphysics__workflow_get_status)$"\n\n[[hooks.PreToolUse.hooks]]\ntype = "command"\ncommand = "/opt/op/venv/bin/python -P -m openphysics.hooks.pre_call --harness codex"\n\n[[hooks.PreToolUse]]\nmatcher = "^mcp__openphysics__workflow_get_status$"\n\n[[hooks.PreToolUse.hooks]]\ntype = "command"\ncommand = "/opt/op/venv/bin/python -P -m openphysics.hooks.main_identity --harness codex"\n\n[[hooks.PostToolUse]]\nmatcher = "^(Write|Edit|NotebookEdit)$"\n\n[[hooks.PostToolUse.hooks]]\ntype = "command"\ncommand = "/opt/op/venv/bin/python -P -m openphysics.hooks.log_write --harness codex"\n\n[[hooks.UserPromptSubmit]]\nmatcher = ""\n\n[[hooks.UserPromptSubmit.hooks]]\ntype = "command"\ncommand = "/opt/op/venv/bin/python -P -m openphysics.hooks.turn_start --harness codex"\n\n[[hooks.Stop]]\nmatcher = ""\n\n[[hooks.Stop.hooks]]\ntype = "command"\ncommand = "/opt/op/venv/bin/python -P -m openphysics.hooks.turn_end --harness codex"\n\n[[hooks.SubagentStop]]\nmatcher = ""\n\n[[hooks.SubagentStop.hooks]]\ntype = "command"\ncommand = "/opt/op/venv/bin/python -P -m openphysics.hooks.subagent_stop --harness codex"\n\n'


@pytest.mark.parametrize("nl", ["\n", "\r\n"])
def test_ten_rewrites_of_the_present_writers_file_keep_every_blank_line(nl: str) -> None:
    users = (
        '[[hooks.PreToolUse]]\nmatcher = "^Mine$"\n\n'
        '[[hooks.PreToolUse.hooks]]\ntype = "command"\ncommand = "/usr/bin/audit"\n'
    )
    text = _PRESENT_WRITERS_FILE.replace("\n", nl)
    present = ours_of(tomllib.loads(text))
    assert len(present) == 6
    for round_number in range(10):
        interpreter = f"/py{round_number}/bin/python"
        hooks = [
            (event, matcher, command.replace("/opt/op/venv/bin/python", interpreter, 1))
            for event, _i, _p, matcher, command in present
        ]
        text = ct.set_hook_tables(text, hooks)
        assert text == _PRESENT_WRITERS_FILE.replace("/opt/op/venv/bin/python", interpreter).replace("\n", nl)
        assert text.startswith(users.replace("\n", nl))


@pytest.mark.parametrize("nl", ["\n", "\r\n"])
def test_ten_rewrites_of_an_entry_mid_file_keep_every_blank_line(nl: str) -> None:
    head = 'model = "o"\n\n# servers\n'.replace("\n", nl)
    tail = '\n\n[profiles.x]\n# a profile\nmodel = "p"\n'.replace("\n", nl)
    text = head + entry_table(ENTRY, nl) + tail
    start_runs = _blank_runs(text)
    for round_number in range(10):
        entry = {**ENTRY, "command": f"/py{round_number}/bin/python"}
        text = ct.set_mcp_entry(text, entry)
        assert text == head + entry_table(entry, nl) + tail
        assert _blank_runs(text) == start_runs


@pytest.mark.parametrize("nl", ["\n", "\r\n"])
def test_an_append_a_removal_and_an_append_again_do_not_grow_the_file(nl: str) -> None:
    text = f'model = "o"{nl}[profiles.x]{nl}a = 1{nl}'
    first = ct.set_mcp_entry(text, ENTRY)
    removed = ct.remove_mcp_entry(first)
    assert removed == text + nl
    assert ct.set_mcp_entry(removed, ENTRY) == first


def test_inserted_lines_take_the_files_first_line_ending() -> None:
    assert ct.set_mcp_entry("a = 1\r\nb = 2\n", ENTRY) == "a = 1\r\nb = 2\n\r\n" + entry_table(ENTRY, "\r\n")
    assert ct.set_mcp_entry("a = 1\nb = 2\r\n", ENTRY) == "a = 1\nb = 2\r\n\n" + entry_table(ENTRY)
    assert ct.set_mcp_entry("a = 1", ENTRY) == "a = 1\n\n" + entry_table(ENTRY)
    assert ct.set_project_root_markers("a = 1\r\n", MARKERS) == markers_line(MARKERS, "\r\n") + "a = 1\r\n"


# --- operation 4 ---------------------------------------------------------------------------

_PRE = _INTENDED[0]
_IDENTITY = _INTENDED[1]
_POST = _INTENDED[2]
_STOP = _INTENDED[4]


def _stale(hook: tuple[str, str, str]) -> tuple[str, str, str]:
    return (hook[0], hook[1], hook[2].replace(_NEW, _OLD))


def _record(label: str, index: int) -> str:
    return f'[hooks.state."/c/config.toml:{label}:{index}:0"]\ntrusted_hash = "sha256:{index}"\n'


def test_hooks_state_records_before_between_and_after_the_groups_are_untouched() -> None:
    text = (
        _record("stop", 0) + "\n" + block(*_stale(_PRE)) + "\n" + _record("stop", 1) + "\n"
        + block(*_stale(_POST)) + "\n" + _record("stop", 2)
    )
    result = ct.set_hook_tables(text, [_PRE, _POST])
    assert result == (
        _record("stop", 0) + "\n" + block(*_PRE) + "\n" + _record("stop", 1) + "\n"
        + block(*_POST) + "\n" + _record("stop", 2)
    )


def test_a_users_group_after_ours_keeps_its_entry_index() -> None:
    users = '[[hooks.PreToolUse]]\nmatcher = "^Mine$"\n\n' + handler_table("PreToolUse", "/usr/bin/audit")
    record = '\n[hooks.state."/c/config.toml:pre_tool_use:1:0"]\ntrusted_hash = "sha256:mine"\n'
    text = block(*_stale(_PRE)) + "\n" + users + record
    result = ct.set_hook_tables(text, [_PRE])
    assert result == block(*_PRE) + "\n" + users + record
    groups = tomllib.loads(result)["hooks"]["PreToolUse"]
    assert groups[1]["matcher"] == "^Mine$"


@pytest.mark.parametrize("user_first", [True, False])
def test_a_stale_handler_of_ours_in_a_users_group_with_the_intended_matcher_is_replaced_in_place(
    user_first: bool,
) -> None:
    header = f"[[hooks.PreToolUse]]\nmatcher = {json.dumps(_PRE[1])}\n\n"
    users = handler_table("PreToolUse", "/usr/bin/audit")
    stale, fresh = handler_table("PreToolUse", _stale(_PRE)[2]), handler_table("PreToolUse", _PRE[2])
    order = (users, stale) if user_first else (stale, users)
    result = ct.set_hook_tables(header + order[0] + "\n" + order[1], [_PRE])
    expected = (users, fresh) if user_first else (fresh, users)
    assert result == header + expected[0] + "\n" + expected[1]
    handlers = tomllib.loads(result)["hooks"]["PreToolUse"][0]["hooks"]
    assert handlers[0 if user_first else 1]["command"] == "/usr/bin/audit"
    assert len(ours_of(tomllib.loads(result))) == 1


@pytest.mark.parametrize("user_first", [True, False])
def test_a_stale_handler_of_ours_in_a_users_group_with_another_matcher_goes_and_the_block_is_appended(
    user_first: bool,
) -> None:
    header = '[[hooks.PreToolUse]]\nmatcher = "^Mine$"\n\n'
    users = handler_table("PreToolUse", "/usr/bin/audit")
    stale = handler_table("PreToolUse", _stale(_PRE)[2])
    order = (users, stale) if user_first else (stale, users)
    result = ct.set_hook_tables(header + order[0] + "\n" + order[1], [_PRE])
    assert result == header + users + "\n" + block(*_PRE)
    assert len(ours_of(tomllib.loads(result))) == 1


def test_a_hook_that_stands_in_a_users_group_needs_no_block() -> None:
    text = (
        f"[[hooks.PreToolUse]]\nmatcher = {json.dumps(_PRE[1])}\n\n"
        + handler_table("PreToolUse", "/usr/bin/audit") + "\n" + handler_table("PreToolUse", _PRE[2])
    )
    assert ct.set_hook_tables(text, [_PRE]) == text


def test_a_second_group_of_ours_one_under_another_event_and_one_for_a_retired_module_go() -> None:
    text = (
        block(*_PRE) + "\n" + block(*_stale(_PRE)) + "\n" + block("PermissionRequest", _PRE[1], _PRE[2])
        + "\n" + block("Stop", "", hook_command("retired", _OLD)) + "\n[profiles.x]\na = 1\n"
    )
    assert ct.set_hook_tables(text, [_PRE]) == block(*_PRE) + "\n[profiles.x]\na = 1\n"


def test_a_users_inline_handler_array_and_another_event_as_a_static_array_are_left_alone() -> None:
    users = (
        'hooks.SessionStart = [{ matcher = "", hooks = [{ type = "command", command = "/usr/bin/s" }] }]\n\n'
        '[[hooks.PreToolUse]]\nmatcher = "^Mine$"\nhooks = [{ type = "command", command = "/usr/bin/i" }]\n'
    )
    result = ct.set_hook_tables(users, _INTENDED)
    assert result == users + "\n" + "\n".join(block(*hook) for hook in _INTENDED)


def test_one_of_our_events_as_a_static_array_is_refused_when_a_block_is_missing() -> None:
    text = '[hooks]\nStop = [{ matcher = "^u$", hooks = [{ type = "command", command = "/usr/bin/u" }] }]\n'
    error = refusal(ct.set_hook_tables, text, [_STOP])
    assert error.reason == "hooks_form"
    assert str(error) == "config.toml declares hooks.Stop in a form other than [[hooks.Stop]] tables"
    assert error.hand_edit == (
        "Declare hooks.Stop as [[hooks.Stop]] tables.\n\nThen add these hook tables:\n"
        + block(*_STOP).rstrip("\n")
    )


def test_one_of_our_events_as_a_static_array_needs_no_change_when_the_hook_stands_in_it() -> None:
    text = (
        "[hooks]\nStop = [{ matcher = \"\", hooks = [{ type = \"command\", command = "
        + json.dumps(_STOP[2]) + " }] }]\n"
    )
    assert ct.set_hook_tables(text, [_STOP]) == text


def test_a_stale_handler_of_ours_in_a_users_inline_handler_array_is_refused() -> None:
    text = (
        f"[[hooks.PreToolUse]]\nmatcher = {json.dumps(_PRE[1])}\n"
        f'hooks = [{{ type = "command", command = "/usr/bin/u" }}, '
        f'{{ type = "command", command = {json.dumps(_stale(_PRE)[2])} }}]\n'
    )
    error = refusal(ct.set_hook_tables, text, [_PRE])
    assert error.reason == "inline_handler"
    assert str(error) == (
        "config.toml holds an OpenPhysics handler in an inline array of hooks.PreToolUse, "
        "which OpenPhysics does not edit"
    )
    assert error.hand_edit == (
        "Remove these OpenPhysics handlers from the inline hooks arrays:\n"
        f"hooks.PreToolUse, matcher {json.dumps(_PRE[1])}: {_stale(_PRE)[2]}"
    )


@pytest.mark.parametrize("standing_first", [True, False])
def test_a_hand_made_group_of_two_of_our_hooks_keeps_the_one_that_stands(standing_first: bool) -> None:
    header = f"[[hooks.PreToolUse]]\nmatcher = {json.dumps(_PRE[1])}\n\n"
    standing = handler_table("PreToolUse", _PRE[2])
    stale = handler_table("PreToolUse", _stale(_IDENTITY)[2])
    text = header + (standing + "\n" + stale if standing_first else stale + "\n" + standing)
    result = ct.set_hook_tables(text, [_PRE, _IDENTITY])
    # The stale table goes alone: after the standing one, the blank line
    # before it stays and sets off the appended block; before it, the blank
    # line that followed it goes with it.
    assert result == header + standing + "\n" + block(*_IDENTITY)
    assert ct.set_hook_tables(result, [_PRE, _IDENTITY]) == result


def test_an_event_as_a_users_static_array_is_kept_when_blocks_are_appended_for_the_others() -> None:
    text = (
        "[hooks]\nStop = [\n"
        '  { matcher = "^u$", hooks = [{ type = "command", command = "/usr/bin/u" }] },\n'
        f'  {{ matcher = "", hooks = [{{ type = "command", command = {json.dumps(_STOP[2])} }}] }},\n'
        "]\n"
    )
    result = ct.set_hook_tables(text, _INTENDED)
    assert result == text + "\n" + "\n".join(block(*hook) for hook in _INTENDED if hook != _STOP)


def test_a_users_table_between_a_groups_header_and_its_handler_table_stays_where_it_is() -> None:
    text = (
        '[[hooks.Stop]]\nmatcher = ""\n\n[profiles.x]\na = 1\n\n'
        + handler_table("Stop", _stale(_STOP)[2])
    )
    result = ct.set_hook_tables(text, [_STOP])
    assert result == block(*_STOP) + "\n[profiles.x]\na = 1\n\n"
    assert tomllib.loads(result)["profiles"] == {"x": {"a": 1}}


# --- operation 1 ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, expected",
    [
        ('[mcp_servers.openphysics]\ncommand = "/old"\nargs = []\n\n[t]\n', "{entry}\n[t]\n"),
        ('mcp_servers.openphysics.command = "/old"\nmodel = "o"\n', 'model = "o"\n\n{entry}'),
        (
            '[mcp_servers]\nopenphysics.command = "/old"\nother = { command = "x" }\n',
            '[mcp_servers]\nother = { command = "x" }\n\n{entry}',
        ),
        (
            '[mcp_servers]\nother = { command = "x" }\nopenphysics = { command = "/old" }\n',
            '[mcp_servers]\nother = { command = "x" }\n\n{entry}',
        ),
        ('mcp_servers = { openphysics = { command = "/old" } }\nmodel = "o"\n', 'model = "o"\n\n{entry}'),
        ('[mcp_servers."openphysics"]\ncommand = "/old"\n\n[t]\n', "{entry}\n[t]\n"),
        # A person's sub-table and a person's key stay; the keys of ours are set.
        (
            '[mcp_servers.openphysics]\ncommand = "/old"\n\n[mcp_servers.openphysics.env]\nA = "1"\n\n[t]\n',
            '{entry}\n[mcp_servers.openphysics.env]\nA = "1"\n\n[t]\n',
        ),
        ('["mcp_servers"."openphysics".env]\nA = "1"\n', '["mcp_servers"."openphysics".env]\nA = "1"\n\n{entry}'),
        ('[mcp_servers.openphysics]\ncommand = "/old"\nusers_own_key = 1\n', "{entry}users_own_key = 1\n"),
        ('mcp_servers.other.command = "x"\n', 'mcp_servers.other.command = "x"\n\n{entry}'),
        (
            '[mcp_servers.openphysics_dev]\ncommand = "d"\n\n[mcp_servers."openphysics.dev"]\ncommand = "e"\n',
            '[mcp_servers.openphysics_dev]\ncommand = "d"\n\n[mcp_servers."openphysics.dev"]\ncommand = "e"\n\n{entry}',
        ),
    ],
    ids=[
        "table", "dotted-root", "dotted-under-header", "inline-under-header", "only-member",
        "quoted", "subtables", "quoted-subtable-only", "users-key", "other-server-dotted", "look-alike-names",
    ],
)
def test_set_mcp_entry_takes_every_form_of_the_entry(text: str, expected: str) -> None:
    result = ct.set_mcp_entry(text, ENTRY)
    assert result == expected.replace("{entry}", entry_table(ENTRY))
    assert ct.set_mcp_entry(result, ENTRY) == result


def test_set_mcp_entry_refuses_an_inline_mcp_servers_shared_with_other_entries() -> None:
    error = refusal(ct.set_mcp_entry, 'mcp_servers = { openphysics = { command = "/old" }, other = {} }\n', ENTRY)
    assert error.reason == "shared_value"
    assert str(error) == (
        "config.toml holds the mcp_servers.openphysics entry inside a value it shares with other entries"
    )
    assert error.hand_edit == (
        "Inside the mcp_servers value, set openphysics to:\n"
        '{ command = "/opt/op/bin/python", args = ["-m", "openphysics.mcp.server", "--project-root", '
        '"/home/u/proj"], default_tools_approval_mode = "approve" }'
    )


@pytest.mark.parametrize("text", ["mcp_servers = {}\n", 'mcp_servers = { other = { command = "x" } }\n'])
def test_set_mcp_entry_refuses_an_inline_mcp_servers_without_the_entry(text: str) -> None:
    error = refusal(ct.set_mcp_entry, text, ENTRY)
    assert error.reason == "inline_container"
    assert str(error) == (
        "config.toml declares mcp_servers as one inline value, which OpenPhysics cannot add its entry to"
    )
    assert error.hand_edit.startswith("Inside the mcp_servers value, set openphysics to:\n{ ")


# --- operation 1: an entry that holds a person's key -----------------------------------
#
# The owned keys are ENTRY's own: command, args, default_tools_approval_mode.
# Every other key of the entry is a person's.

_OWNED = tuple(ENTRY)
_HEADER = "[mcp_servers.openphysics]\n"
_ENV = '[mcp_servers.openphysics.env]\nA = "1"\n'
_TIMEOUTS = "startup_timeout_sec = 30\ntool_timeout_sec = 60\n"
_COMMAND_LINE = f"command = {json.dumps(ENTRY['command'])}\n"
_ARGS_LINE = f"args = {json.dumps(ENTRY['args'])}\n"
_CONSENT_LINE = 'default_tools_approval_mode = "approve"\n'
_LINES = entry_lines(ENTRY)
_LINES_WITHDRAWN = entry_lines(_WITHDRAWN)


def _crlf(text: str) -> str:
    return text.replace("\n", "\r\n")


def _check_merge(text: str, entry: dict[str, Any], expected: str) -> None:
    """The merge of ``text`` is ``expected``, reads back as the parse with the
    owned keys as ``entry`` has them, and a second run returns it; with one
    line ending, so does the consent withdrawn and given again."""
    result = ct.set_mcp_entry(text, entry, _OWNED)
    assert result == expected
    assert same(tomllib.loads(result), with_owned_keys(tomllib.loads(text), entry))
    assert ct.set_mcp_entry(result, entry, _OWNED) == result
    if _uniform_endings(text):
        other = _WITHDRAWN if entry == ENTRY else ENTRY
        assert ct.set_mcp_entry(ct.set_mcp_entry(result, other, _OWNED), entry, _OWNED) == result


_STALE = _HEADER + 'command = "/old"\n' + _ARGS_LINE + _CONSENT_LINE + _TIMEOUTS

_MERGES = {
    "stale-command": (_STALE, ENTRY, _HEADER + _LINES + _TIMEOUTS),
    "stale-args": (
        _HEADER + _COMMAND_LINE + 'args = ["-m"]\n' + _CONSENT_LINE + _TIMEOUTS,
        ENTRY,
        _HEADER + _LINES + _TIMEOUTS,
    ),
    "consent-added": (_HEADER + _COMMAND_LINE + _ARGS_LINE + _TIMEOUTS, ENTRY, _HEADER + _LINES + _TIMEOUTS),
    "consent-taken-out": (
        _HEADER + _COMMAND_LINE + _ARGS_LINE + _CONSENT_LINE + _TIMEOUTS,
        _WITHDRAWN,
        _HEADER + _LINES_WITHDRAWN + _TIMEOUTS,
    ),
    "persons-own-value-set": (
        _HEADER + _COMMAND_LINE + _ARGS_LINE + 'default_tools_approval_mode = "prompt"\n' + _TIMEOUTS,
        ENTRY,
        _HEADER + _LINES + _TIMEOUTS,
    ),
    "persons-own-value-taken-out": (
        _HEADER + _COMMAND_LINE + _ARGS_LINE + 'default_tools_approval_mode = "prompt"\n' + _TIMEOUTS,
        _WITHDRAWN,
        _HEADER + _LINES_WITHDRAWN + _TIMEOUTS,
    ),
    "an-owned-key-missing": (_HEADER + 'command = "/old"\n' + _TIMEOUTS, ENTRY, _HEADER + _LINES + _TIMEOUTS),
    "a-key-that-begins-as-an-owned-key": (
        _HEADER + 'command = "/old"\nargs_extra = ["x"]\nargs = []\n',
        ENTRY,
        _HEADER + _LINES + 'args_extra = ["x"]\n',
    ),
    "trailing-comments": (
        _HEADER + 'command = "/old" # ours\nstartup_timeout_sec = 30 # mine\n',
        ENTRY,
        _HEADER + _LINES + "startup_timeout_sec = 30 # mine\n",
    ),
    "a-comment-line-after-the-header": (
        _HEADER + '# the server\ncommand = "/old"\n' + _TIMEOUTS,
        ENTRY,
        _HEADER + "# the server\n" + _LINES + _TIMEOUTS,
    ),
    "a-blank-line-inside": (
        _HEADER + 'command = "/old"\n\nargs = []\n' + _TIMEOUTS,
        ENTRY,
        _HEADER + _LINES + "\n" + _TIMEOUTS,
    ),
    "a-persons-key-between-two-of-ours": (
        _HEADER + 'command = "/old"\nstartup_timeout_sec = 30\n# about args\nargs = []\n',
        ENTRY,
        _HEADER + _LINES + "startup_timeout_sec = 30\n# about args\n",
    ),
    "a-sub-table-before": (
        _ENV + "\n" + _HEADER + 'command = "/old"\n' + _TIMEOUTS,
        ENTRY,
        _ENV + "\n" + _HEADER + _LINES + _TIMEOUTS,
    ),
    "a-sub-table-after": (
        _HEADER + 'command = "/old"\n\n' + _ENV,
        ENTRY,
        _HEADER + _LINES + "\n" + _ENV,
    ),
    "the-header-last": (_ENV + "\n" + _HEADER, ENTRY, _ENV + "\n" + _HEADER + "\n" + _LINES),
    "the-header-last-without-a-final-newline": (
        _ENV + "\n" + _HEADER.rstrip("\n"),
        ENTRY,
        _ENV + "\n" + _HEADER + "\n" + _LINES,
    ),
    "the-header-last-crlf": (
        _crlf(_ENV + "\n" + _HEADER),
        ENTRY,
        _crlf(_ENV + "\n" + _HEADER + "\n" + _LINES),
    ),
    "the-header-then-a-comment-line": (
        _ENV + "\n" + _HEADER + "# a note\n",
        ENTRY,
        _ENV + "\n" + _HEADER + _LINES + "# a note\n",
    ),
    "a-quoted-header": (
        '[ mcp_servers . "openphysics" ]\ncommand = "/old"\n' + _TIMEOUTS,
        ENTRY,
        '[ mcp_servers . "openphysics" ]\n' + _LINES + _TIMEOUTS,
    ),
    "no-final-newline-after-ours": (
        _HEADER + 'startup_timeout_sec = 30\ncommand = "/old"',
        ENTRY,
        _HEADER + "startup_timeout_sec = 30\n" + _LINES,
    ),
    "no-final-newline-after-the-persons": (
        _HEADER + 'command = "/old"\nstartup_timeout_sec = 30',
        ENTRY,
        _HEADER + _LINES + "startup_timeout_sec = 30",
    ),
    "crlf": (_crlf(_STALE), ENTRY, _crlf(_HEADER + _LINES + _TIMEOUTS)),
    "mixed-endings": (
        _crlf(_HEADER) + 'command = "/old"\n' + "startup_timeout_sec = 30\r\n",
        ENTRY,
        _crlf(_HEADER + _LINES) + "startup_timeout_sec = 30\r\n",
    ),
    # An owned key in another form goes, and the keys stand as plain pairs.
    "an-owned-key-as-a-dotted-key": (
        _HEADER + "command.x = 1\nstartup_timeout_sec = 30\n",
        ENTRY,
        _HEADER + _LINES + "startup_timeout_sec = 30\n",
    ),
    "an-owned-key-as-a-sub-table": (
        _HEADER + "startup_timeout_sec = 30\n\n[mcp_servers.openphysics.args]\nx = 1\n",
        ENTRY,
        _HEADER + _LINES + "startup_timeout_sec = 30\n\n",
    ),
    "an-owned-key-as-an-array-of-tables": (
        _HEADER + "startup_timeout_sec = 30\n\n[[mcp_servers.openphysics.args]]\nx = 1\n",
        ENTRY,
        _HEADER + _LINES + "startup_timeout_sec = 30\n\n",
    ),
    # A person's table after an owned sub-table is not the sub-table's.
    "a-persons-sub-table-after-an-owned-one": (
        _HEADER + _TIMEOUTS + "\n[mcp_servers.openphysics.args]\nx = 1\n\n" + _ENV,
        ENTRY,
        _HEADER + _LINES + _TIMEOUTS + "\n\n" + _ENV,
    ),
    # The place of the lines is a pair of an owned key alone, under the header:
    # not a dotted owned key, and not a pair of an owned sub-table.
    "a-dotted-owned-key-after-a-persons-key": (
        _HEADER + "startup_timeout_sec = 30\ncommand.x = 1\n",
        ENTRY,
        _HEADER + _LINES + "startup_timeout_sec = 30\n",
    ),
    "a-dotted-owned-key-before-a-plain-one": (
        _HEADER + "startup_timeout_sec = 30\ncommand.x = 1\nenabled = false\nargs = []\n",
        ENTRY,
        _HEADER + "startup_timeout_sec = 30\nenabled = false\n" + _LINES,
    ),
    "a-pair-named-like-an-owned-key-in-an-owned-sub-table": (
        _HEADER + _TIMEOUTS + '[mcp_servers.openphysics.args]\ncommand = "x"\n',
        ENTRY,
        _HEADER + _LINES + _TIMEOUTS,
    ),
    "a-pair-named-like-an-owned-key-in-an-owned-sub-table-after-a-persons": (
        _HEADER + "startup_timeout_sec = 30\n" + _ENV + '[mcp_servers.openphysics.args]\ncommand = "x"\n',
        ENTRY,
        _HEADER + _LINES + "startup_timeout_sec = 30\n" + _ENV,
    ),
}


@pytest.mark.parametrize("case", sorted(_MERGES))
def test_an_entry_that_holds_a_persons_key_is_merged(case: str) -> None:
    text, entry, expected = _MERGES[case]
    _check_merge(text, entry, expected)


@pytest.mark.parametrize(
    "text, expected",
    [
        (_ENV, _ENV + "\n" + entry_table(ENTRY)),
        # Owned keys outside the entry's tables go, by dotted keys at the root
        # and under [mcp_servers].
        ('mcp_servers.openphysics.command = "/old"\n\n' + _ENV, "\n" + _ENV + "\n" + entry_table(ENTRY)),
        (
            '[mcp_servers]\nopenphysics.command = "/old"\n\n' + _ENV,
            "[mcp_servers]\n\n" + _ENV + "\n" + entry_table(ENTRY),
        ),
    ],
    ids=["sub-table-only", "beside-dotted-keys-at-the-root", "beside-dotted-keys-under-mcp-servers"],
)
def test_an_entry_of_sub_tables_only_gets_the_table_appended(text: str, expected: str) -> None:
    _check_merge(text, ENTRY, expected)


def _inline(entry: dict[str, Any], *extra: str) -> str:
    return "{ " + ", ".join([*entry_lines(entry).rstrip("\n").split("\n"), *extra]) + " }"


_STANDING = {
    "table": _HEADER + _COMMAND_LINE.replace("\n", " # ours\n") + "startup_timeout_sec = 30\n" + _ARGS_LINE + _CONSENT_LINE,
    "table-without-a-final-newline": _HEADER + _COMMAND_LINE + "startup_timeout_sec = 30\n" + _ARGS_LINE + _CONSENT_LINE.rstrip("\n"),
    "table-crlf": _crlf(_HEADER + _COMMAND_LINE + "startup_timeout_sec = 30 # mine\n" + _ARGS_LINE + _CONSENT_LINE),
    "dotted-at-the-root": "".join(
        f"mcp_servers.openphysics.{line}\n"
        for line in [*_LINES.rstrip("\n").split("\n"), "startup_timeout_sec = 30"]
    ),
    "dotted-under-mcp-servers": "[mcp_servers]\n" + "".join(
        f"openphysics.{line}\n" for line in [*_LINES.rstrip("\n").split("\n"), "startup_timeout_sec = 30"]
    ),
    "inline-under-mcp-servers": f"[mcp_servers]\nopenphysics = {_inline(ENTRY, 'startup_timeout_sec = 30')}\n",
    "inline-mcp-servers": f"mcp_servers = {{ openphysics = {_inline(ENTRY, 'startup_timeout_sec = 30')} }}\n",
}


@pytest.mark.parametrize("form", sorted(_STANDING))
def test_an_entry_whose_owned_keys_stand_beside_a_persons_key_needs_nothing(
    monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    text = _STANDING[form]
    assert ct.set_mcp_entry(text, ENTRY, _OWNED) == text
    # An edit made all the same would change the text, or refuse it.
    monkeypatch.setattr(ct._McpEntry, "nothing_to_do", lambda self, parsed: False)
    if form.startswith("table"):
        assert ct.set_mcp_entry(text, ENTRY, _OWNED) != text
    else:
        assert refusal(ct.set_mcp_entry, text, ENTRY, _OWNED).reason == "shape"


def test_an_entry_without_the_consent_key_needs_nothing_once_it_is_withdrawn() -> None:
    text = _HEADER + _COMMAND_LINE + "startup_timeout_sec = 30\n" + _ARGS_LINE
    assert ct.set_mcp_entry(text, _WITHDRAWN, _OWNED) == text
    assert ct.set_mcp_entry(text, ENTRY, _OWNED) == _HEADER + _LINES + "startup_timeout_sec = 30\n"


#: The forms in which a key of the entry stands outside its tables, built
#: from the entry's ``key = value`` pairs.
_OUTSIDE_FORMS = {
    "dotted-under-mcp-servers": lambda pairs: "[mcp_servers]\n" + "".join(f"openphysics.{pair}\n" for pair in pairs),
    "dotted-at-the-root": lambda pairs: "".join(f"mcp_servers.openphysics.{pair}\n" for pair in pairs),
    "inline-under-mcp-servers": lambda pairs: "[mcp_servers]\nopenphysics = { " + ", ".join(pairs) + " }\n",
    "inline-mcp-servers-of-the-entry-alone": lambda pairs: "mcp_servers = { openphysics = { "
    + ", ".join(pairs)
    + " } }\n",
}


def _made_by_hand(hand_edit: str, persons: list[str]) -> list[str]:
    """The pairs of an entry after the hand edit: the keys it sets, the
    person's, and none it removes."""
    heading, *lines = hand_edit.split("\n")
    assert heading == "Set these keys of the mcp_servers.openphysics entry:"
    removed = [line.removeprefix("Also remove its ").removesuffix(" key.") for line in lines if line.startswith("Also remove its ")]
    kept = [pair for pair in persons if pair.split(" = ", 1)[0] not in removed]
    return [line for line in lines if not line.startswith("Also remove its ")] + kept


@pytest.mark.parametrize("form", sorted(_OUTSIDE_FORMS))
def test_a_persons_key_outside_the_entrys_tables_is_refused_with_the_keys_to_set(
    tmp_path: Path, form: str
) -> None:
    build = _OUTSIDE_FORMS[form]
    persons = ["startup_timeout_sec = 30"]
    text = build(['command = "/old"', "args = []", 'default_tools_approval_mode = "approve"', *persons])
    error = refusal(ct.set_mcp_entry, text, _WITHDRAWN, _OWNED)
    assert error.reason == "shape"
    assert str(error) == "config.toml holds mcp_servers.openphysics in a form OpenPhysics does not edit"
    assert error.hand_edit == keys_hand_edit(_WITHDRAWN, ("default_tools_approval_mode",))
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    operation = ct.bind(ct.set_mcp_entry, _WITHDRAWN, _OWNED)
    assert ct.can_apply(path, operation).hand_edit == error.hand_edit
    assert refusal(ct.apply, path, operation).reason == "shape"
    assert path.read_text(encoding="utf-8") == text
    # Made by hand, its "Also remove" line included, the edit leaves nothing to do.
    edited = build(_made_by_hand(error.hand_edit, persons))
    assert ct.set_mcp_entry(edited, _WITHDRAWN, _OWNED) == edited
    assert tomllib.loads(edited)["mcp_servers"]["openphysics"]["startup_timeout_sec"] == 30


@pytest.mark.parametrize(
    "form, expected",
    [
        ("dotted-under-mcp-servers", "[mcp_servers]\n\n{entry}"),
        ("dotted-at-the-root", "{entry}"),
        ("inline-under-mcp-servers", "[mcp_servers]\n\n{entry}"),
        ("inline-mcp-servers-of-the-entry-alone", "{entry}"),
    ],
)
def test_the_same_forms_with_owned_keys_only_are_replaced_whole(form: str, expected: str) -> None:
    text = _OUTSIDE_FORMS[form](['command = "/old"', "args = []"])
    assert ct.set_mcp_entry(text, ENTRY, _OWNED) == expected.replace("{entry}", entry_table(ENTRY))


@pytest.mark.parametrize(
    "persons",
    [["startup_timeout_sec = 30"], ['url = "http://x"', "startup_timeout_sec = 30"], ['url = ""']],
    ids=["a-persons-key", "url-beside-a-persons-key", "an-empty-url"],
)
def test_a_shared_inline_mcp_servers_carries_the_keys_to_set_where_the_entry_holds_a_persons_key(
    persons: list[str],
) -> None:
    other = 'other = { command = "x" }'
    text = f'mcp_servers = {{ openphysics = {{ command = "/old", {", ".join(persons)} }}, {other} }}\n'
    error = refusal(ct.set_mcp_entry, text, ENTRY, _OWNED)
    assert error.reason == "shared_value"
    assert error.hand_edit == keys_hand_edit(ENTRY)
    pairs = _made_by_hand(error.hand_edit, persons)
    edited = f"mcp_servers = {{ openphysics = {{ {', '.join(pairs)} }}, {other} }}\n"
    assert ct.set_mcp_entry(edited, ENTRY, _OWNED) == edited


@pytest.mark.parametrize("entry", ['{ command = "/old" }'], ids=["owned-keys-only"])
def test_a_shared_inline_mcp_servers_keeps_its_inline_hand_edit_otherwise(entry: str) -> None:
    text = f'mcp_servers = {{ openphysics = {entry}, other = {{ command = "x" }} }}\n'
    error = refusal(ct.set_mcp_entry, text, ENTRY, _OWNED)
    assert error.reason == "shared_value"
    assert error.hand_edit == "Inside the mcp_servers value, set openphysics to:\n" + _inline(ENTRY)


_WITH_A_PERSONS_KEY = _HEADER + 'command = "/old"\n' + _ARGS_LINE + _CONSENT_LINE + _TIMEOUTS
_KEYS_TO_SET = keys_hand_edit(_WITHDRAWN, ("default_tools_approval_mode",))
_SET_WITHDRAWN = ct.bind(ct.set_mcp_entry, _WITHDRAWN, _OWNED)


def test_the_work_budgets_refusal_over_a_persons_key_carries_the_keys_to_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_budget(monkeypatch, factor=0, constant=0)
    error = refusal(ct.set_mcp_entry, _WITH_A_PERSONS_KEY, _WITHDRAWN, _OWNED)
    assert (error.reason, error.hand_edit) == ("too_long", _KEYS_TO_SET)


def test_the_file_layers_refusals_over_a_persons_key_carry_the_keys_to_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    path.write_text(_WITH_A_PERSONS_KEY, encoding="utf-8")

    def refuse(source, target):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patched:
        patched.setattr(ct.os, "replace", refuse)
        error = refusal(ct.apply, path, _SET_WITHDRAWN)
    assert (error.reason, error.hand_edit) == ("not_replaced", _KEYS_TO_SET)
    current = ct._current_bytes

    def changing(target: Path) -> bytes | None:
        target.write_text("# n\n" + target.read_text(encoding="utf-8"), encoding="utf-8")
        return current(target)

    with monkeypatch.context() as patched:
        patched.setattr(ct, "_current_bytes", changing)
        error = refusal(ct.apply, path, _SET_WITHDRAWN)
    assert (error.reason, error.hand_edit) == ("changed", _KEYS_TO_SET)


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="access checks do not bind the superuser"
)
@pytest.mark.parametrize("locked", ["file", "directory"])
def test_the_access_refusals_over_a_persons_key_carry_the_keys_to_set(tmp_path: Path, locked: str) -> None:
    directory = tmp_path / "codex"
    directory.mkdir()
    path = directory / "config.toml"
    path.write_text(_WITH_A_PERSONS_KEY, encoding="utf-8")
    held = path if locked == "file" else directory
    held.chmod(0o444 if locked == "file" else 0o555)
    try:
        answer = ct.can_apply(path, _SET_WITHDRAWN)
        error = refusal(ct.apply, path, _SET_WITHDRAWN)
    finally:
        held.chmod(0o644 if locked == "file" else 0o755)
    reason = "not_writable" if locked == "file" else "directory_not_writable"
    assert (answer.reason, answer.hand_edit) == (reason, _KEYS_TO_SET)
    assert (error.reason, error.hand_edit) == (reason, _KEYS_TO_SET)
    assert path.read_text(encoding="utf-8") == _WITH_A_PERSONS_KEY


_URLS = ['url = "http://x/mcp"', 'url = ""', "url = 5", "url = { a = 1 }", "url.x = 1"]
_URL_IDS = ["string", "empty", "number", "table", "dotted"]


@pytest.mark.parametrize("persons", ["", _TIMEOUTS], ids=["url-alone", "beside-a-persons-keys"])
@pytest.mark.parametrize("url", _URLS, ids=_URL_IDS)
def test_an_entry_that_holds_url_beside_every_key_meant_needs_nothing(url: str, persons: str) -> None:
    """A url is a key of the person's like any other. The layout is one an
    edit made all the same would change: a trailing comment on a line of
    ours, and the url between two of ours."""
    text = _HEADER + _COMMAND_LINE.replace("\n", " # ours\n") + url + "\n" + _ARGS_LINE + _CONSENT_LINE + persons
    assert ct.set_mcp_entry(text, ENTRY, _OWNED) == text


@pytest.mark.parametrize("persons", ["", _TIMEOUTS], ids=["url-alone", "beside-a-persons-keys"])
@pytest.mark.parametrize("url", _URLS, ids=_URL_IDS)
def test_an_entry_that_holds_url_is_merged_and_its_url_stays(url: str, persons: str) -> None:
    # A stale command: the keys go in at its place, the url where it stood.
    _check_merge(
        _HEADER + 'command = "/old"\n' + url + "\n" + persons,
        ENTRY,
        _HEADER + _LINES + url + "\n" + persons,
    )
    # A key missing: the keys meant set, the url where it stood.
    _check_merge(
        _HEADER + url + "\n" + _COMMAND_LINE + _ARGS_LINE + persons,
        ENTRY,
        _HEADER + url + "\n" + _LINES + persons,
    )
    # A table that holds url alone gains the keys meant after its header.
    _check_merge(_HEADER + url + "\n" + persons + "\n[t]\n", ENTRY, _HEADER + _LINES + url + "\n" + persons + "\n[t]\n")


@pytest.mark.parametrize(
    "text, expected",
    [
        (
            '[mcp_servers."openphysics"] # note\ncommand = "/old"\nargs = []\n'
            'default_tools_approval_mode = "approve"\n',
            "{entry}",
        ),
        (
            _HEADER + 'command = "/old"\n\nargs = []\ndefault_tools_approval_mode = "approve"\n\n[t]\n',
            "{entry}\n[t]\n",
        ),
    ],
    ids=["a-quoted-header-with-a-comment", "a-blank-line-between-two-of-ours"],
)
def test_an_entry_of_owned_keys_alone_with_the_consent_withdrawn_is_replaced_whole(
    text: str, expected: str
) -> None:
    """An owned key that is not meant is no key of a person's: the entry is
    replaced whole, the header's spelling, its comment and the blank line
    inside the span with it."""
    assert ct.set_mcp_entry(text, _WITHDRAWN, _OWNED) == expected.replace("{entry}", entry_table(_WITHDRAWN))


def test_a_hand_edit_removes_only_an_owned_key_the_entry_holds() -> None:
    text = (
        'mcp_servers.openphysics.command = "/old"\nmcp_servers.openphysics.args = []\n'
        "mcp_servers.openphysics.startup_timeout_sec = 30\n"
    )
    error = refusal(ct.set_mcp_entry, text, _WITHDRAWN, _OWNED)
    assert (error.reason, error.hand_edit) == ("shape", keys_hand_edit(_WITHDRAWN))
    assert "Also remove" not in error.hand_edit


@pytest.mark.parametrize(
    "text, expected",
    [
        ('mcp_servers.openphysics = "x"\nmodel = "o"\n', 'model = "o"\n\n{entry}'),
        ("[mcp_servers]\nopenphysics = 5\n", "[mcp_servers]\n\n{entry}"),
    ],
)
def test_an_entry_that_is_not_a_table_is_replaced_whole(text: str, expected: str) -> None:
    assert ct.set_mcp_entry(text, ENTRY, _OWNED) == expected.replace("{entry}", entry_table(ENTRY))


def test_set_mcp_entry_binds_the_entry_and_the_owned_keys() -> None:
    owned = ["command", "args", "default_tools_approval_mode", "enabled"]
    operation = ct.bind(ct.set_mcp_entry, _WITHDRAWN, iter(owned))
    values, bound = operation.values
    assert dict(values) == {**_WITHDRAWN, "args": tuple(_WITHDRAWN["args"])}
    assert bound == tuple(owned)
    assert ct.BoundOperation(ct.set_mcp_entry, operation.values).values == operation.values
    assert ct.bind(ct.set_mcp_entry, ENTRY).values[1] == _OWNED
    # Every owned key is the caller's, a person's own one included.
    text = _HEADER + 'command = "/old"\nenabled = false\nstartup_timeout_sec = 30\n'
    assert operation(text) == _HEADER + _LINES_WITHDRAWN + "startup_timeout_sec = 30\n"


# --- operations 2 and 3 --------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, expected",
    [
        ('model = "o"\n\n[mcp_servers]\nopenphysics = { command = "x" }\n\n[t]\n', 'model = "o"\n\n[t]\n'),
        ('[mcp_servers]\n# servers\nopenphysics = { command = "x" }\n', "[mcp_servers]\n# servers\n"),
        (
            '[mcp_servers]\nopenphysics = { command = "x" }\n\n[mcp_servers.other]\ncommand = "x"\n',
            '[mcp_servers.other]\ncommand = "x"\n',
        ),
        ('model = "o"\n\n[mcp_servers.openphysics]\ncommand = "x"\n', 'model = "o"\n\n'),
        ('note = """\n[mcp_servers.openphysics]\ncommand = "x"\n"""\n', 'note = """\n[mcp_servers.openphysics]\ncommand = "x"\n"""\n'),
        ('[t]\na = 1\n', '[t]\na = 1\n'),
    ],
    ids=["header-left-empty", "header-with-comment", "header-before-another-table", "from-the-end", "look-alike", "nothing"],
)
def test_remove_mcp_entry(text: str, expected: str) -> None:
    assert ct.remove_mcp_entry(text) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        (
            'matrix = [\n  [1, 2],\n]\nproject_root_markers = [".git"]\n\n[t]\n',
            'matrix = [\n  [1, 2],\n]\n{line}\n[t]\n',
        ),
        ('project_root_markers = [\n  ".git", # vcs\n]\nmodel = "o"\n', '{line}model = "o"\n'),
        ('note = """\nproject_root_markers = ["x"]\n"""\n', '{line}note = """\nproject_root_markers = ["x"]\n"""\n'),
        ('[t]\nproject_root_markers = ["nested"]\n', '{line}[t]\nproject_root_markers = ["nested"]\n'),
        ("", "{line}"),
    ],
    ids=["nested-array-above", "multi-line-value", "look-alike-in-string", "nested-key", "empty"],
)
def test_set_project_root_markers(text: str, expected: str) -> None:
    assert ct.set_project_root_markers(text, MARKERS) == expected.replace("{line}", markers_line(MARKERS))


@pytest.mark.parametrize(
    "text",
    ['project_root_markers = [".git", ".openphysics"]\n', 'project_root_markers = [\n  ".git",  # vcs\n  ".openphysics",\n]\n'],
)
def test_markers_that_already_stand_need_no_change(text: str) -> None:
    assert ct.set_project_root_markers(text, MARKERS) == text


# --- the string writer ----------------------------------------------------------------------


def test_every_string_without_a_character_above_u_ffff_is_written_as_json_dumps_writes_it() -> None:
    # json.dumps escapes each character on its own, so one string per range
    # holds every case; each is read back.
    for low, high in ((0, 0xD800), (0xE000, 0x10000)):
        value = "".join(chr(code) for code in range(low, high))
        written = ct.toml_string(value)
        assert written == json.dumps(value)
        assert tomllib.loads(f"k = {written}")["k"] == value
    rnd = random.Random(0)
    alphabet = ['\\', '"', "u", "U", "d", "8", "3", "f", "0", "\x7f", "\x00", "é", "\u2028", "\n", "'"]
    for _ in range(2000):
        value = "".join(rnd.choice(alphabet) for _ in range(rnd.randint(0, 12)))
        assert ct.toml_string(value) == json.dumps(value)


def test_characters_above_u_ffff_are_written_as_one_long_escape() -> None:
    rnd = random.Random(1)
    alphabet = ["\\", '"', "u", "d83d", "\\ud83d", "\U0001F4D0", "\U0010FFFF", "\U00010000", "a", "é"]
    for _ in range(2000):
        value = "".join(rnd.choice(alphabet) for _ in range(rnd.randint(0, 8)))
        written = ct.toml_string(value)
        assert tomllib.loads(f"k = {written}")["k"] == value
    assert ct.toml_string("\U0001F4D0") == '"\\U0001F4D0"'


def test_paths_above_u_ffff_go_through_operations_1_and_4() -> None:
    entry = {**ENTRY, "args": ["-m", "openphysics.mcp.server", "--project-root", "/home/u/proj\U0001F4D0"]}
    result = ct.set_mcp_entry('model = "o"\n', entry)
    assert tomllib.loads(result)["mcp_servers"]["openphysics"] == entry
    hooks = intended_hooks("/opt/\U0001F40D/python")
    hooked = ct.set_hook_tables(result, hooks)
    assert sorted(o[4] for o in ours_of(tomllib.loads(hooked))) == sorted(h[2] for h in hooks)


def test_a_lone_surrogate_is_refused() -> None:
    error = refusal(ct.set_mcp_entry, "", {**ENTRY, "command": "/opt/\udcff/python"})
    assert (error.reason, error.hand_edit) == ("readback", None)
    assert str(error) == "the edited text of config.toml does not read back as the configuration meant"


# --- the guards --------------------------------------------------------------------------------


def test_a_nan_in_a_users_table_passes_every_operation() -> None:
    text = '[user]\nx = nan\n\n[mcp_servers.openphysics]\ncommand = "/old"\n'
    for result in (
        ct.set_mcp_entry(text, ENTRY),
        ct.remove_mcp_entry(text),
        ct.set_project_root_markers(text, MARKERS),
        ct.set_hook_tables(text, _INTENDED),
    ):
        assert math.isnan(tomllib.loads(result)["user"]["x"])
        assert result.startswith("[user]\nx = nan\n") or result.startswith(markers_line(MARKERS))


@pytest.mark.parametrize("written", ["1", "1.0"])
def test_one_one_point_zero_and_true_are_told_apart(written: str) -> None:
    entry = {"command": "/x", "flag": True}
    text = f'[mcp_servers.openphysics]\ncommand = "/x"\nflag = {written}\n'
    assert ct.set_mcp_entry(text, entry) == '[mcp_servers.openphysics]\ncommand = "/x"\nflag = true\n'


def test_the_values_guard_refuses_a_rendering_that_reads_back_as_another_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ct, "render_entry", lambda entry: '[mcp_servers.openphysics]\ncommand = "/x"\nflag = 1\n')
    error = refusal(ct.set_mcp_entry, "", {"command": "/x", "flag": True})
    assert error.reason == "readback"


def _patched_plan(monkeypatch: pytest.MonkeyPatch, pick) -> None:
    original = ct._McpEntry.plan

    def plan(self, context):
        planned = original(self, context)
        planned.plan.deleted.add(pick(context.statements))
        return planned

    monkeypatch.setattr(ct._McpEntry, "plan", plan)


def test_a_plan_made_to_delete_a_comment_line_is_refused_by_the_comment_line_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patched_plan(monkeypatch, lambda statements: next(i for i, s in enumerate(statements) if s.kind == "comment"))
    text = '# the user\'s comment\nmodel = "o"\n'
    assert refusal(ct.set_mcp_entry, text, ENTRY).reason == "readback"


def test_a_plan_whose_spans_reach_a_users_pair_is_refused_by_the_values_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patched_plan(monkeypatch, lambda statements: next(i for i, s in enumerate(statements) if s.kind == "pair"))
    # With the statement guard out of the way, the values guard alone refuses.
    monkeypatch.setattr(ct, "_guard_statements", lambda *args, **kwargs: None)
    text = 'model = "o"\n'
    assert refusal(ct.set_mcp_entry, text, ENTRY).reason == "readback"


# --- the file layer ---------------------------------------------------------------------------

_SET_ENTRY = ct.bind(ct.set_mcp_entry, ENTRY)
_needs_permissions = pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="access checks do not bind the superuser"
)


@pytest.fixture
def umask_027():
    previous = os.umask(0o027)
    try:
        yield
    finally:
        os.umask(previous)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_a_missing_file_and_its_missing_parents_are_created_under_the_umask(tmp_path: Path, umask_027) -> None:
    path = tmp_path / "home" / "codex" / "config.toml"
    assert ct.can_apply(path, _SET_ENTRY) is None
    assert ct.apply(path, _SET_ENTRY) == (True, entry_table(ENTRY))
    assert path.read_bytes() == entry_table(ENTRY).encode()
    assert _mode(path) == 0o640
    assert _mode(tmp_path / "home") == 0o750 and _mode(tmp_path / "home" / "codex") == 0o750
    assert sorted(p.name for p in path.parent.iterdir()) == ["config.toml"]


def test_an_existing_file_keeps_its_mode(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('model = "o"\n', encoding="utf-8")
    path.chmod(0o604)
    assert ct.apply(path, _SET_ENTRY)[0] is True
    assert _mode(path) == 0o604


def test_the_write_lands_on_the_file_a_symlink_names(tmp_path: Path) -> None:
    real = tmp_path / "real" / "config.toml"
    real.parent.mkdir()
    real.write_text('model = "o"\n', encoding="utf-8")
    link = tmp_path / "config.toml"
    link.symlink_to(real)
    wrote, text = ct.apply(link, _SET_ENTRY)
    assert wrote and link.is_symlink()
    assert real.read_text(encoding="utf-8") == text == 'model = "o"\n\n' + entry_table(ENTRY)


def test_a_plan_that_changes_nothing_writes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    assert ct.apply(path, ct.bind(ct.remove_mcp_entry)) == (False, "")
    assert not path.exists()


def test_a_file_changed_underneath_once_is_planned_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[t]\na = 1\n", encoding="utf-8")
    current = ct._current_bytes
    calls: list[int] = []

    def changing(target: Path) -> bytes | None:
        if not calls:
            target.write_text('model = "o"\n' + target.read_text(encoding="utf-8"), encoding="utf-8")
        calls.append(1)
        return current(target)

    monkeypatch.setattr(ct, "_current_bytes", changing)
    wrote, text = ct.apply(path, _SET_ENTRY)
    assert wrote and len(calls) == 2
    assert path.read_text(encoding="utf-8") == text == 'model = "o"\n[t]\na = 1\n\n' + entry_table(ENTRY)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["config.toml"]


def test_a_file_changed_underneath_twice_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[t]\na = 1\n", encoding="utf-8")
    current = ct._current_bytes
    count = iter(range(100))

    def changing(target: Path) -> bytes | None:
        target.write_text(f"n{next(count)} = 1\n" + target.read_text(encoding="utf-8"), encoding="utf-8")
        return current(target)

    monkeypatch.setattr(ct, "_current_bytes", changing)
    error = refusal(ct.apply, path, _SET_ENTRY)
    assert error.reason == "changed"
    assert str(error) == f"{os.path.realpath(path)} changed while it was being edited"
    assert error.hand_edit.startswith("Replace the mcp_servers.openphysics entry with:")
    assert path.read_text(encoding="utf-8") == "n1 = 1\nn0 = 1\n[t]\na = 1\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["config.toml"]


@_needs_permissions
def test_a_file_without_write_access_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('model = "o"\n', encoding="utf-8")
    path.chmod(0o444)
    try:
        error = ct.can_apply(path, _SET_ENTRY)
        assert error is not None and error.reason == "not_writable"
        assert str(error) == f"{os.path.realpath(path)} is not writable"
        assert refusal(ct.apply, path, _SET_ENTRY).reason == "not_writable"
        assert path.read_text(encoding="utf-8") == 'model = "o"\n'
    finally:
        path.chmod(0o644)


@_needs_permissions
@pytest.mark.parametrize("exists", [True, False])
def test_a_directory_without_write_access_is_refused(tmp_path: Path, exists: bool) -> None:
    directory = tmp_path / "codex"
    directory.mkdir()
    path = directory / "config.toml"
    if exists:
        path.write_text('model = "o"\n', encoding="utf-8")
    directory.chmod(0o555)
    try:
        error = ct.can_apply(path, _SET_ENTRY)
        assert error is not None and error.reason == "directory_not_writable"
        assert str(error) == f"{os.path.realpath(directory)} is not writable"
        assert refusal(ct.apply, path, _SET_ENTRY).reason == "directory_not_writable"
    finally:
        directory.chmod(0o755)
    assert sorted(p.name for p in directory.iterdir()) == (["config.toml"] if exists else [])


def test_an_ancestor_that_is_a_file_is_refused(tmp_path: Path) -> None:
    blocker = tmp_path / "codex"
    blocker.write_text("not a directory", encoding="utf-8")
    path = blocker / "sub" / "config.toml"
    error = ct.can_apply(path, _SET_ENTRY)
    assert error is not None and error.reason == "directory_not_writable"
    assert str(error) == f"{blocker} is not writable"
    assert refusal(ct.apply, path, _SET_ENTRY).reason == "directory_not_writable"
    assert blocker.read_text(encoding="utf-8") == "not a directory"


def test_a_read_only_file_that_is_up_to_date_is_not_refused(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(entry_table(ENTRY), encoding="utf-8")
    path.chmod(0o444)
    try:
        assert ct.can_apply(path, _SET_ENTRY) is None
        assert ct.apply(path, _SET_ENTRY) == (False, entry_table(ENTRY))
    finally:
        path.chmod(0o644)


def test_a_failed_replace_is_refused_and_leaves_no_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    path.write_text('model = "o"\n', encoding="utf-8")

    def refuse(source, target):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(ct.os, "replace", refuse)
    error = refusal(ct.apply, path, _SET_ENTRY)
    assert error.reason == "not_replaced"
    assert str(error) == f"{os.path.realpath(path)} could not be replaced: [Errno 28] No space left on device"
    assert error.hand_edit.startswith("Replace the mcp_servers.openphysics entry with:")
    assert path.read_text(encoding="utf-8") == 'model = "o"\n'
    assert sorted(p.name for p in tmp_path.iterdir()) == ["config.toml"]


def _scenarios(tmp_path: Path) -> list[tuple[Path, ct.BoundOperation]]:
    def make(name: str, content: bytes | None, mode: int | None = None) -> Path:
        path = tmp_path / name / "config.toml"
        path.parent.mkdir()
        if content is not None:
            path.write_bytes(content)
            if mode is not None:
                path.chmod(mode)
        return path

    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    can_restrict = not (hasattr(os, "geteuid") and os.geteuid() == 0)
    scenarios = [
        (make("missing", None), _SET_ENTRY),
        (make("plain", b'model = "o"\n'), _SET_ENTRY),
        (make("current", entry_table(ENTRY).encode(), 0o444), _SET_ENTRY),
        (make("bom", b"\xef\xbb\xbfa = 1\n"), _SET_ENTRY),
        (make("latin", b"a = '\xe9'\n"), _SET_ENTRY),
        (make("shared", b"mcp_servers = { openphysics = {}, x = {} }\n"), ct.bind(ct.remove_mcp_entry)),
        (make("hooks", b"hooks = {}\n"), ct.bind(ct.set_hook_tables, _INTENDED)),
        (make("markers", b"a = 1\n"), ct.bind(ct.set_project_root_markers, MARKERS)),
        (blocker / "config.toml", _SET_ENTRY),
    ]
    if can_restrict:
        scenarios.append((make("readonly", b'model = "o"\n', 0o444), _SET_ENTRY))
    return scenarios


def test_can_apply_answers_none_exactly_where_the_write_then_succeeds(tmp_path: Path) -> None:
    outcomes = []
    for path, operation in _scenarios(tmp_path):
        answer = ct.can_apply(path, operation)
        try:
            ct.apply(path, operation)
            succeeded = True
        except CodexTomlRefused as error:
            succeeded = False
            assert answer is not None and answer.reason == error.reason
        assert (answer is None) == succeeded, path
        outcomes.append(succeeded)
    assert True in outcomes and False in outcomes
    for path in tmp_path.rglob("*"):
        if path.is_file():
            path.chmod(0o644)


def test_nothing_but_a_refusal_leaves_apply_and_can_apply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "config.toml"
    path.write_text('model = "o"\n', encoding="utf-8")
    assert refusal(ct.apply, path, lambda text: text).reason == "readback"
    assert ct.can_apply(path, lambda text: text).reason == "readback"

    def broken(*args, **kwargs):
        raise KeyError("a defect")

    monkeypatch.setattr(ct, "_split", broken)
    assert refusal(ct.apply, path, _SET_ENTRY).reason == "readback"
    assert ct.can_apply(path, _SET_ENTRY).reason == "readback"
    assert refusal(ct.set_mcp_entry, "", ENTRY).reason == "readback"
    assert path.read_text(encoding="utf-8") == 'model = "o"\n'


def test_bind_takes_the_four_operations_only() -> None:
    with pytest.raises(TypeError):
        ct.bind(len)
    assert ct.bind(ct.set_project_root_markers, MARKERS)("") == markers_line(MARKERS)


# --- hand edits --------------------------------------------------------------------------------


def test_the_shared_value_hand_edit_of_operation_1_resolves_the_refusal() -> None:
    text = 'mcp_servers = { openphysics = { command = "/old" }, other = { command = "x" } }\n'
    error = refusal(ct.set_mcp_entry, text, ENTRY)
    heading, inline = error.hand_edit.split("\n", 1)
    assert heading == "Inside the mcp_servers value, set openphysics to:"
    assert tomllib.loads(f"x = {inline}")["x"] == ENTRY
    edited = f'mcp_servers = {{ openphysics = {inline}, other = {{ command = "x" }} }}\n'
    assert ct.set_mcp_entry(edited, ENTRY) == edited


def test_the_shared_value_hand_edit_of_operation_2_resolves_the_refusal() -> None:
    text = 'mcp_servers = { openphysics = { command = "/old" }, other = { command = "x" } }\n'
    error = refusal(ct.remove_mcp_entry, text)
    assert error.reason == "shared_value"
    assert error.hand_edit == "Remove the mcp_servers.openphysics entry."
    edited = 'mcp_servers = { other = { command = "x" } }\n'
    assert ct.remove_mcp_entry(edited) == edited


@pytest.mark.parametrize("others", ["", 'other = { command = "x" }, '])
def test_the_inline_container_hand_edit_resolves_the_refusal(others: str) -> None:
    text = f"mcp_servers = {{ {others.rstrip(', ')} }}\n" if others else "mcp_servers = {}\n"
    error = refusal(ct.set_mcp_entry, text, ENTRY)
    inline = error.hand_edit.split("\n", 1)[1]
    edited = f"mcp_servers = {{ {others}openphysics = {inline} }}\n"
    assert ct.set_mcp_entry(edited, ENTRY) == edited


_STATIC_EVENTS = ["Stop", "PostToolUse", "UserPromptSubmit"]


@pytest.mark.parametrize("count", [1, 2, 3])
def test_the_hooks_form_hand_edit_resolves_the_refusal(count: int) -> None:
    events = _STATIC_EVENTS[:count]
    text = "[hooks]\n" + "".join(
        f'{event} = [{{ matcher = "^u-{event}$", hooks = [{{ type = "command", command = "/usr/bin/{event}" }}] }}]\n'
        for event in events
    )
    error = refusal(ct.set_hook_tables, text, _INTENDED)
    assert error.reason == "hooks_form"
    assert str(error) == f"config.toml declares hooks.{events[0]} in a form other than [[hooks.{events[0]}]] tables"
    declares, blocks = error.hand_edit.split("\n\nThen add these hook tables:\n")
    assert declares.split("\n") == [f"Declare hooks.{event} as [[hooks.{event}]] tables." for event in events]
    assert blocks == "\n".join(block(*hook) for hook in _INTENDED).rstrip("\n")
    tomllib.loads(blocks)
    converted = "".join(
        f'[[hooks.{event}]]\nmatcher = "^u-{event}$"\n\n'
        + handler_table(event, f"/usr/bin/{event}") + "\n"
        for event in events
    )
    edited = converted + blocks + "\n"
    assert ct.set_hook_tables(edited, _INTENDED) == edited


@pytest.mark.parametrize("count", [1, 2, 3])
def test_the_inline_handler_hand_edit_resolves_the_refusal(count: int) -> None:
    hooks = [_PRE, _POST, _STOP][:count]

    def group(hook, with_ours: bool) -> str:
        handlers = ['{ type = "command", command = "/usr/bin/u" }']
        if with_ours:
            handlers.append(f'{{ type = "command", command = {json.dumps(_stale(hook)[2])} }}')
        return f"[[hooks.{hook[0]}]]\nmatcher = {json.dumps(hook[1])}\nhooks = [{', '.join(handlers)}]\n\n"

    text = "".join(group(hook, True) for hook in hooks)
    error = refusal(ct.set_hook_tables, text, _INTENDED)
    assert error.reason == "inline_handler"
    assert error.hand_edit.split("\n") == ["Remove these OpenPhysics handlers from the inline hooks arrays:"] + [
        f"hooks.{hook[0]}, matcher {json.dumps(hook[1])}: {_stale(hook)[2]}" for hook in hooks
    ]
    edited = "".join(group(hook, False) for hook in hooks)
    result = ct.set_hook_tables(edited, _INTENDED)
    assert ct.set_hook_tables(result, _INTENDED) == result


def test_the_plain_hand_edits_parse_where_they_are_toml(monkeypatch: pytest.MonkeyPatch) -> None:
    # With no budget at all, every operation that has something to do is
    # refused at the split with its plain hand edit.
    _patch_budget(monkeypatch, factor=0, constant=0)
    plain = 'model = "o"\n'
    entry = refusal(ct.set_mcp_entry, plain, ENTRY).hand_edit
    heading, table = entry.split("\n", 1)
    assert heading == "Replace the mcp_servers.openphysics entry with:"
    assert tomllib.loads(table) == {"mcp_servers": {"openphysics": ENTRY}}
    with_entry = plain + entry_table({"command": "/old"})
    assert refusal(ct.remove_mcp_entry, with_entry).hand_edit == "Remove the mcp_servers.openphysics entry."
    markers = refusal(ct.set_project_root_markers, plain, MARKERS).hand_edit
    value = markers.removeprefix("Set project_root_markers = ").removesuffix(" among the top-level keys.")
    assert tomllib.loads(f"project_root_markers = {value}")["project_root_markers"] == MARKERS
    hooks = refusal(ct.set_hook_tables, plain, _INTENDED).hand_edit
    heading, blocks = hooks.split("\n", 1)
    assert heading == "Add these hook tables:"
    assert sorted(o[4] for o in ours_of(tomllib.loads(blocks))) == sorted(h[2] for h in _INTENDED)


def test_the_plain_hand_edit_of_operation_4_over_a_stale_group_leaves_one_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    head = 'model = "o"\n\n'
    text = head + block(*_stale(_PRE))
    _patch_budget(monkeypatch, factor=0, constant=0)
    error = refusal(ct.set_hook_tables, text, [_PRE])
    assert error.reason == "too_long"
    added, removed = error.hand_edit.split("\n\nRemove these older OpenPhysics handlers:\n")
    assert added == "Add these hook tables:\n" + block(*_PRE).rstrip("\n")
    assert removed == f"hooks.PreToolUse, matcher {json.dumps(_PRE[1])}: {_stale(_PRE)[2]}"
    # The person removes the group the line names and adds the block.
    edited = head + added.split("\n", 1)[1] + "\n"
    document = tomllib.loads(edited)
    assert [o for o in ours_of(document) if "pre_call" in o[4]] == [
        ("PreToolUse", 0, 0, _PRE[1], _PRE[2])
    ]
    monkeypatch.undo()
    assert ct.set_hook_tables(edited, [_PRE]) == edited


# --- values bound once, and checked where they are bound ---------------------------------


def test_a_one_shot_iterable_of_hooks_is_read_once_by_bind(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    stale = "".join(block(*_stale(hook)) + "\n" for hook in _INTENDED)
    path.write_text(stale, encoding="utf-8")
    operation = ct.bind(ct.set_hook_tables, (hook for hook in _INTENDED))
    assert ct.can_apply(path, operation) is None
    wrote, text = ct.apply(path, operation)
    assert wrote
    assert text == "".join(block(*hook) + "\n" for hook in _INTENDED)
    assert operation.values == (tuple(tuple(hook) for hook in _INTENDED),)


def test_a_one_shot_iterable_of_markers_is_read_once_by_bind(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('project_root_markers = [".git"]\n', encoding="utf-8")
    operation = ct.bind(ct.set_project_root_markers, (marker for marker in MARKERS))
    assert ct.can_apply(path, operation) is None
    assert ct.apply(path, operation) == (True, markers_line(MARKERS))
    assert ct.apply(path, operation) == (False, markers_line(MARKERS))


_BAD_VALUES = [
    (ct.set_mcp_entry, (None,), TypeError),
    (ct.set_mcp_entry, (5,), TypeError),
    (ct.set_mcp_entry, ([("command", "x")],), TypeError),
    (ct.set_mcp_entry, ({"command": 5},), TypeError),
    (ct.set_mcp_entry, ({1: "x"},), TypeError),
    (ct.set_mcp_entry, ({"args": ["-m", 5]},), TypeError),
    (ct.set_mcp_entry, ({"env": {"A": "1"}},), TypeError),
    (ct.set_project_root_markers, (None,), TypeError),
    (ct.set_project_root_markers, (".git",), TypeError),
    (ct.set_project_root_markers, ({".git": 1},), TypeError),
    (ct.set_project_root_markers, ([".git", 5],), TypeError),
    (ct.set_project_root_markers, ([],), ValueError),
    (ct.set_project_root_markers, ([".git", ""],), ValueError),
    (ct.set_hook_tables, (None,), TypeError),
    (ct.set_hook_tables, (5,), TypeError),
    (ct.set_hook_tables, ("PreToolUse",), TypeError),
    (ct.set_hook_tables, ([("Stop", "")],), ValueError),
    (ct.set_hook_tables, ([("Stop", "", 5)],), TypeError),
    (ct.set_hook_tables, (["Stop"],), TypeError),
    (ct.set_hook_tables, ([("Stop", "", "/opt/op/hook-launcher turn_end")],), ValueError),
    (ct.remove_mcp_entry, (ENTRY,), TypeError),
    (ct.set_mcp_entry, (), TypeError),
    (ct.set_mcp_entry, ({},), ValueError),
    (ct.set_mcp_entry, ({"": "x"},), ValueError),
    (ct.set_mcp_entry, ({"a.b": "x"},), ValueError),
    (ct.set_mcp_entry, ({"enabled tools": ["x"]},), ValueError),
    (ct.set_mcp_entry, ({"command": "/x", "args": ["-m"], ".".join(["a"] * 3000): "x"},), ValueError),
    # The owned keys: a sequence of bare keys that holds the entry's.
    (ct.set_mcp_entry, (ENTRY, "command"), TypeError),
    (ct.set_mcp_entry, (ENTRY, {key: 1 for key in ENTRY}), TypeError),
    (ct.set_mcp_entry, (ENTRY, set(ENTRY)), TypeError),
    (ct.set_mcp_entry, (ENTRY, frozenset(ENTRY)), TypeError),
    (ct.set_mcp_entry, (ENTRY, 5), TypeError),
    (ct.set_mcp_entry, (ENTRY, [*ENTRY, 5]), TypeError),
    (ct.set_mcp_entry, (ENTRY, [*ENTRY, "a.b"]), ValueError),
    (ct.set_mcp_entry, (ENTRY, [*ENTRY, ""]), ValueError),
    (ct.set_mcp_entry, (ENTRY, ["command", "args"]), ValueError),
    (ct.set_mcp_entry, (ENTRY, []), ValueError),
    (ct.set_mcp_entry, (ENTRY, tuple(ENTRY), tuple(ENTRY)), TypeError),
    (ct.set_project_root_markers, ({".git", ".openphysics"},), TypeError),
    (ct.set_project_root_markers, (frozenset({".git"}),), TypeError),
    (ct.set_hook_tables, ({("Stop", "", "/py -m openphysics.hooks.turn_end")},), TypeError),
    (ct.set_hook_tables, (frozenset({("Stop", "", "/py -m openphysics.hooks.turn_end")}),), TypeError),
    (ct.set_hook_tables, ([("hooks.Stop", "", "/py -m openphysics.hooks.turn_end")],), ValueError),
    (ct.set_hook_tables, ([("", "", "/py -m openphysics.hooks.turn_end")],), ValueError),
    (ct.set_hook_tables, ([("Stop", "", "/py -m openphysics.hooks.turn_end")] * 2,), ValueError),
    (
        ct.set_hook_tables,
        ([("Stop", "", "/py -m openphysics.hooks.turn_end"), ("Stop", "^x$", "/py -m openphysics.hooks.turn_end")],),
        ValueError,
    ),
    (
        ct.set_hook_tables,
        ([("Stop", "", "/py -m openphysics.hooks.turn_end"), ("Stop", "", "/other -m openphysics.hooks.turn_end")],),
        ValueError,
    ),
]


@pytest.mark.parametrize("function, values, error", _BAD_VALUES)
def test_a_value_of_another_kind_is_the_callers_error_at_bind_and_at_the_operation(
    function, values, error
) -> None:
    with pytest.raises(error):
        ct.bind(function, *values)
    with pytest.raises(error):
        function('model = "o"\n', *values)


def test_a_hook_command_without_the_marker_never_replaces_a_users_handler() -> None:
    users = '[[hooks.PreToolUse]]\nmatcher = "^Bash$"\n\n' + handler_table("PreToolUse", "/usr/bin/audit")
    with pytest.raises(ValueError):
        ct.set_hook_tables(users, [("PreToolUse", "^Bash$", "/opt/op/hook-launcher pre_call")])


@pytest.mark.parametrize(
    "call",
    [
        lambda path: ct.apply(None, _SET_ENTRY),
        lambda path: ct.apply(123, _SET_ENTRY),
        lambda path: ct.apply(path, "not an operation"),
        lambda path: ct.split(None),
        lambda path: ct.split(5),
        lambda path: ct.split("a = 1\n", budget="not a budget"),
    ],
)
def test_apply_and_split_raise_nothing_but_a_refusal_and_chain_its_cause(tmp_path: Path, call) -> None:
    error = refusal(call, tmp_path / "config.toml")
    assert error.reason == "readback"
    assert error.__cause__ is not None


@pytest.mark.parametrize("path, operation", [(None, _SET_ENTRY), (123, _SET_ENTRY), ("x.toml", 5)])
def test_can_apply_answers_a_refusal_with_its_cause_whatever_it_is_given(path, operation) -> None:
    answer = ct.can_apply(path, operation)
    assert isinstance(answer, CodexTomlRefused) and answer.reason == "readback"
    assert answer.__cause__ is not None


# --- project_root_markers by ownership -------------------------------------------------------


@pytest.mark.parametrize(
    "text, rest",
    [
        ('project_root_markers = { a = 1 }\nmodel = "o"\n', 'model = "o"\n'),
        ('model = "o"\nproject_root_markers.a = 1\nproject_root_markers.b = [2]\n\n[t]\n', 'model = "o"\n{line}\n[t]\n'),
        ('model = "o"\n\n[project_root_markers]\na = 1\n\n[t]\nx = 1\n', '{line}model = "o"\n\n[t]\nx = 1\n'),
        ('[project_root_markers.sub]\na = 1\n', "{line}"),
    ],
    ids=["inline-table", "dotted", "table", "sub-table"],
)
def test_everything_at_or_below_the_markers_key_is_ours(text: str, rest: str) -> None:
    line = markers_line(MARKERS)
    expected = rest.replace("{line}", line) if "{line}" in rest else line + rest
    result = ct.set_project_root_markers(text, MARKERS)
    assert result == expected
    assert tomllib.loads(result)["project_root_markers"] == MARKERS


# --- the write ---------------------------------------------------------------------------


@pytest.mark.parametrize("existing_mode", [0o600, 0o640, None])
def test_the_temporary_file_is_fsynced_with_the_files_mode_before_its_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing_mode: int | None
) -> None:
    path = tmp_path / "config.toml"
    if existing_mode is not None:
        path.write_text('TOKEN = "s3cret"\n', encoding="utf-8")
        path.chmod(existing_mode)
    seen: list[tuple[int, int]] = []
    created: list[int] = []
    real_fsync = os.fsync
    real_open = os.open

    def open_(name, flags, mode=0o777, **kwargs):
        if str(name) != str(path):
            created.append(mode)
        return real_open(name, flags, mode, **kwargs)

    monkeypatch.setattr(ct.os, "open", open_)

    def fsync(handle: int) -> None:
        status = os.fstat(handle)
        seen.append((stat.S_IMODE(status.st_mode), status.st_size))
        real_fsync(handle)

    monkeypatch.setattr(ct.os, "fsync", fsync)
    previous = os.umask(0o022)
    try:
        wrote, text = ct.apply(path, _SET_ENTRY)
    finally:
        os.umask(previous)
    assert wrote
    expected_mode = existing_mode if existing_mode is not None else 0o644
    assert seen == [(expected_mode, len(text.encode()))]
    assert created == [existing_mode if existing_mode is not None else 0o666]
    assert _mode(path) == expected_mode


@pytest.mark.parametrize("existing_mode", [0o600, 0o664])
def test_the_temporary_file_has_the_files_mode_before_anything_is_written_to_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing_mode: int
) -> None:
    # Under a umask of 022 a 0664 file's temporary copy is created at 0644 and
    # must be given 0664 before its first byte.
    path = tmp_path / "config.toml"
    path.write_text('TOKEN = "s3cret"\n', encoding="utf-8")
    path.chmod(existing_mode)
    modes: list[int] = []
    real_fdopen = os.fdopen

    class Watched:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            self.stream.__enter__()
            return self

        def __exit__(self, *exc):
            return self.stream.__exit__(*exc)

        def fileno(self):
            return self.stream.fileno()

        def flush(self):
            self.stream.flush()

        def write(self, data):
            modes.append(stat.S_IMODE(os.fstat(self.stream.fileno()).st_mode))
            return self.stream.write(data)

    monkeypatch.setattr(ct.os, "fdopen", lambda handle, mode: Watched(real_fdopen(handle, mode)))
    previous = os.umask(0o022)
    try:
        assert ct.apply(path, _SET_ENTRY)[0]
    finally:
        os.umask(previous)
    assert modes == [existing_mode]


def test_a_file_that_vanishes_before_the_write_is_planned_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    path.write_text('model = "o"\n', encoding="utf-8")
    real_check = ct._check_access
    calls: list[int] = []

    def check(*args, **kwargs):
        real_check(*args, **kwargs)
        if not calls:
            path.unlink()
        calls.append(1)

    monkeypatch.setattr(ct, "_check_access", check)
    assert ct.apply(path, _SET_ENTRY) == (True, entry_table(ENTRY))
    assert len(calls) == 2
    assert path.read_text(encoding="utf-8") == entry_table(ENTRY)


# --- a table of the user's under one of our events ---------------------------------------


def test_a_users_table_under_an_event_lets_a_block_be_appended_under_it() -> None:
    users = (
        '[[hooks.Stop]]\nmatcher = "^mine$"\n[hooks.Stop.extra]\nnote = "mine"\n\n'
        + handler_table("Stop", "/usr/bin/s")
    )
    assert ct.set_hook_tables(users, [_STOP]) == users + "\n" + block(*_STOP)


@pytest.mark.parametrize("hooks", [[_PRE], []], ids=["replaced", "deleted"])
@pytest.mark.parametrize(
    "users",
    ['[hooks.PreToolUse.extra]\nnote = "mine"\n', None],
    ids=["under-the-group", "under-its-handler"],
)
def test_a_group_of_ours_holding_a_users_table_that_has_to_change_is_refused_with_the_hand_edit(
    tmp_path: Path, hooks, users
) -> None:
    """Nothing is written; the refusal names the event and carries the
    operation's own hand edit."""
    stale = handler_table("PreToolUse", _stale(_PRE)[2])
    head = f"[[hooks.PreToolUse]]\nmatcher = {json.dumps(_PRE[1])}\n"
    if users is None:
        text = head + stale + '[hooks.PreToolUse.hooks.extra]\nnote = "mine"\n'
    else:
        text = head + users + stale
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    operation = ct.bind(ct.set_hook_tables, hooks)
    hand_edit = operation.operation.hand_edit(tomllib.loads(text))
    assert hand_edit
    assert ct.can_apply(path, operation).reason == "foreign_hook_table"
    error = refusal(ct.apply, path, operation)
    assert (error.reason, error.hand_edit, error.__cause__) == ("foreign_hook_table", hand_edit, None)
    assert str(error) == (
        f"{path} holds a table that is not OpenPhysics's under the OpenPhysics group of "
        "hooks.PreToolUse, so OpenPhysics does not replace or remove the group; move that "
        "table out of the group"
    )
    assert path.read_text(encoding="utf-8") == text
    standing = text.replace(_stale(_PRE)[2], _PRE[2])
    assert ct.set_hook_tables(standing, [_PRE]) == standing


# --- shape is read where the operation acts ------------------------------------------------


@pytest.mark.parametrize(
    "users",
    [
        "[[hooks.SessionStart]]\nhooks = 5\n",
        "[[hooks.SessionStart]]\nhooks = [5]\n",
        "[[hooks.SessionStart]]\n[[hooks.SessionStart.hooks]]\ncommand = 5\n",
        "hooks.SessionStart = [5]\n",
    ],
)
def test_a_users_malformed_group_under_an_event_of_their_own_does_not_block_a_change(users: str) -> None:
    assert ct.set_hook_tables(users, [_STOP]) == users + "\n" + block(*_STOP)


def test_a_malformed_handler_beside_one_of_ours_under_another_event_is_a_shape() -> None:
    text = (
        '[[hooks.SessionStart]]\nmatcher = ""\nhooks = [{ type = "command", command = 5 }, '
        f'{{ type = "command", command = {json.dumps(_stale(_STOP)[2])} }}]\n'
    )
    error = refusal(ct.set_hook_tables, text, [_STOP])
    assert (error.reason, str(error)) == (
        "shape",
        "config.toml holds hooks.SessionStart.hooks.command in a form OpenPhysics does not edit",
    )


# --- the statements guard, by faults in the splice ---------------------------------------


def _changed(body: str, spans: list[tuple[int, int]], start: int, length: int, put: str = ""):
    """``body`` with ``length`` characters at ``start`` replaced by ``put``,
    the inserted spans after the change moved with it."""
    shift = len(put) - length
    end = start + length
    moved = [(a + shift if a >= end else a, b + shift if b >= end else b) for a, b in spans]
    return body[:start] + put + body[end:], moved


def _drop_trailing_comment(body, spans):
    at = body.index(" # my note")
    return _changed(body, spans, at, len(" # my note"))


def _alter_a_key(body, spans):
    return _changed(body, spans, body.index('model = "o"'), len('model = "o"'), 'model="o"')


def _glue_to_the_inserted(body, spans):
    (start, end), = spans
    return _changed(body, spans, end - 1, 1)


def _straddle_a_kept_statement(body, spans):
    (start, end), = spans
    return body, [(start, end + 3)]


@pytest.mark.parametrize(
    "text, fault",
    [
        ('model = "o" # my note\n', _drop_trailing_comment),
        ('model = "o"\n[t]\n', _alter_a_key),
        ('[mcp_servers.openphysics]\ncommand = "/old"\n# keep\n', _glue_to_the_inserted),
        ('[mcp_servers.openphysics]\ncommand = "/old"\n# keep\n', _straddle_a_kept_statement),
    ],
    ids=[
        "trailing-comment-dropped", "key-text-altered", "statement-glued-to-the-inserted",
        "inserted-span-straddles-a-kept-statement",
    ],
)
def test_the_statements_guard_refuses_a_splice_the_parse_cannot_see(
    monkeypatch: pytest.MonkeyPatch, text: str, fault
) -> None:
    real = ct._splice

    def splice(original, statements, plan, newline):
        body, spans = real(original, statements, plan, newline)
        return fault(body, list(spans))

    monkeypatch.setattr(ct, "_splice", splice)
    error = refusal(ct.set_mcp_entry, text, ENTRY)
    assert (error.reason, error.__cause__) == ("readback", None)
    # The document reads back as meant: only the statements guard sees it.
    monkeypatch.setattr(ct, "_guard_statements", lambda *args, **kwargs: None)
    assert tomllib.loads(ct.set_mcp_entry(text, ENTRY))["mcp_servers"]["openphysics"] == ENTRY


# --- one test for each rule ---------------------------------------------------------------


def test_a_handler_of_another_type_with_the_intended_command_does_not_stand() -> None:
    text = (
        f"[[hooks.PreToolUse]]\nmatcher = {json.dumps(_PRE[1])}\n\n"
        f'[[hooks.PreToolUse.hooks]]\ntype = "prompt"\ncommand = {json.dumps(_PRE[2])}\n'
    )
    assert ct.set_hook_tables(text, [_PRE]) == block(*_PRE)


def test_a_module_name_ends_at_a_space() -> None:
    stale = block(_PRE[0], _PRE[1], _stale(_PRE)[2] + " --debug")
    tail = "\n[profiles.x]\na = 1\n"
    assert ct.set_hook_tables(stale + tail, [_PRE]) == block(*_PRE) + tail


def test_the_first_shortcut_parses_a_long_array_without_closers_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    text = "numbers = [\n" + "".join(f"  {n},\n" for n in range(1000)) + "]\n"
    counting = _CountingTomllib()
    monkeypatch.setattr(ct, "tomllib", counting)
    (statement,) = ct.split(text)
    assert statement.kind == "pair"
    parses = [c for c in counting.chunks if c.startswith("numbers = [") and not c.endswith(" = 0")]
    assert len(parses) == 2


@pytest.mark.parametrize(
    "call, expected",
    [
        (lambda t: ct.set_mcp_entry(t, ENTRY), 'model = "o"\n[t]\n\n' + entry_table(ENTRY)),
        (lambda t: ct.remove_mcp_entry(t), 'model = "o"\n[t]\n'),
    ],
    ids=["set", "remove"],
)
def test_two_spans_of_the_entry_with_a_users_statement_between(call, expected: str) -> None:
    text = 'mcp_servers.openphysics.command = "/old"\n\nmodel = "o"\nmcp_servers.openphysics.args = []\n\n[t]\n'
    assert call(text) == expected


def test_two_spans_of_the_markers_with_a_users_statement_between() -> None:
    text = 'project_root_markers.a = 1\n\nmodel = "o"\nproject_root_markers.b = 2\n\n[t]\n'
    assert ct.set_project_root_markers(text, MARKERS) == markers_line(MARKERS) + '\nmodel = "o"\n[t]\n'


def test_an_array_of_tables_entry_goes_and_the_table_is_appended() -> None:
    text = "[[mcp_servers.openphysics]]\na = 1\n\n[t]\nb = 1\n"
    assert ct.set_mcp_entry(text, ENTRY) == "[t]\nb = 1\n\n" + entry_table(ENTRY)


def test_the_second_split_has_a_budget_of_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    # With no constant, the empty file's budget is nothing; the edited text's
    # own budget, four times its size, is what the second split spends.
    _patch_budget(monkeypatch, factor=4, constant=0)
    assert ct.set_mcp_entry("", ENTRY) == entry_table(ENTRY)


@pytest.mark.parametrize("text", ['model = "o"\n \t\n', 'model = "o"\n \t'])
def test_a_last_line_of_spaces_and_tabs_counts_as_blank(text: str) -> None:
    assert ct.set_mcp_entry(text, ENTRY) == 'model = "o"\n \t\n' + entry_table(ENTRY)


@pytest.mark.parametrize("drop", ["group", "handler"])
def test_statements_that_disagree_with_the_parse_are_a_refusal(
    monkeypatch: pytest.MonkeyPatch, drop: str
) -> None:
    real = ct._hook_statements

    def disagreeing(statements):
        found = real(statements)
        if drop == "group":
            found.groups.pop(max(found.groups))
        else:
            found.handlers.pop(max(found.handlers))
        return found

    monkeypatch.setattr(ct, "_hook_statements", disagreeing)
    # The last group holds two handler tables, so dropping one leaves a count
    # that disagrees with the parse.
    text = block(*_stale(_PRE)) + "\n" + block(*_stale(_IDENTITY)) + "\n" + handler_table("PreToolUse", "/usr/bin/u")
    error = refusal(ct.set_hook_tables, text, [_PRE, _IDENTITY])
    assert error.reason == "readback"
    assert isinstance(error.__cause__, ct._Mismatch)


# --- the cost guard: keys of many dotted parts -----------------------------------------------
#
# tomllib's cost grows with the square of a key's dotted parts; a line that
# begins with more than KEY_PART_LIMIT is refused before tomllib sees the file.
# Every long key built here stays at a few thousand parts.

_QUOTED_PART = '"a.b = \\"q\\" \\\\ \\t"'


def _key(parts: int, form: str) -> str:
    names = [f"k{n}" for n in range(parts)]
    if form == "bare":
        return ".".join(names)
    if form == "basic":
        return ".".join(f'"{name}"' for name in names)
    if form == "literal":
        return ".".join(f"'{name}'" for name in names)
    if form == "spaced":
        return " . ".join(names[:1] + [f"\t{name}" for name in names[1:]])
    return ".".join([_QUOTED_PART] + names[1:])


def _line(key: str, kind: str) -> str:
    return {"pair": f"{key} = 1", "table": f"[{key}]", "array": f"[[ {key} ]]"}[kind]


def _depth(document: Any) -> int:
    depth = 0
    while isinstance(document, (dict, list)):
        if isinstance(document, list):
            document = document[-1]
            continue
        if len(document) != 1:
            break
        (document,) = document.values()
        depth += 1
    return depth


@pytest.mark.parametrize("nl", ["\n", "\r\n"])
@pytest.mark.parametrize("kind", ["pair", "table", "array"])
@pytest.mark.parametrize("form", ["bare", "basic", "literal", "spaced", "quoted"])
def test_a_key_of_sixteen_parts_is_read_and_one_of_seventeen_refused(
    monkeypatch: pytest.MonkeyPatch, nl: str, kind: str, form: str
) -> None:
    assert ct.KEY_PART_LIMIT == 16
    allowed = f"# keys{nl}{_line(_key(16, form), kind)}{nl}"
    assert _depth(ct.parse_toml_text(allowed)) == 16
    refused = f"# keys{nl}{_line(_key(17, form), kind)}{nl}"
    counting = _CountingTomllib()
    monkeypatch.setattr(ct, "tomllib", counting)
    error = refusal(ct.parse_toml_text, refused)
    assert (error.reason, error.hand_edit, error.__cause__) == ("long_key", None, None)
    assert str(error) == "config.toml holds a key of more than 16 dotted parts, which OpenPhysics does not read"
    assert counting.chunks == []


def test_a_key_of_two_thousand_parts_reaches_tomllib_through_no_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = 'model = "o"\n' + ".".join(["a"] * 2000) + " = 1\n"
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    counting = _CountingTomllib()
    monkeypatch.setattr(ct, "tomllib", counting)
    for call in (
        lambda: ct.parse_toml_text(text),
        lambda: ct.read_toml_file(path),
        lambda: ct.split(text),
        lambda: ct.set_mcp_entry(text, ENTRY),
        lambda: ct.remove_mcp_entry(text),
        lambda: ct.set_project_root_markers(text, MARKERS),
        lambda: ct.set_hook_tables(text, _INTENDED),
        lambda: ct.apply(path, _SET_ENTRY),
    ):
        assert refusal(call).reason == "long_key"
    assert ct.can_apply(path, _SET_ENTRY).reason == "long_key"
    assert counting.chunks == []
    assert path.read_text(encoding="utf-8") == text


def test_the_reading_counts_the_parts_tomllib_reads() -> None:
    rnd = random.Random(16)
    pieces = ["a", "b-c", "_9", "x" * 5, '"q.r"', '"s\\"t"', '"u\\\\"', "'l.m'", "'n=\"o'", '""', "''", '"\\u00e9.v"']
    compared = 0
    for _ in range(3000):
        parts = [rnd.choice(pieces) for _ in range(rnd.randint(1, 24))]
        if len(set(parts)) != len(parts) and rnd.random() < 0.5:
            parts = [f"{part}{n}" if part[0] not in "\"'" else part for n, part in enumerate(parts)]
        key = "".join(
            part + (rnd.choice([".", " .", ". ", "\t.\t"]) if n < len(parts) - 1 else "")
            for n, part in enumerate(parts)
        )
        line = _line(key, rnd.choice(["pair", "table", "array"])).replace("[[ ", rnd.choice(["[[", "[[ ", "[[\t"]))
        line = rnd.choice(["", " ", "\t"]) + line
        try:
            document = tomllib.loads(line)
        except tomllib.TOMLDecodeError:
            continue
        compared += 1
        assert ct._key_parts(line, limit=100) == _depth(document), line
    assert compared > 2000
    for line in ["", "# a = b", "   ", '"unclosed', "= 1", "[", "1.2.3"]:
        assert ct._key_parts(line) == (3 if line == "1.2.3" else 0), line


def test_a_line_of_many_dotted_words_inside_a_multi_line_string_is_refused() -> None:
    text = 'note = """\n' + ".".join(["word"] * 17) + '\n"""\n'
    assert refusal(ct.parse_toml_text, text).reason == "long_key"
    text16 = 'note = """\n' + ".".join(["word"] * 16) + '\n"""\n'
    assert ct.parse_toml_text(text16)["note"] == ".".join(["word"] * 16) + "\n"


def test_the_guarded_read_of_a_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "config.toml"
    assert ct.read_toml_file(path) is None
    assert ct.read_toml_file(tmp_path / "blocker" / "config.toml") is None
    path.write_text('model = "o"\n[t]\na = 1\n', encoding="utf-8")
    assert ct.read_toml_file(path) == {"model": "o", "t": {"a": 1}}
    path.write_bytes(b"\xef\xbb\xbfa = 1\n")
    assert refusal(ct.read_toml_file, path).reason == "byte_order_mark"
    path.write_bytes(b"a = '\xe9'\n" + b".".join([b"k"] * 20) + b" = 1\n")
    assert refusal(ct.read_toml_file, path).reason == "not_utf8"
    path.write_text("a = \n", encoding="utf-8")
    assert refusal(ct.read_toml_file, path).reason == "invalid"
    monkeypatch.setattr(ct, "SIZE_LIMIT", 4)
    error = refusal(ct.read_toml_file, path)
    assert (error.reason, error.hand_edit) == ("too_large", None)
    error = refusal(ct.read_toml_file, None)
    assert error.reason == "readback" and error.__cause__ is not None
    error = refusal(ct.parse_toml_text, None)
    assert error.reason == "readback" and error.__cause__ is not None


def test_the_error_for_a_command_without_the_marker_says_what_it_must_hold() -> None:
    with pytest.raises(ValueError, match="must hold '-m openphysics.hooks.'"):
        ct.bind(ct.set_hook_tables, [("Stop", "", "/opt/op/hook-launcher turn_end")])


def test_the_entrys_lists_are_copied_when_bound(tmp_path: Path) -> None:
    args = list(ENTRY["args"])
    entry = {**ENTRY, "args": args}
    operation = ct.bind(ct.set_mcp_entry, entry)
    args.append("--changed")
    entry["command"] = "/changed"
    path = tmp_path / "config.toml"
    assert ct.apply(path, operation) == (True, entry_table(ENTRY))
    # The bound values are the entry and the owned keys, here the entry's own.
    values, owned = operation.values
    assert dict(values) == {**ENTRY, "args": tuple(ENTRY["args"])}
    assert owned == tuple(ENTRY)


def test_a_bound_operations_values_cannot_change_what_it_writes(tmp_path: Path) -> None:
    operation = ct.bind(ct.set_mcp_entry, ENTRY)
    values, owned = operation.values
    with pytest.raises(TypeError):
        values["command"] = "/changed"
    with pytest.raises(AttributeError):
        values["args"].append("--changed")
    with pytest.raises(AttributeError):
        owned.append("startup_timeout_sec")
    markers = ct.bind(ct.set_project_root_markers, MARKERS)
    with pytest.raises(AttributeError):
        markers.values[0].append("x")
    hooks = ct.bind(ct.set_hook_tables, _INTENDED)
    with pytest.raises(AttributeError):
        hooks.values[0].append(("Stop", "", _STOP[2]))
    assert ct.apply(tmp_path / "config.toml", operation) == (True, entry_table(ENTRY))
    # The copy binds again to the same operation.
    assert ct.BoundOperation(ct.set_mcp_entry, operation.values).values == operation.values


def test_a_bound_operation_is_always_its_functions() -> None:
    made = ct.BoundOperation(ct.set_project_root_markers, (MARKERS,))
    assert made("") == markers_line(MARKERS)
    with pytest.raises(TypeError):
        ct.BoundOperation(ct.set_mcp_entry, (ENTRY,), ct.bind(ct.set_hook_tables, _INTENDED).operation)
    with pytest.raises(TypeError):
        ct.BoundOperation(len, ())
    with pytest.raises(ValueError):
        ct.BoundOperation(ct.set_project_root_markers, ([],))


class _RaisingPath:
    def __fspath__(self) -> str:
        raise RuntimeError("no path")


def test_a_path_whose_conversion_raises_anything_is_a_refusal() -> None:
    for call in (
        lambda: ct.apply(_RaisingPath(), _SET_ENTRY),
        lambda: ct.read_toml_file(_RaisingPath()),
    ):
        error = refusal(call)
        assert error.reason == "readback" and isinstance(error.__cause__, RuntimeError)
    answer = ct.can_apply(_RaisingPath(), _SET_ENTRY)
    assert answer.reason == "readback" and isinstance(answer.__cause__, RuntimeError)


def test_the_budget_counts_what_the_split_hands_tomllib(monkeypatch: pytest.MonkeyPatch) -> None:
    text = _ordinary_config(random.Random(41), 20_000) + 'note = """\nline ]\n"""\n"=a=" = 1\n'
    counting = _CountingTomllib()
    monkeypatch.setattr(ct, "tomllib", counting)
    budget = ct.WorkBudget(text)
    ct.split(text, budget=budget)
    assert budget.count == sum(len(chunk) for chunk in counting.chunks)


# --- the cost guard: the dots of a line ----------------------------------------------------


def _dotted(count: int) -> str:
    """A key of ``count`` + 1 parts: ``count`` dots."""
    return ".".join(["b"] * (count + 1))


@pytest.mark.parametrize(
    "template",
    [
        "x = {{ {key} = 1 }}\n",
        'x = [\n  """\n  opening\n""", {{ {key} = 1 }},\n]\n',
        'x = "{key}"\n',
        "# {key}\n",
    ],
    ids=["inline-table-key", "after-a-multi-line-strings-closing-delimiter", "string", "comment"],
)
def test_a_line_of_more_than_the_limit_of_dots_is_refused(
    monkeypatch: pytest.MonkeyPatch, template: str
) -> None:
    assert ct.DOT_LIMIT == 1024
    ct.parse_toml_text(template.format(key=_dotted(1024)))
    counting = _CountingTomllib()
    monkeypatch.setattr(ct, "tomllib", counting)
    error = refusal(ct.parse_toml_text, template.format(key=_dotted(1025)))
    assert (error.reason, error.hand_edit, error.__cause__) == ("too_long", None, None)
    assert str(error) == "config.toml holds a value too long for OpenPhysics to edit around"
    assert counting.chunks == []


def test_a_twenty_thousand_part_inline_key_reaches_tomllib_through_no_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = 'model = "o"\nx = { ' + _dotted(19_999) + " = 1 }\n"
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    counting = _CountingTomllib()
    monkeypatch.setattr(ct, "tomllib", counting)
    for call in (
        lambda: ct.parse_toml_text(text),
        lambda: ct.read_toml_file(path),
        lambda: ct.split(text),
        lambda: ct.set_mcp_entry(text, ENTRY),
        lambda: ct.remove_mcp_entry(text),
        lambda: ct.set_project_root_markers(text, MARKERS),
        lambda: ct.set_hook_tables(text, _INTENDED),
        lambda: ct.apply(path, _SET_ENTRY),
    ):
        assert refusal(call).reason == "too_long"
    assert ct.can_apply(path, _SET_ENTRY).reason == "too_long"
    assert counting.chunks == []
    assert path.read_text(encoding="utf-8") == text


def test_the_dot_bound_carries_no_hand_edit_from_any_entry_point(tmp_path: Path) -> None:
    text = 'model = "o"\nx = { ' + _dotted(1025) + " = 1 }\n"
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    refusals = [
        refusal(ct.set_mcp_entry, text, ENTRY),
        refusal(ct.remove_mcp_entry, text),
        refusal(ct.set_project_root_markers, text, MARKERS),
        refusal(ct.set_hook_tables, text, _INTENDED),
        refusal(ct.parse_toml_text, text),
        refusal(ct.read_toml_file, path),
        refusal(ct.split, text),
    ]
    for operation in (_SET_ENTRY, ct.bind(ct.set_hook_tables, _INTENDED)):
        refusals.append(refusal(ct.apply, path, operation))
        refusals.append(ct.can_apply(path, operation))
    assert {(error.reason, error.hand_edit) for error in refusals} == {("too_long", None)}


def test_the_dot_bound_counts_by_the_line(tmp_path: Path) -> None:
    text = "".join(f"[a{n}.b]\n" for n in range(5000))
    assert len(ct.parse_toml_text(text)) == 5000
    edited = ct.set_mcp_entry(text, ENTRY)
    assert edited == text + "\n" + entry_table(ENTRY)


def test_a_line_over_both_bounds_is_a_long_key() -> None:
    error = refusal(ct.parse_toml_text, ".".join(["k"] * 5000) + " = 1\n")
    assert error.reason == "long_key"


def test_the_editor_never_writes_a_file_its_reader_refuses(tmp_path: Path) -> None:
    entry = {**ENTRY, "command": "/opt/" + "." * 1100 + "/python"}
    error = refusal(ct.set_mcp_entry, 'model = "o"\n', entry)
    assert (error.reason, error.hand_edit, error.__cause__) == ("edit_too_long", None, None)
    assert str(error) == (
        "the edit would put a line of more than 1024 dots into config.toml, which "
        "OpenPhysics does not read"
    )
    path = tmp_path / "config.toml"
    operation = ct.bind(ct.set_mcp_entry, entry)
    assert ct.can_apply(path, operation).reason == "edit_too_long"
    assert refusal(ct.apply, path, operation).reason == "edit_too_long"
    assert not path.exists()


def test_patching_either_limit_moves_its_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    key_of_20 = ".".join(f"k{n}" for n in range(20)) + " = 1\n"
    assert refusal(ct.parse_toml_text, key_of_20).reason == "long_key"
    monkeypatch.setattr(ct, "KEY_PART_LIMIT", 20)
    assert _depth(ct.parse_toml_text(key_of_20)) == 20
    key_of_30 = ".".join(f"k{n}" for n in range(30)) + " = 1\n"
    error = refusal(ct.parse_toml_text, key_of_30)
    assert str(error) == "config.toml holds a key of more than 20 dotted parts, which OpenPhysics does not read"
    monkeypatch.setattr(ct, "KEY_PART_LIMIT", 100)
    assert _depth(ct.parse_toml_text(key_of_30)) == 30
    monkeypatch.setattr(ct, "DOT_LIMIT", 10)
    assert refusal(ct.parse_toml_text, key_of_20).reason == "too_long"
    monkeypatch.setattr(ct, "DOT_LIMIT", 5000)
    inline = "x = { " + _dotted(4500) + " = 1 }\n"
    assert _depth(ct.parse_toml_text(inline)["x"]) == 4501


def test_one_module_under_two_events_is_two_hooks() -> None:
    command = "/py -m openphysics.hooks.subagent_stop --harness codex"
    hooks = [("Stop", "", command), ("SubagentStop", "", command)]
    result = ct.set_hook_tables("", hooks)
    assert ct.set_hook_tables(result, hooks) == result


class _UnshowablePath:
    def __fspath__(self) -> str:
        raise RuntimeError("no path")

    def __str__(self) -> str:
        raise RuntimeError("no text")


def test_a_path_that_cannot_be_shown_is_a_refusal_from_every_public_function() -> None:
    unshowable = _UnshowablePath()
    invalid = "a = \n"
    for call in (
        lambda: ct.parse_toml_text(invalid, path=unshowable),
        lambda: ct.split(invalid, path=unshowable),
        lambda: ct.set_mcp_entry(invalid, ENTRY, path=unshowable),
        lambda: ct.remove_mcp_entry(invalid, path=unshowable),
        lambda: ct.set_project_root_markers(invalid, MARKERS, path=unshowable),
        lambda: ct.set_hook_tables(invalid, _INTENDED, path=unshowable),
        lambda: _SET_ENTRY(invalid, path=unshowable),
    ):
        error = refusal(call)
        assert error.reason == "invalid" and error.path is None
    for call in (lambda: ct.apply(unshowable, _SET_ENTRY), lambda: ct.read_toml_file(unshowable)):
        assert refusal(call).reason == "readback"
    assert ct.can_apply(unshowable, _SET_ENTRY).reason == "readback"


@pytest.mark.parametrize(
    "text",
    ["a = " + "1" * 5000 + "\n", "a = " + "[" * 1000 + "]" * 1000 + "\n"],
    ids=["long-integer", "deep-nesting"],
)
def test_split_answers_invalid_for_what_tomllib_cannot_read(text: str) -> None:
    error = refusal(ct.split, text)
    assert error.reason == "invalid"
    assert refusal(ct.parse_toml_text, text).reason == "invalid"


def test_the_editor_never_writes_a_file_over_the_size_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    text = 'model = "o"\n'
    monkeypatch.setattr(ct, "SIZE_LIMIT", len(text) + 20)
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    assert ct.read_toml_file(path) == {"model": "o"}
    error = refusal(ct.apply, path, _SET_ENTRY)
    assert (error.reason, error.hand_edit, error.__cause__) == ("edit_too_large", None, None)
    assert str(error) == (
        f"the edit would take {path} past {len(text) + 20} bytes, the largest file "
        "OpenPhysics edits"
    )
    assert ct.can_apply(path, _SET_ENTRY).reason == "edit_too_large"
    assert path.read_text(encoding="utf-8") == text


def test_the_second_splits_budget_refusal_carries_the_operations_hand_edit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = ct._split
    calls: list[int] = []

    def split(text, budget):
        calls.append(1)
        if len(calls) == 2:
            raise ct._TooLong
        return real(text, budget)

    monkeypatch.setattr(ct, "_split", split)
    error = refusal(ct.set_mcp_entry, 'model = "o"\n', ENTRY)
    assert len(calls) == 2
    assert (error.reason, error.__cause__) == ("too_long", None)
    assert error.hand_edit == "Replace the mcp_servers.openphysics entry with:\n" + entry_table(ENTRY).rstrip("\n")


# --- a path that holds no regular file ------------------------------------------------


_NEEDS_PIPES = pytest.mark.skipif(
    os.name != "posix" or not Path("/dev/zero").exists(),
    reason="named pipes and /dev/zero are POSIX here",
)


@_NEEDS_PIPES
@pytest.mark.parametrize("kind", ["pipe", "device"])
def test_a_pipe_or_a_device_is_unreadable_and_nothing_waits(tmp_path: Path, kind: str) -> None:
    import threading

    path = tmp_path / "config.toml"
    if kind == "pipe":
        os.mkfifo(path)
    else:
        path.symlink_to("/dev/zero")
    outcome: dict[str, Any] = {}

    def run() -> None:
        outcome["read"] = refusal(ct.read_toml_file, path)
        outcome["apply"] = refusal(ct.apply, path, ct.bind(ct.remove_mcp_entry))
        outcome["dry_run"] = ct.can_apply(path, ct.bind(ct.remove_mcp_entry))

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(5)
    if worker.is_alive():
        if kind == "pipe":
            # Release a reader left waiting on the pipe.
            os.close(os.open(path, os.O_WRONLY | os.O_NONBLOCK))
        pytest.fail("a read of a pipe or a device did not return")
    for error in outcome.values():
        assert error.reason == "unreadable"
        assert str(error) == f"{path} could not be read (not a regular file)"
        assert error.hand_edit is None
    assert path.is_symlink() if kind == "device" else stat.S_ISFIFO(os.lstat(path).st_mode)


def test_a_file_over_the_size_cap_keeps_its_own_refusal_through_the_module(
    tmp_path: Path,
) -> None:
    path = tmp_path / "config.toml"
    with open(path, "wb") as handle:
        handle.truncate(ct.SIZE_LIMIT + 1)
    error = refusal(ct.read_toml_file, path)
    assert error.reason == "too_large"
    assert str(error) == f"{path} is larger than 1 MiB, the largest file OpenPhysics edits"

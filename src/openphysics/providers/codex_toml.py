"""The Codex ``config.toml`` editor.

OpenPhysics edits two TOML files it shares with the user: the project's
``.codex/config.toml`` and the machine-global ``$CODEX_HOME/config.toml``.
This module makes those edits in place. It changes only the statements an
operation owns: every statement and comment line of the user's stays byte
for byte and in order, line endings included, while the blank lines beside a
span of ours go or stay by the editor's rules and a file that gets text
appended gets a final newline first. It writes only text that reads back as
the configuration it meant.

``tomllib`` is the only parser. A file is cut into statements by asking
``tomllib`` for the shortest run of whole lines that parses on its own
(:func:`split`); the module knows nothing else of TOML's syntax but the
first characters of a header (``[``, ``[[``) and of a comment (``#``), the
two places a statement can end, the cut before an ``=`` that reads a pair's
key, and the reading of the key a line begins with, which only refuses.
``tomllib``'s cost grows with the square of a key's dotted parts, so two
bounds stand before every parse, of a file's text and of the text the editor
would write: a line that begins with a key or header of more than
:data:`KEY_PART_LIMIT` dotted parts, and a line that holds more than
:data:`DOT_LIMIT` ``.`` characters wherever they stand, never reach
``tomllib``.

The interface:

- four operations, each a function of the file's text and the values to
  write that returns the new text or refuses: :func:`set_mcp_entry`, which
  sets the keys the caller owns in the ``mcp_servers.openphysics`` entry
  and leaves a key a person put there as it stands, :func:`remove_mcp_entry`,
  which takes the entry whole, :func:`set_project_root_markers` and
  :func:`set_hook_tables`;
- :func:`bind`, which binds an operation to its values for :func:`apply`
  (plan and write) and :func:`can_apply` (the dry run);
- :class:`CodexTomlRefused`, the one exception that leaves the module, with
  its ``reason``, ``path`` and ``hand_edit``;
- :func:`toml_string`, the one writer of a TOML string, and the renderers of
  what the operations insert: :func:`render_entry`,
  :func:`render_hook_block` and :func:`render_markers_line`;
- :func:`parse_toml_text` and :func:`read_toml_file`, the guarded parse the
  editor itself uses, for the other readers of these files and for the Julia
  capability's read of a project's ``Project.toml``.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import stat
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Iterable, Mapping, Sequence

from openphysics.errors import OpenPhysicsError

from . import _harness_files

#: The module's public names. It names no parser, so a star import of the
#: reader brings no way round its guard (``tests/contract/one-toml-reader/``).
__all__ = [
    "BUDGET_CONSTANT",
    "BUDGET_FACTOR",
    "DOT_LIMIT",
    "KEY_PART_LIMIT",
    "REASONS",
    "SIZE_LIMIT",
    "BoundOperation",
    "CodexTomlRefused",
    "Statement",
    "WorkBudget",
    "apply",
    "bind",
    "can_apply",
    "parse_toml_text",
    "read_toml_file",
    "remove_mcp_entry",
    "render_entry",
    "render_hook_block",
    "render_markers_line",
    "set_hook_tables",
    "set_mcp_entry",
    "set_project_root_markers",
    "split",
    "toml_string",
]


#: A file larger than this many bytes is refused unread.
SIZE_LIMIT = 1024 * 1024

#: The work budget: one call hands ``tomllib`` at most this many times the
#: text's size in bytes, plus :data:`BUDGET_CONSTANT` characters, while it
#: splits the text and reads its keys.
BUDGET_FACTOR = 4
BUDGET_CONSTANT = 64 * 1024

#: A line that begins with a key or a table header of more parts than this
#: is refused before ``tomllib`` sees the file: ``tomllib`` keeps a tuple for
#: every prefix of a pair's key, so its cost grows with the square of the
#: number of dotted parts.
KEY_PART_LIMIT = 16

#: A line that holds more ``.`` characters than this is refused before
#: ``tomllib`` sees the file: ``tomllib`` builds a key part by part, so its
#: time grows with the square of a key's parts wherever the key stands, an
#: inline table included, and a key of k parts has k - 1 dots on its line.
DOT_LIMIT = 1024

#: The stable identifiers of a refusal, one per cause.
REASONS = (
    "invalid",
    "byte_order_mark",
    "not_utf8",
    "unreadable",
    "shape",
    "too_large",
    "too_long",
    "long_key",
    "shared_value",
    "inline_container",
    "hooks_form",
    "inline_handler",
    "readback",
    "edit_too_large",
    "edit_too_long",
    "foreign_hook_table",
    "not_writable",
    "directory_not_writable",
    "changed",
    "not_replaced",
)

_MESSAGES = {
    "invalid": "{path} is not valid TOML ({error})",
    "byte_order_mark": "{path} starts with a byte-order mark, which OpenPhysics does not read",
    "not_utf8": "{path} is not UTF-8 text",
    "unreadable": "{path} could not be read ({error})",
    "shape": "{path} holds {key} in a form OpenPhysics does not edit",
    "too_large": "{path} is larger than {limit}, the largest file OpenPhysics edits",
    "too_long": "{path} holds a value too long for OpenPhysics to edit around",
    "long_key": "{path} holds a key of more than {limit} dotted parts, which OpenPhysics does not read",
    "shared_value": (
        "{path} holds the mcp_servers.openphysics entry inside a value it shares "
        "with other entries"
    ),
    "inline_container": (
        "{path} declares mcp_servers as one inline value, which OpenPhysics cannot "
        "add its entry to"
    ),
    "hooks_form": "{path} declares hooks.{event} in a form other than [[hooks.{event}]] tables",
    "inline_handler": (
        "{path} holds an OpenPhysics handler in an inline array of hooks.{event}, "
        "which OpenPhysics does not edit"
    ),
    "readback": "the edited text of {path} does not read back as the configuration meant",
    "edit_too_large": "the edit would take {path} past {limit}, the largest file OpenPhysics edits",
    "edit_too_long": (
        "the edit would put a line of more than {limit} dots into {path}, which "
        "OpenPhysics does not read"
    ),
    "foreign_hook_table": (
        "{path} holds a table that is not OpenPhysics's under the OpenPhysics group of "
        "hooks.{event}, so OpenPhysics does not replace or remove the group; move that "
        "table out of the group"
    ),
    "not_writable": "{path} is not writable",
    "directory_not_writable": "{directory} is not writable",
    "changed": "{path} changed while it was being edited",
    "not_replaced": "{path} could not be replaced: {error}",
}

_HAND_REPLACE_ENTRY = "Replace the mcp_servers.openphysics entry with:"
_HAND_INLINE_ENTRY = "Inside the mcp_servers value, set openphysics to:"
_HAND_SET_KEYS = "Set these keys of the mcp_servers.openphysics entry:"
_HAND_ALSO_REMOVE = "Also remove its {key} key."
_HAND_REMOVE_ENTRY = "Remove the mcp_servers.openphysics entry."
_HAND_MARKERS = "Set project_root_markers = {value} among the top-level keys."
_HAND_ADD_BLOCKS = "Add these hook tables:"
_HAND_REMOVE_OLDER = "Remove these older OpenPhysics handlers:"
_HAND_HANDLER_LINE = "hooks.{event}, matcher {matcher}: {command}"
_HAND_DECLARE = "Declare hooks.{event} as [[hooks.{event}]] tables."
_HAND_THEN_ADD = "Then add these hook tables:"
_HAND_REMOVE_INLINE = "Remove these OpenPhysics handlers from the inline hooks arrays:"

#: The path the four text operations name in a refusal when none is given.
_TEXT_PATH = "config.toml"

_BYTE_ORDER_MARK = b"\xef\xbb\xbf"

#: What marks a hook handler as OpenPhysics's in its ``command``.
_HOOK_MARKER = "-m openphysics.hooks."

_ENTRY_PATH = ("mcp_servers", "openphysics")
_MARKERS_KEY = "project_root_markers"


class CodexTomlRefused(OpenPhysicsError):
    """An edit the module will not make, or a file it cannot read or write.

    ``reason`` is one of :data:`REASONS`. ``path`` is the file the edit was
    for, as the caller named it. ``hand_edit`` is the text of the edit a
    person can make in its place, or ``None`` when there is none to offer.
    The file is left as it stood.
    """

    def __init__(
        self,
        message: str,
        *,
        reason: str,
        path: Path | None,
        hand_edit: str | None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.path = path
        self.hand_edit = hand_edit


def _refused(
    reason: str,
    path: str | os.PathLike[str],
    *,
    hand_edit: str | None = None,
    shown: str | os.PathLike[str] | None = None,
    **fields: Any,
) -> CodexTomlRefused:
    """The refusal for ``reason``; its message names ``shown`` where given
    (the file a symlink names), ``path`` otherwise."""
    try:
        named_text = str(path if shown is None else shown)
    except Exception:
        named_text = object.__repr__(path if shown is None else shown)
    message = _MESSAGES[reason].format(path=named_text, **fields)
    try:
        named: Path | None = Path(path)
    except Exception:
        named = None
    return CodexTomlRefused(message, reason=reason, path=named, hand_edit=hand_edit)


# --- the string writer and the renderers -------------------------------------


_ESCAPE = re.compile(r"\\u(d[89ab][0-9a-f]{2})\\u(d[c-f][0-9a-f]{2})|\\.")


def toml_string(value: str) -> str:
    """``value`` as a TOML basic string.

    ``json.dumps(value)``, with each surrogate pair of ``\\u`` escapes it
    writes for a character above U+FFFF rewritten as one ``\\UXXXXXXXX``
    escape, which TOML reads. For a string without such a character the
    output is exactly ``json.dumps(value)``. A lone surrogate stays a ``\\u``
    escape TOML does not read, so a value holding one fails the read-back.
    """
    if not isinstance(value, str):
        raise TypeError(f"a TOML string is written from a str, not {type(value).__name__}")

    def rewrite(match: re.Match[str]) -> str:
        high, low = match.group(1), match.group(2)
        if high is None:
            return match.group(0)
        code = 0x10000 + ((int(high, 16) - 0xD800) << 10) + (int(low, 16) - 0xDC00)
        return f"\\U{code:08X}"

    return _ESCAPE.sub(rewrite, json.dumps(value))


def _render_value(value: Any) -> str:
    """A value of the entry: a string, a list of strings, or a boolean."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return toml_string(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(toml_string(item) for item in value) + "]"
    raise TypeError(f"the entry holds a {type(value).__name__}, which this module does not write")


def _entry_value(value: Any) -> Any:
    """``value`` as ``tomllib`` reads its rendering back."""
    return list(value) if isinstance(value, tuple) else value


def render_entry(entry: Mapping[str, Any]) -> str:
    """The ``[mcp_servers.openphysics]`` table for ``entry``, LF-terminated.

    The header, then one ``key = value`` line for each item of ``entry`` in
    its order: a string through :func:`toml_string`, a list of strings as
    ``[a, b]`` with each item through it, a boolean as ``true`` or
    ``false``. Raises ``TypeError`` for a value of any other kind.
    """
    lines = ["[mcp_servers.openphysics]"]
    lines.extend(f"{key} = {_render_value(value)}" for key, value in entry.items())
    return "\n".join(lines) + "\n"


def _render_inline_entry(entry: Mapping[str, Any]) -> str:
    """``entry`` as one inline table, for the hand edit inside an inline
    ``mcp_servers``."""
    if not entry:
        return "{}"
    items = ", ".join(f"{key} = {_render_value(value)}" for key, value in entry.items())
    return "{ " + items + " }"


def render_hook_block(event: str, matcher: str, command: str) -> str:
    """One hook group, LF-terminated: ``[[hooks.<event>]]`` with its
    ``matcher``, a blank line, and the ``[[hooks.<event>.hooks]]`` handler
    table with ``type = "command"`` and ``command``."""
    return (
        f"[[hooks.{event}]]\n"
        f"matcher = {toml_string(matcher)}\n"
        "\n"
        + _render_handler_table(event, command)
    )


def _render_handler_table(event: str, command: str) -> str:
    """The handler table of a hook block, LF-terminated."""
    return (
        f"[[hooks.{event}.hooks]]\n"
        'type = "command"\n'
        f"command = {toml_string(command)}\n"
    )


def _render_markers_value(markers: Sequence[str]) -> str:
    return "[" + ", ".join(toml_string(marker) for marker in markers) + "]"


def render_markers_line(markers: Sequence[str]) -> str:
    """``project_root_markers = [a, b]``, LF-terminated, each marker through
    :func:`toml_string`."""
    return f"{_MARKERS_KEY} = {_render_markers_value(markers)}\n"


# --- the work budget and the splitter ------------------------------------------


class _TooLong(Exception):
    """The work budget is spent."""


class _Unsplittable(Exception):
    """No run of lines from a statement's first line parses."""

    def __init__(self, error: Exception | None) -> None:
        super().__init__(str(error) if error is not None else "no statement ends")
        self.error = error


class WorkBudget:
    """The characters one call may hand to ``tomllib`` for one text.

    The limit is :data:`BUDGET_FACTOR` times the text's size in bytes plus
    :data:`BUDGET_CONSTANT`, read when the budget is made. ``count`` is what
    was handed so far. A budget belongs to the call that made it and is
    passed down inside it.
    """

    def __init__(self, text: str) -> None:
        self.size = len(text.encode("utf-8", "surrogatepass"))
        self.limit = BUDGET_FACTOR * self.size + BUDGET_CONSTANT
        self.count = 0

    def spend(self, chunk: str) -> None:
        self.count += len(chunk)
        if self.count > self.limit:
            raise _TooLong


@dataclass(frozen=True)
class Statement:
    """One statement of a text, as :func:`split` found it.

    ``start`` and ``end`` are its character span, line terminators
    included. ``kind`` is ``blank``, ``comment``, ``table``,
    ``array_table`` or ``pair``, and ``parsed`` is ``tomllib``'s parse of
    the statement alone. ``table`` is the key path of the table it sits in:
    for a header, the table it opens; otherwise the last header before it,
    ``()`` before any. A pair also carries ``key``, its key as written
    relative to that table, and ``leaves``, the absolute key paths of its
    leaves (a leaf is a value that is not a non-empty table).
    """

    start: int
    end: int
    kind: str
    parsed: dict[str, Any]
    table: tuple[str, ...]
    key: tuple[str, ...] | None = None
    leaves: tuple[tuple[str, ...], ...] = ()


_LINE = re.compile(r"[^\n]*\n|[^\n]+\Z")
_CLOSERS = ('"""', "'''", "]", "}")
_HEADER_KINDS = ("table", "array_table")


def _chain(parsed: Any) -> tuple[str, ...]:
    """The keys of a run of single-key tables from ``parsed`` down."""
    path: list[str] = []
    while isinstance(parsed, dict) and len(parsed) == 1:
        ((key, parsed),) = parsed.items()
        path.append(key)
    return tuple(path)


def _leaves(parsed: dict[str, Any]) -> list[tuple[str, ...]]:
    """The key paths, in order, of the values in ``parsed`` that are not
    non-empty tables."""
    found: list[tuple[str, ...]] = []
    stack = [((key,), value) for key, value in reversed(list(parsed.items()))]
    while stack:
        prefix, value = stack.pop()
        if isinstance(value, dict) and value:
            stack.extend(
                ((*prefix, key), item) for key, item in reversed(list(value.items()))
            )
        else:
            found.append(prefix)
    return found


def _key_as_written(line: str, budget: WorkBudget) -> tuple[tuple[str, ...], int] | None:
    """The key of the pair ``line`` begins, and where its ``=`` stands.

    The key path of the shortest prefix of ``line``, cut before an ``=``,
    for which ``<prefix> = 0`` parses; ``None`` when no prefix does.
    """
    start = 0
    while True:
        cut = line.find("=", start)
        if cut < 0:
            return None
        probe = line[:cut] + " = 0"
        budget.spend(probe)
        try:
            parsed = tomllib.loads(probe)
        except tomllib.TOMLDecodeError:
            start = cut + 1
            continue
        return _chain(parsed), cut


def _split(text: str, budget: WorkBudget) -> list[Statement]:
    bounds = [(match.start(), match.end()) for match in _LINE.finditer(text)]
    statements: list[Statement] = []
    table: tuple[str, ...] = ()
    index = 0
    while index < len(bounds):
        first = text[bounds[index][0] : bounds[index][1]]
        last = index
        keyed: tuple[tuple[str, ...], int] | None = None
        asked = False
        delimiter: str | None = None
        error: Exception | None = None
        while True:
            line = text[bounds[last][0] : bounds[last][1]]
            if last == index:
                attempt = True
            elif delimiter is not None:
                attempt = delimiter in line
            else:
                attempt = any(closer in line for closer in _CLOSERS)
            if attempt:
                chunk = text[bounds[index][0] : bounds[last][1]]
                budget.spend(chunk)
                try:
                    parsed = tomllib.loads(chunk)
                    break
                except tomllib.TOMLDecodeError as exc:
                    error = exc
                    if last == index:
                        keyed = _key_as_written(first, budget)
                        asked = True
                        if keyed is not None:
                            rest = first[keyed[1] + 1 :].lstrip(" \t")
                            if rest.startswith('"""'):
                                delimiter = '"""'
                            elif rest.startswith("'''"):
                                delimiter = "'''"
                except (ValueError, RecursionError) as exc:
                    # A chunk tomllib cannot read for its own limits (an
                    # integer too long, nesting too deep): the text does not
                    # split.
                    raise _Unsplittable(exc) from None
            last += 1
            if last >= len(bounds):
                raise _Unsplittable(error)
        head = first.lstrip(" \t")
        start, end = bounds[index][0], bounds[last][1]
        if not parsed:
            kind = "comment" if head.startswith("#") else "blank"
            statements.append(Statement(start, end, kind, parsed, table))
        elif head.startswith("[["):
            table = _chain(parsed)
            statements.append(Statement(start, end, "array_table", parsed, table))
        elif head.startswith("["):
            table = _chain(parsed)
            statements.append(Statement(start, end, "table", parsed, table))
        else:
            if not asked:
                keyed = _key_as_written(first, budget)
            if keyed is None:
                raise _Unsplittable(None)
            leaves = tuple((*table, *leaf) for leaf in _leaves(parsed))
            statements.append(
                Statement(start, end, "pair", parsed, table, keyed[0], leaves)
            )
        index = last + 1
    return statements


def split(
    text: str,
    *,
    budget: WorkBudget | None = None,
    path: str | os.PathLike[str] = _TEXT_PATH,
) -> list[Statement]:
    """The statements of ``text``, in order, covering it whole.

    A statement is the shortest run of whole lines, from its first line,
    that ``tomllib`` parses as a document of its own. Lines end at ``\\n``
    only. A parse is attempted for a one-line chunk and thereafter only when
    the added line holds a triple quote, ``]`` or ``}``; for a pair whose
    value begins with a triple quote, only when it holds that triple quote.

    ``budget`` counts the characters handed to ``tomllib``, here and in the
    reading of each pair's key; one is made for ``text`` when none is given.
    Raises :class:`CodexTomlRefused` and nothing else, whatever it is given:
    ``long_key``, and ``too_long`` for a line of too many dots, from the
    cost guard, which reads the text before any of it reaches ``tomllib``
    (:func:`parse_toml_text`); ``too_long`` once the budget is spent;
    ``invalid`` for a text that does not split; and ``readback``, with the
    exception as its ``__cause__``, for any other failure. ``path`` is what a
    refusal names.
    """
    try:
        _guard_key_lengths(text, path)
        work = budget if budget is not None else WorkBudget(text)
        return _split(text, work)
    except CodexTomlRefused:
        raise
    except _TooLong:
        raise _refused("too_long", path) from None
    except _Unsplittable as exc:
        raise _refused("invalid", path, error=exc) from None
    except Exception as exc:
        raise _refused("readback", path) from exc


# --- comparing documents -------------------------------------------------------


_MISSING = object()


def _same(left: Any, right: Any) -> bool:
    """Whether two parsed TOML values are the same value, without recursion.

    Types are kept apart (``1``, ``1.0`` and ``true`` differ) and a NaN is
    the same as a NaN.
    """
    pending = [(left, right)]
    while pending:
        first, second = pending.pop()
        if type(first) is not type(second):
            return False
        if isinstance(first, dict):
            if first.keys() != second.keys():
                return False
            pending.extend((first[key], second[key]) for key in first)
        elif isinstance(first, list):
            if len(first) != len(second):
                return False
            pending.extend(zip(first, second))
        elif isinstance(first, float) and first != first:
            if second == second:
                return False
        elif first != second:
            return False
    return True


def _without_empty(document: dict[str, Any], paths: Sequence[tuple[str, ...]]) -> dict[str, Any]:
    """``document`` with an empty table or array at each of ``paths`` taken
    out, the paths taken in order (deepest first)."""
    result = document
    for path in paths:
        parents = [result]
        node: Any = result
        for key in path[:-1]:
            node = node.get(key) if isinstance(node, dict) else None
            if not isinstance(node, dict):
                break
            parents.append(node)
        else:
            value = node.get(path[-1], _MISSING) if isinstance(node, dict) else _MISSING
            if isinstance(value, (dict, list)) and not value:
                copies = [dict(parent) for parent in parents]
                del copies[-1][path[-1]]
                for depth in range(len(copies) - 1, 0, -1):
                    copies[depth - 1][path[depth - 1]] = copies[depth]
                result = copies[0]
    return result


# --- plans ---------------------------------------------------------------------


@dataclass
class _Plan:
    """What an operation makes of a text: the statements to delete, the
    texts to put in before a statement (LF-terminated, by its index), and
    the texts to append at the end."""

    deleted: set[int] = field(default_factory=set)
    inserted: dict[int, str] = field(default_factory=dict)
    appended: list[str] = field(default_factory=list)


@dataclass
class _Planned:
    """A plan, the document it must read back as, and the paths at which an
    empty table or array counts as absent."""

    plan: _Plan
    intended: dict[str, Any]
    absent: tuple[tuple[str, ...], ...] = ()


def _take_span(
    plan: _Plan,
    statements: Sequence[Statement],
    indices: Sequence[int],
    replacement: str | None,
) -> None:
    """Delete one span of ours, and put ``replacement`` where its first
    statement stood.

    The blank lines between two of the span's statements go with it when
    nothing else stands between those two; where nothing replaces the span,
    the blank lines that directly follow it go too.
    """
    ordered = sorted(indices)
    plan.deleted.update(ordered)
    for before, after in zip(ordered, ordered[1:]):
        gap = range(before + 1, after)
        if all(statements[index].kind == "blank" for index in gap):
            plan.deleted.update(gap)
    if replacement is not None:
        plan.inserted[ordered[0]] = replacement
        return
    index = ordered[-1] + 1
    while index < len(statements) and statements[index].kind == "blank":
        plan.deleted.add(index)
        index += 1


def _runs(statements: Sequence[Statement], ours: set[int]) -> list[list[int]]:
    """The statements of ours grouped into runs that nothing but blank lines
    and comment lines separate."""
    runs: list[list[int]] = []
    current: list[int] = []
    for index, statement in enumerate(statements):
        if index in ours:
            current.append(index)
        elif statement.kind not in ("blank", "comment") and current:
            runs.append(current)
            current = []
    if current:
        runs.append(current)
    return runs


def _newline(text: str) -> str:
    """The text's own line ending: its first one, ``\\n`` when it has none."""
    index = text.find("\n")
    if index > 0 and text[index - 1] == "\r":
        return "\r\n"
    return "\n"


def _last_line_blank(text: str) -> bool:
    """Whether ``text``, which ends in a newline, ends in a line that is
    empty or holds only spaces and tabs."""
    body = text[:-1]
    if body.endswith("\r"):
        body = body[:-1]
    line = body[body.rfind("\n") + 1 :]
    return all(character in " \t" for character in line)


def _splice(
    text: str, statements: Sequence[Statement], plan: _Plan, newline: str
) -> tuple[str, list[tuple[int, int]]]:
    """The text ``plan`` makes of ``text``, and the spans of the new text
    that the plan put in."""
    pieces: list[str] = []
    spans: list[tuple[int, int]] = []
    length = 0
    for index, statement in enumerate(statements):
        if index in plan.inserted:
            piece = plan.inserted[index].replace("\n", newline)
            spans.append((length, length + len(piece)))
            pieces.append(piece)
            length += len(piece)
        if index not in plan.deleted:
            piece = text[statement.start : statement.end]
            pieces.append(piece)
            length += len(piece)
    body = "".join(pieces)
    if plan.appended:
        lead = ""
        if body:
            if not body.endswith("\n"):
                lead = newline
            if not _last_line_blank(body + lead):
                lead += newline
        blocks = "\n".join(plan.appended).replace("\n", newline)
        start = len(body) + len(lead)
        spans.append((start, start + len(blocks)))
        body = body + lead + blocks
    return body, spans


def _without_terminator(piece: str) -> str:
    if piece.endswith("\n"):
        piece = piece[:-1]
        if piece.endswith("\r"):
            piece = piece[:-1]
    return piece


# --- the operations --------------------------------------------------------------


@dataclass
class _Context:
    text: str
    parsed: dict[str, Any]
    statements: list[Statement]
    path: str | os.PathLike[str]


class _Operation:
    """One of the four operations with its values."""

    def nothing_to_do(self, parsed: dict[str, Any]) -> bool:
        raise NotImplementedError

    def shape(self, parsed: dict[str, Any]) -> str | None:
        return None

    def plan(self, context: _Context) -> _Planned:
        raise NotImplementedError

    def hand_edit(self, parsed: dict[str, Any]) -> str | None:
        raise NotImplementedError


def _at_or_below(path: Sequence[str], prefix: Sequence[str]) -> bool:
    return tuple(path[: len(prefix)]) == tuple(prefix)


def _is_bare_key(key: str) -> bool:
    return bool(key) and all(character in _BARE_KEY for character in key)


def _entry_values(entry: Any) -> dict[str, Any]:
    """A copy of ``entry``, its lists copied too, checked: a non-empty mapping
    of bare keys (``A-Za-z0-9_-``) to strings, lists or tuples of strings, or
    booleans. Raises ``TypeError`` for a value of another kind and
    ``ValueError`` for an empty entry or a key that is not a bare key."""
    if not isinstance(entry, Mapping):
        raise TypeError(f"the entry is a mapping, not {type(entry).__name__}")
    if not entry:
        raise ValueError("the entry is a non-empty mapping")
    values: dict[str, Any] = {}
    for key, value in entry.items():
        if not isinstance(key, str):
            raise TypeError(f"an entry key is a str, not {type(key).__name__}")
        if not _is_bare_key(key):
            raise ValueError(f"an entry key is a bare key (A-Za-z0-9_-), not {key!r}")
        if isinstance(value, (list, tuple)):
            for item in value:
                if not isinstance(item, str):
                    raise TypeError(
                        f"the entry's {key} holds a {type(item).__name__}, not a str"
                    )
            values[key] = list(value)
        elif isinstance(value, (str, bool)):
            values[key] = value
        else:
            raise TypeError(
                f"the entry's {key} is a {type(value).__name__}, which this module does not write"
            )
    return values


def _marker_values(markers: Any) -> list[str]:
    """A copy of ``markers``, checked: a non-empty iterable of non-empty
    strings in the caller's order, so not a string, a mapping or a set.
    Raises ``TypeError`` or ``ValueError`` otherwise."""
    if isinstance(markers, _NOT_A_SEQUENCE) or not isinstance(markers, Iterable):
        raise TypeError(f"the markers are a sequence of str, not {type(markers).__name__}")
    values = list(markers)
    if not values:
        raise ValueError("the markers are a non-empty sequence")
    for marker in values:
        if not isinstance(marker, str):
            raise TypeError(f"a marker is a str, not {type(marker).__name__}")
        if not marker:
            raise ValueError("a marker is a non-empty str")
    return values


#: What is not taken for a sequence of values: a string is one value, and a
#: mapping or a set has no order of the caller's.
_NOT_A_SEQUENCE = (str, bytes, bytearray, Mapping, set, frozenset)


def _owned_keys(owned: Any, entry: Mapping[str, Any]) -> tuple[str, ...]:
    """A copy of ``owned``, the keys of the entry the caller owns, checked:
    an iterable of bare keys (``A-Za-z0-9_-``) in the caller's order, so not
    a string, a mapping or a set, that holds every key of ``entry``. ``None``
    is the entry's own keys. Raises ``TypeError`` or ``ValueError``
    otherwise."""
    if owned is None:
        return tuple(entry)
    if isinstance(owned, _NOT_A_SEQUENCE) or not isinstance(owned, Iterable):
        raise TypeError(f"the owned keys are a sequence of str, not {type(owned).__name__}")
    keys = tuple(owned)
    for key in keys:
        if not isinstance(key, str):
            raise TypeError(f"an owned key is a str, not {type(key).__name__}")
        if not _is_bare_key(key):
            raise ValueError(f"an owned key is a bare key (A-Za-z0-9_-), not {key!r}")
    for key in entry:
        if key not in keys:
            raise ValueError(
                f"the owned keys hold every key of the entry, and {key!r} is not among them"
            )
    return keys


def _owned(statements: Sequence[Statement], path: tuple[str, ...]) -> set[int]:
    """The statements at or below ``path``: the headers at or below it with
    their pairs, and every other pair all of whose leaves lie at or below
    it."""
    ours: set[int] = set()
    under_ours = False
    for index, statement in enumerate(statements):
        if statement.kind in _HEADER_KINDS:
            under_ours = _at_or_below(statement.table, path)
            if under_ours:
                ours.add(index)
        elif statement.kind == "pair" and (
            under_ours or all(_at_or_below(leaf, path) for leaf in statement.leaves)
        ):
            ours.add(index)
    return ours


def _under_any(path: Sequence[str], prefixes: Sequence[tuple[str, ...]]) -> bool:
    return any(_at_or_below(path, prefix) for prefix in prefixes)


def _owned_under(statements: Sequence[Statement], paths: Sequence[tuple[str, ...]]) -> set[int]:
    """The statements at or below one of ``paths``, wherever they stand: the
    headers at or below one with their pairs, and every other pair each of
    whose leaves lies at or below one."""
    ours: set[int] = set()
    under_ours = False
    for index, statement in enumerate(statements):
        if statement.kind in _HEADER_KINDS:
            under_ours = _under_any(statement.table, paths)
            if under_ours:
                ours.add(index)
        elif statement.kind == "pair" and (
            under_ours or all(_under_any(leaf, paths) for leaf in statement.leaves)
        ):
            ours.add(index)
    return ours


class _McpEntry(_Operation):
    """Operations 1 and 2: the ``mcp_servers.openphysics`` entry set to
    ``entry``, or removed.

    A setting owns the keys ``owned`` of the entry, ``entry``'s among them.
    An entry the parse holds as a table that holds a key beside the owned
    ones holds a person's key, and is merged: the
    statements of the owned keys are rewritten and every other statement
    stays. Any other entry, or none, is replaced whole."""

    def __init__(
        self,
        entry: dict[str, Any],
        *,
        owned: tuple[str, ...] = (),
        removing: bool = False,
    ) -> None:
        self.entry = entry
        self.owned = owned
        self.removing = removing

    @classmethod
    def setting(cls, entry: Any, owned: Any = None) -> "_McpEntry":
        values = _entry_values(entry)
        return cls(values, owned=_owned_keys(owned, values))

    @classmethod
    def removal(cls) -> "_McpEntry":
        return cls({}, removing=True)

    def values(self) -> tuple[Any, ...]:
        if self.removing:
            return ()
        return (
            MappingProxyType(
                {key: tuple(value) if isinstance(value, list) else value for key, value in self.entry.items()}
            ),
            self.owned,
        )

    def _intended_entry(self) -> dict[str, Any]:
        return {key: _entry_value(value) for key, value in self.entry.items()}

    @staticmethod
    def _current(parsed: dict[str, Any]) -> Any:
        """The entry the parse holds, :data:`_MISSING` for none."""
        servers = parsed.get("mcp_servers")
        if not isinstance(servers, dict):
            return _MISSING
        return servers.get("openphysics", _MISSING)

    def _merging(self, parsed: dict[str, Any]) -> bool:
        """Whether the parse holds the entry as a table that holds a key that
        is not an owned key: a person's."""
        if self.removing:
            return False
        current = self._current(parsed)
        return isinstance(current, dict) and any(key not in self.owned for key in current)

    def nothing_to_do(self, parsed: dict[str, Any]) -> bool:
        current = self._current(parsed)
        if self.removing:
            return current is _MISSING
        if current is _MISSING:
            return False
        intended = self._intended_entry()
        if isinstance(current, dict):
            return all(
                key in current and _same(current[key], value) for key, value in intended.items()
            ) and not any(key in current for key in self.owned if key not in intended)
        return _same(current, intended)

    def shape(self, parsed: dict[str, Any]) -> str | None:
        if "mcp_servers" in parsed and not isinstance(parsed["mcp_servers"], dict):
            return "mcp_servers"
        return None

    def hand_edit(self, parsed: dict[str, Any]) -> str | None:
        if self.removing:
            return _HAND_REMOVE_ENTRY
        if self._merging(parsed):
            return self._keys_hand_edit(parsed)
        table = render_entry(self.entry).rstrip("\n")
        return f"{_HAND_REPLACE_ENTRY}\n{table}"

    def _inline_hand_edit(self) -> str:
        return f"{_HAND_INLINE_ENTRY}\n{_render_inline_entry(self.entry)}"

    def _keys_hand_edit(self, parsed: dict[str, Any]) -> str:
        """The hand edit of an entry that holds a person's key: the keys meant,
        each as the table holds it, then the removal of each owned key that is
        not meant and stands in the entry."""
        current = self._current(parsed)
        lines = [_HAND_SET_KEYS, *render_entry(self.entry).rstrip("\n").split("\n")[1:]]
        lines.extend(
            _HAND_ALSO_REMOVE.format(key=key)
            for key in dict.fromkeys(self.owned)
            if key not in self.entry and isinstance(current, dict) and key in current
        )
        return "\n".join(lines)

    def plan(self, context: _Context) -> _Planned:
        statements = context.statements
        ours = _owned(statements, _ENTRY_PATH)
        merging = self._merging(context.parsed)
        for index, statement in enumerate(statements):
            if (
                index not in ours
                and statement.kind == "pair"
                and statement.table == ()
                and statement.key == ("mcp_servers",)
                and isinstance(statement.parsed.get("mcp_servers"), dict)
            ):
                if "openphysics" in statement.parsed["mcp_servers"]:
                    if self.removing:
                        hand_edit = _HAND_REMOVE_ENTRY
                    elif merging:
                        hand_edit = self._keys_hand_edit(context.parsed)
                    else:
                        hand_edit = self._inline_hand_edit()
                    raise _refused("shared_value", context.path, hand_edit=hand_edit)
                if not self.removing:
                    raise _refused(
                        "inline_container", context.path, hand_edit=self._inline_hand_edit()
                    )
        if merging:
            return self._merge(context)
        if self.removing:
            ours |= self._emptied_headers(statements, ours)
        plan = _Plan()
        target: int | None = None
        if not self.removing:
            target = next(
                (
                    index
                    for index in sorted(ours)
                    if statements[index].kind == "table"
                    and statements[index].table == _ENTRY_PATH
                ),
                None,
            )
        for run in _runs(statements, ours):
            replacement = None
            if target is not None and run[0] <= target <= run[-1]:
                replacement = render_entry(self.entry)
            _take_span(plan, statements, run, replacement)
        if not self.removing and target is None:
            plan.appended.append(render_entry(self.entry))
        intended = dict(context.parsed)
        servers = context.parsed.get("mcp_servers")
        servers = dict(servers) if isinstance(servers, dict) else {}
        if self.removing:
            servers.pop("openphysics", None)
        else:
            servers["openphysics"] = self._intended_entry()
        intended["mcp_servers"] = servers
        return _Planned(plan, intended, (("mcp_servers",),))

    def _merge(self, context: _Context) -> _Planned:
        """The plan for an entry that holds a person's key.

        Ours is every statement at or below an owned key of the entry, wherever
        it stands; under the ``[mcp_servers.openphysics]`` header, each pair
        whose key's first part is an owned key. A pair outside the tables at or
        below the entry that holds a leaf of the entry that is not ours is
        refused as ``shape``. Every statement of ours goes, and no blank line
        with it. The lines of the keys meant go in together: at the first pair
        of ours under the header whose key is an owned key alone; else directly
        before the statement after the header; else, where the header ends the
        file, as appended text; and where there is no header, as the whole
        table, appended."""
        statements = context.statements
        paths = [(*_ENTRY_PATH, key) for key in self.owned]
        ours = _owned_under(statements, paths)
        for index, statement in enumerate(statements):
            if (
                statement.kind == "pair"
                and index not in ours
                and not _at_or_below(statement.table, _ENTRY_PATH)
                and any(
                    _at_or_below(leaf, _ENTRY_PATH) and not _under_any(leaf, paths)
                    for leaf in statement.leaves
                )
            ):
                raise _refused(
                    "shape",
                    context.path,
                    key="mcp_servers.openphysics",
                    hand_edit=self._keys_hand_edit(context.parsed),
                )
        plan = _Plan()
        plan.deleted.update(ours)
        lines = render_entry(self.entry).split("\n", 1)[1]
        header = next(
            (
                index
                for index, statement in enumerate(statements)
                if statement.kind == "table" and statement.table == _ENTRY_PATH
            ),
            None,
        )
        first = next(
            (
                index
                for index in sorted(ours)
                if statements[index].kind == "pair"
                and statements[index].table == _ENTRY_PATH
                and statements[index].key is not None
                and len(statements[index].key) == 1
                and statements[index].key[0] in self.owned
            ),
            None,
        )
        if first is not None:
            plan.inserted[first] = lines
        elif header is not None and header + 1 < len(statements):
            plan.inserted[header + 1] = lines
        elif header is not None:
            plan.appended.append(lines)
        else:
            plan.appended.append(render_entry(self.entry))
        intended = dict(context.parsed)
        servers = dict(context.parsed["mcp_servers"])
        entry = dict(servers["openphysics"])
        meant = self._intended_entry()
        for key in self.owned:
            if key in meant:
                entry[key] = meant[key]
            else:
                entry.pop(key, None)
        servers["openphysics"] = entry
        intended["mcp_servers"] = servers
        return _Planned(plan, intended, (("mcp_servers",),))

    @staticmethod
    def _emptied_headers(statements: Sequence[Statement], ours: set[int]) -> set[int]:
        """The ``[mcp_servers]`` headers followed by nothing but blank lines,
        up to the next header or the end, once ours are gone."""
        emptied: set[int] = set()
        for index, statement in enumerate(statements):
            if statement.kind != "table" or statement.table != ("mcp_servers",):
                continue
            following = index + 1
            while following < len(statements) and statements[following].kind not in _HEADER_KINDS:
                if following not in ours and statements[following].kind != "blank":
                    break
                following += 1
            else:
                emptied.add(index)
        return emptied


class _Markers(_Operation):
    """Operation 3: the root table's ``project_root_markers`` set to
    ``markers``."""

    def __init__(self, markers: list[str]) -> None:
        self.markers = markers

    @classmethod
    def setting(cls, markers: Any) -> "_Markers":
        return cls(_marker_values(markers))

    def values(self) -> tuple[Any, ...]:
        return (tuple(self.markers),)

    def nothing_to_do(self, parsed: dict[str, Any]) -> bool:
        return _MARKERS_KEY in parsed and _same(parsed[_MARKERS_KEY], self.markers)

    def hand_edit(self, parsed: dict[str, Any]) -> str | None:
        return _HAND_MARKERS.format(value=_render_markers_value(self.markers))

    def plan(self, context: _Context) -> _Planned:
        """Everything at or below ``project_root_markers`` is ours. The line
        replaces the span that holds the first root pair of ours, or goes in
        as the file's first line; the rest goes."""
        statements = context.statements
        line = render_markers_line(self.markers)
        ours = _owned(statements, (_MARKERS_KEY,))
        target = next(
            (
                index
                for index in sorted(ours)
                if statements[index].kind == "pair" and statements[index].table == ()
            ),
            None,
        )
        plan = _Plan()
        for run in _runs(statements, ours):
            replacement = line if target is not None and run[0] <= target <= run[-1] else None
            _take_span(plan, statements, run, replacement)
        if target is None:
            if statements:
                plan.inserted[0] = line
            else:
                plan.appended.append(line)
        intended = dict(context.parsed)
        intended[_MARKERS_KEY] = list(self.markers)
        return _Planned(plan, intended)


@dataclass(frozen=True)
class _Hook:
    event: str
    matcher: str
    command: str

    @property
    def module(self) -> str | None:
        return _module_of_command(self.command)


def _module_of_command(command: str) -> str | None:
    """The hook module a command names after ``-m openphysics.hooks.``, the
    name ending at a space or at the end of the string."""
    at = command.find(_HOOK_MARKER)
    if at < 0:
        return None
    start = at + len("-m ")
    end = command.find(" ", start)
    return command[start:] if end < 0 else command[start:end]


def _module_of(handler: Any) -> str | None:
    """The module of a handler of ours, ``None`` for any other handler."""
    if not isinstance(handler, dict):
        return None
    command = handler.get("command")
    if not isinstance(command, str):
        return None
    return _module_of_command(command)


@dataclass
class _Group:
    event: str
    index: int
    matcher: Any
    handlers: list[tuple[int, str | None]]

    @property
    def ours(self) -> bool:
        modules = {module for _, module in self.handlers}
        return bool(self.handlers) and None not in modules and len(modules) == 1

    @property
    def module(self) -> str | None:
        return self.handlers[0][1] if self.ours else None


@dataclass
class _HookReading:
    """What the parse says about the hooks: every group, every handler of
    ours, which intended hooks stand and on which handler."""

    events: dict[str, Any]
    groups: dict[tuple[str, int], _Group]
    ours: list[tuple[str, int, int, str]]
    standing: list[tuple[str, int, int] | None]

    @property
    def kept(self) -> set[tuple[str, int, int]]:
        return {where for where in self.standing if where is not None}

    def stale(self) -> list[tuple[str, int, int, str]]:
        kept = self.kept
        return [handler for handler in self.ours if handler[:3] not in kept]


def _matcher_is(matcher: Any, intended: str) -> bool:
    return isinstance(matcher, str) and matcher == intended


def _read_hooks(parsed: dict[str, Any], hooks: Sequence[_Hook]) -> _HookReading:
    table = parsed.get("hooks")
    events = table if isinstance(table, dict) else {}
    groups: dict[tuple[str, int], _Group] = {}
    ours: list[tuple[str, int, int, str]] = []
    for event, value in events.items():
        if not isinstance(value, list):
            continue
        for index, group in enumerate(value):
            if not isinstance(group, dict):
                continue
            handlers = group.get("hooks")
            entries: list[tuple[int, str | None]] = []
            if isinstance(handlers, list):
                for position, handler in enumerate(handlers):
                    module = _module_of(handler)
                    entries.append((position, module))
                    if module is not None:
                        ours.append((event, index, position, module))
            groups[(event, index)] = _Group(
                event, index, group.get("matcher", _MISSING), entries
            )
    standing: list[tuple[str, int, int] | None] = []
    for hook in hooks:
        found = None
        value = events.get(hook.event)
        if isinstance(value, list):
            for index, group in enumerate(value):
                if not isinstance(group, dict) or not _matcher_is(
                    group.get("matcher"), hook.matcher
                ):
                    continue
                handlers = group.get("hooks")
                if not isinstance(handlers, list):
                    continue
                for position, handler in enumerate(handlers):
                    if (
                        isinstance(handler, dict)
                        and handler.get("type") == "command"
                        and isinstance(handler.get("command"), str)
                        and handler["command"] == hook.command
                    ):
                        found = (hook.event, index, position)
                        break
                if found is not None:
                    break
        standing.append(found)
    return _HookReading(events, groups, ours, standing)


def _handler_line(event: str, matcher: Any, command: str) -> str:
    shown = matcher if isinstance(matcher, str) else ("" if matcher is _MISSING else str(matcher))
    return _HAND_HANDLER_LINE.format(event=event, matcher=toml_string(shown), command=command)


def _blocks_text(hooks: Iterable[_Hook]) -> str:
    return "\n".join(
        render_hook_block(hook.event, hook.matcher, hook.command) for hook in hooks
    ).rstrip("\n")


@dataclass
class _HookStatements:
    """Where the groups and handler tables of the header-declared events
    stand among the statements."""

    declared: set[str]
    groups: dict[tuple[str, int], list[int]]
    handlers: dict[tuple[str, int, int], list[int]]
    inline: set[tuple[str, int]]
    #: The header of each table under a group that is not one of its
    #: handler tables (``[hooks.<event>.extra]``, a table under a handler).
    foreign: dict[tuple[str, int], list[int]] = field(default_factory=dict)


class _Mismatch(Exception):
    """The statements and the parse disagree about the hooks."""


def _hook_statements(statements: Sequence[Statement]) -> _HookStatements:
    declared: set[str] = set()
    groups: dict[tuple[str, int], list[int]] = {}
    handlers: dict[tuple[str, int, int], list[int]] = {}
    inline: set[tuple[str, int]] = set()
    foreign: dict[tuple[str, int], list[int]] = {}
    group_count: dict[str, int] = {}
    handler_count: dict[tuple[str, int], int] = {}
    last_group: dict[str, tuple[str, int]] = {}
    owner: tuple[str, Any] | None = None
    for index, statement in enumerate(statements):
        path = statement.table
        if statement.kind in _HEADER_KINDS:
            owner = None
            if (
                len(path) >= 3
                and path[0] == "hooks"
                and path[1] in last_group
                and not (statement.kind == "array_table" and len(path) == 3 and path[2] == "hooks")
            ):
                foreign.setdefault(last_group[path[1]], []).append(index)
                continue
            if statement.kind != "array_table" or not path or path[0] != "hooks":
                continue
            if len(path) == 2:
                event = path[1]
                declared.add(event)
                number = group_count.get(event, 0)
                group_count[event] = number + 1
                group = (event, number)
                groups[group] = [index]
                last_group[event] = group
                owner = ("group", group)
            elif len(path) == 3 and path[2] == "hooks" and path[1] in last_group:
                group = last_group[path[1]]
                number = handler_count.get(group, 0)
                handler_count[group] = number + 1
                handler = (*group, number)
                handlers[handler] = [index]
                owner = ("handler", handler)
        elif statement.kind == "pair" and owner is not None:
            kind, where = owner
            if kind == "group":
                groups[where].append(index)
                if statement.key == ("hooks",):
                    inline.add(where)
            else:
                handlers[where].append(index)
    return _HookStatements(declared, groups, handlers, inline, foreign)


def _hook_values(hooks: Any) -> list[_Hook]:
    """A copy of ``hooks``, checked: an iterable, in the caller's order (so
    not a set), of ``(event, matcher, command)`` triples of strings whose
    event is a bare key and whose command holds ``-m openphysics.hooks.``, no
    two of one event and one module. Raises ``TypeError`` or ``ValueError``
    otherwise."""
    if isinstance(hooks, _NOT_A_SEQUENCE) or not isinstance(hooks, Iterable):
        raise TypeError(f"the hooks are an iterable of triples, not {type(hooks).__name__}")
    values: list[_Hook] = []
    for hook in hooks:
        if isinstance(hook, (str, bytes, bytearray)) or not isinstance(hook, Sequence):
            raise TypeError(f"a hook is an (event, matcher, command) triple, not {type(hook).__name__}")
        if len(hook) != 3:
            raise ValueError(f"a hook is an (event, matcher, command) triple, not {len(hook)} values")
        for part in hook:
            if not isinstance(part, str):
                raise TypeError(f"a hook's event, matcher and command are str, not {type(part).__name__}")
        event, matcher, command = hook
        if not _is_bare_key(event):
            raise ValueError(f"a hook's event is a bare key (A-Za-z0-9_-), not {event!r}")
        if _module_of_command(command) is None:
            raise ValueError(f"a hook's command must hold {_HOOK_MARKER!r}, and {command!r} does not")
        fresh = _Hook(event, matcher, command)
        if fresh in values:
            raise ValueError(f"a hook is listed once, and {tuple(hook)!r} is listed twice")
        if any(other.event == event and other.module == fresh.module for other in values):
            raise ValueError(
                f"a hook's event and module are listed once, and {event!r} with "
                f"{fresh.module!r} is listed twice"
            )
        values.append(fresh)
    return values


class _HookTables(_Operation):
    """Operation 4: the OpenPhysics hook tables set to ``hooks``."""

    def __init__(self, hooks: list[_Hook]) -> None:
        self.hooks = hooks

    @classmethod
    def setting(cls, hooks: Any) -> "_HookTables":
        return cls(_hook_values(hooks))

    def values(self) -> tuple[Any, ...]:
        return (tuple((hook.event, hook.matcher, hook.command) for hook in self.hooks),)

    def nothing_to_do(self, parsed: dict[str, Any]) -> bool:
        reading = _read_hooks(parsed, self.hooks)
        if any(where is None for where in reading.standing):
            return False
        return not reading.stale()

    def shape(self, parsed: dict[str, Any]) -> str | None:
        """The first value of a kind this does not read, among ``hooks`` and
        the events it acts under: the intended hooks' events and the events
        that hold a handler of ours."""
        if "hooks" not in parsed:
            return None
        events = parsed["hooks"]
        if not isinstance(events, dict):
            return "hooks"
        acted = {hook.event for hook in self.hooks} | {
            handler[0] for handler in _read_hooks(parsed, self.hooks).ours
        }
        for event, value in events.items():
            if event not in acted or not isinstance(value, list):
                continue
            for group in value:
                if not isinstance(group, dict):
                    return f"hooks.{event}"
                if "hooks" not in group:
                    continue
                handlers = group["hooks"]
                if not isinstance(handlers, list):
                    return f"hooks.{event}.hooks"
                for handler in handlers:
                    if not isinstance(handler, dict):
                        return f"hooks.{event}.hooks"
                    if "command" in handler and not isinstance(handler["command"], str):
                        return f"hooks.{event}.hooks.command"
        return None

    def hand_edit(self, parsed: dict[str, Any]) -> str | None:
        reading = _read_hooks(parsed, self.hooks)
        missing = [hook for hook, where in zip(self.hooks, reading.standing) if where is None]
        stale = reading.stale()
        parts: list[str] = []
        if missing:
            parts.append(f"{_HAND_ADD_BLOCKS}\n{_blocks_text(missing)}")
        if stale:
            parts.append(
                _HAND_REMOVE_OLDER
                + "\n"
                + "\n".join(self._handler_lines(reading, stale))
            )
        return "\n\n".join(parts) or None

    @staticmethod
    def _handler_lines(
        reading: _HookReading, handlers: Iterable[tuple[str, int, int, str]]
    ) -> list[str]:
        lines = []
        for event, index, position, _module in handlers:
            group = reading.events[event][index]
            lines.append(
                _handler_line(
                    event, group.get("matcher", _MISSING), group["hooks"][position]["command"]
                )
            )
        return lines

    def plan(self, context: _Context) -> _Planned:
        statements = context.statements
        if any(
            statement.kind == "pair" and statement.table == () and statement.key == ("hooks",)
            for statement in statements
        ):
            raise _refused("shape", context.path, key="hooks")
        reading = _read_hooks(context.parsed, self.hooks)
        where = _hook_statements(statements)
        headers = Counter(group[0] for group in where.groups)
        for event in where.declared:
            if len(reading.events.get(event) or ()) != headers[event]:
                raise _Mismatch(event)
        tables_of: dict[tuple[str, int], list[int]] = {}
        for handler, indices in where.handlers.items():
            tables_of.setdefault(handler[:2], []).extend(indices)
        tables = Counter(handler[:2] for handler in where.handlers)
        for group_key, group in reading.groups.items():
            count = tables[group_key]
            if count and (count != len(group.handlers) or group_key in where.inline):
                raise _Mismatch(group_key)

        replaced_groups: dict[tuple[str, int], _Hook] = {}
        replaced_handlers: dict[tuple[str, int, int], _Hook] = {}
        appended: list[_Hook] = []
        for hook, standing in zip(self.hooks, reading.standing):
            if standing is not None:
                continue
            own = next(
                (
                    key
                    for key, group in reading.groups.items()
                    if key[0] == hook.event
                    and key not in replaced_groups
                    and group.ours
                    and group.module == hook.module
                ),
                None,
            )
            if own is not None:
                replaced_groups[own] = hook
                continue
            table = next(
                (
                    (key[0], key[1], position)
                    for key, group in reading.groups.items()
                    if key[0] == hook.event
                    and not group.ours
                    and _matcher_is(group.matcher, hook.matcher)
                    and key not in where.inline
                    for position, module in group.handlers
                    if module is not None
                    and module == hook.module
                    and (key[0], key[1], position) in where.handlers
                    and (key[0], key[1], position) not in replaced_handlers
                ),
                None,
            )
            if table is not None:
                replaced_handlers[table] = hook
                continue
            appended.append(hook)

        kept = reading.kept
        going = [
            handler
            for handler in reading.ours
            if handler[:3] not in kept
            and handler[:2] not in replaced_groups
            and handler[:3] not in replaced_handlers
        ]
        going_keys = {handler[:3] for handler in going}
        deleted_groups: set[tuple[str, int]] = set()
        deleted_handlers: list[tuple[str, int, int]] = []
        for event, index, position, _module in going:
            group = reading.groups[(event, index)]
            if all((event, index, other) in going_keys for other, _ in group.handlers):
                deleted_groups.add((event, index))
            else:
                deleted_handlers.append((event, index, position))
        held = sorted(
            key for key in (*replaced_groups, *deleted_groups) if where.foreign.get(key)
        )
        if held:
            raise _refused(
                "foreign_hook_table",
                context.path,
                hand_edit=self.hand_edit(context.parsed),
                event=held[0][0],
            )

        touched = (
            {key[0] for key in replaced_groups}
            | {key[0] for key in replaced_handlers}
            | {key[0] for key in deleted_groups}
            | {key[0] for key in deleted_handlers}
            | {hook.event for hook in appended}
        )
        other_form = [
            event
            for event in reading.events
            if event in touched and event not in where.declared
        ]
        missing = [hook for hook, standing in zip(self.hooks, reading.standing) if standing is None]
        if other_form:
            declares = "\n".join(_HAND_DECLARE.format(event=event) for event in other_form)
            hand_edit = declares
            if missing:
                hand_edit += f"\n\n{_HAND_THEN_ADD}\n{_blocks_text(missing)}"
            raise _refused(
                "hooks_form", context.path, hand_edit=hand_edit, event=other_form[0]
            )
        alone = set(deleted_handlers)
        inline = [
            handler
            for handler in going
            if handler[:3] in alone and handler[:2] in where.inline
        ]
        if inline:
            raise _refused(
                "inline_handler",
                context.path,
                hand_edit=_HAND_REMOVE_INLINE
                + "\n"
                + "\n".join(self._handler_lines(reading, inline)),
                event=inline[0][0],
            )

        def group_span(key: tuple[str, int]) -> list[int]:
            return where.groups[key] + tables_of.get(key, [])

        plan = _Plan()
        for key, hook in replaced_groups.items():
            _take_span(
                plan,
                statements,
                group_span(key),
                render_hook_block(hook.event, hook.matcher, hook.command),
            )
        for key, hook in replaced_handlers.items():
            _take_span(
                plan,
                statements,
                where.handlers[key],
                _render_handler_table(hook.event, hook.command),
            )
        for key in deleted_groups:
            _take_span(plan, statements, group_span(key), None)
        for key in deleted_handlers:
            _take_span(plan, statements, where.handlers[key], None)
        plan.appended.extend(
            render_hook_block(hook.event, hook.matcher, hook.command) for hook in appended
        )

        intended = dict(context.parsed)
        events = dict(reading.events)
        dropped = set(deleted_handlers)
        for event in touched:
            current = events.get(event)
            old = current if isinstance(current, list) else []
            new: list[Any] = []
            for index, group in enumerate(old):
                if (event, index) in replaced_groups:
                    new.append(_fresh_group(replaced_groups[(event, index)]))
                    continue
                if (event, index) in deleted_groups:
                    continue
                handlers = group.get("hooks") if isinstance(group, dict) else None
                if isinstance(handlers, list) and any(
                    (event, index, position) in dropped
                    or (event, index, position) in replaced_handlers
                    for position in range(len(handlers))
                ):
                    changed = []
                    for position, handler in enumerate(handlers):
                        if (event, index, position) in dropped:
                            continue
                        if (event, index, position) in replaced_handlers:
                            changed.append(
                                _fresh_handler(replaced_handlers[(event, index, position)])
                            )
                            continue
                        changed.append(handler)
                    group = dict(group)
                    group["hooks"] = changed
                new.append(group)
            new.extend(_fresh_group(hook) for hook in appended if hook.event == event)
            events[event] = new
        intended["hooks"] = events
        absent = tuple(("hooks", event) for event in sorted(touched)) + (("hooks",),)
        return _Planned(plan, intended, absent)


def _fresh_handler(hook: _Hook) -> dict[str, Any]:
    return {"type": "command", "command": hook.command}


def _fresh_group(hook: _Hook) -> dict[str, Any]:
    return {"matcher": hook.matcher, "hooks": [_fresh_handler(hook)]}


# --- the edit ------------------------------------------------------------------


_BARE_KEY = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")


def _key_parts(line: str, limit: int | None = None) -> int:
    """The number of dotted parts of the key or table header ``line``
    begins with, read as ``tomllib`` reads a key, counting stopped once it is
    past ``limit`` (:data:`KEY_PART_LIMIT` as it stands when called); ``0``
    for a line that begins with no key.

    After spaces and tabs and an optional ``[`` or ``[[`` with spaces or tabs
    after it come parts separated by a ``.`` with optional spaces or tabs on
    either side: a run of bare-key characters, a ``"basic"`` string in which
    a backslash escapes the next character, or a ``'literal'`` string. Used to
    refuse, and for nothing else."""
    if limit is None:
        limit = KEY_PART_LIMIT
    end = len(line)

    def blanks(at: int) -> int:
        while at < end and line[at] in " \t":
            at += 1
        return at

    at = blanks(0)
    for _ in range(2):
        if at < end and line[at] == "[":
            at += 1
    at = blanks(at)
    parts = 0
    while at < end and parts <= limit:
        character = line[at]
        if character in _BARE_KEY:
            while at < end and line[at] in _BARE_KEY:
                at += 1
        elif character == '"':
            at += 1
            while at < end and line[at] != '"':
                at += 2 if line[at] == "\\" else 1
            if at >= end:
                break
            at += 1
        elif character == "'":
            close = line.find("'", at + 1)
            if close < 0:
                break
            at = close + 1
        else:
            break
        parts += 1
        at = blanks(at)
        if at < end and line[at] == ".":
            at = blanks(at + 1)
        else:
            break
    return parts


def _guard_key_lengths(text: str, path: str | os.PathLike[str]) -> None:
    """The cost guard. Refuse, as ``long_key``, a text in which a line begins
    with a key or table header of more than :data:`KEY_PART_LIMIT` dotted
    parts, and as ``too_long``, one in which a line holds more than
    :data:`DOT_LIMIT` ``.`` characters, wherever they stand; a line is read for
    its key first. Neither refusal carries a hand edit: no edit an operation
    could name lifts it, only a repair of the file. Both limits are read as
    they stand when the guard runs. Lines end at ``\\n``. A
    line inside a multi-line string that begins with such dotted words, or
    holds so many dots, is refused with it."""
    key_limit, dot_limit = KEY_PART_LIMIT, DOT_LIMIT
    for line in text.split("\n"):
        if _key_parts(line, key_limit) > key_limit:
            raise _refused("long_key", path, limit=key_limit)
        if line.count(".") > dot_limit:
            raise _refused("too_long", path)


def _parse_document(text: str, path: str | os.PathLike[str]) -> dict[str, Any]:
    """``text`` parsed by ``tomllib`` once the cost guard let it through."""
    _guard_key_lengths(text, path)
    try:
        return tomllib.loads(text)
    except (tomllib.TOMLDecodeError, ValueError, RecursionError) as exc:
        raise _refused("invalid", path, error=exc) from None


def parse_toml_text(text: str, *, path: str | os.PathLike[str] = _TEXT_PATH) -> dict[str, Any]:
    """``text`` parsed by ``tomllib`` behind the cost guard: a line that
    begins with a key or table header of more than :data:`KEY_PART_LIMIT`
    dotted parts is refused as ``long_key``, and one that holds more than
    :data:`DOT_LIMIT` dots as ``too_long`` (no hand edit), before ``tomllib``
    sees the text; a text it cannot read is ``invalid``.

    It takes a text, so it applies no size cap, byte-order-mark or UTF-8
    test: a reader that has a file reads it through :func:`read_toml_file`.
    Raises :class:`CodexTomlRefused` and nothing else, whatever it is given;
    ``path`` is what a refusal names, and a refusal made from another
    exception carries it as its ``__cause__``."""
    try:
        return _parse_document(text, path)
    except CodexTomlRefused:
        raise
    except Exception as exc:
        raise _refused("readback", path) from exc


def read_toml_file(path: str | os.PathLike[str]) -> dict[str, Any] | None:
    """The file at ``path`` parsed, or ``None`` for a file that does not
    exist (a path whose parent is not a directory included).

    It is read as the editor reads it: a file over :data:`SIZE_LIMIT` is
    refused unread (``too_large``), then ``unreadable``, ``byte_order_mark``
    and ``not_utf8``, then the cost guard and the parse as
    :func:`parse_toml_text` has them. Raises :class:`CodexTomlRefused`, with
    no hand edit, and nothing else, whatever it is given."""
    try:
        file_path = Path(path)
        data, text = _read(file_path, Path(os.path.realpath(file_path)))
        if data is None:
            return None
        return _parse_document(text, file_path)
    except CodexTomlRefused:
        raise
    except Exception as exc:
        raise _refused("readback", path) from exc


def _edit(
    text: str, operation: _Operation, path: str | os.PathLike[str]
) -> tuple[str, dict[str, Any]]:
    """The text ``operation`` makes of ``text``, and the text's parse.

    Returns ``text`` itself when what the operation would write already
    stands. Every refusal is a :class:`CodexTomlRefused`.
    """
    parsed = _parse_document(text, path)
    if operation.nothing_to_do(parsed):
        return text, parsed
    key = operation.shape(parsed)
    if key is not None:
        raise _refused("shape", path, key=key)
    try:
        statements = _split(text, WorkBudget(text))
    except _TooLong:
        raise _refused("too_long", path, hand_edit=operation.hand_edit(parsed)) from None
    except _Unsplittable as exc:
        raise _refused("invalid", path, error=exc) from None
    planned = operation.plan(_Context(text, parsed, statements, path))
    plan = planned.plan
    if any(statements[index].kind == "comment" for index in plan.deleted):
        raise _refused("readback", path)
    edited, inserted = _splice(text, statements, plan, _newline(text))
    dot_limit = DOT_LIMIT
    try:
        _guard_key_lengths(edited, path)
    except CodexTomlRefused as refusal:
        # A value of the caller's would make a file the reader refuses: a line
        # of too many dots is a value of ours, and no hand edit lifts it.
        if refusal.reason == "too_long":
            raise _refused("edit_too_long", path, limit=dot_limit) from None
        raise _refused("readback", path) from None
    if len(edited.encode("utf-8", "surrogatepass")) > SIZE_LIMIT:
        # So would a text over the size cap, which a repair of the file lifts.
        raise _refused("edit_too_large", path, limit=_size_text(SIZE_LIMIT))
    _guard_values(edited, planned, path)
    _guard_statements(text, statements, plan, edited, inserted, path, operation, parsed)
    return edited, parsed


def _guard_values(edited: str, planned: _Planned, path: str | os.PathLike[str]) -> None:
    """The edited text must read back as the intended document."""
    try:
        actual = tomllib.loads(edited)
    except (tomllib.TOMLDecodeError, ValueError, RecursionError):
        raise _refused("readback", path) from None
    if not _same(
        _without_empty(actual, planned.absent),
        _without_empty(planned.intended, planned.absent),
    ):
        raise _refused("readback", path)


def _guard_statements(
    text: str,
    statements: Sequence[Statement],
    plan: _Plan,
    edited: str,
    inserted: Sequence[tuple[int, int]],
    path: str | os.PathLike[str],
    operation: _Operation,
    parsed: dict[str, Any],
) -> None:
    """The edited text's statements, less the ones the plan put in, must be
    the original's that the plan kept, blank lines aside on both sides, in
    order and byte for byte but for each one's line terminator."""
    try:
        again = _split(edited, WorkBudget(edited))
    except _TooLong:
        raise _refused("too_long", path, hand_edit=operation.hand_edit(parsed)) from None
    except _Unsplittable:
        raise _refused("readback", path) from None
    after: list[str] = []
    for statement in again:
        inside = False
        for start, end in inserted:
            if start <= statement.start and statement.end <= end:
                inside = True
                break
            if statement.start < end and start < statement.end:
                raise _refused("readback", path)
        if not inside and statement.kind != "blank":
            after.append(_without_terminator(edited[statement.start : statement.end]))
    before = [
        _without_terminator(text[statement.start : statement.end])
        for index, statement in enumerate(statements)
        if index not in plan.deleted and statement.kind != "blank"
    ]
    if after != before:
        raise _refused("readback", path)


# --- the public operations ------------------------------------------------------


def _run(
    text: str, operation: _Operation, path: str | os.PathLike[str]
) -> str:
    """``operation`` on ``text``; any exception but a refusal leaves as the
    ``readback`` refusal, with that exception as its cause."""
    try:
        return _edit(text, operation, path)[0]
    except CodexTomlRefused:
        raise
    except Exception as exc:
        raise _refused("readback", path) from exc


def set_mcp_entry(
    text: str,
    entry: Mapping[str, Any],
    owned: Iterable[str] | None = None,
    *,
    path: str | os.PathLike[str] = _TEXT_PATH,
) -> str:
    """``text`` with the keys ``owned`` of ``mcp_servers.openphysics`` set as
    ``entry`` has them.

    ``entry`` is a mapping of the entry's keys (strings), in order, to their
    values: strings, lists or tuples of strings, or booleans. ``owned`` is
    the keys of the entry the caller owns, bare keys in its order with
    ``entry``'s among them; left out, they are ``entry``'s own. An owned key
    ``entry`` does not hold is one to take out. Every other key of the entry
    is a person's.

    Nothing to do when the parse holds the entry as a table that holds each
    key of ``entry`` with its value and no other owned key, or holds exactly
    ``entry`` in whatever form.

    An entry that the parse holds as a table, with a key of a person's in it,
    is merged. Ours is every statement at or below an owned
    key of the entry, wherever it stands: the tables at or below one with
    their pairs, and every other pair each of whose leaves lies at or below
    one; under the ``[mcp_servers.openphysics]`` header, each pair whose
    key's first part is an owned key. Every statement of ours goes, and no
    blank line with it; every other statement stays byte for byte and in
    order. The keys of ``entry`` go in together, one line each as
    :func:`render_entry` writes them: at the first pair of ours under the
    header whose key is an owned key alone; else directly after the header,
    before the statement that follows it; else, where the header ends the
    text, appended; and where the entry has no such header, as the table
    :func:`render_entry` writes, appended at the end. A key of a person's
    that stood between two lines of ours then stands after the lines of
    ours.

    Any other entry, or none, is replaced whole: an entry that is not a
    table, and one that holds no key but owned ones. Every statement of the entry goes — the tables at
    or below ``mcp_servers.openphysics`` with their pairs, and every pair
    elsewhere all of whose leaves lie at or below that path — and the table
    :func:`render_entry` writes takes the place of the span that held the
    first ``[mcp_servers.openphysics]`` header, or is appended at the end.

    Refusals beside the file's own: an ``mcp_servers`` that is not a table
    is ``shape``; an inline ``mcp_servers`` that holds the entry beside other
    entries is ``shared_value``, and one that does not hold it is
    ``inline_container``; then, for an entry that is merged, a pair outside
    the tables at or below the entry that holds a key of a person's (a dotted
    key under ``[mcp_servers]`` or at the root, or an inline value) is
    ``shape``, with the key ``mcp_servers.openphysics``. A hand edit over an
    entry that is merged sets the keys of ``entry``, removes each owned key
    that ``entry`` leaves out and the file's entry holds, and leaves the
    person's; over any other entry it replaces the entry, or sets it inside
    an inline ``mcp_servers``.

    The values are checked before anything is read: a value of another kind
    raises ``TypeError`` or ``ValueError``, as the caller's error (``owned``
    as a string, a mapping or a set, an owned key that is not a bare key,
    and a key of ``entry`` that is not among the owned keys among them).
    Every other failure is a :class:`CodexTomlRefused`; ``path`` is the file
    a refusal names, and a refusal made from another exception carries it as
    its ``__cause__``.
    """
    return _run(text, _McpEntry.setting(entry, owned), path)


def remove_mcp_entry(text: str, *, path: str | os.PathLike[str] = _TEXT_PATH) -> str:
    """``text`` without ``mcp_servers.openphysics``.

    The entry goes whole, every key in it: the tables at or below
    ``mcp_servers.openphysics`` with their pairs and every pair elsewhere all
    of whose leaves lie at or below that path, and nothing is put in their
    place; a ``[mcp_servers]`` header then followed by nothing but blank
    lines, up to the next header or the end, goes too. Nothing to do when
    the parse holds no entry. Beside the file's own refusals, an entry
    inside an inline ``mcp_servers`` that holds other entries is
    ``shared_value``.

    The values are checked before anything is read: a value of another kind
    raises ``TypeError`` or ``ValueError``, as the caller's error. Every
    other failure is a :class:`CodexTomlRefused`; ``path`` is the file a
    refusal names, and a refusal made from another exception carries it as
    its ``__cause__``.
    """
    return _run(text, _McpEntry.removal(), path)


def set_project_root_markers(
    text: str, markers: Sequence[str], *, path: str | os.PathLike[str] = _TEXT_PATH
) -> str:
    """``text`` with the root table's ``project_root_markers`` set to
    ``markers``, a non-empty sequence of non-empty strings.

    Nothing to do when it already equals ``markers``. Otherwise everything at
    or below ``project_root_markers`` is ours: the root pairs all of whose
    leaves lie at or below it, and a ``[project_root_markers…]`` table with
    its pairs. The line :func:`render_markers_line` writes replaces the span
    that holds the first such root pair, whatever its value, or goes in as
    the file's first line; the rest of ours goes.

    The values are checked before anything is read: a value of another kind
    raises ``TypeError`` or ``ValueError``, as the caller's error. Every
    other failure is a :class:`CodexTomlRefused`; ``path`` is the file a
    refusal names, and a refusal made from another exception carries it as
    its ``__cause__``.
    """
    return _run(text, _Markers.setting(markers), path)


def set_hook_tables(
    text: str,
    hooks: Iterable[Sequence[str]],
    *,
    path: str | os.PathLike[str] = _TEXT_PATH,
) -> str:
    """``text`` with the OpenPhysics hook handlers set to ``hooks``.

    ``hooks`` is the intended list, each an ``(event, matcher, command)``
    triple of strings whose command holds ``-m openphysics.hooks.``, no two of
    one event and one module. A handler is ours when its ``command`` is a
    string holding that marker, and
    it belongs to the intended hook whose module it names. A hook stands when
    its event holds a group with its matcher and a ``command`` handler with
    its command, in whatever form.

    For each hook that does not stand: the first group of ours under its
    event that holds its handler is replaced where it stands by
    :func:`render_hook_block`'s block; else a handler table of ours for it
    in a user's group with its matcher is replaced where it stands by the
    fresh handler table; else the block is appended. Then every other
    handler of ours goes, alone from a user's group, with its group where
    none is left. ``[hooks.state]`` records and a user's groups and handlers
    are never touched. A group replaced in place keeps its position; a group
    that goes moves the groups after it under its event up by one.

    Refusals beside the file's own: ``shape`` for a ``hooks``, or under an
    event this acts under a group, handler list, handler or ``command``, of
    a kind this does not read, and for a ``hooks`` declared as one inline
    value where something has to change; ``hooks_form`` where a change lies
    under an event declared other than by ``[[hooks.<event>]]`` tables;
    ``inline_handler`` where a handler of ours that has to go sits in an
    inline handler array; ``foreign_hook_table``, with the hand edit, where a
    group of ours that has to be replaced or deleted holds a table that is
    not ours (``[hooks.<event>.extra]`` under its header, or a table under
    one of its handlers): nothing is written.

    The values are checked before anything is read: a value of another kind
    raises ``TypeError`` or ``ValueError``, as the caller's error. Every
    other failure is a :class:`CodexTomlRefused`; ``path`` is the file a
    refusal names, and a refusal made from another exception carries it as
    its ``__cause__``.
    """
    return _run(text, _HookTables.setting(hooks), path)


_OPERATIONS: dict[Callable[..., str], Callable[..., _Operation]] = {
    set_mcp_entry: _McpEntry.setting,
    remove_mcp_entry: _McpEntry.removal,
    set_project_root_markers: _Markers.setting,
    set_hook_tables: _HookTables.setting,
}


@dataclass(frozen=True)
class BoundOperation:
    """One of the four operations with its values.

    Made by :func:`bind`, or by ``BoundOperation(function, values)`` with the
    values in a tuple: the operation is built from those two when the object
    is made and cannot be given otherwise, so it is always ``function``'s.
    The values are read and checked once, then; ``values`` becomes a copy
    that cannot be changed (a read-only mapping, tuples), so nothing done
    to it reaches the operation. Called with a text, it runs the operation on it.
    """

    function: Callable[..., str]
    values: tuple[Any, ...]
    operation: _Operation = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.function not in _OPERATIONS:
            raise TypeError(f"{self.function!r} is not one of the four operations")
        operation = _OPERATIONS[self.function](*self.values)
        object.__setattr__(self, "values", operation.values())
        object.__setattr__(self, "operation", operation)

    def __call__(self, text: str, *, path: str | os.PathLike[str] = _TEXT_PATH) -> str:
        return _run(text, self.operation, path)


def bind(function: Callable[..., str], *values: Any) -> BoundOperation:
    """``function``, one of the four operations, bound to the values it
    takes after the text: ``bind(set_mcp_entry, entry, owned)`` (or
    ``bind(set_mcp_entry, entry)``, the owned keys then the entry's own),
    ``bind(remove_mcp_entry)``, ``bind(set_project_root_markers, markers)``,
    ``bind(set_hook_tables, hooks)``.

    The values are read once, here (an iterator is consumed), checked as the
    function checks them, and copied, lists included; the one bound
    operation then serves any number of :func:`can_apply` and :func:`apply`
    calls. The bound values of a bound ``set_mcp_entry`` are the entry and
    the owned keys, as a tuple. Raises ``TypeError`` for any other function,
    for the wrong number of values and for a value of another kind (a set of
    markers, of hooks or of owned keys among them), and ``ValueError`` for a
    value of the right kind that the function does not take: an empty entry,
    an entry key, owned key or hook event that is not a bare key, an entry
    key that is not among the owned keys, empty markers or an empty marker,
    a hook command without ``-m openphysics.hooks.``, a hook listed twice,
    two hooks of one event and one module.

    The edited text passes the cost guard and the size cap before it is read
    back or written, so the editor never writes a file its own reader
    refuses: an edit that would take the file past the cap ends as
    ``edit_too_large``, a value of the caller's that would put a line of more
    than :data:`DOT_LIMIT` dots into it as ``edit_too_long``, and one that
    would make another such file as ``readback``; none of the three carries
    a hand edit.
    """
    return BoundOperation(function, tuple(values))


# --- the file layer ------------------------------------------------------------


def _size_text(size: int) -> str:
    if size % (1024 * 1024) == 0:
        return f"{size // (1024 * 1024)} MiB"
    if size % 1024 == 0:
        return f"{size // 1024} KiB"
    return f"{size} bytes"


def _read(path: Path, target: Path) -> tuple[bytes | None, str]:
    """The file's bytes (``None`` for a missing one) and its text, under the
    size cap, then the byte-order-mark and UTF-8 tests. A ``too_large``
    refusal carries no hand edit: the readers refuse such a file too, so no
    edit inside it helps."""
    try:
        size = os.stat(target).st_size
    except (FileNotFoundError, NotADirectoryError):
        return None, ""
    except OSError as exc:
        raise _refused("unreadable", path, error=exc) from None

    def too_large() -> CodexTomlRefused:
        return _refused(
            "too_large",
            path,
            limit=_size_text(SIZE_LIMIT),
        )

    if size > SIZE_LIMIT:
        raise too_large()
    # Through the harness-file module: nothing but a regular file is read, and
    # nothing waits on a pipe or reads a device through.
    data = _harness_files.read_bytes(target)
    if isinstance(data, _harness_files.Cannot):
        if data.kind == _harness_files.TOO_LARGE:
            raise too_large()
        raise _refused("unreadable", path, error=data.detail) from None
    if len(data) > SIZE_LIMIT:
        raise too_large()
    if data.startswith(_BYTE_ORDER_MARK):
        raise _refused("byte_order_mark", path)
    try:
        return data, data.decode("utf-8")
    except UnicodeDecodeError:
        raise _refused("not_utf8", path) from None


def _check_access(
    path: Path, target: Path, exists: bool, hand_edit: str | None
) -> None:
    """The file may be written: an existing file and its directory, written
    and searched; for a missing one, the nearest existing ancestor, which
    must be a directory."""
    if exists:
        if not os.access(target, os.W_OK):
            raise _refused("not_writable", path, hand_edit=hand_edit, shown=target)
        directory = target.parent
        if not os.access(directory, os.W_OK | os.X_OK):
            raise _refused(
                "directory_not_writable", path, hand_edit=hand_edit, directory=directory
            )
        return
    ancestor = target.parent
    while not os.path.exists(ancestor) and ancestor.parent != ancestor:
        ancestor = ancestor.parent
    if not ancestor.is_dir() or not os.access(ancestor, os.W_OK | os.X_OK):
        raise _refused(
            "directory_not_writable", path, hand_edit=hand_edit, directory=ancestor
        )


def _current_bytes(target: Path) -> bytes | None:
    try:
        return target.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return None


def _set_mode(handle: int, temporary: Path, mode: int) -> None:
    """Give the open temporary file exactly ``mode``, which the umask may
    have narrowed at its creation."""
    if hasattr(os, "fchmod"):
        os.fchmod(handle, mode)
    else:
        os.chmod(temporary, mode)


def _write(
    path: Path,
    target: Path,
    original: bytes | None,
    encoded: bytes,
    hand_edit: str | None,
) -> bool:
    """Replace ``target`` with ``encoded`` through a temporary file beside
    it; ``False``, with nothing written, when the file no longer holds
    ``original`` (a file that vanished included).

    The temporary file of an existing file is created with that file's mode
    before anything is written to it; that of a new file with ``0o666`` under
    the umask."""
    temporary: Path | None = None
    try:
        mode: int | None = None
        if original is not None:
            try:
                mode = stat.S_IMODE(os.stat(target).st_mode)
            except (FileNotFoundError, NotADirectoryError):
                return False
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f"{target.name}.{secrets.token_hex(8)}")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        handle = os.open(temporary, flags, 0o666 if mode is None else mode)
        with os.fdopen(handle, "wb") as stream:
            if mode is not None:
                _set_mode(stream.fileno(), temporary, mode)
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        if _current_bytes(target) != original:
            return False
        os.replace(temporary, target)
        temporary = None
        return True
    except OSError as exc:
        raise _refused(
            "not_replaced", path, hand_edit=hand_edit, shown=target, error=exc
        ) from None
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def _resolve(operation: BoundOperation) -> _Operation:
    if not isinstance(operation, BoundOperation):
        raise TypeError("apply and can_apply take an operation made by bind")
    return operation.operation


def _apply(path: Path, operation: BoundOperation) -> tuple[bool, str]:
    work = _resolve(operation)
    target = Path(os.path.realpath(path))
    hand_edit: str | None = None
    for _attempt in range(2):
        original, text = _read(path, target)
        edited, parsed = _edit(text, work, path)
        if edited == text:
            return False, text
        hand_edit = work.hand_edit(parsed)
        _check_access(path, target, original is not None, hand_edit)
        if _write(path, target, original, edited.encode("utf-8"), hand_edit):
            return True, edited
    raise _refused("changed", path, hand_edit=hand_edit, shown=target)


def apply(
    path: str | os.PathLike[str], operation: BoundOperation
) -> tuple[bool, str]:
    """Make ``operation`` (from :func:`bind`) on the file at ``path``.

    Reads the file (a missing one as empty), plans the edit and runs both
    guards, and returns ``(wrote, text)``: whether the file was written, and
    the text it then holds. A plan that changes nothing writes nothing and
    asks for no access. Otherwise the file must be writable and its
    directory writable and searchable (for a missing file, its nearest
    existing ancestor, which must be a directory); missing parent
    directories are created. The write lands on the file a symlink names,
    through a temporary file beside it that is fsynced and replaces it; an
    existing file keeps its mode, a new one is made under the umask. The
    replace happens only if the file still holds the bytes the plan was
    made from; otherwise it is read and planned once more, and a file that
    changed again is refused.

    Raises :class:`CodexTomlRefused`, and nothing else, whatever it is
    given; the file is then as it stood. A refusal made from another
    exception carries it as its ``__cause__``.
    """
    try:
        return _apply(Path(path), operation)
    except CodexTomlRefused:
        raise
    except Exception as exc:
        raise _refused("readback", path) from exc


def can_apply(
    path: str | os.PathLike[str], operation: BoundOperation
) -> CodexTomlRefused | None:
    """The dry run of :func:`apply`: reads, plans, runs the guards and, where
    the plan changes something, tests the access the write needs; writes
    nothing. Returns ``None`` where the write would be made, and otherwise
    the refusal it would meet; it raises nothing, whatever it is given. A
    refusal made from another exception carries it as its ``__cause__``."""
    try:
        file_path = Path(path)
        work = _resolve(operation)
        target = Path(os.path.realpath(file_path))
        original, text = _read(file_path, target)
        edited, parsed = _edit(text, work, file_path)
        if edited != text:
            _check_access(file_path, target, original is not None, work.hand_edit(parsed))
        return None
    except CodexTomlRefused as refusal:
        return refusal
    except Exception as exc:
        refusal = _refused("readback", path)
        refusal.__cause__ = exc
        return refusal

"""The two keys the OpenCode adapter owns in ``.opencode/opencode.json``.

OpenCode merges every config layer it finds, with ``instructions`` and
``plugin`` concatenating across layers and scalars from later layers winning.
The adapter therefore never needs to own a whole file: it owns
``mcp.openphysics`` and one ``plugin`` entry, and writes them into
``<root>/.opencode/opencode.json`` with a key-scoped read-modify-write that
leaves every other key in that file untouched. It never writes the sibling
``opencode.jsonc``, which merges *after* the ``.json`` and can therefore
override scalars written here; readiness reports one that redefines an owned
key.

Root guidance is not among the owned keys: it reaches OpenCode as a managed
block in the root guidance file OpenCode reads. An ``instructions`` entry
pointing into ``.openphysics/generated/opencode/`` is one OpenPhysics wrote
before that, so writing the owned keys drops it — a stale artifact of ours, not
the user's configuration.

OpenCode reads every one of those files with a JSONC parser
(``config/parse.ts`` ``jsonc()``, ``allowTrailingComma``), so an
``opencode.json`` carrying comments or trailing commas is one OpenCode loads.
The reader here accepts them too, and the writer edits such a file in place
(:func:`edit_text`): the owned entries change, with the commas and line breaks
beside them, and every comment and byte elsewhere stays. The edit is written
only when it reads back as exactly the intended configuration; otherwise the
file is left as it stands and the render target degrades to ``manual``,
carrying the edits to make by hand.
"""

from __future__ import annotations

import bisect
import json
import os
import stat
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from .. import _harness_files
from .._module_launch import MCP_SERVER_MODULE, legacy_mcp_args, managed_mcp_args

from openphysics.common import stable_hash

from ..opencode_paths import project_opencode_config_path


#: The MCP server key the adapter owns. Everything else under ``mcp`` belongs to
#: the user, and the surfaced tool names derive from it
#: (``openphysics_comm_get_brief``).
MCP_SERVER_KEY = "openphysics"

#: Path prefix of an ``instructions`` entry OpenPhysics wrote when root guidance
#: was delivered through OpenCode's include surface. Any entry under it is ours
#: and is removed when the owned keys are written; every other entry in the array
#: is the user's and stays where it is.
OPENPHYSICS_INSTRUCTIONS_PREFIX = ".openphysics/generated/opencode/"

#: Per-tool-call budget in milliseconds. OpenCode's own 30 s default covers the
#: connection and the tool listing only; with no ``timeout`` key each call falls
#: to the MCP SDK's default, so this is the only control OpenPhysics has. The
#: longest capability budget in ``DEFAULT_CONFIG`` is a 60 s evaluation, and
#: evaluations queue behind ``max_concurrent``, so five minutes leaves room for a
#: queued call plus transport without letting a wedged call hang a turn forever.
DEFAULT_MCP_TIMEOUT_MS = 300_000

#: JSON keys the adapter owns at the top level of the file.
OWNED_TOP_LEVEL_KEYS = ("mcp", "plugin")

#: The path tails that identify an OpenPhysics plugin entry of each major,
#: relative to ``openphysics/hooks/``: the OpenCode 1 shim file and the
#: OpenCode 2 plugin directory. Ownership is decided by the tail, never by
#: install identity, so an entry a moved install left behind is still ours.
SHIM_TAIL_V1 = "_shim/opencode/plugin.ts"
SHIM_TAIL_V2 = "_shim/opencode/v2"

#: The OpenCode 2 ``plugins`` key, and the id the OpenCode 2 plugin declares
#: (``hooks/_shim/opencode/v2/server.ts``), which is what a ``-<id>`` removal
#: entry selects (``plugin/supervisor.ts``: ``*``, the id itself, or a
#: ``<prefix>.*`` wildcard).
PLUGINS_KEY = "plugins"
PLUGIN_ID = "openphysics"

#: The two constructs OpenCode's JSONC parser accepts and plain JSON does not,
#: as :func:`strip_jsonc` reports them.
JSONC_COMMENTS = "comments"
JSONC_TRAILING_COMMAS = "trailing commas"


class OpenCodeConfigError(RuntimeError):
    """Raised when an existing ``opencode.json`` cannot be read.

    The adapter never overwrites a file it could not parse: the user's own keys
    would be lost. Callers turn this into a readiness/compatibility signal and
    leave the file alone.

    ``event`` is the log-event name the cause is recorded under. The causes
    degrade identically — the file is left alone and the render target becomes
    ``manual`` — but they ask different things of whoever reads the log, so they
    are counted separately: repairing JSON syntax, fixing one key's value, and
    typing the owned keys into a commented file are three different jobs.
    """

    event = "config_unparseable"


class OpenCodeOwnedKeyShapeError(OpenCodeConfigError):
    """Raised when an owned key holds a shape this writer cannot merge into.

    A subclass, so a caller that wants either cause catches the base class.
    ``key`` is the key as a dotted path (``mcp``, ``mcp.servers.openphysics``),
    and ``found`` and ``expected`` are in JSON's words: ``found`` the kind of
    value the key holds (:func:`json_kind`), ``expected`` what the writer
    accepts there (``an object``; ``a list or a string``).
    """

    event = "config_owned_key_shape"

    def __init__(self, message: str, *, key: str, found: str, expected: str) -> None:
        super().__init__(message)
        self.key = key
        self.found = found
        self.expected = expected


#: What the writer accepts under an owned key, in JSON's words.
EXPECTED_OBJECT = "an object"
EXPECTED_LIST_OR_STRING = "a list or a string"


def json_kind(value: Any) -> str:
    """The kind of a parsed JSON value, in JSON's words: ``an object``,
    ``a list``, ``a string``, ``a number``, ``a boolean`` or ``null``."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "a boolean"
    if isinstance(value, dict):
        return "an object"
    if isinstance(value, list):
        return "a list"
    if isinstance(value, str):
        return "a string"
    return "a number"


class OpenCodeConfigNeedsManualEditError(OpenCodeConfigError):
    """Raised when the writer could not update OpenPhysics's own entries in
    the file.

    The editor refused a JSONC file's change, its result did not read back as
    the intended configuration, the file could not be replaced, or the
    configuration's text could not be encoded or, in a plain file, rendered
    without nesting too deep to walk; and, from the configure action's dry
    run, the file is one the daemon's account may not write. The event is the
    same for a plain file as for a JSONC one. The writer writes nothing and
    lists the edits to make by hand instead.

    A subclass, so a caller that wants any refusal catches the base class.
    """

    event = "config_jsonc_manual"


#: What stands in the way of a path the write needs, as
#: :class:`OpenCodePathRefusedError` names it.
NOT_A_DIRECTORY = "is not a directory"
NOT_WRITABLE = "is not writable"
UNRESOLVED = "cannot be resolved"

#: The sentence for a path that stands in the way of OpenPhysics's OpenCode
#: files (proposed text); ``{path}`` is that path and ``{problem}`` one of the
#: three above.
PATH_REFUSED_MESSAGE = (
    "{path} {problem}, so OpenPhysics cannot write its OpenCode files there."
)


class OpenCodePathRefusedError(OpenCodeConfigError):
    """Raised when a path the write needs stands in the way: a directory the
    configuration file or the agent and skill directories would be created
    in is not a directory, or is one the daemon's account may not write and
    search, or a path does not resolve. ``path`` is that path and ``problem``
    what is wrong with it; the message is :data:`PATH_REFUSED_MESSAGE`.

    A subclass, so a caller that wants any refusal catches the base class.
    """

    event = "config_unwritable"

    def __init__(self, path: Path, problem: str) -> None:
        super().__init__(PATH_REFUSED_MESSAGE.format(path=path, problem=problem))
        self.path = path
        self.problem = problem


def openphysics_mcp_entry(
    *,
    command: list[str],
    timeout_ms: int = DEFAULT_MCP_TIMEOUT_MS,
    environment: dict[str, str] | None = None,
) -> dict[str, Any]:
    """The ``mcp.openphysics`` entry.

    ``command`` is the whole argv, interpreter first — OpenCode's local-MCP
    schema takes one array rather than a command/args pair. ``timeout`` is
    always written: see :data:`DEFAULT_MCP_TIMEOUT_MS`.
    """
    entry: dict[str, Any] = {
        "type": "local",
        "command": list(command),
        "enabled": True,
        "timeout": int(timeout_ms),
    }
    if environment:
        entry["environment"] = dict(environment)
    return entry


#: The characters JSON itself allows between tokens. Deliberately narrower than
#: :meth:`str.isspace`, so the stripper and :func:`json.loads` agree on what may
#: sit between a trailing comma and the bracket that closes its container.
_JSON_WHITESPACE = " \t\n\r"


class UnterminatedCommentError(ValueError):
    """A ``/*`` in the text that no ``*/`` closes.

    Its own type because the JSONC parser OpenCode uses reports it as a parse
    error rather than reading the rest of the file as a comment, and
    :func:`read_opencode_config_source` turns it into the same refusal every
    other unparseable file gets.
    """


def strip_jsonc(text: str) -> tuple[str, tuple[str, ...]]:
    """Blank the JSONC out of ``text``; return it with the constructs found.

    The grammar, one character at a time. Inside a string literal — an opening
    ``"`` to the next unescaped ``"``, ``\\`` escaping whatever follows it —
    every character is copied through, so ``//``, ``/*`` and ``,`` in a value
    stay data. Outside one, ``//`` runs to the next line break and ``/*`` to the
    next ``*/``. And a ``,`` with nothing but whitespace and comments between it
    and the ``}`` or ``]`` that closes its container is a trailing comma, so
    long as that container already holds a value — the comma of ``{,}`` is the
    syntax error it is to OpenCode.

    Nothing is deleted: a comment body and a trailing comma become spaces, and
    the line breaks inside a comment stay line breaks. Every offset, line and
    column in the returned text is therefore the one the file has on disk, so a
    :class:`json.JSONDecodeError` raised on the result still points at what the
    user actually wrote.

    The returned tuple holds :data:`JSONC_COMMENTS` then
    :data:`JSONC_TRAILING_COMMAS`, whichever were present. Raises
    :class:`UnterminatedCommentError` for a ``/*`` with no ``*/``.
    """
    stripped, constructs, _trailing, _comments = _scan_jsonc(text)
    return stripped, constructs


def _scan_jsonc(
    text: str,
) -> tuple[str, tuple[str, ...], list[int], list[tuple[int, int]]]:
    """:func:`strip_jsonc`, also returning where it blanked: the offset of
    every trailing comma, and the ``(start, end)`` span of every comment, both
    in file order. A line comment's span stops short of the line break that
    ends it. The JSONC editor reads them; the reader needs only the text.
    """
    chars = list(text)
    size = len(chars)
    index = 0
    #: One flag per open container, ``True`` once it holds a value. A comma is a
    #: trailing comma only inside a container that already has one; the comma of
    #: ``{,}`` is the syntax error OpenCode's parser calls it.
    containers: list[bool] = []
    pending_comma: int | None = None
    found_comment = False
    found_trailing_comma = False
    trailing: list[int] = []
    comments: list[tuple[int, int]] = []

    while index < size:
        char = chars[index]

        if char == '"':
            if containers:
                containers[-1] = True
            pending_comma = None
            index += 1
            while index < size:
                if chars[index] == "\\":
                    index += 2
                    continue
                if chars[index] == '"':
                    index += 1
                    break
                index += 1
            continue

        if char == "/" and index + 1 < size and chars[index + 1] in "/*":
            found_comment = True
            if chars[index + 1] == "/":
                end = index + 2
                while end < size and chars[end] not in "\n\r":
                    end += 1
            else:
                end = index + 2
                while end < size and not (
                    chars[end] == "*" and end + 1 < size and chars[end + 1] == "/"
                ):
                    end += 1
                if end >= size:
                    raise UnterminatedCommentError(
                        f"a block comment opened at offset {index} is never closed"
                    )
                end += 2
            comments.append((index, end))
            for position in range(index, end):
                if chars[position] not in "\n\r":
                    chars[position] = " "
            index = end
            continue

        if char == ",":
            pending_comma = index if containers and containers[-1] else None
            index += 1
            continue

        if char in "{[":
            if containers:
                containers[-1] = True
            containers.append(False)
            pending_comma = None
            index += 1
            continue

        if char in "}]":
            if pending_comma is not None:
                chars[pending_comma] = " "
                found_trailing_comma = True
                trailing.append(pending_comma)
            pending_comma = None
            if containers:
                containers.pop()
            index += 1
            continue

        if char not in _JSON_WHITESPACE:
            if containers:
                containers[-1] = True
            pending_comma = None
        index += 1

    constructs = tuple(
        name
        for name, present in (
            (JSONC_COMMENTS, found_comment),
            (JSONC_TRAILING_COMMAS, found_trailing_comma),
        )
        if present
    )
    return "".join(chars), constructs, trailing, comments


@dataclass(frozen=True)
class OpenCodeConfigRead:
    """A parsed config, and the JSONC constructs the file it came from used.

    ``jsonc_constructs`` is empty for plain JSON, and non-empty exactly when a
    whole-file render would lose something the user wrote — which is when
    :func:`write_opencode_config` edits the file in place instead.
    """

    data: dict[str, Any]
    jsonc_constructs: tuple[str, ...] = ()

    @property
    def is_jsonc(self) -> bool:
        """Whether the file used a construct a whole-file render cannot
        preserve, so the writers edit it in place."""
        return bool(self.jsonc_constructs)


def read_opencode_config_source(path: Path) -> OpenCodeConfigRead:
    """Parse a config file, tolerating JSONC and reporting that it did.

    Used for ``.opencode/opencode.json`` and for the ``.jsonc`` sibling alike:
    OpenCode reads both with the same parser, so both are read with the same
    tolerance here.

    Raises :class:`OpenCodeConfigError` for a file that exists with content but
    does not parse as a JSON object once its comments and trailing commas are
    out of the way, and for one that cannot be read or decoded, and the
    ``OSError`` of a path it cannot inspect.
    """
    if not _present(path):
        return OpenCodeConfigRead({})
    return parse_opencode_config_text(path, read_opencode_config_text(path))


def _present(path: Path) -> bool:
    """Whether something is at ``path``, by the harness-file module's answer
    to what a path is; raises the ``OSError`` of a path it cannot inspect."""
    found = _harness_files.kind(path)
    if found.error is not None:
        raise found.error
    return found.exists


def read_opencode_config_text(path: Path) -> str:
    """The file's text exactly as it is on disk: its bytes decoded as UTF-8,
    with no newline translation, so offsets into it are the file's own and a
    write of edited text keeps every line ending it did not touch.

    Raises :class:`OpenCodeConfigError` for a file that cannot be read or does
    not decode; one that is not a regular file or is larger than 16 MiB is
    one that cannot be read.
    """
    data = _harness_files.read_bytes(path)
    if isinstance(data, _harness_files.Cannot):
        # An unreadable file: the same non-destructive treatment.
        raise OpenCodeConfigError(f"{path} could not be read: {data.detail}") from data.error
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        # An undecodable file: the same non-destructive treatment.
        raise OpenCodeConfigError(f"{path} could not be read: {exc}") from exc


def _parse_jsonc(text: str) -> tuple[Any, tuple[str, ...]]:
    """``text`` parsed as OpenCode parses it — comments and trailing commas
    out of the way, then the JSON — and the JSONC constructs it used. Raises
    :class:`UnterminatedCommentError` and :class:`json.JSONDecodeError` for a
    syntax error, :class:`RecursionError` for nesting past the parser's depth
    and :class:`ValueError` for an integer literal past its digit limit."""
    stripped, constructs = strip_jsonc(text)
    return json.loads(stripped), constructs


def parse_opencode_config_text(path: Path, text: str) -> OpenCodeConfigRead:
    """The text-level half of :func:`read_opencode_config_source`: ``text``
    parsed as the file at ``path`` would be, which is what the rewrite guard
    reads an edited text back with before the file is touched. ``path`` only
    names the file in the refusal.
    """
    if not text.strip():
        return OpenCodeConfigRead({})
    try:
        parsed, constructs = _parse_jsonc(text)
    except UnterminatedCommentError as exc:
        raise OpenCodeConfigError(
            f"{path} is not valid JSONC ({exc}); the OpenPhysics keys were not written."
        ) from exc
    except json.JSONDecodeError as exc:
        raise OpenCodeConfigError(
            f"{path} is not valid JSON ({exc}); the OpenPhysics keys were not written."
        ) from exc
    except (RecursionError, ValueError) as exc:
        # Nesting past the parser's depth, or an integer literal past its
        # digit limit: a file this reader cannot hold.
        raise OpenCodeConfigError(f"{path} could not be read: {exc}") from exc
    if not isinstance(parsed, dict):
        raise OpenCodeConfigError(
            f"{path} does not hold a JSON object; the OpenPhysics keys were not written."
        )
    return OpenCodeConfigRead(parsed, constructs)


def read_opencode_config(path: Path) -> dict[str, Any]:
    """The parsed config alone; ``{}`` when the file is absent or empty.

    For the callers that ask only what the config says.
    :func:`read_opencode_config_source` also reports the JSONC the file used,
    which is what the writer needs.
    """
    return read_opencode_config_source(path).data


@dataclass(frozen=True)
class JsoncSiblingRead:
    """A sibling ``.opencode/opencode.jsonc``, read and parsed once.

    ``present`` says a regular file is there, or a path that could not be
    inspected. ``problem`` says why one that is there could not be read: it
    could not be inspected, opened or decoded, or its parse raised for an
    integer too long or a nesting too deep; ``text`` and ``data`` are then
    ``None``. Otherwise ``text`` is the file's text and
    ``data`` the parsed document, ``None`` for a text with a syntax error.
    """

    present: bool = False
    text: str | None = None
    data: Any = None
    problem: str | None = None


def read_jsonc_sibling(path: Path) -> JsoncSiblingRead:
    """Read and parse the sibling at ``path``, as OpenCode reads it: comments
    and trailing commas out of the way, then parsed. Never raises. A path it
    cannot inspect is read as a file there that could not be read."""
    found = _harness_files.kind(path)
    if found.error is not None:
        return JsoncSiblingRead(present=True, problem=str(found.error))
    if not found.is_file:
        return JsoncSiblingRead()
    text = _harness_files.read_text(path)
    if isinstance(text, _harness_files.Cannot):
        return JsoncSiblingRead(present=True, problem=text.detail)
    try:
        data, _ = _parse_jsonc(text)
    except (UnterminatedCommentError, json.JSONDecodeError):
        return JsoncSiblingRead(present=True, text=text)
    except (RecursionError, ValueError) as exc:
        return JsoncSiblingRead(present=True, problem=str(exc))
    return JsoncSiblingRead(present=True, text=text, data=data)


def apply_openphysics_keys(
    config: dict[str, Any],
    *,
    mcp_entry: dict[str, Any],
    plugin_target: str | list[Any],
) -> dict[str, Any]:
    """Return ``config`` with the two owned keys set, everything else intact.

    Order is preserved on both the top level and inside the arrays, and the
    owned plugin entry appears exactly once, so a second pass over an
    already-written file is a no-op and the render stays byte-stable.

    An ``instructions`` entry of ours from an earlier install is dropped here,
    and the key goes with it when nothing else was in it. Root guidance now
    reaches OpenCode through the managed block in its root guidance file, so
    leaving the entry would load a second, stale copy of the same guidance.

    A value under an owned key that this writer cannot merge into — an ``mcp``
    that is not an object, an ``instructions`` or ``plugin`` that is neither a
    list nor a string — raises :class:`OpenCodeConfigError` rather than being
    replaced, so the user's value reaches the same refusal path an unparseable
    file does instead of disappearing.

    The OpenPhysics entries of the OpenCode 2 form are removed first
    (:func:`strip_openphysics_entries`), so a compose over a file an OpenCode 2
    compose wrote leaves one registration standing.
    """
    updated = strip_openphysics_entries(config, major=2)

    mcp = _owned_mapping(updated, "mcp")
    existing_entry = mcp.get(MCP_SERVER_KEY)
    if existing_entry is not None and not isinstance(existing_entry, dict):
        raise OpenCodeOwnedKeyShapeError(
            f"mcp.{MCP_SERVER_KEY} holds a "
            f"{type(existing_entry).__name__}, not a server object; the "
            "OpenPhysics keys were not written.",
            key=f"mcp.{MCP_SERVER_KEY}",
            found=json_kind(existing_entry),
            expected=EXPECTED_OBJECT,
        )
    mcp[MCP_SERVER_KEY] = merge_mcp_entry(existing_entry, mcp_entry)
    updated["mcp"] = mcp

    _remove_openphysics_instructions(updated)
    updated["plugin"] = _with_plugin_entry(updated, plugin_target)
    return updated


def is_openphysics_instructions_entry(value: Any) -> bool:
    """Whether an ``instructions`` array entry is one OpenPhysics wrote."""
    return isinstance(value, str) and value.startswith(OPENPHYSICS_INSTRUCTIONS_PREFIX)


def openphysics_instructions_entries(config: Mapping[str, Any]) -> list[str]:
    """Every ``instructions`` entry in ``config`` that OpenPhysics wrote."""
    current = config.get("instructions")
    values = [current] if isinstance(current, str) else current
    if not isinstance(values, list):
        return []
    return [value for value in values if is_openphysics_instructions_entry(value)]


def _remove_openphysics_instructions(config: dict[str, Any]) -> None:
    """Remove our own entries from ``config["instructions"]``, in place.

    The key goes when it held nothing but our entries. A value holding none of
    ours — a user's bare string, an empty list, a ``null`` — stays as it is:
    the writers change only OpenPhysics's own entries. A shape this writer
    cannot read is refused rather than dropped, for the same reason
    :func:`_owned_mapping` refuses one.
    """
    if "instructions" not in config:
        return
    current = config["instructions"]
    if current is None:
        return
    if isinstance(current, str):
        if is_openphysics_instructions_entry(current):
            del config["instructions"]
        return
    if not isinstance(current, list):
        raise OpenCodeOwnedKeyShapeError(
            f"instructions holds a {type(current).__name__}, not a list or a "
            "string; the OpenPhysics keys were not written.",
            key="instructions",
            found=json_kind(current),
            expected=EXPECTED_LIST_OR_STRING,
        )
    kept = [value for value in current if not is_openphysics_instructions_entry(value)]
    if len(kept) == len(current):
        return
    if kept:
        config["instructions"] = kept
    else:
        del config["instructions"]


def render_opencode_config(config: dict[str, Any]) -> str:
    """Serialize a config back to disk bytes."""
    return json.dumps(config, indent=2, ensure_ascii=False) + "\n"


# --- the JSONC editor --------------------------------------------------------


class JsoncEditRefusedError(OpenCodeConfigError):
    """The writer cannot put the change into the file.

    Raised by :func:`edit_text` for a shape it cannot plan — a duplicate key on
    an edited path — by the rewrite of a JSONC file when the edited text does
    not read back as exactly the intended configuration or the file cannot be
    replaced, and by the rewrite of either kind of file when the text does not
    encode. The writers turn it into the hand-edit refusal
    (:class:`OpenCodeConfigNeedsManualEditError`) and the retire pass into an
    entry it could not take; its own text is a diagnosis for the log.

    ``source`` is the file as read, which the hand-edit message is built from.
    """

    event = "config_jsonc_manual"

    def __init__(self, reason: str, *, source: "OpenCodeConfigRead | None" = None) -> None:
        super().__init__(reason)
        self.source = source


class _JsoncFileChangedError(JsoncEditRefusedError):
    """A JSONC file that no longer held the bytes its edit was planned from
    when the edited text was to replace it; the file is left as it stood."""


#: Arrays aligned by longest common subsequence beyond this many cell
#: comparisons are refused rather than planned: no ``opencode.json`` array is
#: that long, and the hand edit is the answer for one that is.
_LCS_LIMIT = 250_000

_LINE_BREAKS = "\r\n"
_BLANK = " \t"


@dataclass(eq=False)
class _Span:
    """One value of the file and where it is.

    ``start``/``end`` delimit the value. A container also lists its items:
    ``starts`` (a member's key, an element's value), ``keys`` (decoded member
    names; ``None`` for an element), ``values``, the ``commas`` between items,
    the ``colons`` of its members, and the offset of a ``trailing`` comma.
    """

    kind: str
    start: int
    end: int = -1
    starts: list[int] = field(default_factory=list)
    keys: list[str | None] = field(default_factory=list)
    values: list["_Span"] = field(default_factory=list)
    commas: list[int] = field(default_factory=list)
    colons: list[int] = field(default_factory=list)
    trailing: int | None = None


def _refuse(reason: str) -> JsoncEditRefusedError:
    return JsoncEditRefusedError(reason)


def _span_tree(stripped: str, trailing: Sequence[int]) -> _Span:
    """The value tree of ``stripped`` (:func:`strip_jsonc`'s output, whose
    offsets are the file's), built with an explicit stack so nesting depth
    costs no recursion. ``trailing`` holds the trailing commas the stripper
    blanked; each is assigned to the container it closes."""
    text = stripped
    size = len(text)

    def skip(index: int) -> int:
        while index < size and text[index] in _JSON_WHITESPACE:
            index += 1
        return index

    def token_end(index: int) -> int:
        if index >= size:
            raise _refuse("the text ends where a value should be")
        if text[index] == '"':
            cursor = index + 1
            while cursor < size:
                if text[cursor] == "\\":
                    cursor += 2
                    continue
                if text[cursor] == '"':
                    return cursor + 1
                cursor += 1
            raise _refuse(f"a string opened at offset {index} is never closed")
        cursor = index
        while cursor < size and text[cursor] not in _JSON_WHITESPACE + ',:[]{}"':
            cursor += 1
        if cursor == index:
            raise _refuse(f"unexpected {text[index]!r} at offset {index}")
        return cursor

    def member_key(node: _Span, index: int) -> int:
        if index >= size or text[index] != '"':
            raise _refuse(f"a member name was expected at offset {index}")
        end = token_end(index)
        key = json.loads(text[index:end])
        colon = skip(end)
        if colon >= size or text[colon] != ":":
            raise _refuse(f"a colon was expected at offset {colon}")
        node.starts.append(index)
        node.keys.append(key)
        node.colons.append(colon)
        return skip(colon + 1)

    stack: list[_Span] = []
    index = skip(0)
    while True:
        value: _Span | None
        if index < size and text[index] in "{[":
            node = _Span("object" if text[index] == "{" else "array", index)
            stack.append(node)
            index = skip(index + 1)
            closer = "}" if node.kind == "object" else "]"
            if index < size and text[index] == closer:
                node.end = index + 1
                stack.pop()
                value = node
                index += 1
            elif node.kind == "object":
                index = member_key(node, index)
                continue
            else:
                node.starts.append(index)
                node.keys.append(None)
                continue
        else:
            end = token_end(index)
            value = _Span("scalar", index, end)
            index = end
        # Attach the finished value, closing every container it completes.
        while value is not None:
            if not stack:
                if skip(index) != size:
                    raise _refuse(f"text follows the value at offset {index}")
                return value
            top = stack[-1]
            top.values.append(value)
            index = skip(index)
            closer = "}" if top.kind == "object" else "]"
            if index < size and text[index] == ",":
                top.commas.append(index)
                index = skip(index + 1)
                if top.kind == "object":
                    index = member_key(top, index)
                else:
                    top.starts.append(index)
                    top.keys.append(None)
                value = None
            elif index < size and text[index] == closer:
                top.end = index + 1
                position = bisect.bisect_left(trailing, top.values[-1].end)
                if position < len(trailing) and trailing[position] < index:
                    top.trailing = trailing[position]
                stack.pop()
                value = top
                index += 1
            else:
                raise _refuse(f"a comma or {closer!r} was expected at offset {index}")


def _same(left: Any, right: Any) -> bool:
    """Whether two parsed values are the same JSON value, without recursion.

    Stricter than ``==``: ``true`` is not ``1`` and ``1`` is not ``1.0``, since
    a file that reads back with either swapped is not the configuration meant.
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


class _Planner:
    """The edits that turn one parsed configuration into another, in the
    file's own layout. See :func:`edit_text`."""

    def __init__(self, text: str, comments: Sequence[tuple[int, int]]) -> None:
        self.text = text
        self.comment_starts = [start for start, _end in comments]
        self.comment_ends = [end for _start, end in comments]
        self.edits: list[tuple[int, int, str]] = []
        counts = {
            "\n": text.count("\n") - text.count("\r\n"),
            "\r\n": text.count("\r\n"),
            "\r": text.count("\r") - text.count("\r\n"),
        }
        self.eol = max(counts, key=lambda ending: counts[ending]) if any(
            counts.values()
        ) else "\n"
        self.unit = "  "
        self.key_sep = ": "
        self.item_space = " "

    # -- layout reads ---------------------------------------------------------

    def line_start(self, position: int) -> int:
        while position > 0 and self.text[position - 1] not in _LINE_BREAKS:
            position -= 1
        return position

    def blank(self, start: int, end: int) -> bool:
        return not self.text[start:end].strip(_BLANK)

    def indent_of_line(self, position: int) -> str:
        start = self.line_start(position)
        end = start
        while end < len(self.text) and self.text[end] in _BLANK:
            end += 1
        return self.text[start:end]

    def in_comment(self, position: int) -> bool:
        index = bisect.bisect_right(self.comment_starts, position) - 1
        return index >= 0 and position < self.comment_ends[index]

    def break_length(self, position: int) -> int:
        return 2 if self.text.startswith("\r\n", position) else 1

    def free_break(
        self, start: int, limit: int, ranges: Sequence[tuple[int, int]]
    ) -> int | None:
        """The first line break in ``[start, limit)`` outside a comment and
        outside every deletion range, or ``None``."""
        position = start
        while position < limit:
            if self.text[position] in _LINE_BREAKS and not self.in_comment(position):
                inside = next((end for begin, end in ranges if begin < position < end), None)
                if inside is None:
                    return position
                position = inside
                continue
            position += 1
        return None

    def multiline(self, node: _Span) -> bool:
        """Whether ``node`` puts its items on lines of their own: its first
        item starts after a line break; an empty one, whether the file breaks
        lines before it closes."""
        if node.values:
            gap = self.text[node.start + 1 : node.starts[0]]
        else:
            gap = self.text[: node.end]
        return any(ending in gap for ending in _LINE_BREAKS)

    def learn_style(self, root: _Span) -> None:
        """The file's indentation unit and separators, from its first object
        member and first comma; JSON's pretty-printing defaults otherwise."""
        pending = [root]
        unit_found = colon_found = comma_found = False
        while pending and not (unit_found and colon_found and comma_found):
            node = pending.pop(0)
            if node.kind == "scalar":
                continue
            if not unit_found and node.values and self.multiline(node):
                start = node.starts[0]
                if self.blank(self.line_start(start), start):
                    outer = self.indent_of_line(node.start)
                    inner = self.indent_of_line(start)
                    if inner.startswith(outer) and len(inner) > len(outer):
                        self.unit = inner[len(outer) :]
                        unit_found = True
            if not colon_found and node.colons:
                following = self.text[node.colons[0] + 1 : node.colons[0] + 2]
                self.key_sep = ":" if following and following not in _JSON_WHITESPACE else ": "
                colon_found = True
            if not comma_found and node.commas:
                comma = node.commas[0]
                following = self.text[comma + 1 : comma + 2]
                if not following or following not in _LINE_BREAKS:
                    self.item_space = " " if following in (" ", "\t") else ""
                    comma_found = True
            pending.extend(node.values)

    def render(self, value: Any, indent: str, inline: bool) -> str:
        if inline:
            return json.dumps(
                value,
                ensure_ascii=False,
                separators=("," + self.item_space, self.key_sep),
            )
        rendered = json.dumps(
            value, ensure_ascii=False, indent=self.unit, separators=(",", self.key_sep)
        )
        return rendered.replace("\n", self.eol + indent)

    # -- the diff -------------------------------------------------------------

    def plan(self, root: _Span, old: Any, new: Any) -> None:
        if not (isinstance(old, dict) and isinstance(new, dict)) or root.kind != "object":
            raise _refuse("the file does not hold an object")
        pending: list[tuple[_Span, Any, Any]] = [(root, old, new)]
        while pending:
            node, before, after = pending.pop()
            if _same(before, after):
                continue
            if isinstance(before, dict) and node.kind == "object":
                self.object_edits(node, before, after, pending)
            elif isinstance(before, list) and node.kind == "array":
                self.array_edits(node, before, after)
            else:
                raise _refuse(f"the value at offset {node.start} is not the one parsed")

    def object_edits(
        self,
        node: _Span,
        before: dict[str, Any],
        after: dict[str, Any],
        pending: list[tuple[_Span, Any, Any]],
    ) -> None:
        index: dict[str, int] = {}
        counts: dict[str, int] = {}
        for position, key in enumerate(node.keys):
            assert key is not None
            index[key] = position
            counts[key] = counts.get(key, 0) + 1
        if index.keys() != before.keys():
            raise _refuse(f"the object at offset {node.start} is not the one parsed")
        deleted: set[int] = set()
        replaced: dict[int, Any] = {}
        for key, value in before.items():
            if key in after and _same(value, after[key]):
                continue
            if counts[key] > 1:
                raise _refuse(f"the key {key!r} the change edits appears more than once")
            position = index[key]
            if key not in after:
                deleted.add(position)
            elif (isinstance(value, dict) and isinstance(after[key], dict)) or (
                isinstance(value, list) and isinstance(after[key], list)
            ):
                pending.append((node.values[position], value, after[key]))
            else:
                replaced[position] = after[key]
        added = [(key, value) for key, value in after.items() if key not in before]
        survivors = [position for position in range(len(node.values)) if position not in deleted]
        inserts = {(survivors[-1] if survivors else -1): added} if added else {}
        self.container_edits(node, deleted, replaced, inserts)

    def array_edits(self, node: _Span, before: list[Any], after: list[Any]) -> None:
        if len(node.values) != len(before):
            raise _refuse(f"the array at offset {node.start} is not the one parsed")
        old_count, new_count = len(before), len(after)
        head = 0
        while head < min(old_count, new_count) and _same(before[head], after[head]):
            head += 1
        tail = 0
        while tail < min(old_count, new_count) - head and _same(
            before[old_count - 1 - tail], after[new_count - 1 - tail]
        ):
            tail += 1
        middle_old = list(range(head, old_count - tail))
        middle_new = list(range(head, new_count - tail))
        if len(middle_old) * len(middle_new) > _LCS_LIMIT:
            raise _refuse(f"the array at offset {node.start} is too long to align")
        # Longest common subsequence over the middle, so an element the change
        # keeps is never inside a replaced span.
        rows, cols = len(middle_old), len(middle_new)
        table = [[0] * (cols + 1) for _ in range(rows + 1)]
        for row in range(rows - 1, -1, -1):
            for col in range(cols - 1, -1, -1):
                if _same(before[middle_old[row]], after[middle_new[col]]):
                    table[row][col] = table[row + 1][col + 1] + 1
                else:
                    table[row][col] = max(table[row + 1][col], table[row][col + 1])
        matches = [(position, position) for position in range(head)]
        row = col = 0
        while row < rows and col < cols:
            if _same(before[middle_old[row]], after[middle_new[col]]):
                matches.append((middle_old[row], middle_new[col]))
                row += 1
                col += 1
            elif table[row + 1][col] >= table[row][col + 1]:
                row += 1
            else:
                col += 1
        matches.extend(
            (old_count - tail + offset, new_count - tail + offset) for offset in range(tail)
        )
        anchors = [(-1, -1), *matches, (old_count, new_count)]
        deleted: set[int] = set()
        replaced: dict[int, Any] = {}
        inserts: dict[int, list[Any]] = {}
        for (old_from, new_from), (old_to, new_to) in zip(anchors, anchors[1:]):
            olds = list(range(old_from + 1, old_to))
            news = list(range(new_from + 1, new_to))
            paired = min(len(olds), len(news))
            for offset in range(paired):
                replaced[olds[offset]] = after[news[offset]]
            deleted.update(olds[paired:])
            if len(news) > paired:
                anchor = olds[paired - 1] if paired else old_from
                inserts.setdefault(anchor, []).extend(after[j] for j in news[paired:])
        self.container_edits(node, deleted, replaced, inserts)

    # -- one container's edits, planned together ---------------------------------

    def container_edits(
        self,
        node: _Span,
        deleted: set[int],
        replaced: dict[int, Any],
        inserts: dict[int, list[Any]],
    ) -> None:
        text = self.text
        count = len(node.values)
        last = count - 1
        close = node.end - 1
        multiline = self.multiline(node)
        outer_indent = self.indent_of_line(node.start)
        if (
            count
            and multiline
            and self.blank(self.line_start(node.starts[0]), node.starts[0])
        ):
            item_indent = self.indent_of_line(node.starts[0])
        else:
            item_indent = outer_indent + self.unit

        ranges: list[tuple[int, int]] = []
        for position in sorted(deleted):
            start = node.starts[position]
            if position < last:
                end = node.commas[position] + 1
            elif node.trailing is not None:
                end = node.trailing + 1
            else:
                end = node.values[position].end
            after_blank = end
            while after_blank < len(text) and text[after_blank] in _BLANK:
                after_blank += 1
            line = self.line_start(start)
            if (
                line > node.start
                and self.blank(line, start)
                and after_blank < close
                and text[after_blank] in _LINE_BREAKS
            ):
                # The item has its lines to itself: they go whole.
                ranges.append((line, after_blank + self.break_length(after_blank)))
            elif position < last:
                ranges.append((start, after_blank))
            else:
                begin = start
                while text[begin - 1] in _BLANK:
                    begin -= 1
                ranges.append((begin, end))

        survivors = [position for position in range(count) if position not in deleted]
        final = survivors[-1] if survivors else None
        end_anchor = final if final is not None else -1
        if (
            final is not None
            and final < last
            and not inserts.get(end_anchor)
            and node.trailing is None
        ):
            # The survivor's separator now precedes nothing.
            comma = node.commas[final]
            ranges.append((comma, comma + 1))

        merged: list[tuple[int, int]] = []
        for begin, end in sorted(ranges):
            if merged and begin <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((begin, end))
        self.edits.extend((begin, end, "") for begin, end in merged)

        for position, value in replaced.items():
            span = node.values[position]
            self.edits.append(
                (
                    span.start,
                    span.end,
                    self.render(value, self.indent_of_line(span.start), not multiline),
                )
            )

        def item_text(payload: Any) -> str:
            if node.kind == "object":
                key, value = payload
                return (
                    json.dumps(key, ensure_ascii=False)
                    + self.key_sep
                    + self.render(value, item_indent, not multiline)
                )
            return self.render(payload, item_indent, not multiline)

        space = self.item_space
        trail = "," if node.trailing is not None else ""
        for anchor, payloads in inserts.items():
            if not payloads:
                continue
            texts = [item_text(payload) for payload in payloads]
            if anchor == end_anchor and final is not None:
                comma_kept = final < last or node.trailing is not None
                if comma_kept:
                    comma = node.commas[final] if final < last else node.trailing
                    assert comma is not None
                    at = comma + 1
                else:
                    at = node.values[final].end
                if multiline:
                    body = ",".join(self.eol + item_indent + item for item in texts) + trail
                    breaking = self.free_break(at, close, merged)
                    where = breaking if breaking is not None else at
                    if not comma_kept:
                        if where == at:
                            body = "," + body
                        else:
                            self.edits.append((at, at, ","))
                    self.edits.append((where, where, body))
                else:
                    body = ("," + space).join(texts) + trail
                    self.edits.append((at, at, (space if comma_kept else "," + space) + body))
            elif anchor == end_anchor:
                # Nothing survives: the items fill the container on their own.
                start = node.start + 1
                if multiline:
                    body = ",".join(self.eol + item_indent + item for item in texts) + trail
                    breaking = self.free_break(start, close, merged)
                    if breaking is not None:
                        self.edits.append((breaking, breaking, body))
                    elif self.blank(start, close):
                        self.edits.append((start, close, body + self.eol + outer_indent))
                    else:
                        self.edits.append((start, start, body + self.eol + outer_indent))
                else:
                    self.edits.append((start, start, ("," + space).join(texts)))
            elif anchor == -1:
                first = survivors[0]
                start = node.starts[first]
                line = self.line_start(start)
                if multiline and line > node.start and self.blank(line, start):
                    body = "".join(item_indent + item + "," + self.eol for item in texts)
                    self.edits.append((line, line, body))
                else:
                    body = "".join(item + "," + space for item in texts)
                    self.edits.append((start, start, body))
            else:
                comma = node.commas[anchor]
                following = next(position for position in survivors if position > anchor)
                breaking = (
                    self.free_break(comma + 1, node.starts[following], merged)
                    if multiline
                    else None
                )
                if breaking is not None:
                    body = "".join(self.eol + item_indent + item + "," for item in texts)
                    self.edits.append((breaking, breaking, body))
                else:
                    body = "".join(space + item + "," for item in texts)
                    self.edits.append((comma + 1, comma + 1, body))


def plan_edits(text: str, old: dict[str, Any], new: dict[str, Any]) -> list[tuple[int, int, str]]:
    """The ``(start, end, replacement)`` edits :func:`edit_text` applies, in
    file order. Raises :class:`JsoncEditRefusedError` for a change it cannot
    plan."""
    stripped, _constructs, trailing, comments = _scan_jsonc(text)
    parsed = json.loads(stripped)
    if not _same(parsed, old):
        raise _refuse("the text does not hold the configuration it was given as")
    root = _span_tree(stripped, sorted(trailing))
    planner = _Planner(text, comments)
    planner.learn_style(root)
    planner.plan(root, old, new)
    edits = sorted(planner.edits, key=lambda edit: (edit[0], edit[1]))
    for (start, end, _), (next_start, next_end, _) in zip(edits, edits[1:]):
        if end > next_start or (start == end == next_start == next_end):
            raise _refuse(f"two edits meet at offset {next_start}")
    return edits


def edit_text(text: str, old: dict[str, Any], new: dict[str, Any]) -> str:
    """``text``, holding ``old``, edited in place to hold ``new``.

    ``text`` is the file's raw text — comments, trailing commas, line endings
    and all. Its spans are read off :func:`strip_jsonc`'s output, which keeps
    every offset, and ``old`` is diffed against ``new``: a subtree equal in both
    is not touched; objects are compared by key, so a member is deleted, its
    value edited, or a member added after the container's last remaining item;
    arrays are aligned by longest common subsequence, so an element both keep
    is never inside a replaced span, and an element only one side holds is
    replaced, deleted or added where it stands; any other difference replaces
    that value's span. A deleted item takes its comma and, when it has its
    lines to itself, those lines; an added one takes its neighbours'
    indentation, line ending and comma style. All of one container's edits are
    planned together, so a member deleted and another added in one object
    leave one comma between each pair. The edits are applied back to front.

    A comment inside a replaced or deleted span goes with it; every other byte
    is the file's. ``old == new`` edits nothing. Raises
    :class:`JsoncEditRefusedError` for a duplicate key on an edited path, and
    for any shape it cannot plan; the caller's guard reads the result back.
    """
    edited = text
    for start, end, replacement in reversed(plan_edits(text, old, new)):
        edited = edited[:start] + replacement + edited[end:]
    return edited


# --- rewriting a file in place ------------------------------------------------


@dataclass(frozen=True)
class _Rewrite:
    """A planned rewrite of one config file.

    ``original`` is the bytes read (``None`` for an absent file), ``content``
    the text to write and ``encoded`` its bytes, and ``in_place`` whether it
    is a JSONC file edited in place, which is written atomically; plain JSON
    is rendered whole and written through the harness-file module's safe
    write.
    """

    path: Path
    source: OpenCodeConfigRead
    original: bytes | None
    content: str
    encoded: bytes
    in_place: bool

    @property
    def changed(self) -> bool:
        return self.original is None or self.encoded != self.original


def _plan_rewrite(
    path: Path, transform: Callable[[dict[str, Any]], dict[str, Any]]
) -> _Rewrite:
    """Read ``path`` and plan the text ``transform`` asks for.

    A missing or whitespace-only file, and a plain-JSON one, is rendered whole
    (:func:`render_opencode_config`). A JSONC file is edited in place
    (:func:`edit_text`) and the edited text read back before anything is
    written: it must parse to exactly what ``transform`` returned. Either text
    is encoded here, so a configuration whose text cannot be encoded — a lone
    surrogate a ``\\ud800`` escape decoded to — is refused before anything is
    written. Raises what the reader and ``transform`` raise, and
    :class:`JsoncEditRefusedError` when a JSONC file's edit is refused or does
    not read back, when a plain file's render nests too deep to walk, or when
    the text does not encode.

    An existing file whose configuration ``transform`` leaves as it is plans
    no change: its own text and bytes, with nothing rendered or encoded.
    """
    if _present(path):
        original: bytes | None
        text = read_opencode_config_text(path)
        original = text.encode("utf-8")
    else:
        original = None
        text = ""
    source = parse_opencode_config_text(path, text)
    # A fresh parse for ``transform``, so ``source.data`` stays the file's.
    updated = transform(parse_opencode_config_text(path, text).data)
    if original is not None and _same(updated, source.data):
        return _Rewrite(path, source, original, text, original, source.is_jsonc)
    if not source.is_jsonc:
        try:
            content = render_opencode_config(updated)
        except RecursionError as exc:
            raise JsoncEditRefusedError(str(exc), source=source) from exc
        try:
            encoded = content.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise JsoncEditRefusedError(
                f"{path}'s configuration does not encode: {exc}", source=source
            ) from exc
        return _Rewrite(path, source, original, content, encoded, False)
    try:
        content = edit_text(text, source.data, updated)
        readback = parse_opencode_config_text(path, content)
        if not _same(readback.data, updated):
            raise _refuse("the edited text does not read back as the configuration meant")
        encoded = content.encode("utf-8")
    except JsoncEditRefusedError as exc:
        exc.source = source
        raise
    except (OpenCodeConfigError, RecursionError, ValueError) as exc:
        raise JsoncEditRefusedError(str(exc), source=source) from exc
    return _Rewrite(path, source, original, content, encoded, True)


def _write_target(rewrite: _Rewrite) -> Path:
    """The file ``rewrite`` lands on — the one a symlink names — once the
    daemon's account may write it: the file itself, and for a JSONC file's
    in-place write, which creates its temporary file beside the target, the
    directory holding it, written and searched. Raises
    :class:`JsoncEditRefusedError` naming what it may not write.

    The one check the dry run (:func:`rewrite_refusal`) and the in-place
    write (:func:`_write_in_place`) both make, so the two agree.
    """
    target = Path(os.path.realpath(rewrite.path))
    if not os.access(target, os.W_OK):
        raise JsoncEditRefusedError(f"{target} is not writable", source=rewrite.source)
    if rewrite.in_place and not os.access(target.parent, os.W_OK | os.X_OK):
        raise JsoncEditRefusedError(
            f"{target.parent} is not writable", source=rewrite.source
        )
    return target


def _write_in_place(rewrite: _Rewrite) -> None:
    """Replace a JSONC file with its edited text, atomically.

    The write lands on the file a symlink names, so the link stays a link; it
    is refused when that file, or the directory its temporary file goes in, is
    one the daemon's account may not write (:func:`_write_target`). The text
    goes to a temporary file beside it, carrying its mode, and replaces it
    only if the file still holds the bytes the edit was planned from; one that
    no longer does raises :class:`_JsoncFileChangedError`. Every failure
    raises :class:`JsoncEditRefusedError` and leaves the file as it was.
    """
    target = _write_target(rewrite)
    temporary: str | None = None
    try:
        mode = stat.S_IMODE(os.stat(target).st_mode)
        handle, temporary = tempfile.mkstemp(
            dir=target.parent, prefix=f".{target.name}.", suffix=".tmp"
        )
        with os.fdopen(handle, "wb") as stream:
            stream.write(rewrite.encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        if target.read_bytes() != rewrite.original:
            raise _JsoncFileChangedError(
                f"{target} changed while it was being edited", source=rewrite.source
            )
        os.replace(temporary, target)
        temporary = None
    except OSError as exc:
        raise JsoncEditRefusedError(
            f"{target} could not be replaced: {exc}", source=rewrite.source
        ) from exc
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def _standing_directory(path: Path, *, writable: bool) -> None:
    """Raise :class:`OpenCodePathRefusedError` unless ``path`` resolves to a
    directory, and, with ``writable``, one the daemon's account may write and
    search."""
    try:
        info = os.stat(path)
    except (OSError, ValueError):
        raise OpenCodePathRefusedError(path, UNRESOLVED) from None
    if not stat.S_ISDIR(info.st_mode):
        raise OpenCodePathRefusedError(path, NOT_A_DIRECTORY)
    if writable and not os.access(path, os.W_OK | os.X_OK):
        raise OpenCodePathRefusedError(path, NOT_WRITABLE)


def _creatable(path: Path) -> None:
    """Raise :class:`OpenCodePathRefusedError` unless the missing ``path`` can
    be created: its nearest existing ancestor a directory the daemon's
    account may write and search."""
    ancestor = path.parent
    while not os.path.lexists(ancestor) and ancestor != ancestor.parent:
        ancestor = ancestor.parent
    _standing_directory(ancestor, writable=True)


def _directory_in_place(path: Path) -> None:
    """Raise :class:`OpenCodePathRefusedError` unless the directory ``path``
    exists or can be created."""
    if os.path.lexists(path):
        _standing_directory(path, writable=False)
    else:
        _creatable(path)


def _link_target_creatable(path: Path) -> None:
    """Raise :class:`OpenCodePathRefusedError` unless the file the link
    ``path`` leads to, by itself or a chain of links, can be created where the
    write would create it: in a directory that exists (else ``path`` cannot
    be resolved), is a directory, and is one the daemon's account may write
    and search (else that directory is named)."""
    directory = Path(os.path.dirname(os.path.realpath(path)))
    if not os.path.lexists(directory):
        raise OpenCodePathRefusedError(path, UNRESOLVED)
    _standing_directory(directory, writable=True)


def _resolvable(path: Path) -> None:
    """Raise :class:`OpenCodePathRefusedError` when ``path`` is there and does
    not resolve: a link loop, or a directory above it that cannot be
    searched, which is then the one named. A missing path resolves. A link
    that leads to a missing file resolves when the write can create that file
    (:func:`_link_target_creatable`)."""
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        if os.path.islink(path):
            _link_target_creatable(path)
        return
    except (OSError, ValueError):
        _standing_directory(path.parent, writable=True)
        raise OpenCodePathRefusedError(path, UNRESOLVED) from None


def rewrite_refusal(
    path: Path,
    *,
    transform: Callable[[dict[str, Any]], dict[str, Any]],
    directories: Sequence[Path] = (),
) -> OpenCodeConfigError | OSError | None:
    """What refuses the writers' putting ``transform``'s configuration into
    ``path``, or ``None`` when nothing does.

    The dry run of the write itself, nothing written: the path resolves, the
    file reads, the merge takes it, and, where the merge changes the
    configuration, a JSONC file's edit plans and reads back, the text
    encodes, an existing file is one the write may land on
    (:func:`_write_target`), and a missing one is one the write may create,
    its nearest existing ancestor a directory the daemon's account may write
    and search. A file that already holds the configuration is refused
    nothing, as the write leaves it untouched. Each of ``directories`` — the
    ones the configure action creates beside the file — exists as a
    directory or can be created.

    The refusal is the error the write would meet:
    :class:`OpenCodeOwnedKeyShapeError` for an owned key of a shape the merge
    refuses, :class:`OpenCodePathRefusedError` for a path that stands in the
    way, :class:`JsoncEditRefusedError` for a change OpenPhysics could not
    make in the file, another :class:`OpenCodeConfigError` for a file that
    does not read, and an :class:`OSError` for one whose existence cannot be
    checked. Nesting too deep to walk is a :class:`JsoncEditRefusedError`.
    """
    try:
        _resolvable(path)
        rewrite = _plan_rewrite(path, transform)
        if rewrite.original is None:
            _creatable(path)
        elif rewrite.changed:
            _write_target(rewrite)
        for directory in directories:
            _directory_in_place(directory)
    except (OpenCodeConfigError, OSError) as exc:
        return exc
    except RecursionError as exc:
        return JsoncEditRefusedError(str(exc))
    return None


def can_rewrite(
    path: Path, *, transform: Callable[[dict[str, Any]], dict[str, Any]]
) -> bool:
    """Whether the writers can put ``transform``'s configuration into
    ``path``: the dry run (:func:`rewrite_refusal`) finds nothing that
    refuses it."""
    return rewrite_refusal(path, transform=transform) is None


def rewrite_in_place(
    path: Path, transform: Callable[[dict[str, Any]], dict[str, Any]]
) -> bool:
    """Edit a JSONC file to hold ``transform``'s configuration; return whether
    anything was written. The retire pass's removal, through the editor and
    the atomic write the writers use; a file that changed meanwhile is read
    and planned once more. Raises :class:`OpenCodeConfigError` (a
    :class:`JsoncEditRefusedError` for a refused edit, and for a file that
    changed again) and nothing else."""
    for attempt in range(2):
        try:
            rewrite = _plan_rewrite(path, transform)
        except RecursionError as exc:
            raise JsoncEditRefusedError(str(exc)) from exc
        if not rewrite.in_place:
            raise JsoncEditRefusedError(f"{path} is not a JSONC file", source=rewrite.source)
        if not rewrite.changed:
            return False
        try:
            _write_in_place(rewrite)
        except _JsoncFileChangedError:
            if attempt:
                raise
            continue
        return True
    raise AssertionError("unreachable")


def write_opencode_config(
    project_root: Path,
    *,
    config_root: Path | None = None,
    mcp_entry: dict[str, Any],
    plugin_target: Any,
    apply: Callable[..., dict[str, Any]] | None = None,
    manual_edit: Callable[..., str] | None = None,
) -> tuple[Path, str]:
    """Write the owned keys into ``<config_root>/.opencode/opencode.json``:
    :func:`write_opencode_config_reporting`'s path and hash."""
    path, content_hash, _wrote = write_opencode_config_reporting(
        project_root,
        config_root=config_root,
        mcp_entry=mcp_entry,
        plugin_target=plugin_target,
        apply=apply,
        manual_edit=manual_edit,
    )
    return path, content_hash


def write_opencode_config_reporting(
    project_root: Path,
    *,
    config_root: Path | None = None,
    mcp_entry: dict[str, Any],
    plugin_target: Any,
    apply: Callable[..., dict[str, Any]] | None = None,
    manual_edit: Callable[..., str] | None = None,
) -> tuple[Path, str, bool]:
    """Write the owned keys into ``<config_root>/.opencode/opencode.json``.

    ``config_root`` defaults to ``project_root``; the adapter passes the
    provider-native root so that in authoring mode the file lands under
    ``.tmp/native/`` instead of registering the install checkout with OpenCode.

    A missing, whitespace-only or plain-JSON file is rendered whole. A JSONC
    file is edited in place (:func:`edit_text`): only OpenPhysics's own
    entries change, with the commas and line breaks beside them, and the file
    is replaced atomically once the edited text reads back as exactly the
    intended configuration. A plain-JSON file is written through the
    harness-file module's safe write (:func:`._harness_files.replace_bytes`):
    replaced through a temporary file beside it, only while it still holds
    the bytes the rewrite was planned from, or in place where it cannot be
    replaced; a write that fails leaves the file whole. A file of either kind
    that changed meanwhile is read and planned once more; a plain file that
    changed again raises the ``OSError`` that says so, and a JSONC file the
    hand-edit refusal. A file whose
    configuration the merge leaves as it is is not written.

    Returns ``(path, content_hash, wrote)``, ``wrote`` whether the file was
    replaced or written in place. Raises :class:`OpenCodeConfigError` when an
    existing file cannot be parsed or an owned key has a shape the merge
    refuses, and :class:`OpenCodeConfigNeedsManualEditError`, carrying the
    edits to make by hand, when a JSONC file cannot be rewritten that way or
    the configuration's text does not encode. Nothing is written in any of
    these cases.

    ``apply`` merges the owned keys into the parsed file and ``manual_edit``
    words the hand-edit refusal; they default to this module's
    :func:`apply_openphysics_keys` and :func:`_manual_edit_message`, and the
    OpenCode 2 writer passes its own.
    """
    merge = apply if apply is not None else apply_openphysics_keys
    refusal = manual_edit if manual_edit is not None else _manual_edit_message
    path = project_opencode_config_path(config_root or project_root)

    def transform(data: dict[str, Any]) -> dict[str, Any]:
        return merge(data, mcp_entry=mcp_entry, plugin_target=plugin_target)

    for attempt in range(2):
        try:
            rewrite = _plan_rewrite(path, transform)
            if rewrite.in_place:
                if rewrite.changed:
                    try:
                        _write_in_place(rewrite)
                    except _JsoncFileChangedError:
                        # A file that changed after it was read is read and
                        # planned once more.
                        if attempt:
                            raise
                        continue
                return path, stable_hash({"content": rewrite.content}), rewrite.changed
        except JsoncEditRefusedError as exc:
            source = exc.source if exc.source is not None else read_opencode_config_source(path)
            raise OpenCodeConfigNeedsManualEditError(
                refusal(
                    path,
                    source,
                    mcp_entry=mcp_entry,
                    plugin_target=plugin_target,
                )
            ) from exc
        content = rewrite.content
        path.parent.mkdir(parents=True, exist_ok=True)
        if not rewrite.changed:
            return path, stable_hash({"content": content}), False
        cannot = _harness_files.replace_bytes(
            path, rewrite.encoded, expected=rewrite.original
        )
        if cannot is None:
            return path, stable_hash({"content": content}), True
        # A file that changed after it was read is read and planned once more.
        if cannot.kind != _harness_files.CHANGED or attempt:
            raise cannot.as_oserror()
    raise AssertionError("unreachable")


def openphysics_entry_of(config: dict[str, Any]) -> dict[str, Any] | None:
    """The ``mcp.openphysics`` entry of a parsed config, or ``None``."""
    mcp = config.get("mcp")
    if not isinstance(mcp, dict):
        return None
    entry = mcp.get(MCP_SERVER_KEY)
    return entry if isinstance(entry, dict) else None


def plugin_entry_specifier(entry: Any) -> str | None:
    """The specifier half of a ``plugin`` array entry, in either accepted form.

    OpenCode's schema takes a bare string or a ``[spec, options]`` pair
    (``core/v1/config/plugin.ts``) and keys its own dedupe on the specifier alone
    (``config/plugin.ts`` ``pluginSpecifier`` / ``deduplicatePluginOrigins``), so
    every reader and writer here does the same.
    """
    if isinstance(entry, str):
        return entry
    if isinstance(entry, list) and entry and isinstance(entry[0], str):
        return entry[0]
    return None


def plugin_entry_options(entry: Any) -> dict[str, Any]:
    """The options half of a ``plugin`` array entry; ``{}`` for a bare string."""
    if isinstance(entry, list) and len(entry) > 1 and isinstance(entry[1], dict):
        return dict(entry[1])
    return {}


#: The opening of the refusal a file draws when the writer could not update
#: OpenPhysics's own entries in it (owner-approved text); ``{path}`` is the
#: file. :func:`manual_edit_message` follows it with the hand-edit list.
MANUAL_EDIT_OPENING = (
    "OpenPhysics could not update its own entries in {path}, so the "
    "OpenPhysics keys were not written."
)


def manual_edit_message(path: Path, edits: str) -> str:
    """The hand-edit refusal: :data:`MANUAL_EDIT_OPENING`, then ``edits``
    (:func:`hand_edits` or the OpenCode 2 module's)."""
    return f"{MANUAL_EDIT_OPENING.format(path=path)} {edits}"


def hand_edit_list(edits: Sequence[str]) -> str:
    """The edits a person makes in place of the writer, as one sentence."""
    return (
        f"Make these {len(edits)} edits by hand, keeping every other "
        f"value under those keys: {'; '.join(edits)}."
    )


def hand_edits(
    config: Mapping[str, Any],
    *,
    mcp_entry: dict[str, Any],
    plugin_target: str | list[Any],
) -> str:
    """The edits the OpenCode 1 writer would have made to ``config``, for a
    person to make by hand: the one text the readiness rows, the render
    report and the writer's refusal all carry.

    Each is phrased the way the merge behaves — one sub-key set under ``mcp``,
    one entry added to the ``plugin`` array, and the removal of an
    ``instructions`` entry of ours where the file still carries one — so that
    following the message keeps the user's own servers, instruction files and
    plugins, which spelling a whole key's new value out would have had them type
    over.

    Their values are named by position rather than quoted back: this text
    reaches the log and the render report, and an ``mcp`` entry's
    ``environment`` holds credentials.
    """
    edits = [
        mcp_hand_edit(_v1_mcp_entry(config), mcp_entry, "mcp"),
        _array_edit(
            dict(config),
            "plugin",
            plugin_target,
            matches=lambda value: (
                plugin_entry_specifier(value) == plugin_entry_specifier(plugin_target)
            ),
        ),
    ]
    edits.extend(_instructions_and_other_form_edits(config, other_major=2))
    return hand_edit_list(edits)


def _instructions_and_other_form_edits(
    config: Mapping[str, Any], *, other_major: int
) -> list[str]:
    """The removals both majors' hand edits share: an ``instructions`` entry
    of ours, and the other major's OpenPhysics entries."""
    edits: list[str] = []
    stale = openphysics_instructions_entries(config)
    if stale:
        rendered = ", ".join(json.dumps(entry, ensure_ascii=False) for entry in stale)
        edits.append(
            f'remove {rendered} from "instructions" — OpenPhysics wrote that '
            "entry, and root guidance now reaches OpenCode as a managed block in "
            "its root guidance file"
        )
    other_form = openphysics_entry_names(config, major=other_major)
    if other_form:
        edits.append(other_form_edit(other_form))
    return edits


def _manual_edit_message(
    path: Path,
    source: OpenCodeConfigRead,
    *,
    mcp_entry: dict[str, Any],
    plugin_target: str | list[Any],
) -> str:
    """The OpenCode 1 writer's hand-edit refusal for ``source``."""
    return manual_edit_message(
        path, hand_edits(source.data, mcp_entry=mcp_entry, plugin_target=plugin_target)
    )


def _array_edit(
    config: dict[str, Any],
    key: str,
    entry: str | list[Any],
    *,
    matches: Callable[[Any], bool],
) -> str:
    """One array key's share of the hand edit, in the words its merge deserves.

    :func:`_with_plugin_entry` puts our entry in the array once and leaves every
    other entry where it is, so the hand edit is an addition — or, where the
    array already holds an entry ``matches`` claims as ours, a change to that one
    entry.
    """
    current = config.get(key)
    if isinstance(current, str):
        values: list[Any] = [current]
    elif isinstance(current, list):
        values = list(current)
    else:
        values = []
    rendered = json.dumps(entry, ensure_ascii=False)
    for value in values:
        if matches(value):
            if value == entry:
                return f'"{key}" already holds {rendered}'
            return f'update the OpenPhysics entry in "{key}" to {rendered}'
    return f'add {rendered} to "{key}"'


def _owned_mapping(config: dict[str, Any], key: str) -> dict[str, Any]:
    """The mapping under ``key``, refusing a value that is not one.

    OpenPhysics owns one entry inside ``mcp`` and the user owns the rest, so a
    ``mcp`` that is not an object is a shape this writer cannot merge into.
    Replacing it would delete whatever the user meant by it.
    """
    value = config.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise OpenCodeOwnedKeyShapeError(
            f"{key} holds a {type(value).__name__}, not an object; the "
            "OpenPhysics keys were not written.",
            key=key,
            found=json_kind(value),
            expected=EXPECTED_OBJECT,
        )
    return dict(value)


def _with_plugin_entry(config: dict[str, Any], entry: str | list[Any]) -> list[Any]:
    """``config["plugin"]`` holding our entry exactly once, order preserved.

    Our plugin entry carries options — the interpreter the shim spawns the hook
    modules with — and those change whenever the install moves. Matching on the
    whole value would append a second entry for the same shim every time the
    interpreter changed, and OpenCode would then load whichever one its own
    specifier-keyed dedupe kept while the file accumulated dead entries. Matching
    on the specifier replaces ours in place and leaves every foreign entry
    alone.
    """
    current = config.get("plugin")
    if isinstance(current, str):
        values: list[Any] = [current]
    elif isinstance(current, list):
        values = list(current)
    elif current is None:
        values = []
    else:
        raise OpenCodeOwnedKeyShapeError(
            f"plugin holds a {type(current).__name__}, not a list or a string; "
            "the OpenPhysics keys were not written.",
            key="plugin",
            found=json_kind(current),
            expected=EXPECTED_LIST_OR_STRING,
        )
    specifier = plugin_entry_specifier(entry)
    seen_owned = False
    result: list[Any] = []
    for value in values:
        if plugin_entry_specifier(value) == specifier:
            if seen_owned:
                continue
            seen_owned = True
            result.append(entry)
            continue
        result.append(value)
    if not seen_owned:
        result.append(entry)
    return result


# --- the OpenPhysics entries of either major --------------------------------


def _tail_matches(specifier: str, tail: str) -> bool:
    """Whether ``specifier`` names a path ending in ``tail``, in any spelling.

    The tail must start at a path segment, so ``.../my_shim/opencode/v2`` is
    not ``_shim/opencode/v2``."""
    normalized = specifier.replace("\\", "/").rstrip("/")
    return normalized == tail or normalized.endswith("/" + tail)


def _names_openphysics_server(entry: Any) -> bool:
    """Whether an MCP entry's command runs the OpenPhysics server module."""
    if not isinstance(entry, dict):
        return False
    command = entry.get("command")
    if isinstance(command, str):
        return MCP_SERVER_MODULE in command.split()
    if isinstance(command, list):
        return any(part == MCP_SERVER_MODULE for part in command)
    return False


def legacy_mcp_command(entry: Any) -> bool:
    command = entry.get("command") if isinstance(entry, dict) else None
    return isinstance(command, list) and legacy_mcp_args(command[1:])


def merge_mcp_entry(existing: Any, managed: dict[str, Any]) -> dict[str, Any]:
    """Keep local settings beside the generated command and its managed keys."""
    command = existing.get("command") if isinstance(existing, dict) else None
    kept = existing if isinstance(command, list) and managed_mcp_args(command[1:]) else {}
    return {**kept, **managed}


def mcp_hand_edit(existing: Any, managed: dict[str, Any], parent: str) -> str:
    if merge_mcp_entry(existing, managed).keys() != managed.keys():
        return (
            f'update only these keys in "{MCP_SERVER_KEY}" under "{parent}": '
            f"{json.dumps(managed, ensure_ascii=False)}"
        )
    return f'set "{MCP_SERVER_KEY}" under "{parent}" to {json.dumps(managed, ensure_ascii=False)}'


def plugins_entry_package(entry: Any) -> str | None:
    """The package half of an OpenCode 2 ``plugins`` entry, in either form.

    OpenCode 2 takes a bare string or a ``{package, options}`` object
    (``config/plugin/source.ts`` ``parse``). A string beginning with ``-`` is a
    removal, which names a plugin id rather than a package, so it has no
    package half.
    """
    if isinstance(entry, str):
        return None if entry.startswith("-") else entry
    if isinstance(entry, dict) and isinstance(entry.get("package"), str):
        return entry["package"]
    return None


def plugins_entry_options(entry: Any) -> dict[str, Any]:
    """The options of a ``{package, options}`` entry; ``{}`` otherwise."""
    if isinstance(entry, dict) and isinstance(entry.get("options"), dict):
        return dict(entry["options"])
    return {}


def plugins_removal_selector(entry: Any) -> str | None:
    """The selector of a ``-<selector>`` removal entry, or ``None``."""
    if isinstance(entry, str) and entry.startswith("-") and len(entry) > 1:
        return entry[1:]
    return None


def selector_selects_openphysics(selector: str) -> bool:
    """Whether a selector selects the OpenPhysics plugin's id.

    OpenCode 2 matches a removal, and a non-removal entry that names no
    package to load, against plugin ids: ``*`` selects every plugin,
    ``<prefix>.*`` every id starting with ``<prefix>.``, anything else the id
    itself (``plugin/supervisor.ts`` ``matches``).
    """
    if selector == "*":
        return True
    if selector.endswith(".*"):
        return PLUGIN_ID.startswith(selector[:-1])
    return selector == PLUGIN_ID


def is_openphysics_v2_plugin_entry(entry: Any) -> bool:
    """A ``plugins`` entry naming an OpenPhysics plugin directory, by its tail.

    A removal is never ours; the bare-string form of our own entry, which a
    hand edit can leave, is.
    """
    package = plugins_entry_package(entry)
    return package is not None and _tail_matches(package, SHIM_TAIL_V2)


def is_openphysics_v1_plugin_entry(entry: Any) -> bool:
    """A ``plugin`` entry naming an OpenPhysics shim file, by its tail."""
    specifier = plugin_entry_specifier(entry)
    return specifier is not None and _tail_matches(specifier, SHIM_TAIL_V1)


def _v1_mcp_entry(config: Mapping[str, Any]) -> Any:
    mcp = config.get("mcp")
    return mcp.get(MCP_SERVER_KEY) if isinstance(mcp, dict) else None


def _v2_mcp_entry(config: Mapping[str, Any]) -> Any:
    mcp = config.get("mcp")
    servers = mcp.get("servers") if isinstance(mcp, dict) else None
    return servers.get(MCP_SERVER_KEY) if isinstance(servers, dict) else None


def _array_values(value: Any) -> list[Any] | None:
    """An array key's entries; ``None`` for a shape no reader here can read."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return list(value)
    return None


def _v1_plugin_entries(config: Mapping[str, Any]) -> list[Any]:
    values = _array_values(config.get("plugin")) or []
    return [value for value in values if is_openphysics_v1_plugin_entry(value)]


def _v2_plugin_entries(config: Mapping[str, Any]) -> list[Any]:
    values = _array_values(config.get(PLUGINS_KEY)) or []
    return [value for value in values if is_openphysics_v2_plugin_entry(value)]


def _has_entries_of(config: Mapping[str, Any], major: int) -> bool:
    if major == 1:
        return _names_openphysics_server(_v1_mcp_entry(config)) or bool(
            _v1_plugin_entries(config)
        )
    return _names_openphysics_server(_v2_mcp_entry(config)) or bool(
        _v2_plugin_entries(config)
    )


def rendered_major(config: Mapping[str, Any]) -> Literal[1, 2, "mixed"] | None:
    """Which OpenCode major's OpenPhysics entries a parsed config carries.

    ``2`` when only OpenCode 2 entries are present — ``mcp.servers.openphysics``
    naming the OpenPhysics server module, or a ``plugins`` entry with the
    OpenCode 2 plugin's tail — ``1`` when only OpenCode 1 entries are —
    ``mcp.openphysics`` naming the module, or a ``plugin`` entry with the shim's
    tail — ``"mixed"`` when both majors' are, and ``None`` when neither is. The
    markers are exactly the ones :func:`strip_openphysics_entries` removes by,
    so an ``openphysics`` MCP entry that does not run the module is the user's
    and counts as no form. Never raises: an owned key of a shape no reader here
    can read contributes nothing.
    """
    v1 = _has_entries_of(config, 1)
    v2 = _has_entries_of(config, 2)
    if v1 and v2:
        return "mixed"
    if v2:
        return 2
    if v1:
        return 1
    return None


def strip_openphysics_entries(
    config: Mapping[str, Any], *, major: int, instructions: bool = False
) -> dict[str, Any]:
    """``config`` without the OpenPhysics entries of OpenCode ``major``'s form,
    and with ``instructions`` also without the entries under
    :data:`OPENPHYSICS_INSTRUCTIONS_PREFIX`, which no form keeps.

    The MCP entry goes by its key name together with the OpenPhysics server
    module in its command (``mcp.openphysics`` for ``major=1``,
    ``mcp.servers.openphysics`` for ``major=2``); the plugin entry by its
    specifier's path tail (:data:`SHIM_TAIL_V1` in ``plugin``,
    :data:`SHIM_TAIL_V2` in ``plugins``) — never by install identity, so an
    entry a moved install left goes too. A container the removal empties
    (``mcp.servers``, ``mcp``, ``plugin``, ``plugins``, ``instructions``) goes
    with it; one that was empty before is left as it was, and so is every user
    entry, removal entries included.

    Never raises: an owned key of a shape no reader here can read is skipped,
    and the writer that runs afterwards refuses it.
    """
    updated = dict(config)
    mcp = updated.get("mcp")
    if isinstance(mcp, dict):
        if major == 1:
            if _names_openphysics_server(mcp.get(MCP_SERVER_KEY)):
                mcp = {k: v for k, v in mcp.items() if k != MCP_SERVER_KEY}
                if mcp:
                    updated["mcp"] = mcp
                else:
                    updated.pop("mcp")
        else:
            servers = mcp.get("servers")
            if isinstance(servers, dict) and _names_openphysics_server(
                servers.get(MCP_SERVER_KEY)
            ):
                servers = {k: v for k, v in servers.items() if k != MCP_SERVER_KEY}
                mcp = dict(mcp)
                if servers:
                    mcp["servers"] = servers
                else:
                    mcp.pop("servers")
                if mcp:
                    updated["mcp"] = mcp
                else:
                    updated.pop("mcp")
    key = "plugin" if major == 1 else PLUGINS_KEY
    ours = is_openphysics_v1_plugin_entry if major == 1 else is_openphysics_v2_plugin_entry
    values = _array_values(updated.get(key))
    if values is not None:
        kept = [value for value in values if not ours(value)]
        if len(kept) != len(values):
            if kept:
                updated[key] = kept
            else:
                updated.pop(key)
    if instructions:
        values = _array_values(updated.get("instructions"))
        if values is not None:
            kept = [value for value in values if not is_openphysics_instructions_entry(value)]
            if len(kept) != len(values):
                if kept:
                    updated["instructions"] = kept
                else:
                    updated.pop("instructions")
    return updated


def openphysics_entry_names(
    config: Mapping[str, Any], *, major: int, instructions: bool = False
) -> list[str]:
    """The OpenPhysics entries of OpenCode ``major``'s form ``config`` carries,
    each named the way a hand edit finds it, and with ``instructions`` the
    ``instructions`` entries :func:`strip_openphysics_entries` takes too."""
    names: list[str] = []
    if major == 1:
        if _names_openphysics_server(_v1_mcp_entry(config)):
            names.append(f"mcp.{MCP_SERVER_KEY}")
        names.extend(
            f'the entry {json.dumps(plugin_entry_specifier(value), ensure_ascii=False)} of "plugin"'
            for value in _v1_plugin_entries(config)
        )
    else:
        if _names_openphysics_server(_v2_mcp_entry(config)):
            names.append(f"mcp.servers.{MCP_SERVER_KEY}")
        names.extend(
            f'the entry {json.dumps(plugins_entry_package(value), ensure_ascii=False)} of "{PLUGINS_KEY}"'
            for value in _v2_plugin_entries(config)
        )
    if instructions:
        names.extend(
            f'the entry {json.dumps(value, ensure_ascii=False)} of "instructions"'
            for value in openphysics_instructions_entries(config)
        )
    return names


def other_form_edit(names: list[str]) -> str:
    """The hand edit that removes the other major's OpenPhysics entries."""
    return (
        "Remove the OpenPhysics entries of the other OpenCode form: "
        f"{', '.join(names)}"
    )

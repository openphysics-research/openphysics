"""The one encoder the sharing format uses, and the identities built from it.

The manifest, an anchor as a checkpoint's database stores it, and every
published object a family reader produces are the bytes :func:`canonical_json`
produces, and every object's name is the SHA-256 of its own bytes. Two
workspaces that hold the same file therefore name it the same, which is what
lets unchanged files be shared between checkpoints by hash.

A file's identity is its anchor together with its path within that anchor.
:func:`anchor_to_json` is the single anchor encoding — a database's file rows
and the one-string :func:`file_unit_id` both go through it — so an anchor reads
the same wherever it appears.

A published value nests at most :data:`NESTING_BOUND` levels of lists and
objects, as :func:`nesting` counts them; the families' field lists hold every
value they admit to it.

The sharing contract owns these rules: § Objects and integrity the encoder and
the object hash, § The database the stored-path rule, and § File anchors and
§ A file's unit id the anchor codec and the file unit id.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any

from ..errors import ValidationError
from .types import FileAnchor


#: The keys each anchor kind names, in the `FileAnchor` field order. An anchor's
#: JSON carries `kind` and exactly these, so a key the kind does not name is
#: absent rather than null and the encoding depends only on the anchor's meaning.
ANCHOR_KEYS: Mapping[str, tuple[str, ...]] = {
    "project": (),
    "working_dir": ("target", "revision", "dir"),
    "paper_dir": ("paper",),
}

#: Which of the two per-(target, revision) working directories a `working_dir`
#: anchor names.
WORKING_DIRS: tuple[str, ...] = ("calculations", "code")

_HASH_LENGTH = 64
_HASH_DIGITS = frozenset("0123456789abcdef")

#: A path component that would leave the tree its path is relative to.
_UNSAFE_COMPONENTS = frozenset({"", ".", ".."})

#: Both path separators. A stored path is written with `/`, and is read for
#: containment the way the platform it lands on would join it.
_SEPARATORS = re.compile(r"[/\\]")

#: How many levels of lists and objects a published value may nest
#: (:func:`nesting`). A family's field list refuses a value nested deeper.
NESTING_BOUND = 100


def nesting(value: Any) -> int:
    """How many levels of lists and objects ``value`` nests: 0 for a scalar, 1
    for a list or an object of scalars.

    Counted with a stack of its own rather than the interpreter's, so a value of
    any depth is measured from any caller.
    """
    deepest = 0
    pending: list[tuple[Any, int]] = [(value, 1)]
    while pending:
        item, depth = pending.pop()
        if isinstance(item, Mapping):
            children: Any = item.values()
        elif isinstance(item, (list, tuple)):
            children = item
        else:
            continue
        deepest = max(deepest, depth)
        pending.extend((child, depth + 1) for child in children)
    return deepest


def canonical_json(value: Any) -> bytes:
    """Encode ``value`` as the sharing format's canonical JSON bytes.

    Sorted keys, no insignificant whitespace, UTF-8 with non-ASCII preserved, no
    trailing newline; a non-finite float and a string that does not encode as
    UTF-8 are refused. Object keys are the caller's strings (sharing.md
    § Canonical JSON).
    """
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        # A lone surrogate passes `json.dumps` and fails only the encode, which
        # raises `UnicodeEncodeError`, a `ValueError`.
        raise ValidationError(f"value is not canonically encodable: {exc}") from exc


def object_hash(payload: bytes) -> str:
    """The lowercase hex SHA-256 of ``payload`` — an object's name."""
    return hashlib.sha256(payload).hexdigest()


#: An imported material's born-with identity, `new_uid("imp")`'s form.
_IMPORT_ID = re.compile(r"imp-[0-9a-f]{16}")


def is_import_id(value: object) -> bool:
    """Whether ``value`` has an imported material's identity's shape, as against
    the path of its root."""
    return isinstance(value, str) and _IMPORT_ID.fullmatch(value) is not None


def is_object_hash(value: object) -> bool:
    """Whether ``value`` has the shape of an object hash or a checkpoint id."""
    return (
        isinstance(value, str)
        and len(value) == _HASH_LENGTH
        and _HASH_DIGITS.issuperset(value)
    )


def require_object_hash(value: object, *, what: str = "object hash") -> str:
    """Return ``value`` as an object hash, or refuse it."""
    if not is_object_hash(value):
        raise ValidationError(f"{what} must be 64 lowercase hex characters: {value!r}")
    assert isinstance(value, str)
    return value


def anchor_to_json(anchor: FileAnchor) -> dict[str, Any]:
    """Encode ``anchor`` as its manifest form: ``kind`` and the keys it names."""
    keys = ANCHOR_KEYS.get(anchor.kind)
    if keys is None:
        raise ValidationError(f"unknown file anchor kind: {anchor.kind!r}")
    payload: dict[str, Any] = {"kind": anchor.kind}
    for key in keys:
        value = getattr(anchor, key)
        if value is None:
            raise ValidationError(
                f"a {anchor.kind} anchor requires {key!r}"
            )
        payload[key] = value
    _validate_anchor_values(payload)
    return payload


def anchor_from_json(payload: Mapping[str, Any]) -> FileAnchor:
    """Decode an anchor's manifest form, refusing a key its kind does not name."""
    if not isinstance(payload, Mapping):
        raise ValidationError(f"a file anchor must be an object: {payload!r}")
    kind = payload.get("kind")
    keys = ANCHOR_KEYS.get(kind) if isinstance(kind, str) else None
    if keys is None:
        raise ValidationError(f"unknown file anchor kind: {kind!r}")
    unexpected = set(payload) - {"kind", *keys}
    if unexpected:
        raise ValidationError(
            f"a {kind} anchor carries no "
            f"{', '.join(repr(key) for key in sorted(unexpected))}"
        )
    values: dict[str, Any] = {}
    for key in keys:
        if key not in payload:
            raise ValidationError(f"a {kind} anchor requires {key!r}")
        values[key] = payload[key]
    _validate_anchor_values({"kind": kind, **values})
    return FileAnchor(kind=kind, **values)  # type: ignore[arg-type]


def file_unit_id(anchor: FileAnchor, path: str) -> str:
    """The one string that identifies a file: its anchor and its path within it.

    The canonical JSON of the pair, decoded as UTF-8 — exact for any path the
    encoder can represent, and comparable as one string wherever a disposition, a
    boundary row or a `UnitRef` needs a single identity.
    """
    if not is_text(path) or not path:
        raise ValidationError(f"a file unit id needs a path that is text: {path!r}")
    return canonical_json([anchor_to_json(anchor), path]).decode("utf-8")


def parse_file_unit_id(unit_id: str) -> tuple[FileAnchor, str]:
    """Invert :func:`file_unit_id`: only its exact form is a file unit id, so
    one unit has one id and every copy of it compares equal."""
    if not isinstance(unit_id, str):
        raise ValidationError(f"a file unit id must be a string: {unit_id!r}")
    try:
        parsed = json.loads(unit_id)
    except (ValueError, RecursionError) as exc:
        # Nesting too deep for the decoder is an id that does not parse.
        raise ValidationError(f"malformed file unit id: {unit_id!r}") from exc
    if not isinstance(parsed, list) or len(parsed) != 2:
        raise ValidationError(f"malformed file unit id: {unit_id!r}")
    anchor_payload, path = parsed
    if not is_text(path) or not path:
        raise ValidationError(f"a file unit id needs a path that is text: {unit_id!r}")
    anchor = anchor_from_json(anchor_payload)
    if file_unit_id(anchor, path) != unit_id:
        raise ValidationError(f"a file unit id not in its canonical form: {unit_id!r}")
    return anchor, path


def is_text(value: object) -> bool:
    """Whether ``value`` is text this encoder can write: a string that encodes
    as UTF-8, which a decoded escape of a lone surrogate (`"\\ud800"`) does not.

    The decoder accepts such an escape, so what an origin's files hold is
    checked with this before it is kept; a value that fails it is ill-typed.
    """
    if not isinstance(value, str):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def is_contained_path(value: object) -> bool:
    """Whether ``value`` is a stored path: writable text that stays inside the
    tree it is relative to.

    The one rule for every stored path — a checkpoint database's file rows and
    member rows, a published directory object's member listing, and the writes
    an install makes from them: text holding no U+0000,
    which no file system can name, not starting with a separator, and with no
    empty, `.` or `..` component under either separator.
    """
    return (
        is_text(value)
        and bool(value)
        and "\x00" not in value
        and not value.startswith(("/", "\\"))
        and not any(part in _UNSAFE_COMPONENTS for part in _SEPARATORS.split(value))
    )


def _validate_anchor_values(payload: Mapping[str, Any]) -> None:
    """Refuse an anchor value whose type or vocabulary is wrong."""
    kind = payload["kind"]
    for key in ANCHOR_KEYS[kind]:
        value = payload[key]
        if key == "revision":
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValidationError(
                    f"a {kind} anchor's 'revision' must be an integer: {value!r}"
                )
            continue
        if not is_text(value) or not value:
            raise ValidationError(
                f"a {kind} anchor's {key!r} must be a non-empty string: {value!r}"
            )
    if kind == "working_dir" and payload["dir"] not in WORKING_DIRS:
        raise ValidationError(
            f"a working_dir anchor's 'dir' is one of "
            f"{', '.join(WORKING_DIRS)}: {payload['dir']!r}"
        )


__all__ = [
    "ANCHOR_KEYS",
    "NESTING_BOUND",
    "WORKING_DIRS",
    "anchor_from_json",
    "anchor_to_json",
    "canonical_json",
    "file_unit_id",
    "is_contained_path",
    "is_import_id",
    "is_object_hash",
    "is_text",
    "nesting",
    "object_hash",
    "parse_file_unit_id",
    "require_object_hash",
]

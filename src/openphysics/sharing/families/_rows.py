"""Row plumbing shared by the family serializer modules.

A serializer reads the live store through a `CaptureContext` and writes one
canonical-JSON object per portable identity, so every module here needs a read
connection, JSON-column codecs, node-identity lookups that turn integer row ids
into the `uid` a published `live` reference carries, and field shapes for
`deserialize` to check a published object against.

Private to `sharing/families/`: it carries no `FAMILY`, so the registry passes
over it.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

from ...errors import ValidationError
from ..canonical import NESTING_BOUND, nesting
from ..types import CaptureContext


@contextmanager
def read_connection(context: CaptureContext) -> Iterator[sqlite3.Connection]:
    """The capture's read connection, or one opened for this read alone.

    A Push "read[s] the database inside one read transaction, producing the unit
    set for every family in the effective scope" (sharing.md §"Capture"), so where
    the context carries that connection every serializer reads the one snapshot.
    A context that carries none — a serializer driven on its own — gets a
    connection of its own, closed on the way out.
    """
    if context.connection is not None:
        yield context.connection
        return
    conn = context.store._connect()
    try:
        yield conn
    finally:
        conn.close()


# --- JSON columns ---------------------------------------------------------


def json_list(value: str | None) -> list[Any]:
    """A JSON-array column as a list. A NULL or empty column is an empty list."""
    if not value:
        return []
    parsed = json.loads(value)
    if not isinstance(parsed, list):
        raise ValidationError(f"Expected a JSON array column, got {type(parsed).__name__}.")
    return parsed


def json_object(value: str | None) -> dict[str, Any]:
    """A JSON-object column as a dict. A NULL or empty column is an empty dict."""
    if not value:
        return {}
    parsed = json.loads(value)
    if not isinstance(parsed, dict):
        raise ValidationError(f"Expected a JSON object column, got {type(parsed).__name__}.")
    return parsed


def optional_json_list(value: str | None) -> list[Any] | None:
    """A nullable JSON-array column: NULL stays NULL, which is its own value."""
    if value is None:
        return None
    return json_list(value)


def as_bool(value: Any) -> bool:
    """A `CHECK (col IN (0, 1))` column as the boolean its field list publishes."""
    return bool(value)


def as_flag(value: Any) -> int:
    """The inverse of :func:`as_bool`.

    A deserialized row carries column-shaped values, so this is where a published
    boolean becomes the 0 or 1 its column holds and the owner's helper writes
    what it is given.
    """
    return 1 if value else 0


# --- identities -----------------------------------------------------------


def node_uid(conn: sqlite3.Connection, node_id: Any) -> str | None:
    """The travel identity of one `nodes` row, or None for a null reference."""
    if node_id is None:
        return None
    row = conn.execute(
        "SELECT uid FROM nodes WHERE node_id = ?", (int(node_id),)
    ).fetchone()
    return None if row is None else str(row["uid"])


# --- payloads -------------------------------------------------------------


def require(payload: Mapping[str, Any], key: str, family: str) -> str:
    """The identity field of a published unit, which is a string, not empty.

    Its type is the shape check's; what is left to refuse is the empty string.
    """
    value = payload.get(key)
    if value is None or value == "":
        raise ValidationError(f"A {family} unit must carry {key!r}.")
    return value


def int_or_none(value: Any) -> int | None:
    return None if value is None else int(value)


def str_list(values: Sequence[Any] | None) -> list[str]:
    return [str(value) for value in (values or [])]


# --- the shape of a published object ---------------------------------------


class Shape:
    """What one published field's value may be, with the words a refusal uses."""

    def __init__(self, describes: str, admits: Callable[[Any], bool]) -> None:
        self.describes = describes
        self._admits = admits

    def admits(self, value: Any) -> bool:
        """Whether ``value`` is of this shape at its own level."""
        return self._admits(value)

    def problem(self, value: Any, where: str) -> str | None:
        """Why ``value``, at the field path ``where``, is not of this shape."""
        if self._admits(value):
            return None
        return f"{where!r} is not {self.describes}: {_brief(value)}"


class _Bounded(Shape):
    """A shape that admits arbitrary JSON of its type, nested no deeper than
    `canonical.NESTING_BOUND`."""

    def problem(self, value: Any, where: str) -> str | None:
        found = super().problem(value, where)
        if found is not None:
            return found
        if nesting(value) > NESTING_BOUND:
            # The refusal of a published value nested deeper than the bound.
            return f"{where!r} nests deeper than {NESTING_BOUND} levels"
        return None


class _Record(Shape):
    """An object carrying exactly the named fields, each of its own shape."""

    def __init__(self, fields: Mapping[str, Shape], optional: frozenset[str]) -> None:
        super().__init__("an object", lambda value: isinstance(value, Mapping))
        self.fields = fields
        self.optional = optional

    def problem(self, value: Any, where: str) -> str | None:
        found = super().problem(value, where)
        if found is not None:
            return found
        nested = _first_problem(value, self.fields, self.optional, f"{where}.")
        return None if nested is None else nested[1]


class _Each(Shape):
    """A list whose every item is of one shape."""

    def __init__(self, item: Shape, describes: str) -> None:
        super().__init__(describes, lambda value: isinstance(value, list))
        self.item = item

    def problem(self, value: Any, where: str) -> str | None:
        found = super().problem(value, where)
        if found is not None:
            return found
        for index, item in enumerate(value):
            found = self.item.problem(item, f"{where}[{index}]")
            if found is not None:
                return found
        return None


class _Nullable(Shape):
    """A shape, or null."""

    def __init__(self, shape: Shape) -> None:
        super().__init__(f"{shape.describes} or null", lambda value: True)
        self.shape = shape

    def problem(self, value: Any, where: str) -> str | None:
        if value is None:
            return None
        if not self.shape.admits(value):
            return f"{where!r} is not {self.describes}: {_brief(value)}"
        return self.shape.problem(value, where)


def _is_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


#: A string.
TEXT = Shape("a string", lambda value: isinstance(value, str))
#: An integer, which a boolean is not.
INTEGER = Shape("an integer", _is_integer)
#: A finite number.
NUMBER = Shape(
    "a finite number",
    lambda value: (_is_integer(value) or isinstance(value, float)) and math.isfinite(value),
)
#: A JSON boolean.
BOOLEAN = Shape("a boolean", lambda value: isinstance(value, bool))
#: A list of anything JSON holds, nested no deeper than the bound.
LIST = _Bounded("a list", lambda value: isinstance(value, list))
#: An object of anything JSON holds, nested no deeper than the bound.
OBJECT = _Bounded("an object", lambda value: isinstance(value, Mapping))
#: Any JSON value, null included, nested no deeper than the bound.
ANY = _Bounded("a value", lambda value: True)
#: A list of strings.
TEXT_LIST = _Each(TEXT, "a list of strings")
#: A directory object's member listing: `[<relative path>, <object hash>]` rows.
MEMBER_LISTING = _Each(
    Shape(
        "a [path, object] pair",
        lambda value: isinstance(value, list)
        and len(value) == 2
        and all(isinstance(part, str) for part in value),
    ),
    "a member listing",
)


def nullable(shape: Shape) -> Shape:
    """``shape``, or null."""
    return _Nullable(shape)


def one_of(*values: str) -> Shape:
    """One of these strings."""
    listed = ", ".join(repr(value) for value in values)
    return Shape(
        f"one of {listed}",
        lambda value: isinstance(value, str) and value in values,
    )


def record(fields: Mapping[str, Shape], *, optional: Sequence[str] = ()) -> Shape:
    """An object of exactly ``fields``, those named in ``optional`` possibly absent."""
    return _Record(fields, frozenset(optional))


def records(fields: Mapping[str, Shape], *, optional: Sequence[str] = ()) -> Shape:
    """A list of objects, each exactly ``fields``."""
    return _Each(record(fields, optional=optional), "a list of objects")


def _first_problem(
    payload: Mapping[str, Any],
    fields: Mapping[str, Shape],
    optional: frozenset[str],
    prefix: str = "",
) -> tuple[str, str] | None:
    """The first field of ``payload`` that breaks ``fields``, and why, or ``None``."""
    unnamed = sorted(str(key) for key in payload if key not in fields)
    if unnamed:
        return unnamed[0], (
            f"{prefix + unnamed[0]!r} is not a field its family's list names"
        )
    for name, shape in fields.items():
        if name not in payload:
            if name in optional:
                continue
            return name, f"{prefix + name!r} is absent"
        found = shape.problem(payload[name], prefix + name)
        if found is not None:
            return name, found
    return None


class ShapeError(ValidationError):
    """A published object its family's field list refuses.

    ``field`` names the top-level field that breaks the list, so a caller that
    knows where the family reads that field can say where it came from.
    """

    def __init__(self, family: str, field: str, problem: str) -> None:
        super().__init__(f"{family}: {problem}.")
        self.family = family
        self.field = field


def check_shape(
    payload: Mapping[str, Any],
    family: str,
    fields: Mapping[str, Shape],
    *,
    optional: Sequence[str] = (),
) -> None:
    """Refuse a published object that is not exactly its family's field list.

    Every field the list names is present — those in ``optional``, which the list
    makes conditional, aside — no key it does not name is, and each value is of
    its field's declared shape.
    """
    if not isinstance(payload, Mapping):
        raise ValidationError(f"{family}: a unit is not an object: {_brief(payload)}.")
    found = _first_problem(payload, fields, frozenset(optional))
    if found is not None:
        raise ShapeError(family, *found)


def _brief(value: Any) -> str:
    """A value as a refusal quotes it, cut short."""
    text = repr(value)
    return text if len(text) <= 80 else f"{text[:77]}..."

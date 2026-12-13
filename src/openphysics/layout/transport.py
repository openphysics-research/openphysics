"""Field-wise codec for native layout requests, display and envelope.

Dictionary fields match ``js/layout_transport.mjs`` (including ``parentStage``
and ``edgeOffsets``); all coordinates and generations are exact Python ints.
Checkpoint and basis sections remain opaque, immutable bytes. Their envelope
digests detect corruption; only the native executable validates their contents.
Graph normalization, semantic fingerprints and invocation scheduling belong to
the caller. No defaults lookup or process invocation occurs in this module.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from hashlib import sha256
import struct
from typing import Any

MAX_FILE_BYTES = 1 << 30
MAX_ID_BYTES = 4096
_U32_MAX = (1 << 32) - 1
_U64_MAX = (1 << 64) - 1
_I64_MIN = -(1 << 63)
_I64_MAX = (1 << 63) - 1
_REQUEST_MAGIC = b"OPINPUT2"
_DISPLAY_MAGIC = b"OPLAYT02"
_GENERATION_MAGIC = b"OPGENR02"
_WORK_MAGIC = b"OPWORK02"
_VERSION = 2
_REQUEST_VERSION = 3
_ENVELOPE_BYTES = 216
_SCALARS = {"u32": struct.Struct("<I"), "u64": struct.Struct("<Q"),
            "i64": struct.Struct("<q")}
_INTEGER_RANGES = {"u32": (0, _U32_MAX), "u64": (0, _U64_MAX),
                   "i64": (_I64_MIN, _I64_MAX)}

# Wire order, not dictionary insertion order, defines the exact 316-byte v3 block.
_OPTION_GROUPS = (
    ("assignment", "u32", ("dependency_weight", "goal_span_weight",
        "stability_weight", "search_sweeps", "search_candidates")),
    ("coordinates", "i64", ("node_width", "node_height", "node_gap", "row_gap",
        "stage_padding", "stage_header", "goal_padding", "goal_header", "container_gap")),
    ("coordinates", "u32", ("edge_weight", "stage_width_weight", "goal_width_weight",
        "stability_weight", "row_span_weight", "plan_limit")),
    ("assignment", "u32", ("search_policy", "search_pair_cells",
        "search_incidence_pairs", "search_graph_arcs", "search_exact_children",
        "search_exact_bytes", "search_exact_trials", "search_forster_visits",
        "routing_cut_straightness_weight")),
    ("routing", "u32", ("vertical_reversal", "horizontal_reversal", "quarter_turn",
        "top_bottom_only")),
    ("metric", "i64", ("passage_width", "passage_height", "event_gap", "opening",
        "wire_gap", "wire_wall_gap", "outer_width_weight", "outer_height_weight", "container_width_weight",
        "alignment_weight", "wire_length_weight", "node_center_weight",
        "wire_straightness_weight", "cut_straightness_weight", "stage_padding",
        "stage_header", "goal_padding", "goal_header")),
    ("options", "u32", ("retain_vertical_start_order",)),
)

# Native default_layout_pipeline_options(), with start-order retention enabled.
# The cross-language test checks the entire native defaults request byte-for-byte.
_DEFAULT_OPTIONS = {
    "assignment": {
        "dependency_weight": 1, "goal_span_weight": 1, "stability_weight": 0,
        "search_sweeps": 8, "search_candidates": 4096,
        "coordinates": {
            "node_width": 144, "node_height": 48, "node_gap": 24, "row_gap": 48,
            "stage_padding": 12, "stage_header": 24, "goal_padding": 24,
            "goal_header": 32, "container_gap": 24, "edge_weight": 1,
            "stage_width_weight": 1, "goal_width_weight": 1, "stability_weight": 0,
            "row_span_weight": 1, "plan_limit": 64,
        },
        "search_policy": 1, "search_pair_cells": 1048576,
        "search_incidence_pairs": 10000000, "search_graph_arcs": 1048576,
        "search_exact_children": 16, "search_exact_bytes": 8388608,
        "search_exact_trials": 2000000, "search_forster_visits": 10000000,
        "routing_cut_straightness_weight": 4,
    },
    "routing": {"vertical_reversal": 8, "horizontal_reversal": 4,
                "quarter_turn": 1, "top_bottom_only": 1},
    "metric": {
        "passage_width": 12, "passage_height": 12, "event_gap": 12, "opening": 2,
        "wire_gap": 2, "wire_wall_gap": 4, "outer_width_weight": 4, "outer_height_weight": 4,
        "container_width_weight": 4, "alignment_weight": 4, "wire_length_weight": 1,
        "node_center_weight": 32, "wire_straightness_weight": 16,
        "cut_straightness_weight": 4, "stage_padding": 12, "stage_header": 24,
        "goal_padding": 24, "goal_header": 32,
    },
    "retain_vertical_start_order": 1,
}


class LayoutTransportError(ValueError):
    """Invalid, unsupported, truncated or corrupted transport data."""


def default_options() -> dict[str, Any]:
    """Return independent mutable options matching the native defaults."""
    return deepcopy(_DEFAULT_OPTIONS)


def _integer(value: Any, kind: str, label: str) -> int:
    low, high = _INTEGER_RANGES[kind]
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise LayoutTransportError(f"{label} must be {kind}")
    return value


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise LayoutTransportError(f"{label} must be an object")
    return value


def _array(value: Any, label: str) -> list:
    if not isinstance(value, list):
        raise LayoutTransportError(f"{label} must be an array")
    _integer(len(value), "u32", f"{label} count")
    return value


def _binary(value: Any) -> memoryview:
    try:
        result = memoryview(value).cast("B")
    except (TypeError, ValueError) as exc:
        raise LayoutTransportError("input must be contiguous binary data") from exc
    if len(result) > MAX_FILE_BYTES:
        raise LayoutTransportError("transport exceeds 1 GiB file-size limit")
    return result


class _Reader:
    def __init__(self, data: Any):
        self.data = _binary(data)
        self.offset = 0

    @property
    def remaining(self) -> int:
        return len(self.data) - self.offset

    def require(self, length: int, label: str = "input") -> None:
        if length > self.remaining:
            raise LayoutTransportError(f"truncated {label}")

    def take(self, length: int) -> memoryview:
        self.require(length)
        begin = self.offset
        self.offset += length
        return self.data[begin:self.offset]

    def scalar(self, kind: str) -> int:
        scalar = _SCALARS[kind]
        self.require(scalar.size)
        value = scalar.unpack_from(self.data, self.offset)[0]
        self.offset += scalar.size
        return value

    def finish(self) -> None:
        if self.remaining:
            raise LayoutTransportError("trailing bytes")


class _Writer:
    def __init__(self):
        self.data = bytearray()

    def write(self, data: Any) -> None:
        if len(data) > MAX_FILE_BYTES - len(self.data):
            raise LayoutTransportError("transport exceeds 1 GiB file-size limit")
        self.data.extend(data)

    def scalar(self, kind: str, value: int) -> None:
        self.write(_SCALARS[kind].pack(value))

    def finish(self) -> bytes:
        return bytes(self.data)


def _read_header(reader: _Reader, magic: bytes, word: int = 0, *,
                 version: int = _VERSION) -> int:
    if reader.take(8) != magic:
        raise LayoutTransportError("invalid magic")
    if reader.scalar("u32") != version or reader.scalar("u32") != word:
        raise LayoutTransportError("unsupported version or reserved/section-count word")
    generation = reader.scalar("u64")
    if not generation:
        raise LayoutTransportError("generation must be nonzero")
    return generation


def _write_header(writer: _Writer, magic: bytes, generation: Any, word: int = 0, *,
                  version: int = _VERSION) -> None:
    generation = _integer(generation, "u64", "generation")
    if not generation:
        raise LayoutTransportError("generation must be nonzero")
    writer.write(magic)
    writer.scalar("u32", version)
    writer.scalar("u32", word)
    writer.scalar("u64", generation)


def _options_fields(options: Mapping[str, Any]):
    assignment = _mapping(options.get("assignment"), "assignment")
    owners = {"assignment": assignment, "options": options,
              "coordinates": _mapping(assignment.get("coordinates"), "coordinates"),
              "routing": _mapping(options.get("routing"), "routing"),
              "metric": _mapping(options.get("metric"), "metric")}
    for group, kind, keys in _OPTION_GROUPS:
        for key in keys:
            yield owners[group], key, kind, f"{group}.{key}"


def _validate_options(options: Mapping[str, Any]) -> None:
    for owner, key, kind, label in _options_fields(options):
        value = _integer(owner.get(key), kind, label)
        if kind == "i64" and value < 0:
            raise LayoutTransportError(f"{label} must be nonnegative")
    if options["assignment"]["search_policy"] not in (1, 2):
        raise LayoutTransportError("search_policy must be Forster (1) or exact (2)")
    if options["routing"]["top_bottom_only"] not in (0, 1):
        raise LayoutTransportError("top_bottom_only must be 0 or 1")
    if options["retain_vertical_start_order"] != 1:
        raise LayoutTransportError("retain_vertical_start_order must be 1")


def _read_ids(reader: _Reader, count: int, label: str) -> list[str]:
    ids, seen = [], set()
    for _ in range(count):
        length = reader.scalar("u32")
        if not 1 <= length <= MAX_ID_BYTES:
            raise LayoutTransportError(f"invalid {label} identity length")
        try:
            identity = reader.take(length).tobytes().decode("utf-8")
        except UnicodeDecodeError as exc:
            raise LayoutTransportError(f"invalid {label} UTF-8 identity") from exc
        if "\0" in identity or identity in seen:
            raise LayoutTransportError(f"invalid or duplicate {label} identity")
        seen.add(identity)
        ids.append(identity)
    return ids


def _encode_ids(records: list, label: str) -> list[bytes]:
    ids, seen = [], set()
    for record in records:
        identity = _mapping(record, label).get("id")
        if not isinstance(identity, str) or not identity or "\0" in identity:
            raise LayoutTransportError(f"{label} identity must be a nonempty string without NUL")
        try:
            encoded = identity.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise LayoutTransportError(f"invalid {label} UTF-8 identity") from exc
        if len(encoded) > MAX_ID_BYTES or identity in seen:
            raise LayoutTransportError(f"oversized or duplicate {label} identity")
        seen.add(identity)
        ids.append(encoded)
    return ids


def encode_request(request: Mapping[str, Any]) -> bytes:
    """Encode authored IDs, dense parent maps, ordered edges and complete options."""
    request = _mapping(request, "request")
    options = _mapping(request.get("options"), "options")
    _validate_options(options)
    nodes, stages, goals, edges = (
        _array(request.get(key), key) for key in ("nodes", "stages", "goals", "edges")
    )
    identities = [_encode_ids(records, label) for records, label in
                  ((nodes, "node"), (stages, "Stage"), (goals, "Goal"))]
    size = 356 + 4 * (len(nodes) + len(stages)) + 8 * len(edges)
    size += sum(4 + len(identity) for section in identities for identity in section)
    if size > MAX_FILE_BYTES:
        raise LayoutTransportError("transport exceeds 1 GiB file-size limit")
    writer = _Writer()
    _write_header(writer, _REQUEST_MAGIC, request.get("generation"), version=_REQUEST_VERSION)
    for owner, key, kind, _ in _options_fields(options):
        writer.scalar(kind, owner[key])
    for records in (nodes, stages, goals, edges):
        writer.scalar("u32", len(records))
    for section in identities:
        for identity in section:
            writer.scalar("u32", len(identity))
            writer.write(identity)
    for records, key, limit in ((nodes, "parentStage", len(stages)),
                                (stages, "parentGoal", len(goals))):
        for record in records:
            parent = _integer(record.get(key), "u32", key)
            if parent >= limit:
                raise LayoutTransportError(f"{key} out of range")
            writer.scalar("u32", parent)
    for edge in edges:
        edge = _mapping(edge, "edge")
        bottom, top = (_integer(edge.get(key), "u32", key) for key in ("bottom", "top"))
        if bottom >= len(nodes) or top >= len(nodes) or bottom == top:
            raise LayoutTransportError("edge endpoint out of range or self-loop")
        writer.scalar("u32", bottom)
        writer.scalar("u32", top)
    return writer.finish()


def decode_request(data: Any) -> dict[str, Any]:
    """Decode a complete request, rejecting malformed counts before owner allocation."""
    reader = _Reader(data)
    generation = _read_header(reader, _REQUEST_MAGIC, version=_REQUEST_VERSION)
    options = {"assignment": {"coordinates": {}}, "routing": {}, "metric": {}}
    for owner, key, kind, _ in _options_fields(options):
        owner[key] = reader.scalar(kind)
    _validate_options(options)
    n, s, g, e = (reader.scalar("u32") for _ in range(4))
    reader.require(9 * n + 9 * s + 5 * g + 8 * e, "request payload")
    node_ids, stage_ids, goal_ids = (
        _read_ids(reader, count, label) for count, label in ((n, "node"), (s, "Stage"), (g, "Goal"))
    )
    reader.require(4 * (n + s) + 8 * e, "topology")
    nodes, stages = [], []
    for ids, records, key, limit in ((node_ids, nodes, "parentStage", s),
                                    (stage_ids, stages, "parentGoal", g)):
        for identity in ids:
            parent = reader.scalar("u32")
            if parent >= limit:
                raise LayoutTransportError(f"{key} out of range")
            records.append({"id": identity, key: parent})
    edges = []
    for _ in range(e):
        bottom, top = reader.scalar("u32"), reader.scalar("u32")
        if bottom >= n or top >= n or bottom == top:
            raise LayoutTransportError("edge endpoint out of range or self-loop")
        edges.append({"bottom": bottom, "top": top})
    reader.finish()
    return {"generation": generation, "options": options, "nodes": nodes,
            "stages": stages, "goals": [{"id": identity} for identity in goal_ids], "edges": edges}


def _validate_display(display: Mapping[str, Any]) -> tuple[int, int, int, int]:
    counts = tuple(_integer(display.get(key), "u32", key) for key in
                   ("nodeCount", "stageCount", "goalCount", "edgeCount"))
    objects = _array(display.get("objects"), "objects")
    offsets = _array(display.get("edgeOffsets"), "edgeOffsets")
    points = _array(display.get("points"), "points")
    if len(objects) != sum(counts[:3]) + 1 or len(offsets) != counts[3] + 1:
        raise LayoutTransportError("display object/offset counts do not match graph counts")
    for index, obj in enumerate(objects):
        obj = _mapping(obj, "object")
        if type(obj.get("present")) is not bool:
            raise LayoutTransportError("object presence must be boolean")
        values = [_integer(obj.get(key), "i64", key) for key in ("x", "y", "width", "height")]
        if values[2] < 0 or values[3] < 0:
            raise LayoutTransportError("negative object extent")
        if not obj["present"] and (index < counts[0] or any(values)):
            raise LayoutTransportError("absent node or nonzero absent geometry")
    for offset in offsets:
        _integer(offset, "u32", "edge offset")
    if offsets[0] != 0 or offsets[-1] != len(points):
        raise LayoutTransportError("edge offsets must cover all points")
    for point in points:
        point = _mapping(point, "point")
        _integer(point.get("x"), "i64", "point.x")
        _integer(point.get("y"), "i64", "point.y")
    for begin, end in zip(offsets, offsets[1:]):
        if end < begin + 2 or end > len(points):
            raise LayoutTransportError("edge must have at least two points")
        for index in range(begin + 1, end):
            a, b = points[index - 1], points[index]
            if a["x"] == b["x"] and a["y"] == b["y"]:
                raise LayoutTransportError("duplicate consecutive edge points")
    return counts


def encode_display(display: Mapping[str, Any]) -> bytes:
    """Encode Cartesian integer geometry; object order is nodes, Stages, Goals, root."""
    display = _mapping(display, "display")
    counts = _validate_display(display)
    writer = _Writer()
    _write_header(writer, _DISPLAY_MAGIC, display.get("generation"))
    for count in (*counts, len(display["points"]), 0):
        writer.scalar("u32", count)
    for obj in display["objects"]:
        writer.scalar("u32", int(obj["present"]))
        for key in ("x", "y", "width", "height"):
            writer.scalar("i64", obj[key])
    for offset in display["edgeOffsets"]:
        writer.scalar("u32", offset)
    for point in display["points"]:
        writer.scalar("i64", point["x"])
        writer.scalar("i64", point["y"])
    return writer.finish()


def decode_display(data: Any) -> dict[str, Any]:
    """Decode complete display geometry with count, offset and path validation."""
    reader = _Reader(data)
    generation = _read_header(reader, _DISPLAY_MAGIC)
    n, s, g, e, p, reserved = (reader.scalar("u32") for _ in range(6))
    if reserved:
        raise LayoutTransportError("nonzero display reserved word")
    reader.require(36 * (n + s + g + 1) + 4 * (e + 1) + 16 * p, "display payload")
    objects = []
    for _ in range(n + s + g + 1):
        present = reader.scalar("u32")
        if present > 1:
            raise LayoutTransportError("invalid object presence")
        obj = {key: reader.scalar("i64") for key in ("x", "y", "width", "height")}
        obj["present"] = bool(present)
        objects.append(obj)
    offsets = [reader.scalar("u32") for _ in range(e + 1)]
    points = [{"x": reader.scalar("i64"), "y": reader.scalar("i64")} for _ in range(p)]
    reader.finish()
    display = {"generation": generation, "nodeCount": n, "stageCount": s,
               "goalCount": g, "edgeCount": e, "objects": objects,
               "edgeOffsets": offsets, "points": points}
    _validate_display(display)
    return display


def _agree(request: Mapping[str, Any], display: Mapping[str, Any]) -> None:
    if request["generation"] != display["generation"] or any(
        len(request[records]) != display[count]
        for records, count in (("nodes", "nodeCount"), ("stages", "stageCount"),
                               ("goals", "goalCount"), ("edges", "edgeCount"))
    ):
        raise LayoutTransportError("generation request/display identity does not match")


def _write_generation_sections(generation, sections, *, work=False):
    # Reserve room for the durable envelope even for transient work output.
    if _ENVELOPE_BYTES + sum(len(section) for section in sections) > MAX_FILE_BYTES:
        raise LayoutTransportError("transport exceeds 1 GiB file-size limit")
    writer = _Writer()
    _write_header(writer, _WORK_MAGIC if work else _GENERATION_MAGIC, generation, 4)
    for kind, section in enumerate(sections, 1):
        writer.scalar("u32", kind)
        writer.scalar("u32", 0)
        writer.scalar("u64", len(section))
        if not work:
            writer.write(sha256(section).digest())
    for section in sections:
        writer.write(section)
    return writer.finish()


def _read_generation_sections(data, *, work=False):
    reader = _Reader(data)
    reader.require(88 if work else _ENVELOPE_BYTES, "generation header")
    generation = _read_header(reader, _WORK_MAGIC if work else _GENERATION_MAGIC, 4)
    descriptors = []
    for expected in range(1, 5):
        kind, reserved, length = reader.scalar("u32"), reader.scalar("u32"), reader.scalar("u64")
        digest = None if work else reader.take(32)
        if kind != expected or reserved or length > MAX_FILE_BYTES:
            raise LayoutTransportError("invalid section descriptor")
        descriptors.append((length, digest))
    size = sum(length for length, _ in descriptors)
    if _ENVELOPE_BYTES + size > MAX_FILE_BYTES:
        raise LayoutTransportError("transport exceeds 1 GiB file-size limit")
    reader.require(size, "generation sections")
    sections = []
    for length, digest in descriptors:
        section = reader.take(length)
        if digest is not None and sha256(section).digest() != digest:
            raise LayoutTransportError("section digest mismatch")
        sections.append(section)
    reader.finish()
    request, display = decode_request(sections[0]), decode_display(sections[1])
    _agree(request, display)
    if request["generation"] != generation:
        raise LayoutTransportError("generation mismatch")
    return generation, sections, request, display


def encode_generation(parts: Mapping[str, Any]) -> bytes:
    """Envelope four already-encoded sections in request/display/checkpoint/basis order."""
    parts = _mapping(parts, "generation parts")
    sections = [_binary(parts.get(key)) for key in ("request", "display", "checkpoint", "basis")]
    request, display = decode_request(sections[0]), decode_display(sections[1])
    _agree(request, display)
    return _write_generation_sections(request["generation"], sections)


def decode_generation(data: Any) -> dict[str, Any]:
    """Verify all lengths/digests before decoding owners; private bytes stay opaque."""
    generation, sections, request, display = _read_generation_sections(data)
    return {"generation": generation, "request": request, "display": display,
            "checkpoint": sections[2].tobytes(), "basis": sections[3].tobytes()}


def unwrap_generation(data: Any) -> bytes:
    """Verify a persisted OPGENR02 and produce transient OPWORK02 for the engine.

    Sections are copied verbatim, including private state. A work bundle is not
    a persisted generation and is never accepted by the durable decoder.
    """
    generation, sections, _, _ = _read_generation_sections(data)
    return _write_generation_sections(generation, sections, work=True)


def wrap_generation(data: Any) -> bytes:
    """Validate an engine OPWORK02 and add the unchanged durable SHA-256 envelope.

    The caller must still match the embedded request to the job before publication.
    """
    generation, sections, _, _ = _read_generation_sections(data, work=True)
    return _write_generation_sections(generation, sections)


def can_resume_generation(parts: Mapping[str, Any]) -> bool:
    """State-format compatibility, independent of executable bytes or backend.

    These are the version headers accepted by the packaged C readers. Private
    payloads remain opaque here; the engine validates their contents on import.
    Both hashed and structured basis identities are supported by that reader.
    """
    return (parts["checkpoint"][:12] == b"OPCACHE3\x03\0\0\0"
            and parts["basis"][:12] in (b"INCSTA03\x03\0\0\0", b"INCSTA04\x04\0\0\0"))

"""Standalone native transport boundary checks."""

from hashlib import sha256
import struct

import pytest

from openphysics.layout import transport as codec


@pytest.fixture
def authored():
    return {
        "generation": 9_999_999_999_999_999_999,
        "options": codec.default_options(),
        "nodes": [{"id": "\ufeffnode-α", "parentStage": 0},
                  {"id": "node-α", "parentStage": 0}],
        "stages": [{"id": "stage-1", "parentGoal": 0}],
        "goals": [{"id": "goal-1"}],
        "edges": [{"bottom": 0, "top": 1}, {"bottom": 0, "top": 1}],
    }


@pytest.fixture
def display(authored):
    return {
        "generation": authored["generation"], "nodeCount": 2, "stageCount": 1,
        "goalCount": 1, "edgeCount": 2,
        "objects": [{"present": True, "x": index, "y": -2, "width": 3, "height": 4}
                    for index in range(5)],
        "edgeOffsets": [0, 2, 4],
        "points": [{"x": 1, "y": 2}, {"x": 3, "y": 4},
                   {"x": 1, "y": 2}, {"x": 3, "y": 4}],
    }


def _parts(authored, display):
    return {"request": codec.encode_request(authored), "display": codec.encode_display(display),
            "checkpoint": b"opaque checkpoint\0", "basis": b"opaque basis\xff"}


def _mutate(data, offset, value, kind="I"):
    result = bytearray(data)
    struct.pack_into("<" + kind, result, offset, value)
    return result


def test_defaults_are_independent_and_complete():
    first = codec.default_options()
    first["assignment"]["coordinates"]["node_width"] = 0
    assert codec.default_options()["assignment"]["coordinates"]["node_width"] == 144
    empty = {"generation": 1, "options": codec.default_options(),
             "nodes": [], "stages": [], "goals": [], "edges": []}
    encoded = codec.encode_request(empty)
    assert len(encoded) == 24 + 316 + 16
    assert struct.unpack_from("<I", encoded, 8) == (3,)
    assert codec.decode_request(encoded) == empty


def test_request_inverse_preserves_ids_order_multiplicity_and_u64(authored):
    authored["generation"] = (1 << 64) - 1
    authored["nodes"][0]["id"] = "\ufeff" + "α" * 2045 + "abc"
    authored["nodes"][1]["id"] = "é"
    authored["stages"][0]["id"] = "e\u0301"
    authored["goals"][0]["id"] = "é"  # Uniqueness is within each kind.
    data = codec.encode_request(authored)
    assert codec.decode_request(data) == authored
    assert codec.encode_request(codec.decode_request(memoryview(data))) == data


@pytest.mark.parametrize("change", [
    lambda r: r.update(generation=0),
    lambda r: r.update(generation=1 << 64),
    lambda r: r.update(generation=True),
    lambda r: r["nodes"][0].update(id=""),
    lambda r: r["nodes"][0].update(id="a\0b"),
    lambda r: r["nodes"][0].update(id="\ud800"),
    lambda r: r["nodes"][0].update(id="a" * 4097),
    lambda r: r["nodes"][1].update(id=r["nodes"][0]["id"]),
    lambda r: r["nodes"][0].update(parentStage=1),
    lambda r: r["nodes"][0].update(parentStage=-1),
    lambda r: r["stages"][0].update(parentGoal=1),
    lambda r: r["edges"][0].update(bottom=2),
    lambda r: r["edges"][0].update(top=0),
    lambda r: r["options"]["assignment"].update(search_policy=0),
    lambda r: r["options"]["assignment"].update(dependency_weight=1 << 32),
    lambda r: r["options"]["assignment"]["coordinates"].update(node_width=-1),
    lambda r: r["options"]["metric"].update(passage_width=1 << 63),
    lambda r: r["options"]["metric"].update(wire_wall_gap=-1),
    lambda r: r["options"]["metric"].update(wire_wall_gap=1 << 63),
    lambda r: r["options"]["metric"].pop("wire_wall_gap"),
    lambda r: r["options"]["routing"].update(top_bottom_only=2),
    lambda r: r["options"].update(retain_vertical_start_order=0),
    lambda r: r["options"].pop("metric"),
])
def test_request_writer_rejects_invalid_boundaries(authored, change):
    change(authored)
    with pytest.raises(codec.LayoutTransportError):
        codec.encode_request(authored)


@pytest.mark.parametrize("offset,value,kind", [
    (8, 2, "I"), (8, 4, "I"), (12, 1, "I"), (16, 0, "Q"),
    (340, 0xffff_ffff, "I"), (344, 0xffff_ffff, "I"),
    (348, 0xffff_ffff, "I"), (352, 0xffff_ffff, "I"),
    (356, 0, "I"), (356, 4097, "I"),
    (44, -1, "q"), (140, 0, "I"), (232, -1, "q"), (336, 0, "I"),
])
def test_request_reader_rejects_headers_counts_ids_and_options(authored, offset, value, kind):
    data = _mutate(codec.encode_request(authored), offset, value, kind)
    with pytest.raises(codec.LayoutTransportError):
        codec.decode_request(data)


def test_request_reader_rejects_utf8_nul_duplicate_and_parent_maps(authored):
    data = codec.encode_request(authored)
    for byte in (0, 0xff):
        damaged = bytearray(data)
        damaged[360] = byte
        with pytest.raises(codec.LayoutTransportError):
            codec.decode_request(damaged)
    # Equal-width replacement preserves the remaining record boundaries.
    authored["nodes"][0]["id"], authored["nodes"][1]["id"] = "first", "other"
    data = codec.encode_request(authored)
    duplicate = data.replace(b"other", b"first")
    with pytest.raises(codec.LayoutTransportError, match="duplicate"):
        codec.decode_request(duplicate)
    for offset in (-28, -20, -8):  # First parent, Stage parent, final edge source.
        with pytest.raises(codec.LayoutTransportError):
            codec.decode_request(_mutate(data, len(data) + offset, 0xffff_ffff))


def test_request_all_truncated_prefixes_and_trailing_bytes(authored):
    data = codec.encode_request(authored)
    for length in range(len(data)):
        with pytest.raises(codec.LayoutTransportError):
            codec.decode_request(data[:length])
    with pytest.raises(codec.LayoutTransportError, match="trailing"):
        codec.decode_request(data + b"\0")


def test_display_exact_integer_bounds_and_absent_container(display):
    display["objects"][0].update(x=-(1 << 63), y=(1 << 63) - 1, width=(1 << 63) - 1)
    display["objects"][2].update(present=False, x=0, y=0, width=0, height=0)
    display["points"][0].update(x=-(1 << 63), y=(1 << 63) - 1)
    data = codec.encode_display(display)
    assert codec.decode_display(data) == display
    assert codec.encode_display(codec.decode_display(data)) == data


@pytest.mark.parametrize("change", [
    lambda d: d.update(generation=0),
    lambda d: d["objects"][0].update(present=False),
    lambda d: d["objects"][2].update(present=False),
    lambda d: d["objects"][2].update(present=1),
    lambda d: d["objects"][2].update(width=-1),
    lambda d: d["objects"][2].update(x=1 << 63),
    lambda d: d.update(nodeCount=3),
    lambda d: d.update(edgeOffsets=[0, 1, 4]),
    lambda d: d.update(edgeOffsets=[1, 2, 4]),
    lambda d: d.update(edgeOffsets=[0, 2, 5]),
    lambda d: d.update(edgeOffsets=[0, 3, 4]),
    lambda d: d["points"][1].update(d["points"][0]),
])
def test_display_writer_rejects_invalid_geometry(display, change):
    change(display)
    with pytest.raises(codec.LayoutTransportError):
        codec.encode_display(display)


@pytest.mark.parametrize("offset,value", [
    (8, 3), (12, 1), (24, 0xffff_ffff), (36, 0xffff_ffff),
    (40, 0xffff_ffff), (44, 1), (48, 2), (48, 0),
    (48 + 36 * 5 + 4, 1),
])
def test_display_reader_rejects_invalid_counts_presence_and_offsets(display, offset, value):
    with pytest.raises(codec.LayoutTransportError):
        codec.decode_display(_mutate(codec.encode_display(display), offset, value))


def test_display_all_truncated_prefixes_and_trailing_bytes(display):
    data = codec.encode_display(display)
    for length in range(len(data)):
        with pytest.raises(codec.LayoutTransportError):
            codec.decode_display(data[:length])
    with pytest.raises(codec.LayoutTransportError, match="trailing"):
        codec.decode_display(data + b"\0")


def test_generation_inverse_and_opaque_owners(authored, display):
    parts = _parts(authored, display)
    data = codec.encode_generation(parts)
    result = codec.decode_generation(bytearray(data))
    assert result == {"generation": authored["generation"], "request": authored,
                      "display": display, "checkpoint": parts["checkpoint"], "basis": parts["basis"]}
    assert codec.encode_generation(_parts(result["request"], result["display"])) == data
    assert isinstance(result["checkpoint"], bytes) and isinstance(result["basis"], bytes)


def test_generation_checks_all_four_digests_before_decoding(authored, display):
    parts = _parts(authored, display)
    data = codec.encode_generation(parts)
    offset = 216
    for part in parts.values():
        damaged = bytearray(data)
        damaged[offset] ^= 1
        with pytest.raises(codec.LayoutTransportError, match="digest"):
            codec.decode_generation(damaged)
        offset += len(part)
    damaged = bytearray(data)
    damaged[216] ^= 1  # Malformed request with a correct descriptor digest.
    damaged[40:72] = sha256(damaged[216:216 + len(parts["request"])]).digest()
    damaged[-1] ^= 1
    with pytest.raises(codec.LayoutTransportError, match="digest"):
        codec.decode_generation(damaged)


@pytest.mark.parametrize("offset,value,kind", [
    (8, 3, "I"), (12, 3, "I"), (16, 0, "Q"), (16, 1, "Q"),
    (24, 2, "I"), (28, 1, "I"), (32, 1 << 63, "Q"),
])
def test_generation_rejects_envelope_boundary_fields(authored, display, offset, value, kind):
    data = codec.encode_generation(_parts(authored, display))
    with pytest.raises(codec.LayoutTransportError):
        codec.decode_generation(_mutate(data, offset, value, kind))


def test_generation_requires_matching_request_display_and_exact_length(authored, display):
    display["generation"] += 1
    with pytest.raises(codec.LayoutTransportError, match="does not match"):
        codec.encode_generation(_parts(authored, display))
    display["generation"] -= 1
    data = codec.encode_generation(_parts(authored, display))
    with pytest.raises(codec.LayoutTransportError, match="truncated"):
        codec.decode_generation(data[:-1])
    with pytest.raises(codec.LayoutTransportError, match="trailing"):
        codec.decode_generation(data + b"\0")


def test_file_bound_is_checked_on_read_and_write(authored, monkeypatch):
    data = codec.encode_request(authored)
    monkeypatch.setattr(codec, "MAX_FILE_BYTES", len(data) - 1)
    with pytest.raises(codec.LayoutTransportError, match="file-size"):
        codec.decode_request(data)
    with pytest.raises(codec.LayoutTransportError, match="file-size"):
        codec.encode_request(authored)


def test_host_envelope_boundary_preserves_every_section(authored, display):
    durable = codec.encode_generation(_parts(authored, display))
    work = codec.unwrap_generation(durable)
    assert work[:8] == b"OPWORK02" and len(work) == len(durable) - 128
    assert codec.wrap_generation(work) == durable
    assert codec.unwrap_generation(codec.wrap_generation(work)) == work
    # Neither boundary silently treats the other format as unchecked input.
    for operation, wrong in ((codec.decode_generation, work),
                             (codec.unwrap_generation, work),
                             (codec.wrap_generation, durable)):
        with pytest.raises(codec.LayoutTransportError):
            operation(wrong)
    for length in range(len(work)):
        with pytest.raises(codec.LayoutTransportError):
            codec.wrap_generation(work[:length])
    with pytest.raises(codec.LayoutTransportError, match="trailing"):
        codec.wrap_generation(work + b"x")
    for offset in (8, 12, 16, 24, 28, 32):
        bad = _mutate(work, offset, 0xffffffff)
        with pytest.raises(codec.LayoutTransportError):
            codec.wrap_generation(bad)
    # Corruption in each opaque or public stored section is rejected before
    # any unchecked engine bundle can be created.
    offset = 216
    for section in _parts(authored, display).values():
        damaged = bytearray(durable)
        damaged[offset] ^= 1
        with pytest.raises(codec.LayoutTransportError, match="digest"):
            codec.unwrap_generation(damaged)
        offset += len(section)

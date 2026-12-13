"""The one encoder, and the identities built from it."""

from __future__ import annotations

from typing import get_args

import pytest

from openphysics.errors import ValidationError
from openphysics.sharing.canonical import (
    ANCHOR_KEYS,
    anchor_from_json,
    anchor_to_json,
    canonical_json,
    file_unit_id,
    object_hash,
    parse_file_unit_id,
)
from openphysics.sharing.types import AnchorKind, FileAnchor


def test_canonical_json_is_the_contracts_encoder_line() -> None:
    assert canonical_json({"b": 1, "a": [2, {"d": 4, "c": 3}]}) == (
        b'{"a":[2,{"c":3,"d":4}],"b":1}'
    )


def test_canonical_json_preserves_non_ascii_and_adds_no_newline() -> None:
    assert canonical_json({"label": "Γ-function"}) == '{"label":"Γ-function"}'.encode()


def test_canonical_json_refuses_a_non_finite_float() -> None:
    with pytest.raises(ValidationError):
        canonical_json({"x": float("inf")})
    with pytest.raises(ValidationError):
        canonical_json({"x": float("nan")})


def test_canonical_json_refuses_an_unencodable_value() -> None:
    with pytest.raises(ValidationError):
        canonical_json({"x": object()})


def test_object_hash_is_the_sha256_of_the_bytes() -> None:
    assert object_hash(b"") == (
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    )


def test_the_anchor_key_table_covers_every_anchor_kind() -> None:
    assert set(ANCHOR_KEYS) == set(get_args(AnchorKind))


def test_an_anchor_carries_only_the_keys_its_kind_names() -> None:
    assert anchor_to_json(FileAnchor(kind="project")) == {"kind": "project"}
    assert anchor_to_json(
        FileAnchor(kind="working_dir", target="target-77ab", revision=2, dir="code")
    ) == {"kind": "working_dir", "target": "target-77ab", "revision": 2, "dir": "code"}
    assert anchor_to_json(
        FileAnchor(kind="paper_dir", paper="doi:10.1000/xyz", target="ignored")
    ) == {"kind": "paper_dir", "paper": "doi:10.1000/xyz"}


@pytest.mark.parametrize(
    "anchor",
    [
        FileAnchor(kind="project"),
        FileAnchor(kind="working_dir", target="target-77ab", revision=2, dir="code"),
        FileAnchor(kind="paper_dir", paper="doi:10.1000/xyz"),
    ],
)
def test_the_anchor_codec_round_trips(anchor: FileAnchor) -> None:
    assert anchor_from_json(anchor_to_json(anchor)) == anchor


def test_an_anchor_missing_a_key_its_kind_names_is_refused() -> None:
    with pytest.raises(ValidationError):
        anchor_to_json(FileAnchor(kind="working_dir", target="target-77ab", dir="code"))
    with pytest.raises(ValidationError):
        anchor_from_json({"kind": "paper_dir"})


def test_an_anchor_carrying_a_foreign_key_is_refused() -> None:
    with pytest.raises(ValidationError):
        anchor_from_json({"kind": "project", "target": "target-77ab"})


def test_an_unknown_anchor_kind_is_refused() -> None:
    with pytest.raises(ValidationError):
        anchor_from_json({"kind": "sketchbook"})


def test_a_working_dir_anchor_names_one_of_the_two_directories() -> None:
    with pytest.raises(ValidationError):
        anchor_to_json(
            FileAnchor(kind="working_dir", target="target-77ab", revision=2, dir="notes")
        )


def test_file_unit_ids_read_as_the_contract_writes_them() -> None:
    assert (
        file_unit_id(FileAnchor(kind="project"), "write-up/intro.tex")
        == '[{"kind":"project"},"write-up/intro.tex"]'
    )
    assert file_unit_id(
        FileAnchor(kind="working_dir", target="target-77ab", revision=2, dir="code"),
        "solver.py",
    ) == (
        '[{"dir":"code","kind":"working_dir","revision":2,'
        '"target":"target-77ab"},"solver.py"]'
    )
    assert (
        file_unit_id(FileAnchor(kind="paper_dir", paper="doi:10.1000/xyz"), "notes.md")
        == '[{"kind":"paper_dir","paper":"doi:10.1000/xyz"},"notes.md"]'
    )


@pytest.mark.parametrize(
    "path",
    ["write-up/intro.tex", "a b/c.tex", "Γ/δ.md", 'odd"quote.txt', "back\\slash.txt"],
)
def test_the_file_unit_id_inverts_for_any_path_the_encoder_represents(path: str) -> None:
    anchor = FileAnchor(kind="paper_dir", paper="doi:10.1000/xyz")
    assert parse_file_unit_id(file_unit_id(anchor, path)) == (anchor, path)


def test_a_malformed_file_unit_id_is_refused() -> None:
    for bad in ["", "not json", "[]", '[{"kind":"project"}]', '{"kind":"project"}']:
        with pytest.raises(ValidationError):
            parse_file_unit_id(bad)


@pytest.mark.parametrize(
    "alias",
    [
        '[{"kind": "project"}, "write-up/intro.tex"]',
        ' [{"kind":"project"},"write-up/intro.tex"]',
        '[{"kind":"project"},"write-up/intro.tex"]\n',
        '[{"kind":"project"},"write-up\\/intro.tex"]',
        '[{"dir":"code","revision":2,"kind":"working_dir","target":"t-1"},"a.py"]',
    ],
    ids=["spaced", "leading-space", "trailing-newline", "escaped-slash", "keys-unsorted"],
)
def test_a_file_unit_id_not_in_its_canonical_form_is_refused(alias: str) -> None:
    """Only `file_unit_id`'s exact form is an id, so one file has one id and a
    copy of it spelled otherwise names no unit (F5, review round 2, S5)."""
    with pytest.raises(ValidationError, match="canonical form"):
        parse_file_unit_id(alias)


# --- the fleet review's hostile inputs (F5) ---------------------------------


@pytest.mark.parametrize(
    "value",
    [{"a": "\ud800"}, ["\udc80"], {"\udcff": 1}],
    ids=["value", "array-member", "key"],
)
def test_canonical_json_refuses_a_string_that_does_not_encode_as_utf8(value) -> None:
    """A lone surrogate passes `json.dumps` and fails only the encode; it is a
    value the encoder cannot write, refused like any other (library-031)."""
    with pytest.raises(ValidationError, match="not canonically encodable"):
        canonical_json(value)


def test_a_file_unit_id_refuses_a_path_that_does_not_encode_as_utf8_naming_it() -> None:
    """What `os.listdir` makes of a non-UTF-8 name byte is refused with the
    path in the message, as the Push's manifest codec refuses it."""
    with pytest.raises(ValidationError, match=r"write-up/bad\\udcff\.tex"):
        file_unit_id(FileAnchor(kind="project"), "write-up/bad\udcff.tex")


@pytest.mark.parametrize(
    "unit_id",
    [
        "[" * 20_000 + "]" * 20_000,
        '[{"kind":"project"},' + "[" * 20_000 + "]" * 20_000 + "]",
        '[{"kind":"project","x":' + '{"a":' * 20_000 + "1" + "}" * 20_000 + '},"p"]',
        '[{"kind":"project"},"\\ud800"]',
    ],
    ids=["deep-array", "deep-path", "deep-anchor-object", "lone-surrogate-path"],
)
def test_a_file_unit_id_nested_too_deep_or_not_text_is_refused(unit_id: str) -> None:
    """The decoder's `RecursionError` is an id that does not parse, and a path
    `file_unit_id` could not have written is not one (library-036)."""
    with pytest.raises(ValidationError):
        parse_file_unit_id(unit_id)


@pytest.mark.parametrize(
    "path, contained",
    [
        ("write-up/intro.tex", True),
        ("a b/Γ.md", True),
        ("write-up/a\x00b.tex", False),
        ("write-up/\ud800b.tex", False),
        ("write-up/\udcffb.tex", False),
        ("../escape", False),
        ("a/./b", False),
        ("a\\..\\b", False),
        ("/rooted", False),
        ("\\rooted", False),
        ("a//b", False),
        ("", False),
    ],
)
def test_a_stored_path_is_writable_text_inside_its_tree(path: str, contained: bool) -> None:
    """The one stored-path rule: text holding no U+0000, no leading separator,
    and no empty, `.` or `..` component under either separator (library-016)."""
    from openphysics.sharing.canonical import is_contained_path

    assert is_contained_path(path) is contained


# --- how deep a value nests ---------------------------------------------------


@pytest.mark.parametrize(
    "value, levels",
    [
        (7, 0),
        ("text", 0),
        (None, 0),
        ([], 1),
        ([1], 1),
        ({}, 1),
        ({"a": 1}, 1),
        ({"a": [1]}, 2),
        ([[], [[]], {"b": [{"c": 1}]}], 4),
    ],
    ids=["integer", "string", "null", "empty-list", "list", "empty-object", "object",
         "object-of-a-list", "deepest-branch"],
)
def test_nesting_counts_the_levels_of_lists_and_objects(value, levels: int) -> None:
    """A scalar nests no level, a list or an object of scalars one, and a value
    as many as its deepest branch."""
    from openphysics.sharing.canonical import nesting

    assert nesting(value) == levels


def _from_frames(frames: int, call):
    """``call``'s answer, called ``frames`` frames deeper than the caller."""
    if frames:
        return _from_frames(frames - 1, call)
    return call()


def test_nesting_measures_ten_thousand_levels_from_a_deep_stack() -> None:
    """The count keeps a stack of its own: a value nested 10,000 levels is
    measured from a caller 500 frames deep."""
    from openphysics.sharing.canonical import nesting

    value: list = []
    for _ in range(10_000 - 1):
        value = [value]

    assert _from_frames(500, lambda: nesting(value)) == 10_000

"""An entry of the user's guidance save may name its audience apart from its
labels (`daemon-api-contract.md` §Agent MCP guidance tools, `data-model.md`
§Project Guidance).

`audience` is a list of names, each `main`, a role id, or a name one of the
row's audience tags held before the call. The save edits the row's tags in
place: a label stays where it stands, an audience tag whose name the list
holds stays as stored, every other audience tag goes, and a name the row
lacks is added as `only-<name>` after the last tag. A list that names the
audience the row has changes nothing.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from openphysics import skills
from openphysics.errors import ValidationError
from openphysics.logging import read_log_records
from openphysics.skills import load_builtin_source_library
from openphysics.store import ensure_project
from openphysics.store import project_guidance as guidance_module

_ROLE_IDS = ", ".join(
    meta.role_id for meta in load_builtin_source_library().list_role_metadata()
)
_SEEDED_AT = "2026-10-01T00:00:00Z"
_NOW = "2026-11-01T00:00:00Z"


@pytest.fixture()
def clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guidance_module, "utc_now", lambda: _NOW)


def _install(store: Any, entry_id: str, tags: list[str]) -> None:
    """A row as a sharing install writes it, its tags as they come."""
    store.apply_shared_guidance_entries(
        [
            {
                "id": entry_id,
                "title": None,
                "content": f"Content {entry_id}.",
                "enabled": 1,
                "ordering": 0,
                "author_kind": "human",
                "author_role": None,
                "author_user": "",
                "tags": tags,
                "created_at": _SEEDED_AT,
                "updated_at": _SEEDED_AT,
            }
        ]
    )


def _tags(store: Any, entry_id: str) -> list[str]:
    with sqlite3.connect(store.paths.db_path) as conn:
        row = conn.execute(
            "SELECT tags FROM project_guidance_entries WHERE id = ?", (entry_id,)
        ).fetchone()
    return json.loads(row[0])


def _rows(store: Any) -> dict[str, tuple[Any, ...]]:
    with sqlite3.connect(store.paths.db_path) as conn:
        return {
            row[0]: tuple(row)
            for row in conn.execute("SELECT * FROM project_guidance_entries")
        }


def _store(project_root: Path, tags: list[str]) -> Any:
    store = ensure_project(project_root)
    _install(store, "a", tags)
    return store


def _save(store: Any, *entries: dict[str, Any]) -> None:
    store.update_project_guidance(list(entries), actor="human")


# --- the edit in place ----------------------------------------------------------


def test_a_tick_after_another_writer_added_a_label_keeps_the_label(project_root: Path) -> None:
    store = _store(project_root, ["only-writer"])
    store.propose_guidance_entries(
        [{"id": "a", "content": "Content a.", "tags": ["only-writer", "notation"]}], actor="agent"
    )

    _save(store, {"id": "a", "audience": ["main"]})

    assert _tags(store, "a") == ["notation", "only-main"]


def test_a_tick_that_clears_the_last_audience_leaves_a_label_added_since(
    project_root: Path,
) -> None:
    store = _store(project_root, ["only-main"])
    store.propose_guidance_entries(
        [{"id": "a", "content": "Content a.", "tags": ["only-main", "notation"]}], actor="agent"
    )

    _save(store, {"id": "a", "audience": []})

    assert _tags(store, "a") == ["notation"]


def test_a_list_naming_the_audience_the_row_has_moves_nothing(
    project_root: Path, clock: None
) -> None:
    store = _store(project_root, ["first", "Only-Main", "second", "only-writer"])
    before = _rows(store)
    revision = store.get_revision("guidance")

    _save(store, {"id": "a", "audience": ["WRITER", " main "]})

    assert _rows(store) == before
    assert store.get_revision("guidance") == revision


def test_an_empty_list_over_a_row_with_no_audience_tag_changes_nothing(
    project_root: Path, clock: None
) -> None:
    store = _store(project_root, ["notation"])
    before = _rows(store)
    revision = store.get_revision("guidance")

    _save(store, {"id": "a", "audience": []})

    assert _rows(store) == before
    assert store.get_revision("guidance") == revision


def test_a_role_is_added_after_the_last_tag_and_a_stored_only_main_stays_one_tag_as_stored(
    project_root: Path, clock: None
) -> None:
    store = _store(project_root, ["Only-Main", "label"])

    _save(store, {"id": "a", "audience": ["main", "Writer", "writer"]})

    assert _tags(store, "a") == ["Only-Main", "label", "only-writer"]
    assert store.get_project_guidance()["entries"][0]["updated_at"] == _NOW


def test_a_stored_audience_that_names_no_role_stays_where_named_and_goes_where_not(
    project_root: Path,
) -> None:
    store = _store(project_root, ["only-oldrole", "x"])

    _save(store, {"id": "a", "audience": ["oldrole", "main"]})
    assert _tags(store, "a") == ["only-oldrole", "x", "only-main"]

    _save(store, {"id": "a", "audience": ["main"]})
    assert _tags(store, "a") == ["x", "only-main"]


def test_a_stored_bare_only_is_kept_by_a_list_that_names_the_empty_name(
    project_root: Path,
) -> None:
    store = _store(project_root, ["only-", "label"])

    _save(store, {"id": "a", "audience": ["", "main"]})

    assert _tags(store, "a") == ["only-", "label", "only-main"]


@pytest.mark.parametrize(
    ("stored", "names"),
    [
        (["only- main"], [" main"]),
        (["only- main"], ["main"]),
        (["only-\tmain", "x"], ["main"]),
        (["label", "only- oldrole"], [" oldrole"]),
    ],
)
def test_a_held_tag_named_by_its_trimmed_name_stays_as_stored_and_moves_nothing(
    project_root: Path, clock: None, stored: list[str], names: list[str]
) -> None:
    store = _store(project_root, stored)
    before = _rows(store)
    revision = store.get_revision("guidance")

    _save(store, {"id": "a", "audience": names})

    assert _rows(store) == before
    assert store.get_revision("guidance") == revision


def test_a_tick_of_another_box_keeps_a_held_tag_with_white_space_after_its_prefix(
    project_root: Path,
) -> None:
    store = _store(project_root, ["only- main", "label"])

    _save(store, {"id": "a", "audience": [" main", "writer"]})

    assert _tags(store, "a") == ["only- main", "label", "only-writer"]


def test_a_held_name_sent_in_its_stored_letter_case_is_taken_and_kept_as_stored(
    project_root: Path,
) -> None:
    store = _store(project_root, ["only-Ᲊx", "notation"])

    _save(store, {"id": "a", "audience": ["Ᲊx", "writer"]})

    assert _tags(store, "a") == ["only-Ᲊx", "notation", "only-writer"]


def test_a_name_only_the_stored_row_held_is_taken_after_an_entry_that_cleared_it(
    project_root: Path,
) -> None:
    store = _store(project_root, ["Only-OldRole"])

    _save(store, {"id": "a", "audience": []}, {"id": "a", "audience": ["OldRole"]})

    assert _tags(store, "a") == ["only-oldrole"]


def test_two_entries_for_one_row_a_label_then_an_audience(project_root: Path) -> None:
    store = _store(project_root, ["only-writer"])

    _save(
        store,
        {"id": "a", "tags": ["only-writer", "notation"]},
        {"id": "a", "audience": ["main"]},
    )

    assert _tags(store, "a") == ["notation", "only-main"]


def test_tags_null_with_audience_is_taken_and_audience_null_changes_nothing(
    project_root: Path, clock: None
) -> None:
    store = _store(project_root, ["label", "only-main"])

    _save(store, {"id": "a", "tags": None, "audience": ["writer"]})
    assert _tags(store, "a") == ["label", "only-writer"]

    before = _rows(store)
    revision = store.get_revision("guidance")
    _save(store, {"id": "a", "audience": None})
    assert _rows(store) == before
    assert store.get_revision("guidance") == revision


# --- a new entry ------------------------------------------------------------------


def test_a_new_entry_carrying_audience_has_the_audiences_tags(project_root: Path) -> None:
    store = ensure_project(project_root)

    _save(
        store,
        {"content": "No id.", "audience": ["writer", "Main", "writer"]},
        {"id": "n", "content": "An id.", "enabled": True, "audience": []},
    )

    entries = store.get_project_guidance()["entries"]
    assert [entry["tags"] for entry in entries] == [["only-writer", "only-main"], []]


# --- refusals ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entries", "message"),
    [
        (
            [{"id": "a", "audience": [" Nobody "]}],
            f"Entry a: 'Nobody' is no audience: use main, or one of {_ROLE_IDS}.",
        ),
        (
            [{"id": "a", "title": "Kept."}, {"content": "New.", "audience": ["main", "nobody"]}],
            f"The entry at index 1: 'nobody' is no audience: use main, or one of {_ROLE_IDS}.",
        ),
        (
            [{"id": "n", "content": "New.", "enabled": True, "audience": ["oldrole"]}],
            f"Entry n: 'oldrole' is no audience: use main, or one of {_ROLE_IDS}.",
        ),
        ([{"id": "a", "tags": [], "audience": []}], "Entry a: send tags or audience, not both."),
        (
            [{"id": "a"}, {"content": "New.", "tags": ["x"], "audience": ["main"]}],
            "The entry at index 1: send tags or audience, not both.",
        ),
        ([{"id": "a", "audience": "main"}], "Entry a: audience must be a list of text."),
        ([{"id": "a", "audience": [1]}], "Entry a: audience must be a list of text."),
        ([{"id": "a", "audience": {"main": True}}], "Entry a: audience must be a list of text."),
    ],
)
def test_each_refusal_writes_nothing_and_is_not_logged_as_a_failed_write(
    project_root: Path, entries: list[dict[str, Any]], message: str
) -> None:
    store = _store(project_root, ["only-main"])
    before = _rows(store)
    revision = store.get_revision("guidance")

    with pytest.raises(ValidationError) as excinfo:
        _save(store, *entries)

    assert str(excinfo.value) == message
    assert _rows(store) == before
    assert store.get_revision("guidance") == revision
    assert [
        record for record in read_log_records(store.paths) if record["event"] == "store_write_failed"
    ] == []


# --- the role catalogue -------------------------------------------------------------


def test_the_role_catalogue_is_read_before_the_transaction_for_an_audience_name(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(project_root, [])
    store_class = type(store)
    open_transactions: list[bool] = []
    write_transaction = store_class._write_transaction

    @contextmanager
    def recording_transaction(self: Any, *args: Any, **kwargs: Any) -> Iterator[Any]:
        open_transactions.append(True)
        try:
            with write_transaction(self, *args, **kwargs) as conn:
                yield conn
        finally:
            open_transactions.pop()

    load_library = skills.load_builtin_source_library
    reads_inside_a_transaction: list[bool] = []

    def recording_load() -> Any:
        reads_inside_a_transaction.append(bool(open_transactions))
        return load_library()

    monkeypatch.setattr(store_class, "_write_transaction", recording_transaction)
    monkeypatch.setattr(skills, "load_builtin_source_library", recording_load)

    _save(store, {"id": "a", "audience": ["writer"]})
    _save(store, {"content": "New.", "audience": [" Calculator "]})

    assert reads_inside_a_transaction == [False, False]
    assert [entry["tags"] for entry in store.get_project_guidance()["entries"]] == [
        ["only-writer"],
        ["only-calculator"],
    ]

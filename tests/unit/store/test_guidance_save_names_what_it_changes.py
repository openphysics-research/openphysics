"""The user's guidance save names what it changes (`data-model.md` §Project
Guidance, `daemon-api-contract.md` §Agent MCP guidance tools).

`update_project_guidance` takes `entries` to add or change, `delete` and
`order`; a row the body names in none of them keeps its fields. A row's
`updated_at` moves only where one of its five fields changed, its `ordering`
only where the save had to renumber it, and a save that changes nothing moves
no revision and leaves the rendered file. Each check that reads `updated_at`
pins the clock, a check of the rendered file backdates it first, and a check of
`ordering` starts from a list with a gap.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from openphysics.errors import ValidationError
from openphysics.logging import read_log_records
from openphysics.store import ensure_project
from openphysics.store import project_guidance as guidance_module

_SEEDED_AT = "2026-10-01T00:00:00Z"


_NOW = "2026-11-01T00:00:00Z"


@pytest.fixture()
def clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guidance_module, "utc_now", lambda: _NOW)


def _install(store: Any, *rows: tuple[str, int], created_at: str = _SEEDED_AT) -> None:
    """Rows as a sharing install writes them: ``(id, ordering)``, each enabled,
    each its id's content, all stamped ``created_at``."""
    store.apply_shared_guidance_entries(
        [
            {
                "id": row_id,
                "title": f"Title {row_id}",
                "content": f"Content {row_id}.",
                "enabled": 1,
                "ordering": ordering,
                "author_kind": "human",
                "author_role": None,
                "author_user": "",
                "tags": ["label"],
                "created_at": created_at,
                "updated_at": created_at,
            }
            for row_id, ordering in rows
        ]
    )
    store.render_project_guidance()


def _rows(store: Any) -> dict[str, dict[str, Any]]:
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.row_factory = sqlite3.Row
        return {
            row["id"]: dict(row)
            for row in conn.execute(
                "SELECT id, title, content, enabled, ordering, author_kind, "
                "author_role, tags, created_at, updated_at FROM project_guidance_entries"
            )
        }


def _read_order(store: Any) -> list[str]:
    return [entry["id"] for entry in store.get_project_guidance()["entries"]]


def _bookkeeping(store: Any) -> tuple[Any, ...]:
    with sqlite3.connect(store.paths.db_path) as conn:
        return conn.execute(
            "SELECT updated_at, updated_by FROM project_guidance WHERE guidance_id = 'default'"
        ).fetchone()


def _failed_writes(store: Any) -> list[str]:
    return [
        record["context"]["exception_type"]
        for record in read_log_records(store.paths)
        if record["event"] == "store_write_failed"
    ]


def _gapped(project_root: Path) -> Any:
    store = ensure_project(project_root)
    _install(store, ("a", 0), ("b", 5), ("c", 9), ("d", 12))
    return store


# --- what a save writes -------------------------------------------------------


def test_a_save_of_one_field_writes_that_field_and_that_rows_updated_at_alone(
    project_root: Path, clock: None
) -> None:
    store = _gapped(project_root)
    before = _rows(store)
    revision = store.get_revision("guidance")

    store.update_project_guidance([{"id": "b", "enabled": False}], actor="human")

    after = _rows(store)
    expected = {row_id: dict(row) for row_id, row in before.items()}
    expected["b"].update(enabled=0, updated_at=_NOW)
    assert after == expected
    assert store.get_revision("guidance") == revision + 1


def test_a_save_that_changes_nothing_moves_nothing_and_leaves_the_file(
    project_root: Path, clock: None
) -> None:
    store = _gapped(project_root)
    rendered = store.paths.project_guidance_path
    os.utime(rendered, ns=(1_000_000_000_000_000_000, 1_000_000_000_000_000_000))
    before = _rows(store)
    revision = store.get_revision("guidance")
    bookkeeping = _bookkeeping(store)

    # The panel's echo of what it read: every entry, every field as served.
    store.update_project_guidance(store.get_project_guidance()["entries"], actor="human")
    store.update_project_guidance(order=["a", "b", "c", "d"], actor="human")
    store.update_project_guidance(actor="human")

    assert _rows(store) == before
    assert store.get_revision("guidance") == revision
    assert _bookkeeping(store) == bookkeeping
    assert rendered.stat().st_mtime_ns == 1_000_000_000_000_000_000


def test_a_missing_rendered_file_is_written_by_a_save_that_changes_nothing(
    project_root: Path,
) -> None:
    store = _gapped(project_root)
    store.paths.project_guidance_path.unlink()
    store.update_project_guidance(actor="human")
    assert "Content a." in store.paths.project_guidance_path.read_text(encoding="utf-8")


def test_a_delete_removes_the_ids_it_names_and_leaves_the_others_ordering(
    project_root: Path, clock: None
) -> None:
    store = _gapped(project_root)
    before = _rows(store)

    store.update_project_guidance(delete=["b", "unknown"], actor="human")

    assert _rows(store) == {row_id: before[row_id] for row_id in ("a", "c", "d")}
    assert _read_order(store) == ["a", "c", "d"]


def test_a_move_at_the_head_of_a_gapped_list_writes_ordering_alone_and_leaves_the_unmoved_rows(
    project_root: Path, clock: None
) -> None:
    store = _gapped(project_root)
    before = _rows(store)

    store.update_project_guidance(order=["b", "a"], actor="human")

    after = _rows(store)
    assert _read_order(store) == ["b", "a", "c", "d"]
    assert {row_id: row["ordering"] for row_id, row in after.items()} == {
        "a": 5, "b": 0, "c": 9, "d": 12,
    }
    for row_id, row in after.items():
        assert {**row, "ordering": None} == {**before[row_id], "ordering": None}


def test_order_places_a_row_this_body_adds_and_passes_over_an_unknown_id(
    project_root: Path, clock: None
) -> None:
    store = _gapped(project_root)

    store.update_project_guidance(
        [{"id": "n", "content": "New.", "enabled": True}],
        order=["n", "c", "unknown"],
        actor="human",
    )

    assert _read_order(store) == ["n", "c", "a", "b", "d"]
    assert _rows(store)["n"]["updated_at"] == _NOW


def test_new_entries_go_to_the_end_in_the_body_order_above_every_stored_value(
    project_root: Path,
) -> None:
    store = _gapped(project_root)
    store.update_project_guidance(
        [{"content": "First new."}, {"id": "m", "content": "Second new.", "enabled": False}],
        delete=["d"],
        actor="human",
    )
    entries = store.get_project_guidance()["entries"]
    assert [entry["content"] for entry in entries[3:]] == ["First new.", "Second new."]
    assert [entry["ordering"] for entry in entries] == [0, 5, 9, 13, 14]
    assert [entry["enabled"] for entry in entries[3:]] == [True, False]


def test_a_tie_is_healed_where_the_save_reorders(project_root: Path) -> None:
    store = ensure_project(project_root)
    _install(store, ("a", 3), ("b", 3), ("c", 7))
    store.update_project_guidance(order=["c"], actor="human")
    assert _read_order(store) == ["c", "a", "b"]
    assert {row_id: row["ordering"] for row_id, row in _rows(store).items()} == {
        "c": 0, "a": 1, "b": 2,
    }


@pytest.mark.parametrize(
    ("order", "read", "values"),
    [
        (["n"], ["n", "a", "b", "c", "d"], {"n": 0, "a": 1, "b": 2, "c": 3, "d": 4}),
        (["a", "n"], ["a", "n", "b", "c", "d"], {"a": 0, "n": 1, "b": 2, "c": 3, "d": 4}),
    ],
)
def test_a_new_row_placed_first_or_between_numbers_every_row_by_its_place(
    project_root: Path, order: list[str], read: list[str], values: dict[str, int]
) -> None:
    store = _gapped(project_root)
    store.update_project_guidance(
        [{"id": "n", "content": "New.", "enabled": True}], order=order, actor="human"
    )
    assert _read_order(store) == read
    assert {row_id: row["ordering"] for row_id, row in _rows(store).items()} == values


def test_a_save_naming_tied_rows_in_their_read_order_changes_nothing(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _install(store, ("a", 3), ("b", 3), ("c", 7))
    before = _rows(store)
    revision = store.get_revision("guidance")

    store.update_project_guidance(order=["a", "b", "c"], actor="human")

    assert _rows(store) == before
    assert store.get_revision("guidance") == revision


def test_an_add_and_a_delete_in_a_tied_list_keep_the_stored_values(project_root: Path) -> None:
    store = ensure_project(project_root)
    _install(store, ("a", 3), ("b", 3), ("c", 7))

    store.update_project_guidance(
        [{"id": "n", "content": "New.", "enabled": True}], delete=["c"], actor="human"
    )

    assert _read_order(store) == ["a", "b", "n"]
    assert {row_id: row["ordering"] for row_id, row in _rows(store).items()} == {
        "a": 3, "b": 3, "n": 8,
    }


def test_rows_that_share_an_ordering_read_in_one_fixed_order_everywhere(
    project_root: Path,
) -> None:
    from openphysics.service import BackendService

    service = BackendService(project_root)
    service.initialize_project()
    store = service.store
    # Inserted out of the order of their ids, with one ordering and one stamp.
    _install(store, ("z-second", 4))
    _install(store, ("m-first", 4))

    assert _read_order(store) == ["m-first", "z-second"]
    text = store.paths.project_guidance_path.read_text(encoding="utf-8")
    assert text.index("Content m-first.") < text.index("Content z-second.")
    served = service._subscription_project_guidance()["data"]["served_set"]
    assert [row_id for row_id, _hash in served] == ["m-first", "z-second"]


# --- fields --------------------------------------------------------------------


def test_null_in_each_field_and_for_each_part(project_root: Path, clock: None) -> None:
    store = _gapped(project_root)
    store.update_project_guidance(
        [{"id": "a", "author_role": "calculator", "tags": ["one"]}], actor="human"
    )
    before = _rows(store)

    store.update_project_guidance(
        [{"id": "a", "content": None, "enabled": None, "author_role": None, "tags": None}],
        delete=None,
        order=None,
        actor="human",
    )
    store.update_project_guidance(None, delete=None, order=None, actor="human")
    assert _rows(store) == before

    store.update_project_guidance([{"id": "a", "title": None}], actor="human")
    assert _rows(store)["a"]["title"] is None
    assert _rows(store)["a"]["content"] == "Content a."


def test_an_entry_sets_the_fields_it_carries_and_keeps_the_others(project_root: Path) -> None:
    store = _gapped(project_root)
    store.update_project_guidance([{"id": "c", "content": "Changed."}], actor="human")
    row = _rows(store)["c"]
    assert (row["title"], row["content"], row["enabled"], row["tags"]) == (
        "Title c", "Changed.", 1, '["label"]',
    )


def test_author_role_alone_writes_that_field_and_that_rows_updated_at(
    project_root: Path, clock: None
) -> None:
    store = _gapped(project_root)
    before = _rows(store)

    store.update_project_guidance([{"id": "c", "author_role": "calculator"}], actor="human")

    expected = {row_id: dict(row) for row_id, row in before.items()}
    expected["c"].update(author_role="calculator", updated_at=_NOW)
    assert _rows(store) == expected


def test_two_entries_for_one_row_apply_in_the_body_order(project_root: Path) -> None:
    store = _gapped(project_root)
    store.update_project_guidance(
        [{"id": "a", "content": "First."}, {"id": "a", "content": "Second.", "enabled": False}],
        actor="human",
    )
    row = _rows(store)["a"]
    assert (row["content"], row["enabled"]) == ("Second.", 0)


# --- refusals --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"entries": {"id": "a"}}, "entries must be a list of entries."),
        ({"entries": ["a"]}, "entries must be a list of entries."),
        ({"entries": [{"id": 7, "content": "x"}]}, "An entry's id must be a string."),
        ({"delete": "a"}, "delete must be a list of entry ids."),
        ({"delete": [1]}, "delete must be a list of entry ids."),
        ({"order": "a"}, "order must be a list of entry ids, each once."),
        ({"order": ["a", " a "]}, "order must be a list of entry ids, each once."),
        (
            {"entries": [{"id": "a", "content": "x"}], "delete": ["a"]},
            "Entry a is both saved and deleted.",
        ),
        (
            {"entries": [
                {"id": "n", "content": "x", "enabled": True},
                {"id": "n", "content": "y", "enabled": True},
            ]},
            "Entry n is new and appears twice.",
        ),
        (
            {"entries": [{"id": "gone", "enabled": False}]},
            "Entry gone is not in the list; it may have been deleted. "
            "A new entry needs content and enabled.",
        ),
        (
            {"entries": [{"id": "gone", "content": "Edited text."}]},
            "Entry gone is not in the list; it may have been deleted. "
            "A new entry needs content and enabled.",
        ),
        ({"entries": [{"id": "a", "enabled": "false"}]}, "Entry a: enabled must be true or false."),
        ({"entries": [{"id": "a", "enabled": 0}]}, "Entry a: enabled must be true or false."),
        ({"entries": [{"id": "a", "content": 5}]}, "Entry a: content must be text."),
        ({"entries": [{"id": "a", "title": ["x"]}]}, "Entry a: title must be text or null."),
        ({"entries": [{"id": "a", "tags": "only-main"}]}, "Entry a: tags must be a list of text."),
        ({"entries": [{"id": "a", "tags": [1]}]}, "Entry a: tags must be a list of text."),
        ({"entries": [{"id": "a", "tags": {"x": 1}}]}, "Entry a: tags must be a list of text."),
        ({"entries": [{"id": "a", "author_role": 3}]}, "Entry a: author_role must be text or null."),
        (
            {"entries": [{"content": "New.", "author_kind": ["human"]}]},
            "The entry at index 0: author_kind must be text.",
        ),
        (
            {"entries": [{"id": "n", "content": "New.", "enabled": True, "author_kind": {"k": 1}}]},
            "Entry n: author_kind must be text.",
        ),
        (
            {"entries": [{"id": "a", "title": "Kept."}, {"content": "New.", "author_kind": ["human"]}]},
            "The entry at index 1: author_kind must be text.",
        ),
        (
            {"entries": [{"id": "a"}, {"content": "New.", "enabled": "yes"}]},
            "The entry at index 1: enabled must be true or false.",
        ),
        ({"entries": [{"title": "No content."}]}, "content must be non-empty."),
        ({"entries": [{"id": "a", "content": "  "}]}, "content must be non-empty."),
    ],
)
def test_each_refusal_writes_nothing_and_is_not_logged_as_a_failed_write(
    project_root: Path, body: dict[str, Any], message: str
) -> None:
    store = _gapped(project_root)
    before = _rows(store)
    revision = store.get_revision("guidance")

    with pytest.raises(ValidationError) as excinfo:
        store.update_project_guidance(**body, actor="human")

    assert str(excinfo.value) == message
    assert _rows(store) == before
    assert store.get_revision("guidance") == revision
    assert _failed_writes(store) == []


def test_the_author_kind_an_entry_for_a_stored_row_carries_is_passed_over(
    project_root: Path,
) -> None:
    store = _gapped(project_root)
    store.update_project_guidance(
        [{"id": "a", "title": "Retitled", "author_kind": ["agent"]}], actor="human"
    )
    row = _rows(store)["a"]
    assert (row["title"], row["author_kind"]) == ("Retitled", "human")


def test_an_edit_of_an_entry_deleted_meanwhile_creates_nothing(project_root: Path) -> None:
    store = _gapped(project_root)
    store.update_project_guidance(delete=["b"], actor="human")
    with pytest.raises(ValidationError):
        store.update_project_guidance([{"id": "b", "tags": ["only-main"]}], actor="human")
    assert "b" not in _rows(store)


# --- the agent's refine ------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "field", "value"),
    [
        ({"title": "Another title"}, "title", "Another title"),
        ({"tags": ["label", "more"]}, "tags", '["label", "more"]'),
        ({"author_role": "calculator"}, "author_role", "calculator"),
    ],
)
def test_an_agents_refine_of_one_field_alone_stamps_that_row(
    project_root: Path, clock: None, change: dict[str, Any], field: str, value: Any
) -> None:
    store = _gapped(project_root)
    before = _rows(store)
    revision = store.get_revision("guidance")

    store.propose_guidance_entries(
        [{"id": "a", "title": "Title a", "content": "Content a.", **change}], actor="agent"
    )

    expected = {row_id: dict(row) for row_id, row in before.items()}
    expected["a"].update({field: value, "updated_at": _NOW})
    assert _rows(store) == expected
    assert store.get_revision("guidance") == revision + 1


def test_an_agents_refine_that_leaves_out_the_title_keeps_it(project_root: Path) -> None:
    store = _gapped(project_root)
    store.propose_guidance_entries([{"id": "a", "content": "Refined."}], actor="agent")
    row = _rows(store)["a"]
    assert (row["title"], row["content"], row["tags"]) == ("Title a", "Refined.", '["label"]')
    store.propose_guidance_entries([{"id": "a", "title": None, "content": "Refined."}], actor="agent")
    assert _rows(store)["a"]["title"] is None


def test_an_agents_refine_that_changes_nothing_moves_no_revision(
    project_root: Path, clock: None
) -> None:
    store = _gapped(project_root)
    before = _rows(store)
    revision = store.get_revision("guidance")
    bookkeeping = _bookkeeping(store)

    store.propose_guidance_entries(
        [{"id": "a", "title": "Title a", "content": "Content a.", "tags": ["label"]}],
        actor="agent",
    )

    assert _rows(store) == before
    assert store.get_revision("guidance") == revision
    assert _bookkeeping(store) == bookkeeping

    store.propose_guidance_entries([{"id": "a", "title": "Title a", "content": "New."}], actor="agent")
    after = _rows(store)
    assert after["a"]["updated_at"] == _NOW
    assert {row_id: row for row_id, row in after.items() if row_id != "a"} == {
        row_id: row for row_id, row in before.items() if row_id != "a"
    }
    assert store.get_revision("guidance") == revision + 1


# --- a row whose id has white space round it ---------------------------------------
#
# A checkpoint no build writes can carry such an id, and an install writes it as
# it comes. A save, a delete, an order and an agent's refine name a stored row by
# its id as stored first, and trimmed where no row holds it so.


def _padded(project_root: Path) -> Any:
    store = ensure_project(project_root)
    _install(store, (" pad ", 0), ("other", 1))
    return store


def test_a_save_naming_a_padded_id_as_stored_edits_that_row(project_root: Path) -> None:
    """Fails where the save trims the id it is given: no row holds ``pad``,
    and the save is refused as an edit of an entry deleted meanwhile."""
    store = _padded(project_root)

    store.update_project_guidance([{"id": " pad ", "content": "Edited."}], actor="human")

    rows = _rows(store)
    assert set(rows) == {" pad ", "other"}
    assert rows[" pad "]["content"] == "Edited."


def test_a_delete_naming_a_padded_id_as_stored_removes_that_row(project_root: Path) -> None:
    """Fails where the delete trims the id: ``pad`` names no row, and the row
    stays."""
    store = _padded(project_root)

    store.update_project_guidance(delete=[" pad "], actor="human")

    assert set(_rows(store)) == {"other"}


def test_an_order_naming_a_padded_id_as_stored_places_that_row(project_root: Path) -> None:
    """Fails where the order trims the id: ``pad`` names no row, and the order
    is passed over, leaving the row last."""
    store = ensure_project(project_root)
    _install(store, ("other", 0), ("third", 1), (" pad ", 2))

    store.update_project_guidance(order=[" pad ", "other"], actor="human")

    assert _read_order(store) == [" pad ", "other", "third"]


def test_the_trimmed_id_names_its_own_row_beside_the_padded_one(project_root: Path) -> None:
    """Two rows, ``pad`` and `` pad ``: each id names its own, so a save of
    one with a delete of the other, and an order of both, are no id twice.
    Fails where the checks are made on the trimmed ids: both read ``pad``."""
    store = ensure_project(project_root)
    _install(store, (" pad ", 0), ("pad", 1), ("other", 2))

    store.update_project_guidance(
        [{"id": " pad ", "content": "Edited."}],
        delete=["pad"],
        order=["other", " pad "],
        actor="human",
    )

    rows = _rows(store)
    assert set(rows) == {" pad ", "other"}
    assert rows[" pad "]["content"] == "Edited."
    assert _read_order(store) == ["other", " pad "]


def test_an_id_no_row_holds_as_given_names_the_row_of_its_trimmed_form(
    project_root: Path,
) -> None:
    """A guard: where no row is stored under the id as given, its trimmed form
    names the row, and two ids that both read ``a`` so are one id twice."""
    store = _gapped(project_root)

    store.update_project_guidance([{"id": " a ", "content": "Edited."}], actor="human")
    assert _rows(store)["a"]["content"] == "Edited."

    with pytest.raises(ValidationError, match="Entry a is both saved and deleted."):
        store.update_project_guidance(
            [{"id": " a ", "content": "Again."}], delete=["a"], actor="human"
        )


def test_an_agents_refine_naming_a_padded_id_as_stored_refines_that_row(
    project_root: Path,
) -> None:
    """Fails where the refine trims the id: no row holds ``pad``, and the agent's
    entry lands as a new row ``pad``."""
    store = _padded(project_root)

    store.propose_guidance_entries([{"id": " pad ", "content": "Refined."}], actor="agent")

    rows = _rows(store)
    assert set(rows) == {" pad ", "other"}
    assert rows[" pad "]["content"] == "Refined."


# --- a row whose stored tags is no JSON list --------------------------------------


@pytest.mark.parametrize("stored", ['"only-main"', "only-main"], ids=["a JSON string", "no JSON"])
def test_a_save_naming_the_audience_a_row_has_leaves_tags_no_list_holds(
    project_root: Path, clock: None, stored: str
) -> None:
    """Only a database edited by hand holds such ``tags``. Fails where the save
    compares its written list with the stored value read as JSON: the two
    differ, and the row is rewritten and stamped."""
    store = ensure_project(project_root)
    _install(store, ("a", 0))
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute("UPDATE project_guidance_entries SET tags = ? WHERE id = 'a'", (stored,))
    before = _rows(store)["a"]
    revision = store.get_revision("guidance")

    store.update_project_guidance([{"id": "a", "audience": ["main"]}], actor="human")

    assert _rows(store)["a"] == before
    assert store.get_revision("guidance") == revision


@pytest.mark.parametrize("stored", ['"only-main"', "only-main"], ids=["a JSON string", "no JSON"])
@pytest.mark.parametrize("tag_fields", [{}, {"audience": ["main"]}], ids=["omitted", "same audience"])
def test_a_content_save_preserves_the_encoding_of_unchanged_tags(
    project_root: Path, stored: str, tag_fields: dict[str, Any],
) -> None:
    store = ensure_project(project_root)
    _install(store, ("a", 0))
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute("UPDATE project_guidance_entries SET tags = ? WHERE id = 'a'", (stored,))

    store.update_project_guidance([{"id": "a", "content": "Edited.", **tag_fields}], actor="human")

    row = _rows(store)["a"]
    assert (row["content"], row["tags"]) == ("Edited.", stored)


@pytest.mark.parametrize("stored", ['"only-main"', "only-main"], ids=["a JSON string", "no JSON"])
def test_explicit_tags_replace_a_non_list_encoding(project_root: Path, stored: str) -> None:
    store = ensure_project(project_root)
    _install(store, ("a", 0))
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute("UPDATE project_guidance_entries SET tags = ? WHERE id = 'a'", (stored,))
    revision = store.get_revision("guidance")

    store.update_project_guidance([{"id": "a", "tags": ["only-main"]}], actor="human")

    assert _rows(store)["a"]["tags"] == '["only-main"]'
    assert store.get_revision("guidance") == revision + 1

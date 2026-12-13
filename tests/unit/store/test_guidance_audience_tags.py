"""A lesson's audience tags where they are stored.

A tag ``only-main`` or ``only-<role_id>``, in any letter case, names an
audience (``data-model.md`` §Project Guidance, ``tags``). The one reading of
it is :func:`openphysics.common.read_tag_audiences`; the store's writers
store an audience tag in lower case and refuse a write that adds one naming
no audience, while a sharing install writes tags as they come.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import openphysics.formatting as _formatting
from openphysics.common import read_tag_audiences
from openphysics.errors import ValidationError
from openphysics.mcp import guidance_tools
from openphysics.skills import load_builtin_source_library
from openphysics.store import ensure_project

_ROLE_IDS = tuple(
    meta.role_id for meta in load_builtin_source_library().list_role_metadata()
)
_REFUSAL = (
    "tag '{tag}' names no audience: use `only-main`, or `only-<role_id>` with one of "
    + ", ".join(_ROLE_IDS)
    + "."
)


def _stored_tags(store, entry_id: str) -> list[str]:
    with sqlite3.connect(store.paths.db_path) as conn:
        row = conn.execute(
            "SELECT tags FROM project_guidance_entries WHERE id = ?", (entry_id,)
        ).fetchone()
    return json.loads(row[0])


def _install(store, entry_id: str, tags: list[str]) -> None:
    store.apply_shared_guidance_entries(
        [
            {
                "id": entry_id,
                "title": None,
                "content": "Installed lesson.",
                "enabled": 1,
                "ordering": 0,
                "author_kind": "agent",
                "author_role": None,
                "author_user": "",
                "tags": tags,
                "created_at": "2026-11-01T00:00:00Z",
                "updated_at": "2026-11-01T00:00:00Z",
            }
        ]
    )


# ── the reading ──────────────────────────────────────────────────────────────


def test_the_reading_names_main_and_whole_role_ids() -> None:
    reading = read_tag_audiences(
        ["Only-Main", " only-calculator-critic ", "convention", "mainly-only"],
        _ROLE_IDS,
    )
    assert reading.named == frozenset({"main", "calculator-critic"})
    assert reading.unknown == ()
    assert reading.addressed is True
    assert reading.tags == (
        "only-main",
        "only-calculator-critic",
        "convention",
        "mainly-only",
    )


def test_the_reading_holds_no_one_for_a_name_outside_the_catalogue() -> None:
    reading = read_tag_audiences(["only-nobody", "Only-", "only-calculator--coder"], _ROLE_IDS)
    assert reading.named == frozenset()
    assert reading.unknown == ("only-nobody", "Only-", "only-calculator--coder")
    assert reading.addressed is True


def test_the_reading_gives_every_audience_name_without_the_catalogue() -> None:
    tags = ["Only-Main", "only-calculator", "only-nobody", "convention"]
    for role_ids in ((), _ROLE_IDS):
        assert read_tag_audiences(tags, role_ids).names == frozenset(
            {"main", "calculator", "nobody"}
        )
    assert read_tag_audiences(["convention"], ()).names == frozenset()


def test_a_bare_string_is_read_as_one_tag() -> None:
    reading = read_tag_audiences("Only-Main", _ROLE_IDS)
    assert reading.tags == ("only-main",)
    assert reading.named == frozenset({"main"})


def test_labels_alone_address_no_audience() -> None:
    reading = read_tag_audiences(["convention", "only_main", "main-only"], _ROLE_IDS)
    assert reading.addressed is False
    assert reading.tags == ("convention", "only_main", "main-only")


# ── the store's writers ──────────────────────────────────────────────────────


def test_an_audience_tag_is_stored_in_lower_case_and_once(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.propose_guidance_entries(
        [
            {"id": "g1", "content": "a", "tags": ["Only-Main", "only-main", "Convention"]},
            {"id": "g2", "content": "b", "tags": ["Only-Calculator"]},
        ],
        actor="agent",
    )
    assert _stored_tags(store, "g1") == ["only-main", "Convention"]
    assert _stored_tags(store, "g2") == ["only-calculator"]


def test_the_users_save_takes_any_sequence_of_entries(project_root: Path) -> None:
    from collections import deque

    store = ensure_project(project_root)
    store.update_project_guidance(
        deque([{"id": "g1", "enabled": True, "content": "a", "tags": ["only-calculator"]}]),
        actor="human",
    )
    assert _stored_tags(store, "g1") == ["only-calculator"]
    with pytest.raises(ValidationError) as excinfo:
        store.update_project_guidance(
            deque([{"id": "g1", "content": "a", "tags": ["only-nobody"]}]), actor="human"
        )
    assert str(excinfo.value) == _REFUSAL.format(tag="only-nobody")


def test_labels_pass_as_they_are(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.update_project_guidance(
        [{"id": "g1", "enabled": True, "content": "a", "tags": ["convention", "mainly-only"]}],
        actor="human",
    )
    assert _stored_tags(store, "g1") == ["convention", "mainly-only"]


def test_guidance_propose_refuses_a_tag_naming_no_audience(project_root: Path) -> None:
    store = ensure_project(project_root)
    backend = SimpleNamespace(store=store, formatting=_formatting)
    text = guidance_tools.guidance_propose(
        backend, entries=[{"content": "a", "tags": ["only-nobody"]}]
    )
    assert "guidance.propose rejected" in text
    assert _REFUSAL.format(tag="only-nobody") in text
    assert store.get_project_guidance()["entries"] == []


def test_the_users_save_refuses_a_tag_naming_no_audience(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.update_project_guidance([{"id": "g0", "enabled": True, "content": "kept"}], actor="human")
    with pytest.raises(ValidationError) as excinfo:
        store.update_project_guidance(
            [
                {"id": "g0", "content": "changed"},
                {"id": "g1", "enabled": True, "content": "a", "tags": ["Only-Nobody"]},
            ],
            actor="human",
        )
    assert str(excinfo.value) == _REFUSAL.format(tag="Only-Nobody")
    entries = store.get_project_guidance()["entries"]
    assert [(e["id"], e["content"]) for e in entries] == [("g0", "kept")]


def test_a_sharing_install_writes_tags_as_they_come(project_root: Path) -> None:
    store = ensure_project(project_root)
    _install(store, "shared-1", ["only-nobody", "Only-Main"])
    assert _stored_tags(store, "shared-1") == ["only-nobody", "Only-Main"]


def test_the_users_save_echoing_a_stored_unknown_audience_is_taken(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _install(store, "shared-1", ["only-nobody", "Only-Main"])
    echoed = store.get_project_guidance()["entries"]
    store.update_project_guidance(echoed, actor="human")
    assert _stored_tags(store, "shared-1") == ["only-nobody", "only-main"]


def test_a_refine_echoing_a_stored_unknown_audience_is_taken_and_one_adding_another_refused(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _install(store, "shared-1", [" Only-Nobody"])
    store.propose_guidance_entries(
        [{"id": "shared-1", "content": "refined", "tags": ["only-nobody"]}],
        actor="agent",
    )
    assert _stored_tags(store, "shared-1") == ["only-nobody"]
    with pytest.raises(ValidationError) as excinfo:
        store.propose_guidance_entries(
            [
                {
                    "id": "shared-1",
                    "content": "refined again",
                    "tags": ["only-nobody", "only-other"],
                }
            ],
            actor="agent",
        )
    assert str(excinfo.value) == _REFUSAL.format(tag="only-other")
    entry = store.get_project_guidance()["entries"][0]
    assert entry["content"] == "refined"


def test_the_users_save_over_a_stored_entry_judges_the_audience_tags_it_adds(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    store.update_project_guidance([{"id": "g0", "enabled": True, "content": "kept"}], actor="human")
    store.update_project_guidance(
        [{"id": "g0", "content": "kept", "tags": ["Only-Calculator"]}], actor="human"
    )
    assert _stored_tags(store, "g0") == ["only-calculator"]
    with pytest.raises(ValidationError) as excinfo:
        store.update_project_guidance(
            [{"id": "g0", "content": "changed", "tags": ["only-calculator", "only-nobody"]}],
            actor="human",
        )
    assert str(excinfo.value) == _REFUSAL.format(tag="only-nobody")
    assert _stored_tags(store, "g0") == ["only-calculator"]
    assert store.get_project_guidance()["entries"][0]["content"] == "kept"


def test_a_refine_adds_an_audience_tag_to_a_stored_entry(project_root: Path) -> None:
    store = ensure_project(project_root)
    store.update_project_guidance([{"id": "g0", "enabled": True, "content": "kept"}], actor="human")
    store.propose_guidance_entries(
        [{"id": "g0", "content": "refined", "tags": ["only-main", "Only-Coder"]}],
        actor="agent",
    )
    assert _stored_tags(store, "g0") == ["only-main", "only-coder"]


def test_a_stored_tag_echoed_in_another_letter_case_is_taken(project_root: Path) -> None:
    store = ensure_project(project_root)
    _install(store, "shared-1", ["Only-Nobody"])
    store.update_project_guidance(
        [{"id": "shared-1", "content": "Installed lesson.", "tags": ["Only-Nobody"]}],
        actor="human",
    )
    assert _stored_tags(store, "shared-1") == ["only-nobody"]
    _install(store, "shared-2", ["Only-Nobody"])
    store.propose_guidance_entries(
        [{"id": "shared-2", "content": "refined", "tags": ["ONLY-NOBODY"]}],
        actor="agent",
    )
    assert _stored_tags(store, "shared-2") == ["only-nobody"]


def test_the_role_catalogue_is_read_before_the_write_transaction_opens(
    project_root: Path, monkeypatch
) -> None:
    from contextlib import contextmanager

    import openphysics.skills as skills

    store = ensure_project(project_root)
    store_class = type(store)
    open_transactions: list[bool] = []
    write_transaction = store_class._write_transaction

    @contextmanager
    def recording_transaction(self, *args, **kwargs):
        open_transactions.append(True)
        try:
            with write_transaction(self, *args, **kwargs) as conn:
                yield conn
        finally:
            open_transactions.pop()

    load_library = skills.load_builtin_source_library
    reads_inside_a_transaction: list[bool] = []

    def recording_load():
        reads_inside_a_transaction.append(bool(open_transactions))
        return load_library()

    monkeypatch.setattr(store_class, "_write_transaction", recording_transaction)
    monkeypatch.setattr(skills, "load_builtin_source_library", recording_load)
    store.update_project_guidance(
        [{"id": "g1", "enabled": True, "content": "a", "tags": ["only-calculator"]}], actor="human"
    )
    store.propose_guidance_entries(
        [{"id": "g2", "content": "b", "tags": ["only-coder"]}], actor="agent"
    )
    assert reads_inside_a_transaction == [False, False]


def test_the_same_entry_twice_in_one_call_on_each_write_path(project_root: Path) -> None:
    """``guidance.propose`` judges the second against the tags the first
    gave the entry; the user's save judges each against the row as stored
    before the call."""
    store = ensure_project(project_root)
    _install(store, "shared-1", ["only-nobody"])
    twice = [
        {"id": "shared-1", "content": "a", "tags": ["only-main"]},
        {"id": "shared-1", "content": "b", "tags": ["only-nobody"]},
    ]
    with pytest.raises(ValidationError) as excinfo:
        store.propose_guidance_entries(twice, actor="agent")
    assert str(excinfo.value) == _REFUSAL.format(tag="only-nobody")
    assert _stored_tags(store, "shared-1") == ["only-nobody"]
    store.update_project_guidance(twice, actor="human")
    assert _stored_tags(store, "shared-1") == ["only-nobody"]
    assert store.get_project_guidance()["entries"][0]["content"] == "b"


def test_a_second_entry_of_one_call_is_judged_against_the_first(project_root: Path) -> None:
    store = ensure_project(project_root)
    with pytest.raises(ValidationError):
        store.propose_guidance_entries(
            [
                {"id": "dup", "content": "a", "tags": ["only-main"]},
                {"id": "dup", "content": "b", "tags": ["only-zzz"]},
            ],
            actor="agent",
        )
    assert store.get_project_guidance()["entries"] == []


def test_the_propose_tool_and_its_payload_rule_name_the_audience_tags() -> None:
    from openphysics.mcp.registry import collect_registry

    metadata, _ = collect_registry([guidance_tools])["guidance.propose"]
    description = " ".join(metadata.description.split())
    assert (
        "A lesson reaches every agent unless a tag names its audience: `only-main` "
        "for the main agents, `only-<role_id>` (e.g. `only-calculator`) for the "
        "agents holding that role; several such tags add up."
    ) in description
    assert (
        "id? (only to refine an existing lesson)}. A tag `only-main` or "
        "`only-<role_id>` names the lesson's audience."
    ) in description


def test_importing_the_store_loads_no_role_catalogue() -> None:
    probe = (
        "import sys, openphysics.store, openphysics.store.project_guidance; "
        "print(sorted(m for m in sys.modules if m.startswith('openphysics.skills')))"
    )
    completed = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert completed.stdout.strip() == "[]"

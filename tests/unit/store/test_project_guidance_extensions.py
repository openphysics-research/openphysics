"""project_guidance_entries extension column tests.

`author_kind`, `author_role`, and `tags` are columns on the existing
table; the writer surface (`guidance.propose`) is an MCP
tool. These tests pin the schema shape and the SQL-level defaults.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from openphysics.store import ensure_project


def test_project_guidance_entries_new_columns_present(project_root: Path) -> None:
    store = ensure_project(project_root)
    with sqlite3.connect(store.paths.db_path) as conn:
        columns = {
            row[1]
            for row in conn.execute(
                "PRAGMA table_info(project_guidance_entries)"
            ).fetchall()
        }
    assert {"author_kind", "author_role", "tags"} <= columns


def test_project_guidance_entries_defaults(project_root: Path) -> None:
    store = ensure_project(project_root)
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(
            "INSERT INTO project_guidance_entries (id, content, ordering, created_at, updated_at)"
            " VALUES ('lesson-1', 'Always double-check signs.', 1,"
            " '2026-05-01T00:00:00Z', '2026-05-01T00:00:00Z')"
        )
        row = conn.execute(
            "SELECT author_kind, author_role, tags FROM project_guidance_entries"
            " WHERE id = 'lesson-1'"
        ).fetchone()
        assert row == ("human", None, "[]")


def test_project_guidance_entries_author_kind_check(project_root: Path) -> None:
    store = ensure_project(project_root)
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO project_guidance_entries (id, content, ordering, author_kind, created_at, updated_at)"
                " VALUES ('lesson-bogus', 'body', 0, 'wizard',"
                " '2026-05-01T00:00:00Z', '2026-05-01T00:00:00Z')"
            )


def test_project_guidance_entries_agent_authored(project_root: Path) -> None:
    store = ensure_project(project_root)
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(
            "INSERT INTO project_guidance_entries (id, content, ordering, author_kind, author_role, tags, created_at, updated_at)"
            " VALUES ('lesson-2', 'Lesson body', 2, 'agent', 'calculator', '[\"signs\",\"qft\"]',"
            " '2026-05-01T00:00:00Z', '2026-05-01T00:00:00Z')"
        )
        row = conn.execute(
            "SELECT author_kind, author_role, tags FROM project_guidance_entries"
            " WHERE id = 'lesson-2'"
        ).fetchone()
        assert row[0] == "agent"
        assert row[1] == "calculator"
        assert row[2] == '["signs","qft"]'


def test_update_project_guidance_persists_author_kind_role_tags(project_root: Path) -> None:
    """Agent writes through update_project_guidance must land with the
    supplied author_kind / author_role / tags."""
    store = ensure_project(project_root)
    store.update_project_guidance(
        [
            {
                "id": "g1",
                "title": "Anti-rubber-stamping",
                "content": "Cite at least one source.",
                "enabled": True,
                "author_kind": "agent",
                "author_role": "calculator-critic",
                "tags": ["computation", "lesson"],
            }
        ],
        actor="agent",
    )
    with sqlite3.connect(store.paths.db_path) as conn:
        row = conn.execute(
            "SELECT author_kind, author_role, tags FROM project_guidance_entries WHERE id = 'g1'"
        ).fetchone()
    assert row == ("agent", "calculator-critic", '["computation", "lesson"]')


def test_update_project_guidance_defaults_new_entry_author_kind_to_actor(
    project_root: Path,
) -> None:
    """When the entry omits author_kind, the caller-declared actor sets it.

    This is the principled fallback: the agent-driven MCP surface defaults
    to ``actor='agent'``; the dashboard endpoint defaults to ``actor='human'``."""
    store = ensure_project(project_root)
    store.update_project_guidance(
        [{"id": "g1", "content": "body", "enabled": True}],
        actor="agent",
    )
    guidance = store.get_project_guidance()
    assert guidance["entries"][0]["author_kind"] == "agent"


def test_update_project_guidance_preserves_existing_author_when_not_overridden(
    project_root: Path,
) -> None:
    """A human dashboard re-write that omits author fields preserves the stored
    author_kind / author_role / tags."""
    store = ensure_project(project_root)
    store.update_project_guidance(
        [
            {
                "id": "g1",
                "content": "v1",
                "enabled": True,
                "author_kind": "agent",
                "author_role": "calculator",
                "tags": ["lesson"],
            }
        ],
        actor="agent",
    )
    store.update_project_guidance(
        [{"id": "g1", "content": "v2", "enabled": True}],
        actor="human",
    )
    entry = store.get_project_guidance()["entries"][0]
    assert entry["content"] == "v2"
    assert entry["author_kind"] == "agent"
    assert entry["author_role"] == "calculator"
    assert entry["tags"] == ["lesson"]


def test_update_project_guidance_author_kind_is_write_once(project_root: Path) -> None:
    """author_kind is write-once: a user's save that EXPLICITLY supplies
    author_kind='human' on an agent row must NOT re-attribute it. This closes the
    latent re-attribution bug where any client echoing the read surface's
    author_kind could flip a lesson's origin."""
    store = ensure_project(project_root)
    store.update_project_guidance(
        [{"id": "g1", "enabled": True, "content": "v1", "author_kind": "agent"}], actor="agent"
    )
    # A client sends the row back with author_kind flipped to human.
    store.update_project_guidance(
        [{"id": "g1", "content": "v1", "enabled": True, "author_kind": "human"}],
        actor="human",
    )
    entry = store.get_project_guidance()["entries"][0]
    assert entry["author_kind"] == "agent"


def test_update_project_guidance_rejects_invalid_author_kind(project_root: Path) -> None:
    from openphysics.errors import ValidationError

    store = ensure_project(project_root)
    with pytest.raises(ValidationError):
        store.update_project_guidance(
            [
                {
                    "id": "g1",
                    "content": "body",
                    "enabled": True,
                    "author_kind": "wizard",
                }
            ],
            actor="agent",
        )


def test_get_project_guidance_returns_author_fields(project_root: Path) -> None:
    """get_project_guidance must echo author_kind / author_role / tags so
    dashboard renders the lessons-vs-guidance split correctly."""
    store = ensure_project(project_root)
    store.update_project_guidance(
        [
            {
                "id": "g1",
                "content": "x",
                "enabled": True,
                "author_kind": "agent",
                "author_role": "writer",
                "tags": ["convention"],
            }
        ],
        actor="agent",
    )
    entry = store.get_project_guidance()["entries"][0]
    assert entry["author_kind"] == "agent"
    assert entry["author_role"] == "writer"
    assert entry["tags"] == ["convention"]


# ── propose_guidance_entries (agent merge path; principles.md §2.8) ───────────


def test_propose_guidance_entries_new_lesson_lands_pending(project_root: Path) -> None:
    """A new agent-proposed lesson lands enabled=0 (pending user approval),
    author_kind='agent', so it does not compose into bundles until enabled.
    (The default config leaves `workflow.auto_guidance` off; the delegated case
    is covered in unit/service/test_autonomy_flag_umbrella.py.)"""
    store = ensure_project(project_root)
    store.propose_guidance_entries(
        [{"id": "g1", "content": "Double-check signs."}], actor="agent"
    )
    entry = store.get_project_guidance()["entries"][0]
    assert entry["enabled"] is False
    assert entry["author_kind"] == "agent"


def test_propose_guidance_entries_merges_without_deleting(project_root: Path) -> None:
    """Unlike update_project_guidance, a propose of one entry leaves prior
    rows intact — the agent is not the list owner."""
    store = ensure_project(project_root)
    store.propose_guidance_entries([{"id": "g1", "content": "first"}], actor="agent")
    store.propose_guidance_entries([{"id": "g2", "content": "second"}], actor="agent")
    ids = {entry["id"] for entry in store.get_project_guidance()["entries"]}
    assert ids == {"g1", "g2"}


def test_propose_guidance_entries_preserves_enabled_when_omitted(project_root: Path) -> None:
    """Once the user enables a pending lesson, a later agent re-propose that
    omits `enabled` must not silently re-disable it (the gate must not flip a
    user-approved row back to pending)."""
    store = ensure_project(project_root)
    store.propose_guidance_entries([{"id": "g1", "content": "v1"}], actor="agent")
    # User approves through the user's save.
    store.update_project_guidance(
        [{"id": "g1", "content": "v1", "enabled": True}], actor="human"
    )
    # Agent refines the same lesson without touching `enabled`.
    store.propose_guidance_entries([{"id": "g1", "content": "v2"}], actor="agent")
    entry = store.get_project_guidance()["entries"][0]
    assert entry["content"] == "v2"
    assert entry["enabled"] is True


def test_propose_guidance_entries_ignores_agent_supplied_enabled(project_root: Path) -> None:
    """The agent does not control `enabled` — the pending gate is enforced, not
    honor-system. A `enabled=True` an agent passes is ignored on a new lesson."""
    store = ensure_project(project_root)
    store.propose_guidance_entries(
        [{"id": "g1", "content": "body", "enabled": True}], actor="agent"
    )
    entry = store.get_project_guidance()["entries"][0]
    assert entry["enabled"] is False


def test_propose_guidance_entries_ignores_agent_supplied_author_kind(project_root: Path) -> None:
    """The agent cannot spoof author_kind (e.g. 'human') — attribution is forced
    to the actor, so the dashboard lessons/guidance split stays trustworthy."""
    store = ensure_project(project_root)
    store.propose_guidance_entries(
        [{"id": "g1", "content": "body", "author_kind": "human"}], actor="agent"
    )
    entry = store.get_project_guidance()["entries"][0]
    assert entry["author_kind"] == "agent"


def test_propose_guidance_entries_preserves_existing_author(project_root: Path) -> None:
    """Re-propose preserves the stored author_role / tags when omitted, matching
    the update_project_guidance preservation contract."""
    store = ensure_project(project_root)
    store.propose_guidance_entries(
        [
            {
                "id": "g1",
                "content": "v1",
                "author_role": "calculator",
                "tags": ["lesson"],
            }
        ],
        actor="agent",
    )
    store.propose_guidance_entries([{"id": "g1", "content": "v2"}], actor="agent")
    entry = store.get_project_guidance()["entries"][0]
    assert entry["content"] == "v2"
    assert entry["author_role"] == "calculator"
    assert entry["tags"] == ["lesson"]


def test_propose_guidance_entries_survives_a_users_delete_then_propose(project_root: Path) -> None:
    """Regression: minted ids must not collide with an `ordering` value. A
    user's save that deletes one lesson, then an agent proposing another, must
    not raise, and the deleted lesson stays deleted."""
    store = ensure_project(project_root)
    store.propose_guidance_entries([{"content": "first"}], actor="agent")
    store.propose_guidance_entries([{"content": "second"}], actor="agent")
    ids = [e["id"] for e in store.get_project_guidance()["entries"]]
    # User deletes the first through the user's save, which names it.
    store.update_project_guidance(delete=[ids[0]], actor="human")
    # Agent proposes a third — must not collide on a `guidance-<ordering>` id.
    store.propose_guidance_entries([{"content": "third"}], actor="agent")
    contents = {e["content"] for e in store.get_project_guidance()["entries"]}
    assert contents == {"second", "third"}


def test_propose_guidance_entries_duplicate_id_in_one_call_upserts(project_root: Path) -> None:
    """Two entries with the same id in one call upsert (last wins), not crash."""
    store = ensure_project(project_root)
    store.propose_guidance_entries(
        [{"id": "dup", "content": "a"}, {"id": "dup", "content": "b"}], actor="agent"
    )
    entries = store.get_project_guidance()["entries"]
    assert len(entries) == 1
    assert entries[0]["content"] == "b"


def test_propose_guidance_entries_does_not_reorder_existing(project_root: Path) -> None:
    """The agent does not control ordering: a refine keeps the row's stored
    position; new lessons append."""
    store = ensure_project(project_root)
    store.propose_guidance_entries([{"id": "a", "content": "a"}], actor="agent")
    store.propose_guidance_entries([{"id": "b", "content": "b"}], actor="agent")
    # Refining `a` with an out-of-band ordering must not move it.
    store.propose_guidance_entries([{"id": "a", "content": "a2", "ordering": 99}], actor="agent")
    order = [e["id"] for e in store.get_project_guidance()["entries"]]
    assert order == ["a", "b"]


def test_update_project_guidance_id_less_entry_does_not_overwrite_by_position(
    project_root: Path,
) -> None:
    """An id-less entry of the user's save inserts; it never claims an existing row's id.

    A position-derived id (`guidance-<index>`) makes the entry at position *n*
    UPDATE whatever unrelated row already carries that id — silently rewriting
    another lesson's title/content/enabled instead of adding one.
    """
    store = ensure_project(project_root)
    # A row keyed exactly like a position-derived id would be.
    store.update_project_guidance(
        [{"id": "guidance-0", "content": "unrelated lesson", "enabled": True}],
        actor="human",
    )
    # Save the same row plus a NEW id-less entry at position 1 — and, on the same
    # save, an id-less entry at position 0's *slot* is the collision this pins.
    store.update_project_guidance(
        [
            {"content": "brand new entry"},
            {"id": "guidance-0", "content": "unrelated lesson", "enabled": True},
        ],
        actor="human",
    )

    entries = store.get_project_guidance()["entries"]
    contents = {entry["content"] for entry in entries}
    assert contents == {"unrelated lesson", "brand new entry"}
    minted = next(e for e in entries if e["content"] == "brand new entry")
    assert minted["id"] != "guidance-0"
    assert minted["id"].startswith("guidance-")


def test_update_project_guidance_refines_by_supplied_id(project_root: Path) -> None:
    """A genuinely-supplied id still refines that row in place (no duplicate)."""
    store = ensure_project(project_root)
    store.update_project_guidance(
        [{"id": "lesson-x", "content": "first", "enabled": True}], actor="human"
    )
    store.update_project_guidance(
        [{"id": "lesson-x", "content": "revised", "enabled": False}], actor="human"
    )
    entries = store.get_project_guidance()["entries"]
    assert [(e["id"], e["content"], e["enabled"]) for e in entries] == [
        ("lesson-x", "revised", False)
    ]


def test_update_project_guidance_id_less_entries_do_not_collide_with_each_other(
    project_root: Path,
) -> None:
    """Two id-less entries in one save become two rows, not one."""
    store = ensure_project(project_root)
    store.update_project_guidance(
        [{"content": "alpha"}, {"content": "beta"}], actor="human"
    )
    entries = store.get_project_guidance()["entries"]
    assert {e["content"] for e in entries} == {"alpha", "beta"}
    assert len({e["id"] for e in entries}) == 2

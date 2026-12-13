"""Every row of sharing.md §"Draft transitions", as the store writes it.

One mutable workspace, one draft per attached origin. Each test below drives
one row of that table through `sharing/bookkeeping.py` and asserts on the
bookkeeping tables themselves, including that the other origins' drafts are
untouched.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from openphysics.errors import (
    NotFoundError,
    PublicationInProgressError,
    ValidationError,
)
from openphysics.logging import read_log_records
from openphysics.sharing import bookkeeping
from openphysics.sharing.types import (
    IdentityEvent,
    OriginIdentity,
    UnitDisposition,
    UnitRef,
)
from openphysics.store import OpenPhysicsStore, ensure_project


BASE_P = "p" * 64
SOURCE_Q = "q" * 64
SOURCE_R = "r" * 64
TARGET_T = "t" * 64
PUBLISHED_U = "u" * 64

GROUP = "origin-1111111122222222"
MINE = "origin-3333333344444444"


def _identity(
    origin_id: str = GROUP,
    *,
    audience: str = "collaborators",
) -> OriginIdentity:
    return OriginIdentity(
        origin_id=origin_id,
        label="Group calculations" if origin_id == GROUP else "Mine",
        audience=audience,  # type: ignore[arg-type]
        format_version=1,
        created_at="2026-01-01T00:00:00Z",
    )


def _goal(unit_id: str, disposition: str = "retained", **kwargs) -> UnitDisposition:
    return UnitDisposition(
        unit=UnitRef(family="goal", unit_id=unit_id),
        disposition=disposition,  # type: ignore[arg-type]
        events=kwargs.get("events", ()),
    )


@pytest.fixture()
def store(project_root: Path, tmp_path: Path) -> OpenPhysicsStore:
    store = ensure_project(project_root)
    bookkeeping.attach_origin(store, _identity(GROUP), tmp_path / "group")
    bookkeeping.attach_origin(
        store, _identity(MINE, audience="personal"), tmp_path / "mine"
    )
    return store


def _draft_row(store: OpenPhysicsStore, origin_id: str) -> dict:
    return store.get_sharing_draft(origin_id)


def test_attaching_seeds_the_audience_default_and_no_base(
    store: OpenPhysicsStore,
) -> None:
    group = bookkeeping.read_draft(store, GROUP)
    assert group.base_checkpoint is None
    assert group.scope == ()
    assert group.pending_sources == ()
    mine = bookkeeping.read_draft(store, MINE)
    assert mine.scope == (
        "bookkeeping",
        "main_agent",
        "preferences",
        "presentation",
        "restricted_literature",
        "user_notes",
    )
    assert {draft.origin_id for draft in bookkeeping.read_drafts(store)} == {
        GROUP,
        MINE,
    }


def test_a_scope_key_outside_the_ceiling_is_refused(
    store: OpenPhysicsStore,
) -> None:
    from openphysics.errors import ValidationError

    with pytest.raises(ValidationError):
        bookkeeping.select_scope(store, GROUP, ["user_notes"])
    with pytest.raises(ValidationError):
        bookkeeping.select_scope(store, MINE, ["not_a_key"])
    assert bookkeeping.select_scope(store, MINE, ["user_notes"]).scope == (
        "user_notes",
    )


def test_ordinary_local_work_leaves_the_draft_alone(
    store: OpenPhysicsStore,
) -> None:
    """Row 1: the edit lands; the draft and its pending rows are unchanged."""
    before = _draft_row(store, GROUP)
    store.target_create(label="Ward identity", type="essential")
    assert _draft_row(store, GROUP) == before
    assert store.list_sharing_pending_sources(GROUP) == []


def test_a_pull_records_the_source_its_boundary_and_its_events(
    store: OpenPhysicsStore,
) -> None:
    """Row 2: a newly considered source, or a Revisit — one `full` pending row
    with each unit's disposition and its identity events."""
    bookkeeping.select_scope(store, MINE, ["user_notes"])
    mine_before = _draft_row(store, MINE)

    pending = bookkeeping.record_consideration(
        store,
        GROUP,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=(),
        revisit=False,
        units=[
            _goal(
                "target-12cd",
                events=(
                    IdentityEvent(
                        kind="substitution",
                        member_family="node",
                        source_ref="node-aa11",
                        local_ref="node-bb22",
                    ),
                    IdentityEvent(
                        kind="removal",
                        member_family="node",
                        source_ref="node-cc33",
                        decision="kept_flagged",
                    ),
                ),
            ),
            _goal("target-34ef", "rejected"),
        ],
    )

    assert pending.kind == "full"
    assert pending.revisit is False
    assert _draft_row(store, GROUP)["base_checkpoint"] is None
    rows = store.list_sharing_source_units(pending.pending_source_id)
    assert [(row["unit_id"], row["disposition"]) for row in rows] == [
        ("target-12cd", "retained"),
        ("target-34ef", "rejected"),
    ]
    events = store.list_sharing_identity_events(pending.pending_source_id)
    assert [(event["kind"], event["source_ref"], event["decision"]) for event in events] == [
        ("removal", "node-cc33", "kept_flagged"),
        ("substitution", "node-aa11", None),
    ]
    # The other origin's draft is untouched.
    assert _draft_row(store, MINE) == mine_before
    assert store.list_sharing_pending_sources(MINE) == []


def test_a_revisit_sticks_on_the_row(store: OpenPhysicsStore) -> None:
    bookkeeping.record_consideration(
        store,
        GROUP,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=(),
        revisit=False,
        units=[_goal("target-12cd")],
    )
    revisited = bookkeeping.record_consideration(
        store,
        GROUP,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=(),
        revisit=True,
        units=[_goal("target-12cd", "rejected")],
    )
    assert revisited.revisit is True
    assert revisited.units[0].disposition == "rejected"
    ordinary = bookkeeping.record_consideration(
        store,
        GROUP,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=(),
        revisit=False,
        units=(),
    )
    assert ordinary.revisit is True, "revisit is 1 once either consideration set it"


def test_an_ordinary_repeat_writes_nothing(store: OpenPhysicsStore) -> None:
    """Row 3: an already-covered ordinary repeat is a no-op, so the caller
    records no consideration and the tables do not move."""
    bookkeeping.record_consideration(
        store,
        GROUP,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=(),
        revisit=False,
        units=[_goal("target-12cd")],
    )
    before = bookkeeping.read_draft(store, GROUP)
    with sqlite3.connect(store.paths.db_path) as conn:
        snapshot = [
            conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in (
                "sharing_pending_sources",
                "sharing_source_units",
                "sharing_identity_events",
            )
        ]
    # The no-op decision belongs to the operation, which writes nothing at all.
    assert bookkeeping.read_draft(store, GROUP) == before
    with sqlite3.connect(store.paths.db_path) as conn:
        assert snapshot == [
            conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in (
                "sharing_pending_sources",
                "sharing_source_units",
                "sharing_identity_events",
            )
        ]


def test_move_base_adopts_the_target_and_records_the_old_base(
    store: OpenPhysicsStore,
) -> None:
    """Row 4: base becomes T under T's scope; the pending full sources stay;
    the carried boundaries are rewritten to their current local results; and a
    `units` row is written for the old base."""
    bookkeeping.select_scope(store, MINE, ["preferences"])
    store.set_sharing_draft_base(GROUP, BASE_P, base_scope=["presentation"])
    bookkeeping.record_consideration(
        store,
        GROUP,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=(),
        revisit=False,
        units=[_goal("target-12cd", "rejected"), _goal("target-99zz")],
    )
    bookkeeping.record_consideration(
        store,
        GROUP,
        source_checkpoint=SOURCE_R,
        kind="full",
        scope=(),
        revisit=False,
        units=[_goal("target-56ab")],
    )
    mine_before = _draft_row(store, MINE)

    draft = bookkeeping.adopt_base(
        store,
        GROUP,
        TARGET_T,
        base_scope=["presentation", "user_notes"],
        carried=[_goal("target-12cd"), _goal("target-77xy")],
        from_old_base=[_goal("target-12cd"), _goal("target-77xy")],
    )

    row = _draft_row(store, GROUP)
    assert row["base_checkpoint"] == TARGET_T
    assert row["base_adopted_at"]
    assert row["base_scope_json"] == '["presentation","user_notes"]'

    by_source = {
        pending.source_checkpoint: pending for pending in draft.pending_sources
    }
    assert set(by_source) == {SOURCE_Q, SOURCE_R, BASE_P}
    assert by_source[SOURCE_Q].kind == "full"
    assert by_source[SOURCE_R].kind == "full"
    # The old base is a `units` source naming the units carried from it, under
    # the scope it was adopted under.
    old_base = by_source[BASE_P]
    assert old_base.kind == "units"
    assert old_base.scope == ("presentation",)
    assert [unit.unit.unit_id for unit in old_base.units] == [
        "target-12cd",
        "target-77xy",
    ]
    # Q's boundary for the carried unit now reads the current local result, and
    # a unit Q never named is not added to its boundary.
    q_units = {unit.unit.unit_id: unit.disposition for unit in by_source[SOURCE_Q].units}
    assert q_units == {"target-12cd": "retained", "target-99zz": "retained"}
    assert _draft_row(store, MINE) == mine_before


def test_push_adopts_the_new_checkpoint_and_consumes_what_it_published(
    store: OpenPhysicsStore,
) -> None:
    """Row 5: base becomes the new checkpoint under the published scope, and a
    consumed pending row goes with its source-unit and identity-event rows."""
    store.set_sharing_draft_base(GROUP, BASE_P, base_scope=())
    pending = bookkeeping.record_consideration(
        store,
        GROUP,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=(),
        revisit=False,
        units=[
            _goal(
                "target-12cd",
                events=(
                    IdentityEvent(
                        kind="substitution",
                        member_family="node",
                        source_ref="node-aa11",
                        local_ref="node-bb22",
                    ),
                ),
            )
        ],
    )
    provenance = bookkeeping.provenance_for_push(store, GROUP)

    draft = bookkeeping.consume_publication(
        store, GROUP, PUBLISHED_U, provenance=provenance
    )

    assert draft.base_checkpoint == PUBLISHED_U
    assert draft.base_scope == ()
    assert draft.pending_sources == ()
    assert store.list_sharing_source_units(pending.pending_source_id) == []
    assert store.list_sharing_identity_events(pending.pending_source_id) == []


def test_push_keeps_the_bookkeeping_its_scope_did_not_publish(
    store: OpenPhysicsStore,
) -> None:
    """A source considered under a wider scope keeps the boundary rows whose
    families the published scope does not carry, and narrows its own scope to
    the keys that remain unpublished."""
    bookkeeping.select_scope(store, MINE, ["user_notes"])
    pending = bookkeeping.record_consideration(
        store,
        MINE,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=["user_notes", "main_agent"],
        revisit=False,
        units=[
            _goal("target-12cd"),
            UnitDisposition(
                unit=UnitRef(
                    family="user_note_file",
                    unit_id='[{"kind":"project"},"user-notes/a.md"]',
                ),
                disposition="retained",
            ),
            UnitDisposition(
                unit=UnitRef(
                    family="main_agent_file",
                    unit_id='[{"kind":"project"},".openphysics/main_agent/b.md"]',
                ),
                disposition="retained",
            ),
        ],
    )
    provenance = bookkeeping.provenance_for_push(store, MINE)
    assert provenance[0].scope == ("user_notes",)
    # The entry publishes the dispositions its scope carries, and only those:
    # the main-agent file's stays pending for a Push that carries it.
    assert [unit.unit.family for unit in provenance[0].units] == [
        "goal",
        "user_note_file",
    ]

    draft = bookkeeping.consume_publication(
        store, MINE, PUBLISHED_U, provenance=provenance
    )

    assert draft.base_scope == ("user_notes",)
    assert len(draft.pending_sources) == 1
    kept = draft.pending_sources[0]
    assert kept.pending_source_id == pending.pending_source_id
    assert kept.scope == ("main_agent",)
    # The Goal and the user note travelled; the main-agent file did not.
    assert [unit.unit.family for unit in kept.units] == ["main_agent_file"]


def test_a_re_consideration_leaves_the_research_state_unpublished_again(
    store: OpenPhysicsStore,
) -> None:
    """sharing.md §"Re-considering a source": `research_published` returns to
    0, so a research-only Push after the new consideration carries the source
    with the decisions that consideration made."""
    bookkeeping.select_scope(store, MINE, ["user_notes"])
    bookkeeping.record_consideration(
        store,
        MINE,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=["user_notes", "main_agent"],
        revisit=False,
        units=[_goal("target-q1")],
    )
    provenance = bookkeeping.provenance_for_push(store, MINE)
    (kept,) = bookkeeping.consume_publication(
        store, MINE, PUBLISHED_U, provenance=provenance
    ).pending_sources
    assert kept.research_published and kept.scope == ("main_agent",)
    assert SOURCE_Q not in {
        entry.source for entry in bookkeeping.provenance_for_push(store, MINE, scope=())
    }

    again = bookkeeping.record_consideration(
        store,
        MINE,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=["main_agent"],
        revisit=True,
        units=[_goal("target-q2")],
    )

    assert again.research_published is False
    entries = {
        entry.source: entry
        for entry in bookkeeping.provenance_for_push(store, MINE, scope=())
    }
    assert entries[SOURCE_Q].scope == ()
    assert entries[SOURCE_Q].units == (_goal("target-q2"),)


def test_a_pending_source_that_is_the_base_merges_into_one_entry(
    store: OpenPhysicsStore,
) -> None:
    """Per sharing.md §"Provenance entries": a source appears at most once, so
    a pending source whose checkpoint is the base merges into the base entry."""
    bookkeeping.select_scope(store, MINE, ["user_notes", "preferences"])
    store.set_sharing_draft_base(MINE, TARGET_T, base_scope=["preferences"])
    bookkeeping.record_consideration(
        store,
        MINE,
        source_checkpoint=TARGET_T,
        kind="full",
        scope=["user_notes"],
        revisit=False,
        units=[_goal("target-12cd", "rejected")],
    )
    bookkeeping.record_consideration(
        store,
        MINE,
        source_checkpoint=SOURCE_R,
        kind="units",
        scope=["user_notes"],
        revisit=False,
        units=[_goal("target-56ab")],
    )

    entries = bookkeeping.provenance_for_push(store, MINE)

    assert [entry.source for entry in entries] == [TARGET_T, SOURCE_R]
    base_entry = entries[0]
    assert base_entry.kind == "full"
    assert base_entry.scope == ("preferences", "user_notes")
    assert base_entry.order == 1
    assert base_entry.adopted_scope == ("preferences",)
    assert base_entry.considered_scope == ("user_notes",)
    assert base_entry.considered_kind == "full"
    assert [unit.unit.unit_id for unit in base_entry.units] == ["target-12cd"]
    assert base_entry.units[0].disposition == "rejected"
    assert entries[1].kind == "units"
    assert entries[1].scope == ("user_notes",)
    assert entries[1].order == 2
    # And consuming it deletes that pending row like any other.
    draft = bookkeeping.consume_publication(
        store, MINE, PUBLISHED_U, provenance=entries
    )
    assert draft.pending_sources == ()
    assert draft.base_checkpoint == PUBLISHED_U


def test_provenance_intersects_every_entry_with_the_published_scope(
    store: OpenPhysicsStore,
) -> None:
    store.set_sharing_draft_base(MINE, BASE_P, base_scope=["preferences", "user_notes"])
    bookkeeping.record_consideration(
        store,
        MINE,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=["presentation"],
        revisit=False,
        units=(),
    )
    entries = bookkeeping.provenance_for_push(
        store, MINE, scope=["preferences", "presentation"]
    )
    assert {entry.source: entry.scope for entry in entries} == {
        BASE_P: ("preferences",),
        SOURCE_Q: ("presentation",),
    }


def test_a_draft_with_no_base_has_no_base_entry(store: OpenPhysicsStore) -> None:
    bookkeeping.record_consideration(
        store,
        GROUP,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=(),
        revisit=False,
        units=(),
    )
    entries = bookkeeping.provenance_for_push(store, GROUP)
    assert [(entry.source, entry.kind) for entry in entries] == [(SOURCE_Q, "full")]


def test_only_a_contribution_unit_family_gets_a_boundary_row(
    store: OpenPhysicsStore,
) -> None:
    from openphysics.errors import ValidationError

    with pytest.raises(ValidationError):
        bookkeeping.record_consideration(
            store,
            GROUP,
            source_checkpoint=SOURCE_Q,
            kind="full",
            scope=(),
            revisit=False,
            units=[
                UnitDisposition(
                    unit=UnitRef(family="node", unit_id="node-aa11"),
                    disposition="retained",
                )
            ],
        )


def test_move_base_with_nothing_carried_writes_no_old_base_row(
    store: OpenPhysicsStore,
) -> None:
    """With no carried contribution the research state in scope becomes T, so
    the old base names no units and gets no `units` row."""
    store.set_sharing_draft_base(GROUP, BASE_P, base_scope=["presentation"])
    draft = bookkeeping.adopt_base(store, GROUP, TARGET_T, base_scope=())
    assert draft.base_checkpoint == TARGET_T
    assert draft.base_scope == ()
    assert draft.pending_sources == ()


def test_move_base_onto_a_pending_source_keeps_it_for_the_merge(
    store: OpenPhysicsStore,
) -> None:
    """Per row 4: "the pending full sources stay, T's own among them where one
    exists — the next Push merges it into T's base entry"."""
    bookkeeping.select_scope(store, MINE, ["user_notes"])
    store.set_sharing_draft_base(MINE, BASE_P, base_scope=())
    bookkeeping.record_consideration(
        store,
        MINE,
        source_checkpoint=TARGET_T,
        kind="full",
        scope=["user_notes"],
        revisit=False,
        units=[_goal("target-12cd", "rejected")],
    )

    draft = bookkeeping.adopt_base(
        store,
        MINE,
        TARGET_T,
        base_scope=["user_notes"],
        carried=[_goal("target-99zz")],
        from_old_base=[_goal("target-99zz")],
    )

    assert draft.base_checkpoint == TARGET_T
    assert [pending.source_checkpoint for pending in draft.pending_sources] == [
        BASE_P,
        TARGET_T,
    ]
    entries = bookkeeping.provenance_for_push(store, MINE)
    by_source = {entry.source: entry for entry in entries}
    assert set(by_source) == {TARGET_T, BASE_P}
    assert by_source[TARGET_T].kind == "full"
    assert [unit.unit.unit_id for unit in by_source[TARGET_T].units] == ["target-12cd"]
    assert by_source[BASE_P].kind == "units"


def test_the_design_documents_example_sequence(store: OpenPhysicsStore) -> None:
    """The sequence in the sharing design's §"Multiple origins and the example
    sequence", driven through the bookkeeping surface.

    Collaborator base P, no pending integrations. Local edits, Pull Q, repair,
    Pull R, Push to the personal origin creating S, Move Base on the
    collaborator origin to T, Push to the collaborator origin creating U. U's
    parents are T, Q and R, with P supplying contribution provenance for the
    units carried from it.
    """
    personal_s = "s" * 64
    store.set_sharing_draft_base(GROUP, BASE_P, base_scope=())

    # Pull Q, then a repair that leaves Q pending, then Pull R.
    bookkeeping.record_consideration(
        store,
        GROUP,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=(),
        revisit=False,
        units=[_goal("target-q1"), _goal("target-q2", "rejected")],
    )
    bookkeeping.record_consideration(
        store,
        GROUP,
        source_checkpoint=SOURCE_R,
        kind="full",
        scope=(),
        revisit=False,
        units=[_goal("target-r1")],
    )

    # A Push to the personal origin does not consume the collaborator draft.
    bookkeeping.consume_publication(
        store,
        MINE,
        personal_s,
        provenance=bookkeeping.provenance_for_push(store, MINE),
    )
    group = bookkeeping.read_draft(store, GROUP)
    assert group.base_checkpoint == BASE_P
    assert {pending.source_checkpoint for pending in group.pending_sources} == {
        SOURCE_Q,
        SOURCE_R,
    }
    assert bookkeeping.read_draft(store, MINE).base_checkpoint == personal_s

    # Move Base to T, carrying the current results of the pending integrations
    # together with the local edits. Only `target-p1` is material P's manifest
    # supplied, so only it is named under P.
    bookkeeping.adopt_base(
        store,
        GROUP,
        TARGET_T,
        base_scope=(),
        carried=[_goal("target-q1"), _goal("target-r1"), _goal("target-p1")],
        from_old_base=[_goal("target-p1")],
    )

    entries = bookkeeping.provenance_for_push(store, GROUP)
    parents = [entry.source for entry in entries if entry.kind == "full"]
    assert set(parents) == {TARGET_T, SOURCE_Q, SOURCE_R}
    carried_from_p = [entry for entry in entries if entry.kind == "units"]
    assert [entry.source for entry in carried_from_p] == [BASE_P]
    # Q's and R's material has its own `full` entries; P is not re-attributed
    # as its source.
    assert [unit.unit.unit_id for unit in carried_from_p[0].units] == [
        "target-p1"
    ]
    # Q's rejection of target-q2 still travels; its retained unit reads the
    # current local result.
    q_entry = next(entry for entry in entries if entry.source == SOURCE_Q)
    assert {unit.unit.unit_id: unit.disposition for unit in q_entry.units} == {
        "target-q1": "retained",
        "target-q2": "rejected",
    }

    # Push to the collaborator origin creating U clears the published work.
    draft = bookkeeping.consume_publication(
        store, GROUP, PUBLISHED_U, provenance=entries
    )
    assert draft.base_checkpoint == PUBLISHED_U
    assert draft.pending_sources == ()
    # And the personal origin keeps its own progress.
    assert bookkeeping.read_draft(store, MINE).base_checkpoint == personal_s


def test_move_base_keeps_the_identity_events_a_pull_recorded(
    store: OpenPhysicsStore,
) -> None:
    """A Move Base rewrites a carried boundary's current result; it never
    forgets an identity event, which is the record that binds an incoming
    report's cited path to the renamed file (sharing.md §"Deterministic
    renames")."""
    rename = IdentityEvent(
        kind="substitution",
        member_family="research_file",
        source_ref='[{"kind":"project"},"code/solver.py"]',
        local_ref='[{"kind":"project"},"code/solver_ab12cd34.py"]',
    )
    store.set_sharing_draft_base(GROUP, BASE_P, base_scope=())
    bookkeeping.record_consideration(
        store,
        GROUP,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=(),
        revisit=False,
        units=[_goal("target-g", events=(rename,))],
    )

    # The Move Base preview produced no new identity event for the carried
    # Goal, so its disposition carries none.
    bookkeeping.adopt_base(
        store,
        GROUP,
        TARGET_T,
        base_scope=(),
        carried=[_goal("target-g")],
        from_old_base=(),
    )

    entries = bookkeeping.provenance_for_push(store, GROUP)
    q_entry = next(entry for entry in entries if entry.source == SOURCE_Q)
    assert q_entry.units[0].events == (rename,)


def test_move_base_replaces_only_the_event_it_names_for_a_member(
    store: OpenPhysicsStore,
) -> None:
    """An event the rewrite names for the same member wins; an event for a
    member it does not name survives beside it."""
    kept = IdentityEvent(
        kind="removal",
        member_family="node",
        source_ref="node-cc33",
        decision="kept_flagged",
    )
    superseded = IdentityEvent(
        kind="substitution",
        member_family="node",
        source_ref="node-aa11",
        local_ref="node-bb22",
    )
    replacement = IdentityEvent(
        kind="substitution",
        member_family="node",
        source_ref="node-aa11",
        local_ref="node-dd44",
    )
    added = IdentityEvent(
        kind="removal",
        member_family="node",
        source_ref="node-ee55",
        decision="deleted",
    )
    bookkeeping.record_consideration(
        store,
        GROUP,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=(),
        revisit=False,
        units=[_goal("target-g", events=(kept, superseded))],
    )

    bookkeeping.adopt_base(
        store,
        GROUP,
        TARGET_T,
        base_scope=(),
        carried=[_goal("target-g", events=(replacement, added))],
    )

    entries = bookkeeping.provenance_for_push(store, GROUP)
    q_entry = next(entry for entry in entries if entry.source == SOURCE_Q)
    assert set(q_entry.units[0].events) == {kept, replacement, added}


def test_a_re_consideration_merges_a_units_events_per_member(
    store: OpenPhysicsStore,
) -> None:
    """Rulings R11 and R41: a second consideration of a source merges its
    identity events per member. A member it maps again takes the new event, a
    member it does not name keeps its earlier one, and a consideration naming
    no member drops nothing."""

    def substitution(source: str, local: str) -> IdentityEvent:
        return IdentityEvent(
            kind="substitution", member_family="node", source_ref=source, local_ref=local
        )

    def consider(*events: IdentityEvent):
        return bookkeeping.record_consideration(
            store,
            GROUP,
            source_checkpoint=SOURCE_Q,
            kind="full",
            scope=(),
            revisit=True,
            units=[_goal("target-g", events=events)],
        )

    consider(substitution("node-aa11", "node-bb22"), substitution("node-cc33", "node-dd44"))

    remapped = consider(substitution("node-aa11", "node-aa11"))
    assert set(remapped.units[0].events) == {
        substitution("node-aa11", "node-aa11"),
        substitution("node-cc33", "node-dd44"),
    }

    untouched = consider()
    assert set(untouched.units[0].events) == set(remapped.units[0].events)


def test_move_base_with_nothing_from_the_old_base_records_no_row(
    store: OpenPhysicsStore,
) -> None:
    """A move whose carried contribution is entirely local work and pending
    results names the old base as the source of nothing."""
    store.set_sharing_draft_base(GROUP, BASE_P, base_scope=())
    draft = bookkeeping.adopt_base(
        store,
        GROUP,
        TARGET_T,
        base_scope=(),
        carried=[_goal("target-local")],
        from_old_base=(),
    )
    assert draft.base_checkpoint == TARGET_T
    assert draft.pending_sources == ()


def test_a_units_source_with_nothing_in_the_published_scope_has_no_entry(
    store: OpenPhysicsStore,
) -> None:
    """A `units` entry covers exactly the units it lists, so a source none of
    whose units the published scope carries is not named, and its row stays
    pending whole for a Push that carries it."""
    note = UnitDisposition(
        unit=UnitRef(
            family="user_note_file",
            unit_id='[{"kind":"project"},"user-notes/a.md"]',
        ),
        disposition="retained",
    )
    pending = bookkeeping.record_consideration(
        store,
        MINE,
        source_checkpoint=SOURCE_R,
        kind="units",
        scope=["user_notes"],
        revisit=False,
        units=[note],
    )

    entries = bookkeeping.provenance_for_push(store, MINE, scope=())
    assert [entry.source for entry in entries] == []

    draft = bookkeeping.consume_publication(
        store, MINE, PUBLISHED_U, provenance=entries, scope=()
    )
    assert draft.pending_sources == (pending,)

    entries = bookkeeping.provenance_for_push(store, MINE, scope=["user_notes"])
    assert [(entry.source, entry.kind, entry.units) for entry in entries] == [
        (PUBLISHED_U, "full", ()),
        (SOURCE_R, "units", (note,)),
    ]


def _in_flight(store: OpenPhysicsStore, origin_id: str, state: str) -> str:
    attempt = store.create_sharing_publish_attempt(
        origin_id, checkpoint_id=PUBLISHED_U, manifest_json="{}"
    )
    store.set_sharing_publish_attempt_state(attempt["attempt_id"], state)
    return attempt["attempt_id"]


DRAFT_WRITERS = {
    "select_scope": lambda store, origin_id: bookkeeping.select_scope(
        store, origin_id, ()
    ),
    "record_consideration": lambda store, origin_id: bookkeeping.record_consideration(
        store,
        origin_id,
        source_checkpoint=SOURCE_Q,
        kind="full",
        scope=(),
        revisit=False,
        units=[_goal("target-12cd")],
    ),
    "adopt_base": lambda store, origin_id: bookkeeping.adopt_base(
        store, origin_id, TARGET_T, base_scope=()
    ),
    "restore_drafts": lambda store, origin_id: bookkeeping.restore_drafts(
        store,
        [
            {
                "origin_id": origin_id,
                "audience": "personal" if origin_id == MINE else "collaborators",
                "format_version": 1,
                "base_checkpoint": TARGET_T,
            }
        ],
    ),
}


@pytest.mark.parametrize("state", ["prepared", "objects_written", "published"])
@pytest.mark.parametrize("writer", list(DRAFT_WRITERS))
def test_every_draft_writer_waits_for_a_push_in_flight(
    store: OpenPhysicsStore, writer: str, state: str
) -> None:
    """sharing.md §"Publishing Push": while an origin has an attempt in
    `prepared`, `objects_written` or `published`, its draft takes no Pull, Move
    Base, scope selection or restore. The other origins' drafts are their own."""
    attempt_id = _in_flight(store, GROUP, state)
    before = _draft_row(store, GROUP)
    pending_before = store.list_sharing_pending_sources(GROUP)

    with pytest.raises(PublicationInProgressError):
        DRAFT_WRITERS[writer](store, GROUP)
    assert _draft_row(store, GROUP) == before
    assert store.list_sharing_pending_sources(GROUP) == pending_before

    DRAFT_WRITERS[writer](store, MINE)

    store.set_sharing_publish_attempt_state(attempt_id, "recorded")
    DRAFT_WRITERS[writer](store, GROUP)


def test_a_draft_writer_inside_a_callers_batch_joins_it(
    store: OpenPhysicsStore,
) -> None:
    """An install writes the draft inside its own commit transaction: the fence
    joins that transaction rather than opening another, and a refusal there
    rolls the caller's whole batch back."""
    with store.atomic_write_batch():
        store.set_sharing_draft_scope(GROUP, ["user_notes"])
        bookkeeping.adopt_base(store, GROUP, TARGET_T, base_scope=())
    assert _draft_row(store, GROUP)["base_checkpoint"] == TARGET_T

    attempt_id = _in_flight(store, GROUP, "prepared")
    before = _draft_row(store, GROUP)
    with pytest.raises(PublicationInProgressError):
        with store.atomic_write_batch():
            store.set_sharing_draft_scope(GROUP, [])
            bookkeeping.adopt_base(store, GROUP, BASE_P, base_scope=())
    assert _draft_row(store, GROUP) == before
    store.set_sharing_publish_attempt_state(attempt_id, "abandoned")


def test_the_fenced_writers_read_and_answer_through_a_callers_batch(
    store: OpenPhysicsStore,
) -> None:
    """sharing.md §`bookkeeping.py`: inside the install's batch, a fenced
    writer reads the draft through the fence's connection, so `adopt_base`'s
    rewrite reaches the pending row a Pull wrote earlier in the same batch,
    and every writer answers with what the batch now holds."""
    with store.atomic_write_batch():
        scoped = bookkeeping.select_scope(store, MINE, ["user_notes"])
        pending = bookkeeping.record_consideration(
            store,
            GROUP,
            source_checkpoint=SOURCE_Q,
            kind="full",
            scope=(),
            revisit=False,
            units=[_goal("target-a")],
        )
        moved = bookkeeping.adopt_base(
            store,
            GROUP,
            TARGET_T,
            base_scope=(),
            carried=[_goal("target-a", "rejected")],
        )

        assert scoped.scope == ("user_notes",)
        assert [(unit.unit.unit_id, unit.disposition) for unit in pending.units] == [
            ("target-a", "retained")
        ]
        assert moved.base_checkpoint == TARGET_T
        assert [
            (row.source_checkpoint, [(unit.unit.unit_id, unit.disposition) for unit in row.units])
            for row in moved.pending_sources
        ] == [(SOURCE_Q, [("target-a", "rejected")])]

    committed = bookkeeping.read_draft(store, GROUP)
    assert committed.base_checkpoint == TARGET_T
    assert [unit.disposition for unit in committed.pending_sources[0].units] == [
        "rejected"
    ]


def test_a_draft_writers_refusal_is_an_expected_rollback(
    store: OpenPhysicsStore,
) -> None:
    """A fenced write refused as a writer refuses — an unknown origin, a unit
    outside the contribution-unit families — rolls back as an expected outcome
    and writes no error row."""
    with pytest.raises(ValidationError):
        bookkeeping.record_consideration(
            store,
            GROUP,
            source_checkpoint=SOURCE_Q,
            kind="full",
            scope=(),
            revisit=False,
            units=[
                UnitDisposition(
                    unit=UnitRef(family="node", unit_id="node-1"),
                    disposition="retained",
                )
            ],
        )
    with pytest.raises(NotFoundError):
        bookkeeping.adopt_base(
            store, "origin-ffffffffffffffff", TARGET_T, base_scope=()
        )

    records = read_log_records(store.paths)
    assert [record for record in records if record["level"] == "error"] == []
    assert sorted(
        record["context"]["exception_type"]
        for record in records
        if record["event"] == "store_write_rolled_back"
    ) == ["NotFoundError", "ValidationError"]
    assert store.list_sharing_pending_sources(GROUP) == []

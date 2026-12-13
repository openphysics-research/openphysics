"""The sharing bookkeeping table owner, per sharing.md §"Bookkeeping tables".

Exercises `store/sharing.py` directly: the origin rows and their folder
binding, the per-origin draft, the re-consideration upsert's five merge rules,
the boundary merge and the identity-event replacement, and the publish-attempt
row with the recovery read that abandons every `previewed` attempt at daemon
start.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from openphysics.errors import NotFoundError, ValidationError
from openphysics.store import OpenPhysicsStore, ensure_project


CHECKPOINT_A = "a" * 64
CHECKPOINT_B = "b" * 64


@pytest.fixture()
def store(project_root: Path) -> OpenPhysicsStore:
    return ensure_project(project_root)


def _attach(
    store: OpenPhysicsStore,
    origin_id: str = "origin-1111aaaa2222bbbb",
    *,
    audience: str = "collaborators",
    folder: str | None = "/shared/group",
) -> str:
    store.attach_sharing_origin(
        origin_id,
        label="Group calculations",
        audience=audience,
        format_version=1,
        folder_path=folder,
    )
    store.ensure_sharing_draft(origin_id, scope=())
    return origin_id


def test_attaching_records_the_origin_and_binds_its_folder(
    store: OpenPhysicsStore,
) -> None:
    origin_id = _attach(store)
    row = store.get_sharing_origin(origin_id)
    assert row is not None
    assert row["label"] == "Group calculations"
    assert row["audience"] == "collaborators"
    assert row["folder_path"] == "/shared/group"
    assert row["last_seen_at"] is None
    assert store.list_sharing_origins() == [row]


def test_reattaching_binds_the_folder_and_leaves_the_draft(
    store: OpenPhysicsStore,
) -> None:
    """An origin restored from a personal checkpoint keeps its base, scope and
    pending sources when its folder comes back."""
    origin_id = _attach(store, folder=None)
    store.set_sharing_draft_base(origin_id, CHECKPOINT_A, base_scope=["user_notes"])
    store.set_sharing_draft_scope(origin_id, ["user_notes", "preferences"])
    store.upsert_sharing_pending_source(
        origin_id, source_checkpoint=CHECKPOINT_B, kind="full", scope=(), revisit=False
    )
    attached_at = store.get_sharing_origin(origin_id)["attached_at"]

    store.attach_sharing_origin(
        origin_id,
        label="Group calculations",
        audience="collaborators",
        format_version=1,
        folder_path="/shared/group",
    )
    store.ensure_sharing_draft(origin_id, scope=())

    origin = store.get_sharing_origin(origin_id)
    assert origin["folder_path"] == "/shared/group"
    assert origin["attached_at"] == attached_at
    draft = store.get_sharing_draft(origin_id)
    assert draft["base_checkpoint"] == CHECKPOINT_A
    assert draft["base_scope_json"] == '["user_notes"]'
    assert draft["scope_json"] == '["preferences","user_notes"]'
    assert len(store.list_sharing_pending_sources(origin_id)) == 1


def test_detaching_takes_the_draft_and_its_pending_rows(
    store: OpenPhysicsStore,
) -> None:
    origin_id = _attach(store)
    pending = store.upsert_sharing_pending_source(
        origin_id, source_checkpoint=CHECKPOINT_A, kind="full", scope=(), revisit=False
    )
    store.merge_sharing_source_units(
        pending["pending_source_id"],
        [{"family": "goal", "unit_id": "target-1", "disposition": "retained"}],
    )
    store.replace_sharing_identity_events(
        pending["pending_source_id"],
        [{"unit_family": "goal", "unit_id": "target-1"}],
        [
            {
                "unit_family": "goal",
                "unit_id": "target-1",
                "kind": "substitution",
                "member_family": "node",
                "source_ref": "node-aa11",
                "local_ref": "node-bb22",
            }
        ],
    )
    store.create_sharing_publish_attempt(
        origin_id, checkpoint_id=CHECKPOINT_B, manifest_json="{}"
    )

    store.detach_sharing_origin(origin_id)

    with sqlite3.connect(store.paths.db_path) as conn:
        for table in (
            "sharing_origins",
            "sharing_drafts",
            "sharing_pending_sources",
            "sharing_source_units",
            "sharing_identity_events",
            "sharing_publish_attempts",
        ):
            assert (
                conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
            ), f"{table} kept a row past the detach"


def test_the_discovery_write_and_bind_refuse_an_unknown_origin(
    store: OpenPhysicsStore,
) -> None:
    with pytest.raises(NotFoundError):
        store.note_sharing_discovery("origin-missing", seen_at="2026-09-27T10:00:00Z")
    with pytest.raises(NotFoundError):
        store.bind_sharing_origin_folder("origin-missing", "/shared")
    origin_id = _attach(store)
    store.note_sharing_discovery(origin_id, seen_at="2026-09-27T10:00:00Z")
    assert store.get_sharing_origin(origin_id)["last_seen_at"] == "2026-09-27T10:00:00Z"


def test_ensure_draft_seeds_the_scope_once(store: OpenPhysicsStore) -> None:
    origin_id = "origin-3333cccc4444dddd"
    store.attach_sharing_origin(
        origin_id,
        label="Mine",
        audience="personal",
        format_version=1,
        folder_path="/mine",
    )
    first = store.ensure_sharing_draft(
        origin_id, scope=["user_notes", "preferences", "user_notes"]
    )
    assert first["base_checkpoint"] is None
    assert first["scope_json"] == '["preferences","user_notes"]'
    again = store.ensure_sharing_draft(origin_id, scope=["bookkeeping"])
    assert again["scope_json"] == first["scope_json"]


def test_ensure_draft_refuses_an_unattached_origin(store: OpenPhysicsStore) -> None:
    with pytest.raises(NotFoundError):
        store.ensure_sharing_draft("origin-missing", scope=())


def test_setting_the_base_stamps_its_adoption(store: OpenPhysicsStore) -> None:
    origin_id = _attach(store)
    store.set_sharing_draft_base(
        origin_id, CHECKPOINT_A, base_scope=["preferences"]
    )
    draft = store.get_sharing_draft(origin_id)
    assert draft["base_checkpoint"] == CHECKPOINT_A
    assert draft["base_adopted_at"]
    assert draft["base_scope_json"] == '["preferences"]'
    store.set_sharing_draft_base(origin_id, None, base_scope=())
    draft = store.get_sharing_draft(origin_id)
    assert draft["base_checkpoint"] is None
    assert draft["base_adopted_at"] is None


def test_reconsideration_applies_the_upsert_rules(
    store: OpenPhysicsStore,
) -> None:
    """Per sharing.md §"Re-considering a source": `units` promotes to `full`,
    the scopes union, `revisit` sticks, `considered_at` is the later stamp,
    `consideration_seq` advances past the origin's rows, `research_published`
    returns to 0, the boundary rows merge with the newer disposition winning,
    and the identity events merge per member."""
    origin_id = _attach(store)
    first = store.upsert_sharing_pending_source(
        origin_id,
        source_checkpoint=CHECKPOINT_A,
        kind="units",
        scope=["user_notes"],
        revisit=True,
        considered_at="2026-02-01T00:00:00Z",
    )
    other = store.upsert_sharing_pending_source(
        origin_id,
        source_checkpoint=CHECKPOINT_B,
        kind="full",
        scope=(),
        revisit=False,
    )
    assert (first["consideration_seq"], other["consideration_seq"]) == (1, 2)
    store.merge_sharing_source_units(
        first["pending_source_id"],
        [
            {"family": "goal", "unit_id": "target-1", "disposition": "rejected"},
            {"family": "goal", "unit_id": "target-2", "disposition": "retained"},
        ],
    )
    store.merge_sharing_identity_events(
        first["pending_source_id"],
        [
            {
                "unit_family": "goal",
                "unit_id": "target-1",
                "kind": "removal",
                "member_family": "node",
                "source_ref": "node-old",
                "decision": "deleted",
            },
            {
                "unit_family": "goal",
                "unit_id": "target-2",
                "kind": "substitution",
                "member_family": "research_file",
                "source_ref": "solver.py",
                "local_ref": "solver_ab12cd34.py",
            },
        ],
    )
    # A Push under a narrower scope published the source's research state.
    store.set_sharing_pending_source_scope(
        first["pending_source_id"], ["user_notes"], research_published=True
    )

    second = store.upsert_sharing_pending_source(
        origin_id,
        source_checkpoint=CHECKPOINT_A,
        kind="full",
        scope=["preferences"],
        revisit=False,
        considered_at="2026-03-01T00:00:00Z",
    )

    # One row per (origin, source): the upsert kept the same id.
    assert second["pending_source_id"] == first["pending_source_id"]
    assert len(store.list_sharing_pending_sources(origin_id)) == 2
    # `units` promotes to `full`.
    assert second["kind"] == "full"
    # The considered scopes union.
    assert second["scope_json"] == '["preferences","user_notes"]'
    # `revisit` is 1 once either consideration was a Revisit.
    assert second["revisit"] == 1
    # `considered_at` is the later timestamp.
    assert second["considered_at"] == "2026-03-01T00:00:00Z"
    # `consideration_seq` is one more than the largest the origin's rows hold.
    assert second["consideration_seq"] == 3
    # `research_published` is 0: the new consideration's research state is
    # unpublished.
    assert second["research_published"] == 0

    # A second consideration that decides target-1 again writes its
    # disposition and merges its events per member: the member it names takes
    # its new event, a member it adds is added, and target-2's are untouched.
    store.merge_sharing_source_units(
        second["pending_source_id"],
        [{"family": "goal", "unit_id": "target-1", "disposition": "retained"}],
    )
    store.merge_sharing_identity_events(
        second["pending_source_id"],
        [
            {
                "unit_family": "goal",
                "unit_id": "target-1",
                "kind": "removal",
                "member_family": "node",
                "source_ref": "node-old",
                "decision": "kept_flagged",
            },
            {
                "unit_family": "goal",
                "unit_id": "target-1",
                "kind": "substitution",
                "member_family": "node",
                "source_ref": "node-new",
                "local_ref": "node-new2",
            },
        ],
    )
    units = {
        row["unit_id"]: row["disposition"]
        for row in store.list_sharing_source_units(second["pending_source_id"])
    }
    assert units == {"target-1": "retained", "target-2": "retained"}
    events = [
        (
            event["unit_id"],
            event["kind"],
            event["source_ref"],
            event["local_ref"],
            event["decision"],
        )
        for event in store.list_sharing_identity_events(second["pending_source_id"])
    ]
    assert events == [
        ("target-1", "removal", "node-old", None, "kept_flagged"),
        ("target-1", "substitution", "node-new", "node-new2", None),
        ("target-2", "substitution", "solver.py", "solver_ab12cd34.py", None),
    ]


def test_considerations_in_one_second_take_increasing_sequences(
    store: OpenPhysicsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ruling R46: `considered_at` has whole-second resolution, so two
    considerations in one second share a stamp; the sequence orders them, a
    re-consideration included."""
    origin_id = _attach(store)
    monkeypatch.setattr(
        "openphysics.store.sharing.utc_now", lambda: "2026-02-01T00:00:00Z"
    )
    first = store.upsert_sharing_pending_source(
        origin_id, source_checkpoint=CHECKPOINT_A, kind="full", revisit=False
    )
    second = store.upsert_sharing_pending_source(
        origin_id, source_checkpoint=CHECKPOINT_B, kind="full", revisit=False
    )
    again = store.upsert_sharing_pending_source(
        origin_id, source_checkpoint=CHECKPOINT_A, kind="full", revisit=False
    )
    assert first["considered_at"] == second["considered_at"] == again["considered_at"]
    assert (
        first["consideration_seq"],
        second["consideration_seq"],
        again["consideration_seq"],
    ) == (1, 2, 3)


def test_the_sequence_counts_within_one_origin(store: OpenPhysicsStore) -> None:
    first = _attach(store, "origin-aaaa1111bbbb2222")
    second = _attach(store, "origin-cccc3333dddd4444", folder=None)
    store.upsert_sharing_pending_source(
        first, source_checkpoint=CHECKPOINT_A, kind="full", revisit=False
    )
    elsewhere = store.upsert_sharing_pending_source(
        second, source_checkpoint=CHECKPOINT_A, kind="full", revisit=False
    )
    assert elsewhere["consideration_seq"] == 1


def test_a_restore_writes_the_sequence_it_carries(store: OpenPhysicsStore) -> None:
    origin_id = _attach(store)
    restored = store.upsert_sharing_pending_source(
        origin_id,
        source_checkpoint=CHECKPOINT_A,
        kind="full",
        revisit=False,
        considered_at="2026-02-01T00:00:00Z",
        consideration_seq=7,
    )
    assert restored["consideration_seq"] == 7
    later = store.upsert_sharing_pending_source(
        origin_id, source_checkpoint=CHECKPOINT_B, kind="full", revisit=False
    )
    assert later["consideration_seq"] == 8


def test_full_stays_full_across_a_reconsideration(store: OpenPhysicsStore) -> None:
    origin_id = _attach(store)
    store.upsert_sharing_pending_source(
        origin_id, source_checkpoint=CHECKPOINT_A, kind="full", scope=(), revisit=False
    )
    merged = store.upsert_sharing_pending_source(
        origin_id, source_checkpoint=CHECKPOINT_A, kind="units", scope=(), revisit=False
    )
    assert merged["kind"] == "full"


def test_deleting_a_pending_row_is_scoped_to_its_origin(
    store: OpenPhysicsStore,
) -> None:
    first = _attach(store, "origin-aaaa1111bbbb2222")
    second = _attach(store, "origin-cccc3333dddd4444", folder=None)
    kept = store.upsert_sharing_pending_source(
        first, source_checkpoint=CHECKPOINT_A, kind="full", scope=(), revisit=False
    )
    store.delete_sharing_pending_sources(second, [kept["pending_source_id"]])
    assert len(store.list_sharing_pending_sources(first)) == 1
    store.delete_sharing_pending_sources(first, [kept["pending_source_id"]])
    assert store.list_sharing_pending_sources(first) == []


def test_identity_events_refuse_a_shape_the_kind_forbids(
    store: OpenPhysicsStore,
) -> None:
    origin_id = _attach(store)
    pending = store.upsert_sharing_pending_source(
        origin_id, source_checkpoint=CHECKPOINT_A, kind="full", scope=(), revisit=False
    )
    refs = [{"unit_family": "goal", "unit_id": "target-1"}]
    base = {
        "unit_family": "goal",
        "unit_id": "target-1",
        "member_family": "node",
        "source_ref": "node-old",
    }
    with pytest.raises(ValidationError):
        store.replace_sharing_identity_events(
            pending["pending_source_id"], refs, [{**base, "kind": "substitution"}]
        )
    with pytest.raises(ValidationError):
        store.replace_sharing_identity_events(
            pending["pending_source_id"],
            refs,
            [{**base, "kind": "removal", "local_ref": "node-new"}],
        )
    with pytest.raises(ValidationError):
        store.replace_sharing_identity_events(
            pending["pending_source_id"], refs, [{**base, "kind": "removal"}]
        )
    with pytest.raises(ValidationError):
        store.replace_sharing_identity_events(
            pending["pending_source_id"],
            [],
            [{**base, "kind": "substitution", "local_ref": "node-new"}],
        )


def test_boundary_rows_refuse_an_unknown_pending_source(
    store: OpenPhysicsStore,
) -> None:
    with pytest.raises(NotFoundError):
        store.merge_sharing_source_units(
            "psrc-missing",
            [{"family": "goal", "unit_id": "target-1", "disposition": "retained"}],
        )


def test_deleting_boundary_rows_takes_their_events(
    store: OpenPhysicsStore,
) -> None:
    origin_id = _attach(store)
    pending = store.upsert_sharing_pending_source(
        origin_id, source_checkpoint=CHECKPOINT_A, kind="full", scope=(), revisit=False
    )
    psid = pending["pending_source_id"]
    store.merge_sharing_source_units(
        psid,
        [
            {"family": "goal", "unit_id": "target-1", "disposition": "retained"},
            {
                "family": "user_note_file",
                "unit_id": '[{"kind":"project"},"user-notes/a.md"]',
                "disposition": "retained",
            },
        ],
    )
    store.replace_sharing_identity_events(
        psid,
        [{"unit_family": "goal", "unit_id": "target-1"}],
        [
            {
                "unit_family": "goal",
                "unit_id": "target-1",
                "kind": "substitution",
                "member_family": "node",
                "source_ref": "node-aa",
                "local_ref": "node-bb",
            }
        ],
    )
    store.delete_sharing_source_units(
        psid, [{"family": "goal", "unit_id": "target-1"}]
    )
    assert [row["family"] for row in store.list_sharing_source_units(psid)] == [
        "user_note_file"
    ]
    assert store.list_sharing_identity_events(psid) == []


def test_publish_attempts_start_previewed_and_keep_their_manifest(
    store: OpenPhysicsStore,
) -> None:
    origin_id = _attach(store)
    attempt = store.create_sharing_publish_attempt(
        origin_id,
        checkpoint_id=CHECKPOINT_A,
        manifest_json='{"format_version":1}',
    )
    assert attempt["state"] == "previewed"
    assert attempt["manifest_json"] == '{"format_version":1}'
    assert attempt["attempt_id"].startswith("push-")
    assert store.get_sharing_publish_attempt(attempt["attempt_id"]) == attempt


def test_the_recovery_read_abandons_every_previewed_attempt(
    store: OpenPhysicsStore,
) -> None:
    """Per sharing.md §"Publishing Push": a `previewed` attempt is never
    resumed — at daemon start every one is set to `abandoned`."""
    origin_id = _attach(store)
    previewed = store.create_sharing_publish_attempt(
        origin_id, checkpoint_id=CHECKPOINT_A, manifest_json="{}"
    )
    confirmed = store.create_sharing_publish_attempt(
        origin_id, checkpoint_id=CHECKPOINT_B, manifest_json="{}"
    )
    store.set_sharing_publish_attempt_state(
        confirmed["attempt_id"], "objects_written"
    )

    stale = store.list_sharing_publish_attempts(
        origin_id=origin_id, states=["previewed"]
    )
    assert [row["attempt_id"] for row in stale] == [previewed["attempt_id"]]
    for row in stale:
        store.set_sharing_publish_attempt_state(
            row["attempt_id"], "abandoned", detail="not confirmed before restart"
        )

    assert (
        store.get_sharing_publish_attempt(previewed["attempt_id"])["state"]
        == "abandoned"
    )
    resumable = store.list_sharing_publish_attempts(
        states=["prepared", "objects_written", "published"]
    )
    assert [row["attempt_id"] for row in resumable] == [confirmed["attempt_id"]]


def test_an_attempt_keeps_its_last_note_across_a_state_advance(
    store: OpenPhysicsStore,
) -> None:
    origin_id = _attach(store)
    attempt = store.create_sharing_publish_attempt(
        origin_id, checkpoint_id=CHECKPOINT_A, manifest_json="{}"
    )
    store.set_sharing_publish_attempt_state(
        attempt["attempt_id"], "prepared", detail="origin unreachable"
    )
    store.set_sharing_publish_attempt_state(attempt["attempt_id"], "objects_written")
    row = store.get_sharing_publish_attempt(attempt["attempt_id"])
    assert row["state"] == "objects_written"
    assert row["detail"] == "origin unreachable"


def test_unknown_states_and_kinds_are_refused(store: OpenPhysicsStore) -> None:
    origin_id = _attach(store)
    with pytest.raises(ValidationError):
        store.list_sharing_publish_attempts(states=["sent"])
    attempt = store.create_sharing_publish_attempt(
        origin_id, checkpoint_id=CHECKPOINT_A, manifest_json="{}"
    )
    with pytest.raises(ValidationError):
        store.set_sharing_publish_attempt_state(attempt["attempt_id"], "sent")
    with pytest.raises(ValidationError):
        store.upsert_sharing_pending_source(
            origin_id, source_checkpoint=CHECKPOINT_A, kind="partial", scope=()
        )
    with pytest.raises(ValidationError):
        store.attach_sharing_origin(
            "origin-bad",
            label="x",
            audience="everyone",
            format_version=1,
            folder_path=None,
        )


def test_narrowing_a_pending_scope_refuses_an_unknown_row(
    store: OpenPhysicsStore,
) -> None:
    with pytest.raises(NotFoundError):
        store.set_sharing_pending_source_scope(
            "psrc-missing", ["user_notes"], research_published=True
        )


def test_merging_identity_events_keeps_the_members_it_does_not_name(
    store: OpenPhysicsStore,
) -> None:
    """The Move Base rewrite: an event already recorded stays unless the write
    names a different one for the same member."""
    origin_id = _attach(store)
    pending = store.upsert_sharing_pending_source(
        origin_id, source_checkpoint=CHECKPOINT_A, kind="full", scope=(), revisit=False
    )
    psid = pending["pending_source_id"]
    store.merge_sharing_source_units(
        psid,
        [{"family": "goal", "unit_id": "target-1", "disposition": "retained"}],
    )
    store.replace_sharing_identity_events(
        psid,
        [{"unit_family": "goal", "unit_id": "target-1"}],
        [
            {
                "unit_family": "goal",
                "unit_id": "target-1",
                "kind": "substitution",
                "member_family": "node",
                "source_ref": "node-aa11",
                "local_ref": "node-bb22",
            },
            {
                "unit_family": "goal",
                "unit_id": "target-1",
                "kind": "removal",
                "member_family": "node",
                "source_ref": "node-cc33",
                "decision": "kept_flagged",
            },
        ],
    )

    store.merge_sharing_identity_events(
        psid,
        [
            {
                "unit_family": "goal",
                "unit_id": "target-1",
                "kind": "substitution",
                "member_family": "node",
                "source_ref": "node-aa11",
                "local_ref": "node-dd44",
            }
        ],
    )

    events = store.list_sharing_identity_events(psid)
    assert [
        (event["source_ref"], event["kind"], event["local_ref"], event["decision"])
        for event in events
    ] == [
        # The listing orders by kind before source_ref.
        ("node-cc33", "removal", None, "kept_flagged"),
        ("node-aa11", "substitution", "node-dd44", None),
    ]


def test_merging_no_identity_events_leaves_the_row_alone(
    store: OpenPhysicsStore,
) -> None:
    origin_id = _attach(store)
    pending = store.upsert_sharing_pending_source(
        origin_id, source_checkpoint=CHECKPOINT_A, kind="full", scope=(), revisit=False
    )
    psid = pending["pending_source_id"]
    store.merge_sharing_source_units(
        psid,
        [{"family": "goal", "unit_id": "target-1", "disposition": "retained"}],
    )
    store.replace_sharing_identity_events(
        psid,
        [{"unit_family": "goal", "unit_id": "target-1"}],
        [
            {
                "unit_family": "goal",
                "unit_id": "target-1",
                "kind": "removal",
                "member_family": "node",
                "source_ref": "node-cc33",
                "decision": "deleted",
            }
        ],
    )
    store.merge_sharing_identity_events(psid, [])
    assert len(store.list_sharing_identity_events(psid)) == 1


def test_a_boundary_row_outside_the_contribution_families_is_a_validation_error(
    store: OpenPhysicsStore,
) -> None:
    """Per sharing.md §Errors an unknown family is a `ValidationError`, on the
    owner's own surface as well as through the library."""
    origin_id = _attach(store)
    pending = store.upsert_sharing_pending_source(
        origin_id, source_checkpoint=CHECKPOINT_A, kind="full", scope=(), revisit=False
    )
    with pytest.raises(ValidationError):
        store.merge_sharing_source_units(
            pending["pending_source_id"],
            [{"family": "node", "unit_id": "node-aa11", "disposition": "retained"}],
        )

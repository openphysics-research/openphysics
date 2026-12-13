"""The `workspace_bookkeeping` family and the restore that reads it.

Per data-model.md §`workspace_bookkeeping`: one unit per attached origin other
than the one being published to, carrying the portable half of that origin's
draft. Per sharing.md §"Installing Pull and Move Base", an incoming unit is
never applied — `APPLY` is None — and the one operation that reads the family
restores a workspace rather than integrating into one.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import types
from pathlib import Path

import pytest

from openphysics.errors import NotFoundError, OriginUnavailableError, ValidationError
from openphysics.sharing import bookkeeping
from openphysics.sharing.families import workspace_bookkeeping as family_module
from openphysics.sharing.types import (
    CaptureContext,
    IdentityEvent,
    OriginIdentity,
    UnitDisposition,
    UnitRef,
)
from openphysics.store import OpenPhysicsStore, ensure_project


FAMILY = family_module.FAMILY

GROUP = "origin-1111111122222222"
MINE = "origin-3333333344444444"
BASE_P = "p" * 64
SOURCE_Q = "q" * 64
SOURCE_R = "r" * 64


def _identity(origin_id: str, audience: str, *, label: str) -> OriginIdentity:
    return OriginIdentity(
        origin_id=origin_id,
        label=label,
        audience=audience,  # type: ignore[arg-type]
        format_version=1,
        created_at="2026-01-01T00:00:00Z",
    )


@pytest.fixture()
def store(project_root: Path, tmp_path: Path) -> OpenPhysicsStore:
    store = ensure_project(project_root)
    bookkeeping.attach_origin(
        store, _identity(GROUP, "collaborators", label="Group calculations"),
        tmp_path / "group",
    )
    bookkeeping.attach_origin(
        store, _identity(MINE, "personal", label="Mine"), tmp_path / "mine"
    )
    bookkeeping.select_scope(store, MINE, ["user_notes", "bookkeeping"])
    store.set_sharing_draft_base(GROUP, BASE_P, base_scope=["presentation"])
    bookkeeping.record_consideration(
        store,
        GROUP,
        source_checkpoint=SOURCE_Q,
        kind="units",
        scope=(),
        revisit=True,
        units=[
            UnitDisposition(
                unit=UnitRef(family="goal", unit_id="target-12cd"),
                disposition="retained",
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
                        decision="deleted",
                    ),
                ),
            ),
            UnitDisposition(
                unit=UnitRef(family="literature_entry", unit_id="doi:10.1000/xyz"),
                disposition="rejected",
            ),
        ],
    )
    return store


def _context(store: OpenPhysicsStore, origin_id: str | None) -> CaptureContext:
    return CaptureContext(
        store=store, paths=store.paths, scope=("bookkeeping",), origin_id=origin_id
    )


def test_the_family_declares_its_shape_and_applies_nowhere() -> None:
    assert FAMILY.name == "workspace_bookkeeping"
    assert FAMILY.category == "optional"
    assert FAMILY.shape == "unit"
    assert family_module.APPLY is None
    assert set(FAMILY.references) == {
        "origin_id",
        "label",
        "base_checkpoint",
        "pending_sources[].source_checkpoint",
        "pending_sources[].units[].unit_id",
        "pending_sources[].units[].events[].source_ref",
        "pending_sources[].units[].events[].local_ref",
    }


def test_units_are_every_origin_but_the_one_published_to(
    store: OpenPhysicsStore,
) -> None:
    assert FAMILY.unit_ids(_context(store, MINE)) == (GROUP,)
    assert FAMILY.unit_ids(_context(store, GROUP)) == (MINE,)


def test_units_are_read_on_the_captures_snapshot(
    store: OpenPhysicsStore, tmp_path: Path
) -> None:
    """A capture reads every family on one snapshot, so an origin attached and a
    base adopted after it was taken are not in the units it reads."""
    before = FAMILY.serialize(_context(store, MINE), GROUP)
    with store.read_transaction() as conn:
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        bookkeeping.attach_origin(
            store,
            _identity("origin-5555555566666666", "personal", label="Later"),
            tmp_path / "later",
        )
        store.set_sharing_draft_base(GROUP, "r" * 64, base_scope=[])
        pinned = CaptureContext(
            store=store,
            paths=store.paths,
            scope=("bookkeeping",),
            origin_id=MINE,
            connection=conn,
        )

        assert FAMILY.unit_ids(pinned) == (GROUP,)
        assert FAMILY.serialize(pinned, GROUP) == before

    assert FAMILY.unit_ids(_context(store, MINE)) == (
        GROUP,
        "origin-5555555566666666",
    )
    assert FAMILY.serialize(_context(store, MINE), GROUP) != before


def test_a_context_with_no_origin_cannot_enumerate_units(
    store: OpenPhysicsStore,
) -> None:
    """A capture that does not know which origin it publishes to would carry
    that origin's own draft into its own checkpoint, so it is refused rather
    than read as "exclude nothing"."""
    with pytest.raises(ValidationError):
        FAMILY.unit_ids(_context(store, None))


def test_a_unit_carries_the_portable_half_of_the_draft(
    store: OpenPhysicsStore,
) -> None:
    payload = FAMILY.serialize(_context(store, MINE), GROUP)
    assert payload["origin_id"] == GROUP
    assert payload["label"] == "Group calculations"
    assert payload["audience"] == "collaborators"
    assert payload["format_version"] == 1
    assert payload["base_checkpoint"] == BASE_P
    assert payload["base_scope"] == ["presentation"]
    assert payload["scope"] == []
    source = payload["pending_sources"][0]
    assert source["source_checkpoint"] == SOURCE_Q
    assert source["kind"] == "units"
    assert source["revisit"] is True
    assert source["considered_at"]
    assert source["consideration_seq"] == 1
    assert [unit["unit_id"] for unit in source["units"]] == [
        "target-12cd",
        "doi:10.1000/xyz",
    ]
    assert [
        (event["kind"], event["source_ref"], event["local_ref"], event["decision"])
        for event in source["units"][0]["events"]
    ] == [
        ("removal", "node-cc33", None, "deleted"),
        ("substitution", "node-aa11", "node-bb22", None),
    ]
    assert source["units"][1]["events"] == []
    # No machine-local binding travels.
    assert "folder_path" not in payload


def test_the_payload_is_stable_across_serializations(
    store: OpenPhysicsStore,
) -> None:
    def canonical() -> bytes:
        return json.dumps(
            FAMILY.serialize(_context(store, MINE), GROUP),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")

    assert canonical() == canonical()


def test_serializing_an_unattached_origin_is_refused(
    store: OpenPhysicsStore,
) -> None:
    with pytest.raises(ValidationError):
        FAMILY.serialize(_context(store, MINE), "origin-missing")


def test_deserialize_validates_the_incoming_unit() -> None:
    with pytest.raises(ValidationError):
        FAMILY.deserialize({"audience": "personal", "format_version": 1})
    with pytest.raises(ValidationError):
        FAMILY.deserialize(
            {"origin_id": GROUP, "audience": "everyone", "format_version": 1}
        )
    with pytest.raises(ValidationError):
        FAMILY.deserialize(
            {
                "origin_id": GROUP,
                "audience": "personal",
                "format_version": 1,
                "pending_sources": [
                    {"source_checkpoint": SOURCE_Q, "kind": "partial"}
                ],
            }
        )
    with pytest.raises(ValidationError):
        FAMILY.deserialize(
            {
                "origin_id": GROUP,
                "audience": "personal",
                "format_version": 1,
                "pending_sources": [
                    {
                        "source_checkpoint": SOURCE_Q,
                        "kind": "full",
                        "units": [
                            {
                                "family": "goal",
                                "unit_id": "target-1",
                                "disposition": "ignored",
                            }
                        ],
                    }
                ],
            }
        )


_VALID_UNIT = {
    "origin_id": GROUP,
    "audience": "personal",
    "format_version": 1,
    "pending_sources": [
        {
            "source_checkpoint": SOURCE_Q,
            "kind": "full",
            "consideration_seq": 1,
            "units": [
                {
                    "family": "goal",
                    "unit_id": "target-1",
                    "disposition": "retained",
                    "events": [
                        {
                            "kind": "substitution",
                            "member_family": "node",
                            "source_ref": "node-a",
                            "local_ref": "node-a2",
                        }
                    ],
                }
            ],
        }
    ],
}


def _malformed(change) -> dict:
    unit = json.loads(json.dumps(_VALID_UNIT))
    change(unit)
    return unit


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param([_VALID_UNIT], id="not-an-object"),
        pytest.param(_malformed(lambda u: u.update(format_version="one")), id="format-version-text"),
        pytest.param(_malformed(lambda u: u.update(scope="bookkeeping")), id="scope-not-an-array"),
        pytest.param(_malformed(lambda u: u.update(pending_sources={})), id="pending-not-an-array"),
        pytest.param(_malformed(lambda u: u["pending_sources"].append("q")), id="pending-not-an-object"),
        pytest.param(_malformed(lambda u: u["pending_sources"][0].pop("source_checkpoint")), id="no-source-checkpoint"),
        pytest.param(_malformed(lambda u: u["pending_sources"][0].pop("consideration_seq")), id="no-consideration-seq"),
        pytest.param(_malformed(lambda u: u["pending_sources"][0].update(consideration_seq="2")), id="consideration-seq-text"),
        pytest.param(_malformed(lambda u: u["pending_sources"][0]["units"][0].pop("family")), id="no-unit-family"),
        pytest.param(_malformed(lambda u: u["pending_sources"][0]["units"][0].pop("unit_id")), id="no-unit-id"),
        pytest.param(_malformed(lambda u: u["pending_sources"][0]["units"][0]["events"][0].pop("member_family")), id="no-member-family"),
        pytest.param(_malformed(lambda u: u["pending_sources"][0]["units"][0]["events"][0].pop("source_ref")), id="no-source-ref"),
        pytest.param(_malformed(lambda u: u["pending_sources"][0]["units"][0]["events"][0].update(local_ref=7)), id="local-ref-not-text"),
    ],
)
def test_deserialize_refuses_a_malformed_unit_as_invalid(payload) -> None:
    """A unit a checkpoint carries is refused with `ValidationError`, which a
    reader of the published object takes as the checkpoint being invalid
    (sharing.md § `materialize.py`), never with a bare lookup or type error."""
    FAMILY.deserialize(_VALID_UNIT)
    with pytest.raises(ValidationError):
        FAMILY.deserialize(payload)


def test_restore_keeps_the_order_of_the_considerations(
    store: OpenPhysicsStore, tmp_path: Path
) -> None:
    """Ruling R46: the consideration sequence travels with the draft, so the
    restored workspace orders its considerations as the original did, and its
    next consideration comes after them."""
    bookkeeping.record_consideration(
        store, GROUP, source_checkpoint=SOURCE_R, kind="full", scope=(),
        revisit=False, units=(),
    )
    bookkeeping.record_consideration(
        store, GROUP, source_checkpoint=SOURCE_Q, kind="full", scope=(),
        revisit=False, units=(),
    )
    original = {
        pending.source_checkpoint: pending.consideration_seq
        for pending in bookkeeping.read_draft(store, GROUP).pending_sources
    }
    assert original == {SOURCE_Q: 3, SOURCE_R: 2}
    unit = FAMILY.deserialize(FAMILY.serialize(_context(store, MINE), GROUP))

    fresh_root = tmp_path / "ordered"
    fresh_root.mkdir()
    (fresh_root / ".git").mkdir()
    fresh = ensure_project(fresh_root)
    (restored,) = bookkeeping.restore_drafts(fresh, [unit])

    assert {
        pending.source_checkpoint: pending.consideration_seq
        for pending in restored.pending_sources
    } == {SOURCE_R: 1, SOURCE_Q: 2}
    later = bookkeeping.record_consideration(
        fresh, GROUP, source_checkpoint=BASE_P, kind="units", scope=(),
        revisit=False, units=(),
    )
    assert later.consideration_seq == 3


def test_a_restore_numbers_its_considerations_after_the_drafts_own(
    store: OpenPhysicsStore, tmp_path: Path
) -> None:
    """A draft that already considered a source for the origin keeps that row
    first: the restored considerations follow it in the snapshot's order, and a
    replay numbers them the same way (fleet review r1 of F3, N1)."""
    bookkeeping.record_consideration(
        store, GROUP, source_checkpoint=SOURCE_R, kind="full", scope=(),
        revisit=False, units=(),
    )
    unit = FAMILY.deserialize(FAMILY.serialize(_context(store, MINE), GROUP))
    assert [
        (source["source_checkpoint"], source["consideration_seq"])
        for source in unit["pending_sources"]
    ] == [(SOURCE_Q, 1), (SOURCE_R, 2)]

    fresh_root = tmp_path / "considered"
    fresh_root.mkdir()
    (fresh_root / ".git").mkdir()
    fresh = ensure_project(fresh_root)
    bookkeeping.attach_origin(
        fresh, _identity(GROUP, "collaborators", label="Group calculations"),
        tmp_path / "group",
    )
    bookkeeping.record_consideration(
        fresh, GROUP, source_checkpoint=BASE_P, kind="units", scope=(),
        revisit=False, units=(),
    )

    first = bookkeeping.restore_drafts(fresh, [unit])
    second = bookkeeping.restore_drafts(fresh, [unit])

    assert first == second
    assert {
        pending.source_checkpoint: pending.consideration_seq
        for pending in second[0].pending_sources
    } == {BASE_P: 1, SOURCE_Q: 2, SOURCE_R: 3}


def test_restore_recreates_the_other_origin_by_identity(
    store: OpenPhysicsStore, tmp_path: Path
) -> None:
    """A fresh workspace continues an unfinished collaborator integration: the
    draft comes back, and its folder binding is left for the user."""
    unit = FAMILY.deserialize(FAMILY.serialize(_context(store, MINE), GROUP))

    fresh_root = tmp_path / "fresh"
    fresh_root.mkdir()
    (fresh_root / ".git").mkdir()
    fresh = ensure_project(fresh_root)

    restored = bookkeeping.restore_drafts(fresh, [unit])

    assert [draft.origin_id for draft in restored] == [GROUP]
    origin = fresh.get_sharing_origin(GROUP)
    assert origin["label"] == "Group calculations"
    assert origin["audience"] == "collaborators"
    assert origin["folder_path"] is None
    draft = restored[0]
    original = bookkeeping.read_draft(store, GROUP)
    assert draft.base_checkpoint == original.base_checkpoint
    assert draft.base_scope == original.base_scope
    assert draft.scope == original.scope
    assert len(draft.pending_sources) == 1
    source = draft.pending_sources[0]
    before = original.pending_sources[0]
    assert source.source_checkpoint == before.source_checkpoint
    assert source.kind == before.kind
    assert source.scope == before.scope
    assert source.revisit == before.revisit
    assert source.considered_at == before.considered_at
    assert source.consideration_seq == before.consideration_seq
    assert source.units == before.units


def test_restore_over_the_same_units_converges(
    store: OpenPhysicsStore, tmp_path: Path
) -> None:
    unit = FAMILY.deserialize(FAMILY.serialize(_context(store, MINE), GROUP))
    fresh_root = tmp_path / "replayed"
    fresh_root.mkdir()
    (fresh_root / ".git").mkdir()
    fresh = ensure_project(fresh_root)
    first = bookkeeping.restore_drafts(fresh, [unit])
    second = bookkeeping.restore_drafts(fresh, [unit])
    assert first == second
    assert len(fresh.list_sharing_pending_sources(GROUP)) == 1


def test_a_restored_unit_with_no_base_has_none(
    store: OpenPhysicsStore, tmp_path: Path
) -> None:
    unit = FAMILY.deserialize(FAMILY.serialize(_context(store, GROUP), MINE))
    fresh_root = tmp_path / "baseless"
    fresh_root.mkdir()
    (fresh_root / ".git").mkdir()
    fresh = ensure_project(fresh_root)
    draft = bookkeeping.restore_drafts(fresh, [unit])[0]
    assert draft.base_checkpoint is None
    assert fresh.get_sharing_draft(MINE)["base_adopted_at"] is None
    assert draft.scope == ("bookkeeping", "user_notes")


def test_open_origin_resolves_the_bound_folder(
    store: OpenPhysicsStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`open_origin` hands back an `OriginStore` over the row's folder. The
    origin store itself is U4's; this drives the resolution through a stub."""
    opened: list[tuple[Path, Path | None]] = []

    class _StubOriginStore:
        def __init__(self, root: Path, *, verified: Path | None = None) -> None:
            self.root = root
            opened.append((root, verified))

    stub = types.ModuleType("openphysics.sharing.origin")
    stub.OriginStore = _StubOriginStore  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "openphysics.sharing.origin", stub)

    handle = bookkeeping.open_origin(store, GROUP)

    assert isinstance(handle, _StubOriginStore)
    record = (
        store.paths.openphysics_dir / "sharing" / "cache" / GROUP
        / bookkeeping.VERIFIED_RECORD_NAME
    )
    assert opened == [(tmp_path / "group", record)]


def test_two_workspaces_in_one_process_keep_a_handle_each(
    store: OpenPhysicsStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sharing.md §`bookkeeping.py`: the handle is the workspace's, its
    verified-object record under that workspace's cache, even where two
    workspaces in one process bind the same origin folder. A detach drops only
    the detaching workspace's handle."""
    monkeypatch.setattr(bookkeeping, "_HANDLES", {})
    other_root = tmp_path / "other"
    other_root.mkdir()
    (other_root / ".git").mkdir()
    other = ensure_project(other_root)
    bookkeeping.attach_origin(
        other,
        _identity(GROUP, "collaborators", label="Group calculations"),
        tmp_path / "group",
    )

    mine = bookkeeping.open_origin(store, GROUP)
    theirs = bookkeeping.open_origin(other, GROUP)

    assert mine is not theirs
    assert mine is bookkeeping.open_origin(store, GROUP)
    for workspace, handle in ((store, mine), (other, theirs)):
        assert handle._record.path == (
            workspace.paths.openphysics_dir / "sharing" / "cache" / GROUP
            / bookkeeping.VERIFIED_RECORD_NAME
        )

    bookkeeping.detach_origin(other, GROUP)
    assert bookkeeping.open_origin(store, GROUP) is mine


def test_open_origin_refuses_an_unbound_or_unknown_origin(
    store: OpenPhysicsStore,
) -> None:
    store.bind_sharing_origin_folder(GROUP, None)
    with pytest.raises(OriginUnavailableError):
        bookkeeping.open_origin(store, GROUP)
    with pytest.raises(NotFoundError):
        bookkeeping.open_origin(store, "origin-missing")


def test_reading_a_draft_for_an_unattached_origin_is_not_found(
    store: OpenPhysicsStore,
) -> None:
    with pytest.raises(NotFoundError):
        bookkeeping.read_draft(store, "origin-missing")


def test_a_restored_disposition_keeps_the_stamp_it_was_decided_at(
    store: OpenPhysicsStore, tmp_path: Path
) -> None:
    """`decided_at` is in the published field list, so a restore must not stamp
    its own clock over it — the history view orders a source's decisions
    against its consideration."""
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute(
            "UPDATE sharing_pending_sources SET considered_at = ?",
            ("2026-02-02T02:02:02Z",),
        )
        conn.execute(
            "UPDATE sharing_source_units SET decided_at = ?",
            ("2026-02-03T03:03:03Z",),
        )

    unit = FAMILY.deserialize(FAMILY.serialize(_context(store, MINE), GROUP))
    assert [entry["decided_at"] for entry in unit["pending_sources"][0]["units"]] == [
        "2026-02-03T03:03:03Z",
        "2026-02-03T03:03:03Z",
    ]

    fresh_root = tmp_path / "stamped"
    fresh_root.mkdir()
    (fresh_root / ".git").mkdir()
    fresh = ensure_project(fresh_root)
    bookkeeping.restore_drafts(fresh, [unit])

    pending = fresh.list_sharing_pending_sources(GROUP)[0]
    assert pending["considered_at"] == "2026-02-02T02:02:02Z"
    rows = fresh.list_sharing_source_units(pending["pending_source_id"])
    assert {row["decided_at"] for row in rows} == {"2026-02-03T03:03:03Z"}
    events = fresh.list_sharing_identity_events(pending["pending_source_id"])
    assert {event["decided_at"] for event in events} == {"2026-02-03T03:03:03Z"}


def test_a_row_whose_research_state_is_published_restores_as_such(
    store: OpenPhysicsStore, tmp_path: Path
) -> None:
    """A row a narrower Push left standing for its remaining keys travels with
    that fact, so the restored draft does not publish the source again as a
    parent."""
    [pending] = bookkeeping.read_draft(store, GROUP).pending_sources
    store.set_sharing_pending_source_scope(
        pending.pending_source_id, ["presentation"], research_published=True
    )
    payload = FAMILY.serialize(_context(store, MINE), GROUP)
    assert payload["pending_sources"][0]["research_published"] is True

    fresh_root = tmp_path / "fresh"
    fresh_root.mkdir()
    (fresh_root / ".git").mkdir()
    fresh = ensure_project(fresh_root)
    [draft] = bookkeeping.restore_drafts(fresh, [FAMILY.deserialize(payload)])

    [restored] = draft.pending_sources
    assert restored.research_published is True
    assert restored.scope == ("presentation",)

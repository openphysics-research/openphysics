"""Arrival notifications, per sharing.md §Discovery and daemon-api-contract.md
`GET /attention` / `POST /attention/ack`.

One tier-4 item per origin and collaborator name lists the checkpoints of that
origin the watcher last found `complete` that the workspace has not considered
or published there. Its id carries the origin and the checkpoints it lists, so
dismissing it records exactly those: any other checkpoint, whatever its
publisher timestamp, raises a new item.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.sharing import bookkeeping
from openphysics.sharing.types import ProvenanceEntry

from sharing_fixtures import (
    Workspace,
    create_origin,
    object_payload,
    handle,
    push,
    set_attempt,
    workspace,
    write_checkpoint,
)


@pytest.fixture()
def ws(tmp_path: Path) -> Workspace:
    return workspace(tmp_path / "project")


def _arrivals(ws: Workspace) -> list[dict]:
    return [
        item
        for item in ws.backend.get_attention()["items"]
        if item["type"] == "sharing_arrival"
    ]


def _listed(item: dict) -> list[str]:
    return [entry["checkpoint_id"] for entry in item["meta"]["checkpoints"]]


def _by_origin_and_name(ws: Workspace) -> dict[tuple[str, str], dict]:
    return {
        (item["meta"]["origin_id"], item["meta"]["collaborator_name"]): item
        for item in _arrivals(ws)
    }


def test_arrivals_are_one_item_per_origin_and_collaborator_name(
    ws: Workspace, tmp_path: Path
) -> None:
    group = tmp_path / "group"
    mine = tmp_path / "mine"
    group_id = create_origin(ws, group)
    mine_id = create_origin(ws, mine, label="Mine")
    ada_g1 = write_checkpoint(handle(group), name="Ada", created_at="2026-09-27T09:00:00Z", token="a1")
    ada_g2 = write_checkpoint(handle(group), name="Ada", created_at="2026-09-27T09:03:00Z", token="a3")
    ada_m = write_checkpoint(handle(mine), name="Ada", created_at="2026-09-27T09:05:00Z", token="a2")
    bob_g = write_checkpoint(handle(group), name="Bob", created_at="2026-09-27T09:01:00Z", token="b1")
    cleo = write_checkpoint(
        handle(group), name="Cleo", created_at="2026-09-27T09:02:00Z", token="c1",
        write_objects=False,
    )

    assert _arrivals(ws) == [], "nothing is listed before the watcher's first pass"
    ws.backend.sharing_discovery_pass()
    items = _by_origin_and_name(ws)

    assert set(items) == {(group_id, "Ada"), (mine_id, "Ada"), (group_id, "Bob")}, (
        "one item per origin and name; an arriving checkpoint is not yet an arrival"
    )
    ada = items[(group_id, "Ada")]
    assert _listed(ada) == [ada_g1, ada_g2], "oldest first"
    assert ada["id"] == f"sharing_arrival:{group_id}:{','.join(sorted([ada_g1, ada_g2]))}"
    assert ada["tier"] == 4
    assert ada["ackable"] is True
    assert ada["created_at"] == "2026-09-27T09:03:00Z"
    assert ada["deep_link"] == {"kind": "sharing", "origin_id": group_id}
    assert ada["meta"]["checkpoints"] == [
        {"checkpoint_id": ada_g1, "created_at": "2026-09-27T09:00:00Z"},
        {"checkpoint_id": ada_g2, "created_at": "2026-09-27T09:03:00Z"},
    ]
    assert "Group" in ada["title"]
    assert _listed(items[(mine_id, "Ada")]) == [ada_m]
    assert items[(mine_id, "Ada")]["deep_link"] == {"kind": "sharing", "origin_id": mine_id}
    assert _listed(items[(group_id, "Bob")]) == [bob_g]

    handle(group).write_object(object_payload("c1"))
    ws.backend.sharing_discovery_pass()
    assert _listed(_by_origin_and_name(ws)[(group_id, "Cleo")]) == [cleo]


def test_attaching_an_origin_with_history_raises_its_items(
    ws: Workspace, tmp_path: Path
) -> None:
    from openphysics.sharing.origin import OriginStore

    folder = tmp_path / "group"
    OriginStore.create(folder, label="Group", audience="collaborators")
    old = write_checkpoint(handle(folder), name="Bob", created_at="2026-09-27T08:00:00Z", token="b0")
    assert ws.client.post("/sharing/origins/attach", json={"folder": str(folder)}).json()["ok"]
    ws.backend.sharing_discovery_pass()
    assert [_listed(item) for item in _arrivals(ws)] == [[old]]


def test_a_considered_checkpoint_is_not_an_arrival(ws: Workspace, tmp_path: Path) -> None:
    group = tmp_path / "group"
    origin_id = create_origin(ws, group)
    own = push(ws, origin_id, collaborator_name="Me")
    older = write_checkpoint(handle(group), name="Bob", created_at="2026-09-27T08:00:00Z", token="b0")
    pulled = write_checkpoint(
        handle(group),
        name="Bob",
        created_at="2026-09-27T09:00:00Z",
        token="b1",
        provenance=(ProvenanceEntry(source=older, kind="full"),),
    )
    fresh = write_checkpoint(handle(group), name="Bob", created_at="2026-09-27T10:00:00Z", token="b2")
    bookkeeping.record_consideration(
        ws.store, origin_id, source_checkpoint=pulled, kind="full", scope=(),
        revisit=False, units=[],
    )

    ws.backend.sharing_discovery_pass()
    [item] = _arrivals(ws)
    assert item["meta"]["collaborator_name"] == "Bob"
    assert _listed(item) == [fresh], (
        "the pending source and its lineage are considered; the Push is the base"
    )
    assert own not in _listed(item)


@pytest.mark.parametrize("state", ["published", "recorded"])
def test_a_checkpoint_this_workspace_published_is_not_an_arrival(
    ws: Workspace, tmp_path: Path, state: str
) -> None:
    """A Push stopped after publishing (attempt `published`, base unmoved), or one
    recorded before a later Move Base left it outside the history the draft
    covers, is still this workspace's own publication."""
    group = tmp_path / "group"
    origin_id = create_origin(ws, group)
    mine = write_checkpoint(handle(group), name="Me", created_at="2026-09-27T09:00:00Z", token="m1")
    other = write_checkpoint(handle(group), name="Me", created_at="2026-09-27T09:01:00Z", token="m2")
    set_attempt(ws, origin_id, state, checkpoint_id=mine)
    assert ws.backend.sharing_draft(origin_id)["base"] is None

    ws.backend.sharing_discovery_pass()
    [item] = _arrivals(ws)
    assert _listed(item) == [other]


def test_a_draft_write_retires_the_checkpoints_it_considers(
    ws: Workspace, tmp_path: Path
) -> None:
    group = tmp_path / "group"
    origin_id = create_origin(ws, group)
    bob = write_checkpoint(handle(group), name="Bob", created_at="2026-09-27T09:00:00Z", token="b1")
    ws.backend.sharing_discovery_pass()
    assert [_listed(item) for item in _arrivals(ws)] == [[bob]]

    bookkeeping.record_consideration(
        ws.store, origin_id, source_checkpoint=bob, kind="full", scope=(),
        revisit=False, units=[],
    )
    assert _arrivals(ws) == []


def test_dismissing_an_item_suppresses_exactly_the_checkpoints_it_listed(
    ws: Workspace, tmp_path: Path
) -> None:
    group = tmp_path / "group"
    create_origin(ws, group)
    b1 = write_checkpoint(handle(group), name="Bob", created_at="2026-09-27T09:00:00Z", token="b1")
    b2 = write_checkpoint(handle(group), name="Bob", created_at="2026-09-27T09:01:00Z", token="b2")
    a1 = write_checkpoint(handle(group), name="Ada", created_at="2026-09-27T09:02:00Z", token="a1")
    ws.backend.sharing_discovery_pass()
    bob = next(item for item in _arrivals(ws) if item["meta"]["collaborator_name"] == "Bob")
    assert _listed(bob) == [b1, b2]

    remaining = ws.backend.ack_attention_item(bob["id"])["items"]
    arrivals = [item for item in remaining if item["type"] == "sharing_arrival"]
    assert [item["meta"]["collaborator_name"] for item in arrivals] == ["Ada"]
    assert _listed(arrivals[0]) == [a1]

    b3 = write_checkpoint(handle(group), name="Bob", created_at="2026-09-27T09:03:00Z", token="b3")
    ws.backend.sharing_discovery_pass()
    bob = next(item for item in _arrivals(ws) if item["meta"]["collaborator_name"] == "Bob")
    assert _listed(bob) == [b3], "the dismissed checkpoints are not listed again"


def test_a_checkpoint_not_listed_raises_a_new_item_whatever_its_timestamp(
    ws: Workspace, tmp_path: Path
) -> None:
    """R25: Bob's 09:10 checkpoint is dismissed while his 09:00 one is still
    arriving; when the older one completes it raises an item of its own."""
    group = tmp_path / "group"
    create_origin(ws, group)
    write_checkpoint(handle(group), name="Bob", created_at="2026-09-27T09:10:00Z", token="b2")
    late = write_checkpoint(
        handle(group), name="Bob", created_at="2026-09-27T09:00:00Z", token="b1",
        write_objects=False,
    )
    ws.backend.sharing_discovery_pass()
    [item] = _arrivals(ws)
    assert late not in _listed(item)
    ws.backend.ack_attention_item(item["id"])
    assert _arrivals(ws) == []

    handle(group).write_object(object_payload("b1"))
    ws.backend.sharing_discovery_pass()
    [raised] = _arrivals(ws)
    assert _listed(raised) == [late]


def test_an_ack_id_of_the_wrong_shape_dismisses_nothing(
    ws: Workspace, tmp_path: Path
) -> None:
    group = tmp_path / "group"
    origin_id = create_origin(ws, group)
    bob = write_checkpoint(handle(group), name="Bob", created_at="2026-09-27T09:00:00Z", token="b1")
    for bogus in (
        f"sharing_arrival:{bob}",
        f"sharing_arrival:{origin_id}:",
        f"sharing_arrival:{origin_id}:{bob[:12]}",
        f"sharing_arrival:not-an-origin:{bob}",
    ):
        ws.store.ack_attention_item(bogus)
    ws.backend.sharing_discovery_pass()
    assert [_listed(item) for item in _arrivals(ws)] == [[bob]]


def test_a_detached_origin_leaves_the_inbox_at_once(ws: Workspace, tmp_path: Path) -> None:
    group = tmp_path / "group"
    origin_id = create_origin(ws, group)
    write_checkpoint(handle(group), name="Bob", created_at="2026-09-27T09:00:00Z", token="b1")
    ws.backend.sharing_discovery_pass()
    assert len(_arrivals(ws)) == 1
    ws.client.post(f"/sharing/origins/{origin_id}/detach")
    assert _arrivals(ws) == [], "no further pass is needed"


def test_an_origin_detached_by_any_caller_leaves_the_inbox_at_once(
    ws: Workspace, tmp_path: Path
) -> None:
    """The inbox reads the attached origins, so a detach made through the
    library, which leaves the surface's watch as the last pass recorded it,
    takes the origin's arrivals with it too."""
    group = tmp_path / "group"
    origin_id = create_origin(ws, group)
    write_checkpoint(handle(group), name="Bob", created_at="2026-09-27T09:00:00Z", token="b1")
    ws.backend.sharing_discovery_pass()
    assert len(_arrivals(ws)) == 1

    bookkeeping.detach_origin(ws.store, origin_id)

    assert ws.backend.sharing._watch[origin_id].states
    assert _arrivals(ws) == []


def test_arrivals_move_the_attention_signature(ws: Workspace, tmp_path: Path) -> None:
    from openphysics.service import attention_revision

    group = tmp_path / "group"
    create_origin(ws, group)
    before = attention_revision(ws.backend)
    write_checkpoint(handle(group), name="Bob", created_at="2026-09-27T09:00:00Z", token="b1")
    ws.backend.sharing_discovery_pass()
    assert attention_revision(ws.backend) != before

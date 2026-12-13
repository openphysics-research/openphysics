"""Partial and invalid arrival, and the agent's read-only tools over every state.

Ada and Bob each hold their own copy of the origin folder, and the scenario is
the transport between them: it delivers Ada's files into Bob's copy in the order
a sync service may, a checkpoint before its objects, or an object with bytes
that do not hash to its name.

`sharing-history-dag-design.md` § 3 (Discovery and notifications) and § 10
item 5 (Receiving partial or invalid data); `sharing.md` § Arrival states,
§ Object hashes and paths (ruling R18), § Discovery (ruling R25) and § Agent
permissions; `daemon-api-contract.md` § Agent MCP sharing tools. Bob's daemon
reads its settle window from a file the test writes: 3600 s while the test
reads a wrong digest `arriving`, then 1 s, and it watches every 0.3 s.
"""

from __future__ import annotations

import hashlib
import time
from typing import Any

import pytest

from openphysics.errors import (
    CheckpointIncompleteError,
    CheckpointInvalidError,
    CheckpointUnsupportedError,
    OriginUnavailableError,
)

from share_e2e import Scenario, Tools, Workspace, transport, write_damaged, write_unsupported


def _arrivals(bob: Workspace) -> list[dict[str, Any]]:
    items = bob.daemon.get("/attention")["items"]
    return [item for item in items if item["type"] == "sharing_arrival"]


def _until(predicate, what: str, timeout: float = 20.0) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        assert time.monotonic() < deadline, what
        time.sleep(0.1)


def test_arrival_states_healing_and_the_read_only_tools(scenario: Scenario) -> None:
    settle_window = scenario.root / "bob-settle-window"
    settle_window.write_text("3600", encoding="utf-8")
    ada, bob = scenario.workspaces_for(
        "Ada",
        "Bob",
        faults={"Bob": {"settle_file": str(settle_window), "discovery_interval": 0.3}},
    )
    ada_copy, bob_copy = scenario.folder("group-ada"), scenario.folder("group-bob")
    origin = ada.create_origin(ada_copy, label="Group", audience="collaborators")
    transport(ada_copy, bob_copy)
    assert bob.attach(bob_copy) == origin
    tools = Tools(bob.root)
    g = ada.goal("G")
    n = ada.node("N", "n0", g)
    ada.write("write-up/notes.tex", "notes\n")
    record = ada.record_directory("r.1_R1", {"run.log": "step 1\n", "sub/deep.txt": "deep\n"})
    c1 = ada.push(origin)

    # The checkpoint arrives before its objects: it is listed as arriving, it
    # cannot be pulled or inspected, and no notification is raised for it.
    seen = bob.revisions().get("sharing_checkpoints", {}).get("revision", 0)
    transport(ada_copy, bob_copy, objects=False)
    listing = bob.checkpoints(origin)
    assert listing[c1]["arrival"] == "arriving" and listing[c1]["collaborator_name"] == "Ada"
    refused = bob.refused("pull-preview", origin, c1).answer
    assert refused["ok"] is False and "arriving" in refused["errors"][0]["message"]
    rows = {row["checkpoint_id"]: row for row in tools("share.list_checkpoints", origin_id=origin)["checkpoints"]}
    assert rows[c1]["arrival"] == "arriving"
    with pytest.raises(CheckpointIncompleteError):
        tools("share.inspect", origin_id=origin, checkpoint_id=c1, family="node", unit_id=n)
    _until(
        lambda: bob.revisions().get("sharing_checkpoints", {}).get("revision", 0) > seen,
        "the watcher never observed the arriving checkpoint",
    )
    assert _arrivals(bob) == []

    # The objects arrive: the checkpoint completes, and one notification names
    # Ada and lists it (R25).
    transport(ada_copy, bob_copy)
    (item,) = _until(lambda: _arrivals(bob), "no arrival notification")
    assert item["id"] == f"sharing_arrival:{origin}:{c1}"
    assert item["deep_link"] == {"kind": "sharing", "origin_id": origin}
    assert item["meta"]["collaborator_name"] == "Ada"
    assert [entry["checkpoint_id"] for entry in item["meta"]["checkpoints"]] == [c1]
    assert bob.checkpoints(origin)[c1]["arrival"] == "complete"
    bob.pull(origin, c1)
    _until(lambda: not _arrivals(bob), "a considered checkpoint is still listed")

    # C2 names the notes' object C1 named, the file unchanged. In Bob's copy that
    # object has other bytes by the time C2 arrives, and C2 brings no object of
    # its own: C1, already complete, stays so; C2 is arriving while the bytes
    # may still be moving, and invalid once the wrong bytes have held still
    # for the window, here shortened to 1 s.
    ada.node("N", "n1", g, update=True)
    c2 = ada.push(origin)
    shared = hashlib.sha256(b"notes\n").hexdigest()
    torn = bob_copy / "objects" / shared[:2] / shared
    torn.write_bytes(torn.read_bytes()[:-3])
    transport(ada_copy, bob_copy, objects=False)
    listing = bob.checkpoints(origin)
    assert (listing[c1]["arrival"], listing[c2]["arrival"]) == ("complete", "arriving")
    settle_window.write_text("1", encoding="utf-8")
    _until(
        lambda: bob.checkpoints(origin)[c2]["arrival"] == "invalid",
        "the torn object never settled",
    )
    refused = bob.refused("pull-preview", origin, c2).answer
    assert refused["ok"] is False and "invalid" in refused["errors"][0]["message"]

    # Bob's own Push captures the notes as C1 had them and writes that object
    # over the wrong bytes (R18): C2 now verifies.
    b1 = bob.push(origin)
    assert (bob_copy / "objects" / shared[:2] / shared).read_bytes() == b"notes\n"
    listing = bob.checkpoints(origin)
    assert listing[c2]["arrival"] == "complete" and listing[b1]["arrival"] == "complete"
    later = bob.pull_preview(origin, c2)
    assert later["plan"]["writes"][f"node:{n}"]["content"] == "n1"

    # Bob's copy also gains a checkpoint of a newer format, a damaged one, a
    # transport's conflict copy, and Ada's next checkpoint without its database,
    # which a folder still syncing delivers after its manifest.
    ada.node("N", "n2", g, update=True)
    c3 = ada.push(origin)
    transport(ada_copy, bob_copy, databases=False)
    newer = write_unsupported(bob_copy, c1)
    damaged = write_damaged(bob_copy)
    (bob_copy / "checkpoints" / c1 / "checkpoint (conflicted copy).json").write_bytes(b"{}")
    listing = bob.checkpoints(origin)
    assert {cid: row["arrival"] for cid, row in listing.items()} == {
        c1: "complete", c2: "complete", b1: "complete", c3: "arriving",
        newer: "unsupported", damaged: "invalid",
    }

    # The read-only tools answer over every state, name the snapshot they
    # read, and write nothing.
    draft, changes = bob.draft(origin), _change_rows(bob)
    rows = {row["checkpoint_id"]: row for row in tools("share.list_checkpoints", origin_id=origin)["checkpoints"]}
    assert {cid: row["arrival"] for cid, row in rows.items()} == {
        cid: row["arrival"] for cid, row in listing.items()
    }
    assert rows[newer]["collaborator_name"] == "Future" and rows[damaged]["collaborator_name"] is None
    for checkpoint, readable in ((c2, True), (c3, True), (newer, False), (damaged, False)):
        answer = tools("share.get_checkpoint", origin_id=origin, checkpoint_id=checkpoint)
        assert answer["checkpoint_id"] == checkpoint and answer["origin_id"] == origin
        assert (answer["manifest"] is not None) is readable
    unit = tools("share.inspect", origin_id=origin, checkpoint_id=c2, family="node", unit_id=n)
    assert (unit["checkpoint_id"], unit["content"]["content"]) == (c2, "n1")
    note = tools(
        "share.inspect", origin_id=origin, checkpoint_id=c1, family="research_file",
        unit_id='[{"kind":"project"},"write-up/notes.tex"]',
    )
    assert note["content"]["data"] == "notes\n" and note["content"]["encoding"] == "utf-8"
    with pytest.raises(CheckpointIncompleteError):
        tools("share.inspect", origin_id=origin, checkpoint_id=c3, family="node", unit_id=n)
    contents = tools("share.list_contents", origin_id=origin, checkpoint_id=c2)
    assert contents["checkpoint_id"] == c2 and contents["origin_id"] == origin
    assert [row["id"] for row in contents["units"] if row["family"] == "record_directory"] == [record]
    _metadata, list_contents = tools.registry["share.list_contents"]
    assert f"\n- {record}" in list_contents(
        tools.backend, origin_id=origin, checkpoint_id=c2, family="record_directory"
    )
    member = tools(
        "share.inspect", origin_id=origin, checkpoint_id=c2, family="record_directory",
        unit_id=record, member="sub/deep.txt",
    )
    assert (member["content"]["path"], member["content"]["data"]) == ("sub/deep.txt", "deep\n")
    for checkpoint, refusal in (
        (c3, CheckpointIncompleteError),
        (newer, CheckpointUnsupportedError),
        (damaged, CheckpointInvalidError),
    ):
        for tool_id, unit in (("share.list_contents", {}), ("share.inspect", {"family": "node", "unit_id": n})):
            with pytest.raises(refusal):
                tools(tool_id, origin_id=origin, checkpoint_id=checkpoint, **unit)
    diff = tools("share.diff", left="workspace", right=f"{origin}:{c2}")
    assert (diff["left"], diff["right"]) == ("workspace", f"{origin}:{c2}")
    assert [entry["id"] for entry in diff["families"]["node"]["changed"]] == [n]
    with pytest.raises(CheckpointIncompleteError):
        tools("share.diff", left=f"{origin}:{c1}", right=f"{origin}:{c3}")
    (listed,) = tools("share.list_origins")
    assert (listed["origin_id"], listed["available"]) == (origin, True)
    assert bob.draft(origin) == draft and _change_rows(bob) == changes

    # With Bob's copy gone, the origin stays attached and reads as unavailable.
    bob_copy.rename(bob_copy.with_name("group-bob-moved"))
    (listed,) = tools("share.list_origins")
    assert listed["available"] is False
    with pytest.raises(OriginUnavailableError):
        tools("share.list_checkpoints", origin_id=origin)


def _change_rows(workspace: Workspace) -> int:
    with workspace.store.read_transaction() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM change_log").fetchone()[0])

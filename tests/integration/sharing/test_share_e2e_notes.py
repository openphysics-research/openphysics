"""Checkpoint notes between two collaborators, through the CLI and the transport.

Ada publishes a checkpoint with a label and a message from `share push-preview`;
the note travels beside it in the folder; Bob edits the message with `share
note`, and Ada's watcher brings his edit into her history view; a transport's
conflict copy of the note changes nothing; the agent's read-only tools show the
note Ada's daemon shows.

`sharing.md` § Checkpoint notes, § Discovery and § Agent permissions (ruling R43
as amended); `daemon-api-contract.md` § Sharing. Both watchers pass every
0.3 s.
"""

from __future__ import annotations

import time
from typing import Any

from share_e2e import Scenario, Tools, transport


def _until(predicate, what: str, timeout: float = 20.0) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        assert time.monotonic() < deadline, what
        time.sleep(0.1)


def test_a_note_set_at_the_push_and_edited_by_a_collaborator(scenario: Scenario) -> None:
    fast = {"discovery_interval": 0.3}
    ada, bob = scenario.workspaces_for("Ada", "Bob", faults={"Ada": fast, "Bob": fast})
    ada_copy, bob_copy = scenario.folder("group-ada"), scenario.folder("group-bob")
    origin = ada.create_origin(ada_copy, label="Group", audience="collaborators")
    ada.node("N", "n0", ada.goal("G"))

    previewed = ada.share(
        "push-preview", origin, "--collaborator-name", "Ada",
        "--label", "Two-loop check", "--message", "Agrees to four digits.",
    )
    assert previewed["ok"] is True and "Two-loop" not in str(previewed["manifest"]), previewed
    pushed = ada.share("push", origin, previewed["attempt_id"])
    checkpoint = pushed["checkpoint_id"]
    row = ada.checkpoints(origin)[checkpoint]
    created_at = row["created_at"]
    assert row["note"] == {
        "label": "Two-loop check",
        "label_changed_at": created_at,
        "label_changed_by": "Ada",
        "message": "Agrees to four digits.",
        "message_changed_at": created_at,
        "message_changed_by": "Ada",
    }

    # The note travels beside the checkpoint; Bob reads it as Ada wrote it.
    transport(ada_copy, bob_copy)
    assert bob.attach(bob_copy) == origin
    assert bob.checkpoints(origin)[checkpoint]["note"] == row["note"]

    # Bob edits the message; his edit reaches Ada's history within a pass of
    # her watcher, with her label and its time and name as they were.
    time.sleep(1.1)  # the edit's time is later than the Push's, to the second
    edited = bob.share("note", origin, checkpoint, "--collaborator-name", "Bob", "--message", "Checked.")
    assert edited["ok"] is True, edited
    seen = ada.revisions().get("sharing_checkpoints", {}).get("revision", 0)
    transport(bob_copy, ada_copy)
    _until(
        lambda: ada.revisions().get("sharing_checkpoints", {}).get("revision", 0) > seen,
        "Ada's watcher never observed Bob's note",
    )
    note = ada.checkpoints(origin)[checkpoint]["note"]
    assert (note["message"], note["message_changed_by"]) == ("Checked.", "Bob")
    assert note["message_changed_at"] > created_at, "changed after the Push"
    assert (note["label"], note["label_changed_at"], note["label_changed_by"]) == (
        "Two-loop check",
        created_at,
        "Ada",
    )
    assert ada.checkpoints(origin)[checkpoint]["arrival"] == "complete"

    # The agent's tool shows what Ada's daemon shows; it has no way to write one.
    tools = Tools(ada.root)
    listed = {
        entry["checkpoint_id"]: entry
        for entry in tools("share.list_checkpoints", origin_id=origin)["checkpoints"]
    }
    assert listed[checkpoint]["note"] == note
    assert tools("share.get_checkpoint", origin_id=origin, checkpoint_id=checkpoint)["note"] == note
    assert not any("note" in tool_id for tool_id in tools.registry)

    # A transport's conflict copy of the note is not the note, and no pass
    # reads it as a change.
    settled = ada.revisions().get("sharing_checkpoints", {}).get("revision", 0)
    conflict = ada_copy / "notes" / f"{checkpoint} (Bob's conflicted copy).json"
    conflict.write_bytes((ada_copy / "notes" / f"{checkpoint}.json").read_bytes().replace(b"Checked.", b"Other."))
    time.sleep(1.0)
    assert ada.revisions().get("sharing_checkpoints", {}).get("revision", 0) == settled
    assert ada.checkpoints(origin)[checkpoint]["note"]["message"] == "Checked."

    # The last write wins: Ada clears the label, and Bob sees it cleared.
    cleared = ada.share("note", origin, checkpoint, "--collaborator-name", "Ada", "--label", "")
    assert (cleared["note"]["label"], cleared["note"]["label_changed_by"]) == ("", "Ada")
    transport(ada_copy, bob_copy)
    note = bob.checkpoints(origin)[checkpoint]["note"]
    assert (note["label"], note["message"]) == ("", "Checked.")

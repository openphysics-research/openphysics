"""Crash recovery across a daemon restart.

`sharing-history-dag-design.md` § 10 item 5: after a Pull's durable install
decision, recovery completes the chosen installation; a Push that published and
then stopped before its bookkeeping is recorded by recovery against the same
checkpoint. `sharing.md` § Recovery and § Publishing Push, and ruling R33: at
the daemon's start the install recovers first, then each origin's Push
attempts, before anything else answers.

Ada's daemon is given two faults: step 5 of its first Push raises, leaving the
attempt `published` while the daemon runs on; and the process dies the moment an
install has committed, with the marker in `finishing` and no staged file placed.
"""

from __future__ import annotations

import sqlite3

from share_e2e import Scenario
from share_e2e_daemon import CRASH_EXIT_CODE


def _raw(db_path, query: str) -> list[tuple]:
    """Read the database without the store, whose connections wait on the marker."""
    with sqlite3.connect(db_path) as conn:
        return conn.execute(query).fetchall()


def test_a_restart_finishes_the_install_and_records_the_push_before_it_answers(
    scenario: Scenario,
) -> None:
    ada, bob = scenario.workspaces_for(
        "Ada", "Bob", faults={"Ada": {"record_fails_on": [1], "crash_in_finishing": True}}
    )
    group, mine = scenario.folder("group"), scenario.folder("mine")
    og = bob.create_origin(group, label="Group", audience="collaborators")
    assert ada.attach(group) == og
    om = ada.create_origin(mine, label="Mine", audience="personal")
    g = bob.goal("G")
    bob.node("N", "Bob's result", g)
    bob.write("write-up/paper.tex", "Bob's paper\n")
    b = bob.push(og)

    ga = ada.goal("GA")
    ada.node("M", "Ada's result", ga)
    pushed = ada.push_preview(om)
    refused = ada.refused("push", om, pushed["attempt_id"]).answer
    assert refused["ok"] is False and refused["attempt"]["state"] == "published", refused
    assert list(ada.checkpoints(om)) == [pushed["checkpoint_id"]]

    preview = ada.pull_preview(og, b)
    dropped = ada.refused("pull", og, preview["preview_id"])
    assert dropped.answer is None and "Traceback" not in dropped.stderr
    assert len(dropped.stderr.strip().splitlines()) == 1
    assert ada.daemon.wait_exit() == CRASH_EXIT_CODE

    db = ada.store.paths.db_path
    assert _raw(db, "SELECT operation, phase FROM sharing_install_state") == [("pull", "finishing")]
    assert _raw(db, "SELECT state FROM sharing_publish_attempts") == [("published",)]
    assert not (ada.root / "write-up/paper.tex").exists()

    scenario.restart(ada)

    # The first answers the new daemon gives already carry both recoveries:
    # the Pull's files are placed and its consideration recorded, and the
    # published checkpoint is the personal origin's base.
    assert ada.draft(om)["base"]["checkpoint_id"] == pushed["checkpoint_id"]
    assert [row["source"] for row in ada.draft(og)["pending_sources"]] == [b]
    assert (ada.root / "write-up/paper.tex").read_text() == "Bob's paper\n"
    assert _raw(db, "SELECT COUNT(*) FROM sharing_install_state") == [(0,)]
    assert _raw(db, "SELECT state FROM sharing_publish_attempts") == [("recorded",)]
    assert {label: row["content"] for label, row in ada.nodes().items()} == {
        "M": "Ada's result", "N": "Bob's result"
    }
    assert list(ada.checkpoints(om)) == [pushed["checkpoint_id"]]
    assert ada.share("pull-preview", og, b) == {"ok": True, "noop": True}

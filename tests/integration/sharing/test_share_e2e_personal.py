"""A personal origin beside a collaborator origin, and the publication boundary.

`sharing-history-dag-design.md` § 10 item 4 (Multiple origins; Personal
restoration and activation) and item 5 (Publishing Push): a Push to one origin
consumes nothing of another's draft; portable bookkeeping travels to the
personal origin and a fresh workspace restored from it continues the
unfinished collaborator integration once its folder is reattached; a Push
publishes the captured state while later edits stay later work; a retry
finishes the same publication rather than creating a second checkpoint.

`sharing.md` § Scope keys and the audience ceiling, § Publishing Push (the
narrowed consumption), § Preview validity, § Bulk helpers and their order (the
restore), § Attachment (detach), and rulings R15 to R17, R24 and R34.
"""

from __future__ import annotations

import threading
import time
from typing import Any

from share_e2e import Scenario, checkpoint_rows

PERSONAL = [
    "bookkeeping", "main_agent", "preferences", "presentation", "restricted_literature", "user_notes",
]
TODO = '[{"kind":"project"},"user-notes/todo.md"]'


def test_a_personal_origin_restores_a_fresh_workspace_and_publishes_in_parts(
    scenario: Scenario,
) -> None:
    ada, bob, ada2 = scenario.workspaces_for("Ada", "Bob", "Ada2")
    group, mine = scenario.folder("group"), scenario.folder("mine")
    og = ada.create_origin(group, label="Group", audience="collaborators")
    om = ada.create_origin(mine, label="Mine", audience="personal")
    bob.attach(group)
    assert ada.draft(om)["scope"] == PERSONAL and ada.draft(og)["scope"] == []
    g = ada.goal("G")
    n = ada.node("N", "n0", g)
    ada.write("user-notes/todo.md", "todo, first\n")
    p = ada.push(og)
    collaborators = ada.share("checkpoint", og, p)["manifest"]
    assert collaborators["scope"] == [] and checkpoint_rows(
        group, p, "SELECT path FROM checkpoint_files WHERE family = 'user_note_file'"
    ) == []
    bob.pull(og, p)
    bob.node("N", "n, Bob's", g, update=True)
    b1 = bob.push(og)
    ada.pull(og, b1)
    group_draft = ada.draft(og)
    assert group_draft["base"]["checkpoint_id"] == p
    assert [row["source"] for row in group_draft["pending_sources"]] == [b1]

    # The personal Push carries the collaborator origin's draft as bookkeeping
    # and leaves that draft as it was.
    m1 = ada.push(om)
    manifest = ada.share("checkpoint", om, m1)["manifest"]
    assert manifest["scope"] == PERSONAL
    assert checkpoint_rows(mine, m1, "SELECT origin_id FROM sharing_drafts") == [(og,)]
    assert checkpoint_rows(
        mine, m1, "SELECT path FROM checkpoint_files WHERE family = 'user_note_file'"
    ) == [("user-notes/todo.md",)]
    assert ada.draft(og) == group_draft
    carried = ada.share("unit", om, m1, "--family", "workspace_bookkeeping", "--id", og)["content"]
    assert carried["base_checkpoint"] == p
    assert [row["source_checkpoint"] for row in carried["pending_sources"]] == [b1]
    diff = ada.share("diff", "workspace", f"{om}:{m1}")
    assert diff["families"]["workspace_bookkeeping"]["coverage"] == "omitted_both"

    # Ada's second machine: a session has run there, which does not block a
    # restore (R34). The restore adopts M1 and recreates the group's draft,
    # its folder left for Ada to reattach.
    ada2.store.mark_turn_running(session_id="ada2-main")
    ada2.store.mark_turn_idle(session_id="ada2-main")
    restored = ada2.share("restore", "--folder", str(mine), "--checkpoint", m1)
    assert restored["ok"] is True and restored["warnings"] == []
    assert restored["draft"]["base"]["checkpoint_id"] == m1
    (group_restored,) = restored["restored"]
    assert group_restored["origin_id"] == og and group_restored["base"]["checkpoint_id"] == p
    assert [row["source"] for row in group_restored["pending_sources"]] == [b1]
    origins = {row["origin_id"]: row for row in ada2.share("origins")}
    assert (origins[og]["folder"], origins[og]["available"]) == (None, False)
    assert ada2.nodes()["N"]["content"] == "n, Bob's"
    assert (ada2.root / "user-notes/todo.md").read_text() == "todo, first\n"
    unbound = ada2.refused("checkpoints", og)
    assert "HTTP 400" in unbound.stderr

    # Reattaching the folder binds it by origin identity and keeps the draft,
    # so Bob's next checkpoint is compared with the pending B1, as on Ada's
    # first machine.
    assert ada2.attach(group) == og
    assert ada2.draft(og)["base"]["checkpoint_id"] == p
    bob.node("N", "n, Bob's second", g, update=True)
    b2 = bob.push(og)
    later = ada2.pull_preview(og, b2)
    assert later["comparison"]["research"] == [b1]
    assert later["unresolved"] == [] and later["plan"]["writes"][f"node:{n}"]["content"] == "n, Bob's second"

    # Ada2 pulls Ada's next personal checkpoint, then publishes it in parts: a
    # research-only Push keeps the source pending for its optional keys, and a
    # Push under `user_notes` publishes that remainder.
    ada.write("user-notes/todo.md", "todo, second\n")
    k = ada.node("K", "k0", g)
    m2 = ada.push(om)
    ada2.pull(om, m2)
    (pending,) = ada2.draft(om)["pending_sources"]
    assert (pending["source"], pending["scope"], pending["research_published"]) == (m2, PERSONAL, False)

    m3 = ada2.push(om, scope=[])
    (pending,) = ada2.draft(om)["pending_sources"]
    assert (pending["source"], pending["scope"], pending["research_published"]) == (m2, PERSONAL, True)
    assert [(unit["family"], unit["id"]) for unit in pending["units"]] == [("user_note_file", TODO)]
    entries = {e["source"]: e for e in ada2.share("checkpoint", om, m3)["manifest"]["provenance"]}
    assert entries[m2]["scope"] == [] and [unit["family"] for unit in entries[m2]["units"]] == ["goal"]

    m4 = ada2.push(om, scope=["user_notes"])
    (pending,) = ada2.draft(om)["pending_sources"]
    assert pending["scope"] == [key for key in PERSONAL if key != "user_notes"]
    assert pending["research_published"] is True and pending["units"] == []
    entries = {e["source"]: e for e in ada2.share("checkpoint", om, m4)["manifest"]["provenance"]}
    assert entries[m2]["scope"] == ["user_notes"]
    assert [(unit["family"], unit["id"]) for unit in entries[m2]["units"]] == [("user_note_file", TODO)]

    # A preview writes nothing to the draft (R16); its confirmation publishes
    # the captured state while the edit made after it stays later work (R15).
    before = ada2.draft(om)
    previewed = ada2.push_preview(om)
    assert ada2.draft(om) == before
    ada2.node("K", "k, after the capture", g, update=True)
    m5 = ada2.share("push", om, previewed["attempt_id"])["checkpoint_id"]
    assert m5 == previewed["checkpoint_id"]
    captured = ada2.share("unit", om, m5, "--family", "node", "--id", k)
    assert captured["content"]["content"] == "k0"
    changed = ada2.share("diff", f"{om}:{m5}", "workspace")["families"]["node"]["changed"]
    assert [entry["id"] for entry in changed] == [k]

    # A change to the selected scope since the preview refuses its
    # confirmation and abandons the attempt (R15, R16).
    previewed = ada2.push_preview(om)
    ada2.share("scope", om, "preferences")
    refused = ada2.refused("push", om, previewed["attempt_id"])
    assert refused.answer["ok"] is False and refused.answer["attempt"]["state"] == "abandoned"
    assert m5 == ada2.draft(om)["base"]["checkpoint_id"]


def test_a_push_left_published_holds_the_draft_until_retried_and_a_detach_warns_or_waits(
    scenario: Scenario,
) -> None:
    """Step 5 of the first and third Push fails in a daemon that keeps running;
    each Push sleeps a second before writing its objects, which is when the
    detach is sent."""
    (carol,) = scenario.workspaces_for(
        "Carol", faults={"Carol": {"record_fails_on": [1, 3], "slow_push_seconds": 1.0}}
    )
    vault = scenario.folder("vault")
    origin = carol.create_origin(vault, label="Vault", audience="personal")
    g = carol.goal("G")
    carol.node("N", "n0", g)

    first = carol.push_preview(origin)
    failed = carol.refused("push", origin, first["attempt_id"]).answer
    assert failed["ok"] is False and failed["attempt"]["state"] == "published", failed
    assert first["checkpoint_id"][:12] in failed["errors"][0]["message"]
    assert "injected: the draft could not be written" in failed["attempt"]["detail"]
    assert list(carol.checkpoints(origin)) == [first["checkpoint_id"]]
    assert carol.draft(origin)["base"] is None

    # While that attempt is published and unrecorded, the draft takes no scope
    # selection and no other Push of the origin is confirmed (R17).
    scope = carol.refused("scope", origin, "user_notes").answer
    assert scope["ok"] is False and first["attempt_id"] in scope["errors"][0]["message"]
    second = carol.push_preview(origin)
    held = carol.refused("push", origin, second["attempt_id"])
    assert held.answer["attempt"]["state"] == "previewed"

    # Retrying the interrupted Push finishes the same publication.
    retried = carol.share("push", origin, first["attempt_id"])
    assert retried["state"] == "recorded" and retried["checkpoint_id"] == first["checkpoint_id"]
    assert list(carol.checkpoints(origin)) == [first["checkpoint_id"]]
    assert carol.draft(origin)["base"]["checkpoint_id"] == first["checkpoint_id"]

    # A detach drops an attempt left published, and warns that its checkpoint
    # stays in the origin (R24).
    carol.node("N", "n1", g, update=True)
    third = carol.push_preview(origin)
    carol.refused("push", origin, third["attempt_id"])
    detached = carol.share("detach", origin)
    assert [w["checkpoint_id"] for w in detached["warnings"]] == [third["checkpoint_id"]]
    assert carol.attach(vault) == origin
    assert carol.draft(origin)["base"] is None

    # A detach sent while the daemon runs a Push waits behind it: the Push
    # records its checkpoint and the detach drops a recorded attempt, with no
    # warning.
    carol.node("N", "n2", g, update=True)
    fourth = carol.push_preview(origin)
    answers: dict[str, Any] = {}
    running = threading.Thread(
        target=lambda: answers.update(
            push=carol.daemon.call(
                "POST", f"/sharing/origins/{origin}/push", body={"attempt_id": fourth["attempt_id"]}
            )
        )
    )
    running.start()
    deadline = time.monotonic() + 30
    while carol.store.get_sharing_publish_attempt(fourth["attempt_id"])["state"] == "previewed":
        assert time.monotonic() < deadline, "the Push was never confirmed"
        time.sleep(0.05)
    detached = carol.share("detach", origin)
    running.join()
    status, pushed = answers["push"]
    assert status == 200 and pushed["ok"] is True and pushed["state"] == "recorded", pushed
    assert detached["ok"] is True and detached["warnings"] == []
    assert carol.share("origins") == []

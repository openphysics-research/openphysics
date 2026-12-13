"""History at work: decisions a Pull records, carried through a Move Base, published,
and reopened by a Revisit.

`sharing-history-dag-design.md` § 10 item 3 (an ordinary repeat Pull is a no-op;
Revisit offers the selected checkpoint's material again) and item 4 (a rejected
contribution with no state diff must not be forgotten by a Move Base; Move
Base keeps pending full integrations as parents); § 11's traces "rejected
contributions with no state diff", "ordinary repeat Pull versus Revisit" and "a
removal that is still a local pending decision at the next Pull". Rulings R10,
R11 and R28 (Move Base carries removals as decisions, rewrites pending
boundaries keeping their identity events, and honours recorded decisions) and
R14 (Revisit's reach).
"""

from __future__ import annotations

from typing import Any

from share_e2e import Scenario, identities


def _choice(preview: dict[str, Any], choice_id: str) -> dict[str, Any]:
    (choice,) = [c for c in preview["choices"] if c["choice_id"] == choice_id]
    return choice


def _ids(preview: dict[str, Any]) -> set[str]:
    return {choice["choice_id"] for choice in preview["choices"]}


def test_decisions_survive_a_repeat_pull_a_move_base_and_a_push_until_revisited(
    scenario: Scenario,
) -> None:
    ada, bob = scenario.workspaces_for("Ada", "Bob")
    folder = scenario.folder("group")
    origin = ada.create_origin(folder, label="Group", audience="collaborators")
    bob.attach(folder)
    g = ada.goal("G")
    a = ada.node("A", "a0", g)
    z = ada.node("Z", "z0", g)
    d = ada.node("D", "d0", g)
    y = ada.node("Y", "y0", g)
    p = ada.push(origin)
    first = bob.move_base(origin, p)
    assert first["choices"] == [] and set(bob.nodes()) == {"A", "Z", "D", "Y"}

    # Ada opens Goal H with C, rereads A and removes Z; Bob rereads A too.
    h = ada.goal("H")
    c = ada.node("C", "c0", h)
    ada.node("A", "a1", g, update=True)
    ada.store.delete_node(label="Z", actor="human")
    q = ada.push(origin)
    bob.node("A", "a2", g, update=True)

    preview = bob.pull_preview(origin, q)
    assert set(preview["unresolved"]) == {f"removal:node:{z}", f"unit:node:{a}"}
    assert _choice(preview, f"removal:node:{z}")["options"] == ["kept_flagged", "deleted"]
    assert {f"unit:goal:{h}", f"unit:node:{c}"} <= _ids(preview)
    applied = bob.apply(origin, preview, {
        f"removal:node:{z}": "kept_flagged",
        f"unit:node:{a}": "keep_both",
        f"unit:goal:{h}": "workspace",
        f"unit:node:{c}": "workspace",
    })
    assert applied["ok"] is True and applied["applied"] is True, applied
    rows = bob.nodes()
    (copy_label,) = [label for label in rows if label.startswith("A_")]
    copy = rows[copy_label]["uid"]
    assert set(rows) == {"A", copy_label, "Z", "D", "Y"}
    assert rows["Z"]["content"] == "z0" and rows["Z"]["flagged"] == 1
    # Z's own record of its creation still names it: the collaborator's copy of
    # that record lost its node with their deletion, which the kept Z settles.
    with bob.store.read_transaction() as conn:
        created = conn.execute(
            "SELECT n.uid FROM change_log c JOIN nodes n ON n.node_id = c.node_id "
            "WHERE c.node_label_snapshot = 'Z' AND c.operation = 'create'"
        ).fetchall()
    assert [row["uid"] for row in created] == [z]
    (pulled,) = bob.draft(origin)["pending_sources"]
    assert pulled["source"] == q and pulled["kind"] == "full"
    assert {(u["id"], u["disposition"]) for u in pulled["units"]} == {(g, "retained"), (h, "rejected")}
    (g_unit,) = [u for u in pulled["units"] if u["id"] == g]
    assert identities(g_unit["removals"]) == [{"family": "node", "id": z, "decision": "kept_flagged"}]
    assert identities(g_unit["substitutions"]) == [{"family": "node", "from": a, "to": copy}]

    # An ordinary repeat Pull of Q is a no-op and writes nothing.
    revisions = bob.revisions()
    assert bob.share("pull-preview", origin, q) == {"ok": True, "noop": True}
    assert bob.revisions() == revisions

    # Q2 edits C, in the rejected Goal, and Y. At the next Pull the rejection,
    # the kept Z and the kept copies stand; Y's update is offered by default and
    # C's change to material Bob declined is an open alternative.
    ada.node("C", "c1", h, update=True)
    ada.node("Y", "y1", g, update=True)
    q2 = ada.push(origin)
    later = bob.pull_preview(origin, q2)
    assert f"removal:node:{z}" not in _ids(later)
    assert {f"unit:node:{a}", f"unit:goal:{h}"}.isdisjoint(_ids(later))
    assert later["unresolved"] == [f"unit:node:{c}"]
    assert _choice(later, f"unit:node:{y}")["kind"] == "update"
    assert _choice(later, f"unit:node:{y}")["selected"] == f"{origin}:{q2}"

    # Bob removes D locally and moves his base to Q2 instead. The decisions the
    # pending Pull of Q recorded stand; D's removal is decided, deleting it by
    # default since Q2 holds D as the base did (R10); Y's change is Q2's.
    bob.store.delete_node(label="D", actor="human")
    moved = bob.move_base_preview(origin, q2)
    assert moved["operation"] == "move_base" and moved["comparison"] is None
    assert identities(moved["carried"]) == [{"family": "goal", "id": g}]
    assert moved["unresolved"] == [f"unit:node:{c}"]
    assert _choice(moved, f"removal:node:{d}")["selected"] == "deleted"
    assert f"removal:node:{z}" not in _ids(moved)
    assert f"goal:{h}" not in moved["plan"]["writes"]
    assert moved["plan"]["writes"][f"node:{y}"]["content"] == "y1"
    applied = bob.apply(origin, moved, {f"unit:node:{c}": "workspace"})
    assert applied["ok"] is True and applied["applied"] is True, applied
    contents = {label: row["content"] for label, row in bob.nodes().items()}
    assert contents == {"A": "a2", copy_label: "a1", "Z": "z0", "Y": "y1"}

    draft = bob.draft(origin)
    assert draft["base"]["checkpoint_id"] == q2
    rows_by_source = {row["source"]: row for row in draft["pending_sources"]}
    assert {source: row["kind"] for source, row in rows_by_source.items()} == {
        q: "full", q2: "full", p: "units"
    }
    # R11: Q's boundary for the carried Goal is rewritten to its current
    # result and keeps the identity events the Pull recorded.
    kept = {u["id"]: u for u in rows_by_source[q]["units"]}
    assert kept[g]["substitutions"] == g_unit["substitutions"]
    assert g_unit["removals"][0] in kept[g]["removals"]
    assert kept[h]["disposition"] == "rejected"
    ((old_base_unit),) = rows_by_source[p]["units"]
    assert old_base_unit["id"] == g
    assert identities(old_base_unit["removals"]) == [{"family": "node", "id": d, "decision": "deleted"}]

    # The Push publishes the integration: its parents are Q2, the new base,
    # and Q, still pending; P contributes the carried Goal and its removal.
    u = bob.push(origin)
    checkpoint = bob.share("checkpoint", origin, u)
    assert checkpoint["locally_published"] is True
    published = {row["checkpoint_id"]: row for row in ada.share("checkpoints", origin)["checkpoints"]}
    assert published[p]["locally_published"] is True
    assert published[u]["locally_published"] is False
    projected = {edge["source"]: edge for edge in published[u]["source_edges"]}
    assert projected[p]["kind"] == "units" and projected[q]["kind"] == "full"
    assert projected[q2]["order"] > 0
    assert projected[q2]["considered_kind"] == "full"
    assert projected[q2]["adopted_scope"] == projected[q2]["considered_scope"] == []
    assert all("units" not in edge for edge in projected.values())
    assert sorted(checkpoint["parents"]) == sorted([q, q2])
    entries = {entry["source"]: entry for entry in checkpoint["manifest"]["provenance"]}
    assert entries[p]["kind"] == "units" and entries[p]["units"] == identities([old_base_unit])
    assert {unit["id"]: unit["disposition"] for unit in entries[q]["units"]} == {
        g: "retained", h: "rejected"
    }
    assert bob.draft(origin)["pending_sources"] == []

    # Revisit reopens every decision recorded under Q's consideration (R14):
    # the removal, the rejected Goal and A's reading are offered again, and
    # only Q's changes relative to P, which Bob considered on its own.
    revisit = bob.pull_preview(origin, q, revisit=True)
    assert revisit["revisit"] is True
    assert set(revisit["unresolved"]) == {f"removal:node:{z}", f"unit:node:{a}"}
    assert _choice(revisit, f"unit:goal:{h}")["kind"] == "addition"
    assert not [cid for cid in _ids(revisit) if cid.startswith("unit:change_event:")]
    assert {f"unit:node:{d}", f"unit:node:{y}", f"removal:node:{d}"}.isdisjoint(_ids(revisit))
    applied = bob.apply(origin, revisit, {
        f"removal:node:{z}": "deleted",
        f"unit:node:{a}": "workspace",
    })
    assert applied["ok"] is True and applied["applied"] is True, applied
    # A's reading answered with the workspace's copy leaves one copy (ruling
    # R41): the copy kept beside A goes, and Q's A continues Bob's A.
    assert set(bob.nodes()) == {"A", "Y", "C"}
    (reconsidered,) = bob.draft(origin)["pending_sources"]
    assert reconsidered["source"] == q and reconsidered["revisit"] is True
    assert {(u["id"], u["disposition"]) for u in reconsidered["units"]} == {
        (g, "retained"), (h, "retained")
    }
    (g_after,) = [u for u in reconsidered["units"] if u["id"] == g]
    assert identities(g_after["substitutions"]) == [{"family": "node", "from": a, "to": a}]
    assert sorted(identities(g_after["removals"]), key=lambda removal: removal["id"]) == sorted(
        [
            {"family": "node", "id": copy, "decision": "deleted"},
            {"family": "node", "id": z, "decision": "deleted"},
        ],
        key=lambda removal: removal["id"],
    )

"""Collaborators' records in the puller's history, read in the puller's identities.

`sharing.md` § `history.py` and § Default treatment: the records the planner
aligns a side through are in the workspace's identities, a collaborator's entry
read through the records about the checkpoint that recorded it. Ada keeps both
of Bob's reading of A and publishes P2; Bob pulls P2 and publishes B2, whose
entry about P2 is written in Bob's identities (P2's kept copy continues his A);
Carl moves his base to P2 and revises the kept copy. Carl's revision reaches
Ada's kept copy as an update whether or not a no-op Pull has put B2's entry in
her history: directly (her base is P2, held as she adopted it), or through
Dan's checkpoint built on B2 with her base one Push past P2 (Dan's D carries
B2's members unrenamed, and her own row about D holds them). A second history
runs the same carry-down through a row that renames: Ada, based on Hana's
keep-both of Carl's A, pulls Fred's checkpoint built on Eve's keep-both of it,
and Xavier's revision of Eve's copy reaches Ada's as an update.
"""

from __future__ import annotations

from typing import Any

import pytest

from share_e2e import Scenario, Workspace

A0 = "A: the supporting definition"
A1 = "A₁: Ada's reading"
B1 = "A₂: Bob's reading"
C1 = "A₂ as Carl revised it"


def _readings(workspace: Workspace) -> dict[str, tuple[str, str]]:
    return {
        label: (node["uid"], node["content"])
        for label, node in workspace.nodes().items()
        if label.startswith("A")
    }


def _three(scenario: Scenario) -> dict[str, Any]:
    ada, bob, carl = scenario.workspaces_for("Ada", "Bob", "Carl")
    folder = scenario.folder("group")
    origin = ada.create_origin(folder, label="Group", audience="collaborators")
    assert bob.attach(folder) == origin and carl.attach(folder) == origin
    goal = ada.goal("G")
    a = ada.node("A", A0, goal)
    p0 = ada.push(origin)
    bob.move_base(origin, p0)
    ada.node("A", A1, goal, update=True)
    ada.push(origin)
    bob.node("A", B1, goal, update=True)
    b1 = bob.push(origin)

    preview = ada.pull_preview(origin, b1)
    assert preview["unresolved"] == [f"unit:node:{a}"]
    assert ada.apply(origin, preview, {f"unit:node:{a}": "keep_both"})["applied"] is True
    p2 = ada.push(origin)
    (kept,) = [uid for uid, content in _readings(ada).values() if content == B1]

    preview = bob.pull_preview(origin, p2)
    assert preview["unresolved"] == []
    assert bob.apply(origin, preview)["applied"] is True
    b2 = bob.push(origin)

    carl.move_base(origin, p2)
    (label,) = [label for label, (_, content) in _readings(carl).items() if content == B1]
    carl.node(label, C1, goal, update=True)
    x = carl.push(origin)
    return {
        "ada": ada, "origin": origin, "goal": goal, "a": a, "kept": kept, "b2": b2, "x": x,
    }


@pytest.mark.parametrize("pulls_b2", [True, False], ids=["after-pulling-B2", "control"])
def test_a_revision_of_the_kept_copy_arrives_as_its_update(
    scenario: Scenario, pulls_b2: bool
) -> None:
    run = _three(scenario)
    ada, origin, a, kept = run["ada"], run["origin"], run["a"], run["kept"]
    if pulls_b2:
        before = _readings(ada)
        preview = ada.pull_preview(origin, run["b2"])
        assert preview["unresolved"] == []
        assert ada.apply(origin, preview)["applied"] is True
        assert _readings(ada) == before
        assert run["b2"] in {
            row["source"] for row in ada.draft(origin)["pending_sources"]
        }

    preview = ada.pull_preview(origin, run["x"])

    assert preview["unresolved"] == []
    (choice,) = [c for c in preview["choices"] if c["choice_id"] == f"unit:node:{kept}"]
    assert choice["kind"] == "update"
    assert not [c for c in preview["choices"] if c["choice_id"] == f"unit:node:{a}"]
    assert {
        key: value["content"]
        for key, value in preview["plan"]["writes"].items()
        if key.startswith("node:")
    } == {f"node:{kept}": C1}
    assert ada.apply(origin, preview)["applied"] is True
    readings = {uid: content for uid, content in _readings(ada).values()}
    assert readings == {a: A1, kept: C1}


@pytest.mark.parametrize("pulls_d", [True, False], ids=["after-pulling-D", "control"])
def test_a_revision_of_the_kept_copy_arrives_through_a_fourth_collaborator(
    scenario: Scenario, pulls_d: bool
) -> None:
    run = _three(scenario)
    ada, origin, a, kept = run["ada"], run["origin"], run["a"], run["kept"]
    dan = scenario.workspaces_for("Dan")[0]
    assert dan.attach(scenario.folder("group")) == origin
    dan.move_base(origin, run["b2"])
    dan.node("N", "Dan's unrelated node", run["goal"])
    d = dan.push(origin)
    ada.node("M", "Ada's unrelated node", run["goal"])
    ada.push(origin)
    if pulls_d:
        before = _readings(ada)
        preview = ada.pull_preview(origin, d)
        assert preview["unresolved"] == []
        assert ada.apply(origin, preview)["applied"] is True
        assert _readings(ada) == before

    preview = ada.pull_preview(origin, run["x"])

    assert preview["unresolved"] == []
    (choice,) = [c for c in preview["choices"] if c["choice_id"] == f"unit:node:{kept}"]
    assert choice["kind"] == "update"
    assert {
        key: value["content"]
        for key, value in preview["plan"]["writes"].items()
        if key.startswith("node:")
    } == {f"node:{kept}": C1}
    assert ada.apply(origin, preview)["applied"] is True
    assert {uid: content for uid, content in _readings(ada).values()} == {a: A1, kept: C1}


@pytest.mark.parametrize("pulls_f", [True, False], ids=["after-pulling-F", "control"])
def test_a_revision_arrives_at_the_copy_the_pullers_own_row_aligned(
    scenario: Scenario, pulls_f: bool
) -> None:
    ada, carl, hana, eve, fred, xavier = scenario.workspaces_for(
        "Ada", "Carl", "Hana", "Eve", "Fred", "Xavier"
    )
    folder = scenario.folder("group")
    origin = ada.create_origin(folder, label="Group", audience="collaborators")
    for workspace in (carl, hana, eve, fred, xavier):
        assert workspace.attach(folder) == origin
    goal = ada.goal("G")
    a = ada.node("A", A0, goal)
    p0 = ada.push(origin)
    for workspace in (carl, hana, eve):
        workspace.move_base(origin, p0)
    carl.node("A", "A by Carl", goal, update=True)
    c = carl.push(origin)
    for workspace, reading in ((hana, "A by Hana"), (eve, "A by Eve")):
        workspace.node("A", reading, goal, update=True)
        preview = workspace.pull_preview(origin, c)
        assert workspace.apply(origin, preview, {f"unit:node:{a}": "keep_both"})["applied"]
    h = hana.push(origin)
    e = eve.push(origin)
    fred.move_base(origin, e)
    fred.node("N", "Fred's unrelated node", goal)
    f = fred.push(origin)
    xavier.move_base(origin, e)
    (copy,) = [label for label, (_, content) in _readings(xavier).items() if content == "A by Carl"]
    xavier.node(copy, "A by Carl, revised by Xavier", goal, update=True)
    x = xavier.push(origin)

    ada.move_base(origin, h)
    (z,) = [uid for uid, content in _readings(ada).values() if content == "A by Carl"]
    if pulls_f:
        preview = ada.pull_preview(origin, f)
        answers = {choice_id: "workspace" for choice_id in preview["unresolved"]}
        assert ada.apply(origin, preview, answers)["applied"] is True
        (row,) = [
            row for row in ada.draft(origin)["pending_sources"] if row["source"] == f
        ]
        assert any(
            substitution["to"] == z
            for unit in row["units"]
            for substitution in unit.get("substitutions", ())
        )
    before = _readings(ada)

    preview = ada.pull_preview(origin, x)

    if pulls_f:
        assert preview["unresolved"] == []
    else:
        # Without F considered, Ada's own A against Eve's reading is still open.
        assert preview["unresolved"] == [f"unit:node:{a}"]
    (choice,) = [c for c in preview["choices"] if c["choice_id"] == f"unit:node:{z}"]
    assert choice["kind"] == "update"
    assert {
        key: value["content"]
        for key, value in preview["plan"]["writes"].items()
        if key.startswith("node:")
    } == {f"node:{z}": "A by Carl, revised by Xavier"}
    answers = {choice_id: "workspace" for choice_id in preview["unresolved"]}
    assert ada.apply(origin, preview, answers)["applied"] is True
    after = _readings(ada)
    assert set(after) == set(before)
    assert {uid: content for uid, content in after.values()}[z] == "A by Carl, revised by Xavier"

"""The design's A₁/A₂/B example, both ways, between two collaborators.

`sharing-history-dag-design.md` § 5 (Divergent nodes): copies of one node with
different contents are kept both; the local copy keeps its uid and the incoming
copy takes a fresh one, both under source flags, one B carrying the combined
dependencies, and the substitution recorded so the collaborator whose copy
received the fresh uid can see their earlier work under it. Each collaborator
pulls the other's divergent checkpoint, so each is the receiving side once. The collaborator whose copy received the
fresh uid then pulls the other's integration, in node and file form (ruling
R36).
"""

from __future__ import annotations

from typing import Any

from share_e2e import Scenario, Workspace, identities

A0 = "A: the supporting definition"
A1 = "A₁: the definition, first reading"
A2 = "A₂: the definition, second reading"


def _diverged(scenario: Scenario) -> dict[str, Any]:
    """Ada published P (A, and B, C, D resting on it), Bob pulled it, and each
    then published a different reading of A: Ada's Q, Bob's R."""
    ada, bob = scenario.workspaces_for("Ada", "Bob")
    folder = scenario.folder("group")
    origin = ada.create_origin(folder, label="Group", audience="collaborators")
    assert bob.attach(folder) == origin
    goal = ada.goal("G")
    a = ada.node("A", A0, goal)
    ada.node("B", "B rests on A", goal, dependencies=["A"])
    ada.node("C", "C rests on B", goal, dependencies=["B"])
    ada.node("D", "D rests on B", goal, dependencies=["B"])
    p = ada.push(origin)
    first = bob.pull(origin, p)
    assert first["unresolved"] == [] and set(bob.nodes()) == {"A", "B", "C", "D"}
    ada.node("A", A1, goal, update=True)
    q = ada.push(origin)
    bob.node("A", A2, goal, update=True)
    r = bob.push(origin)
    return {"ada": ada, "bob": bob, "origin": origin, "a": a, "p": p, "q": q, "r": r, "goal": goal}


def _keep_both(reader: Workspace, origin: str, checkpoint: str, a: str, p: str) -> str:
    """``reader`` pulls the other's reading of A and keeps both; the copy's uid."""
    preview = reader.pull_preview(origin, checkpoint)
    choice_id = f"unit:node:{a}"
    assert preview["unresolved"] == [choice_id]
    assert preview["comparison"]["research"] == [p] and not preview["comparison"]["ambiguous"]
    (choice,) = [c for c in preview["choices"] if c["choice_id"] == choice_id]
    assert choice["kind"] == "alternatives"
    assert choice["options"] == ["workspace", f"{origin}:{checkpoint}", "keep_both"]
    applied = reader.apply(origin, preview, {choice_id: "keep_both"})
    assert applied["ok"] is True and applied["applied"] is True, applied
    pending = {row["source"]: row for row in applied["draft"]["pending_sources"]}
    (unit,) = [u for u in pending[checkpoint]["units"] if u.get("substitutions")]
    (substitution,) = unit["substitutions"]
    assert (substitution["family"], substitution["from"]) == ("node", a)
    return str(substitution["to"])


def _assert_example(reader: Workspace, a: str, copy: str, mine: str, theirs: str) -> None:
    """The design's picture: A₁ and A₂ under source flags, one B depending on
    both, and the flags B, C and D inherit from them."""
    rows = reader.nodes()
    label = reader.label_of(copy)
    assert set(rows) == {"A", label, "B", "C", "D"}
    assert label == f"A_{copy.split('-', 1)[1][:6].upper()}"
    assert (rows["A"]["uid"], rows["A"]["content"]) == (a, mine)
    assert rows[label]["content"] == theirs
    for held in ("A", label):
        assert rows[held]["flagged"] == 1
    assert reader.edges() == {("B", "A"), ("B", label), ("C", "B"), ("D", "B")}
    sources = {"A", label}
    for below in ("B", "C", "D"):
        assert rows[below]["flagged"] == 0
        assert reader.store.get_node(below).node.flag_inherited_from in sources


def test_the_design_example_both_ways(scenario: Scenario) -> None:
    state = _diverged(scenario)
    ada, bob, origin, a = state["ada"], state["bob"], state["origin"], state["a"]

    bob_copy = _keep_both(bob, origin, state["q"], a, state["p"])
    _assert_example(bob, a, bob_copy, mine=A2, theirs=A1)
    ada_copy = _keep_both(ada, origin, state["r"], a, state["p"])
    _assert_example(ada, a, ada_copy, mine=A1, theirs=A2)

    # Bob publishes his integration S: its parents are his base R and the
    # pending Q, and its provenance names the substitution, so Ada can find
    # her own A₁ under the uid Bob's copy received.
    s = bob.push(origin)
    checkpoint = ada.share("checkpoint", origin, s)
    assert checkpoint["arrival"] == "complete"
    assert sorted(checkpoint["parents"]) == sorted([state["q"], state["r"]])
    entries = {entry["source"]: entry for entry in checkpoint["manifest"]["provenance"]}
    assert entries[state["r"]]["units"] == []
    (unit,) = entries[state["q"]]["units"]
    assert unit["disposition"] == "retained"
    assert unit["substitutions"] == [{"family": "node", "from": a, "to": bob_copy}]
    seen = ada.share("unit", origin, s, "--family", "node", "--id", bob_copy)
    assert (seen["checkpoint_id"], seen["content"]["content"]) == (s, A1)
    draft = bob.draft(origin)
    assert draft["base"]["checkpoint_id"] == s and draft["pending_sources"] == []


def _moves(unit: dict[str, Any]) -> set[tuple[str, str]]:
    """The substitutions a recorded unit disposition carries."""
    return {(item["from"], item["to"]) for item in unit.get("substitutions", [])}


def _integration(scenario: Scenario, *, pulled_r: bool) -> dict[str, Any]:
    """Bob keeps both of Ada's reading, his copy of her A₁ under a fresh uid,
    and publishes his integration S; Ada has pulled R and kept both, or not."""
    state = _diverged(scenario)
    ada, bob, origin, a = state["ada"], state["bob"], state["origin"], state["a"]
    state["bob_copy"] = _keep_both(bob, origin, state["q"], a, state["p"])
    if pulled_r:
        state["ada_copy"] = _keep_both(ada, origin, state["r"], a, state["p"])
    state["s"] = bob.push(origin)
    return state


def test_the_collaborator_whose_copy_received_the_fresh_uid_pulls_the_integration(
    scenario: Scenario,
) -> None:
    """Design § 11's keep-both trace (§ 5, § 6, § 10 item 3; ruling R36): S
    records that its A′ continues Q's A, which Ada holds as A itself, and its A
    continues R's, which Ada holds as her copy. Having pulled R, Ada finds S is
    her own state: nothing is offered, and her disposition of S records both
    moves (ruling R37)."""
    state = _integration(scenario, pulled_r=True)
    ada, origin, a, s = state["ada"], state["origin"], state["a"], state["s"]
    before = ada.nodes()

    preview = ada.pull_preview(origin, s)

    assert preview["comparison"]["ambiguous"] is True
    assert preview["choices"] == [] and preview["unresolved"] == []
    assert preview["plan"]["writes"] == {} and preview["plan"]["deletions"] == []
    applied = ada.apply(origin, preview)
    assert applied["ok"] is True and applied["applied"] is True, applied
    assert ada.nodes() == before
    assert (before["A"]["uid"], before["A"]["content"]) == (a, A1)
    pending = {row["source"]: row for row in ada.draft(origin)["pending_sources"]}
    (unit,) = pending[s]["units"]
    assert unit["disposition"] == "retained"
    assert _moves(unit) == {(state["bob_copy"], a), (a, state["ada_copy"])}


def test_the_collaborator_pulls_the_integration_before_the_reading_it_was_kept_beside(
    scenario: Scenario,
) -> None:
    """Design § 5: the local copy keeps its uid, so what is in front of the
    pulling user is preserved. Ada has not pulled R: S's A′ continues her A,
    and S's own A — Bob's A₂, which she has never seen — is displaced by that
    alignment and arrives beside it under a fresh uid and the label suffix, the
    substitution recorded in her disposition of S (ruling R36)."""
    state = _integration(scenario, pulled_r=False)
    ada, origin, a, s = state["ada"], state["origin"], state["a"], state["s"]

    preview = ada.pull_preview(origin, s)

    assert preview["comparison"]["research"] == [state["q"]]
    assert preview["unresolved"] == []
    writes = preview["plan"]["writes"]
    assert writes.get(f"node:{a}", {}).get("content", A1) == A1
    assert writes.get(f"node:{a}", {}).get("label", "A") == "A"
    assert f"node:{state['bob_copy']}" not in writes
    (arrived,) = [
        payload for key, payload in writes.items()
        if key.startswith("node:") and payload.get("content") == A2
    ]
    fresh = arrived["uid"]
    assert fresh not in {a, state["bob_copy"]}
    assert arrived["label"] == f"A_{fresh.split('-', 1)[1][:6].upper()}"
    choices = {choice["choice_id"]: choice for choice in preview["choices"]}
    addition = choices[f"unit:node:{a}@{origin}:{s}"]
    assert (addition["kind"], addition["selected"]) == ("addition", f"{origin}:{s}")

    applied = ada.apply(origin, preview)
    assert applied["ok"] is True and applied["applied"] is True, applied
    rows = ada.nodes()
    label = ada.label_of(fresh)
    assert set(rows) == {"A", label, "B", "C", "D"}
    assert (rows["A"]["uid"], rows["A"]["content"]) == (a, A1)
    assert rows[label]["content"] == A2
    assert ada.edges() == {("B", "A"), ("B", label), ("C", "B"), ("D", "B")}
    pending = {row["source"]: row for row in ada.draft(origin)["pending_sources"]}
    (unit,) = pending[s]["units"]
    assert unit["disposition"] == "retained"
    assert _moves(unit) == {(a, fresh), (state["bob_copy"], a)}


def test_the_collaborator_whose_file_was_kept_both_keeps_it_under_its_name(
    scenario: Scenario,
) -> None:
    """The file form of the same trace (design § 9): Bob keeps both of Ada's
    `write-up/intro.tex`, her draft under `intro_<Q>.tex`, and publishes S.
    Ada, who has not pulled R, keeps her own `intro.tex` under its name, and
    Bob's draft arrives as the alternative at `intro_<S>.tex`."""
    ada, bob = scenario.workspaces_for("Ada", "Bob")
    folder = scenario.folder("group")
    origin = ada.create_origin(folder, label="Group", audience="collaborators")
    assert bob.attach(folder) == origin
    intro = "write-up/intro.tex"
    unit_id = '[{"kind":"project"},"write-up/intro.tex"]'
    ada.write(intro, "\\section{Introduction} first draft\n")
    p = ada.push(origin)
    bob.pull(origin, p)
    ada.write(intro, "\\section{Introduction} Ada's draft\n")
    q = ada.push(origin)
    bob.write(intro, "\\section{Introduction} Bob's draft\n")
    bob.push(origin)
    preview = bob.pull_preview(origin, q)
    assert preview["unresolved"] == [f"unit:research_file:{unit_id}"]
    applied = bob.apply(origin, preview, {f"unit:research_file:{unit_id}": "keep_both"})
    assert applied["ok"] is True and applied["applied"] is True, applied
    kept = f"write-up/intro_{q[:8]}.tex"
    assert (bob.root / kept).read_text(encoding="utf-8").endswith("Ada's draft\n")
    s = bob.push(origin)

    preview = ada.pull_preview(origin, s)

    arrived = f"write-up/intro_{s[:8]}.tex"
    arrived_id = f'[{{"kind":"project"}},"{arrived}"]'
    writes = preview["plan"]["writes"]
    assert preview["unresolved"] == []
    assert f"research_file:{unit_id}" not in writes
    assert not any(kept in key for key in writes)
    assert writes[f"research_file:{arrived_id}"]["path"] == arrived
    choices = {choice["choice_id"]: choice for choice in preview["choices"]}
    addition = choices[f"unit:research_file:{unit_id}@{origin}:{s}"]
    assert (addition["kind"], addition["selected"]) == ("addition", f"{origin}:{s}")
    applied = ada.apply(origin, preview)
    assert applied["ok"] is True and applied["applied"] is True, applied
    assert (ada.root / intro).read_text(encoding="utf-8").endswith("Ada's draft\n")
    assert (ada.root / arrived).read_text(encoding="utf-8").endswith("Bob's draft\n")
    assert not (ada.root / kept).exists()
    pending = {row["source"]: row for row in ada.draft(origin)["pending_sources"]}
    kept_id = f'[{{"kind":"project"}},"{kept}"]'
    units = {row["id"]: row for row in pending[s]["units"]}
    assert set(units) == {unit_id, kept_id}
    assert all(row["disposition"] == "retained" for row in units.values())
    assert _moves(units[unit_id]) == {(unit_id, arrived_id)}
    assert _moves(units[kept_id]) == {(kept_id, unit_id)}


def test_a_move_base_onto_the_collaborators_next_checkpoint_publishes_the_alignment(
    scenario: Scenario,
) -> None:
    """Ada pulled S before R, so she holds Bob's copy of her A₁ as her own A and
    his A₂ under a fresh uid. She moves her base onto his next checkpoint T and
    publishes U: T's row records the identities her workspace gave T's units,
    so U's base entry tells Bob which of his units each of hers continues, and
    his Pull of U offers nothing (design § 6, ruling R36)."""
    state = _integration(scenario, pulled_r=False)
    ada, bob, origin, a, s = state["ada"], state["bob"], state["origin"], state["a"], state["s"]
    pulled = ada.pull_preview(origin, s)
    assert ada.apply(origin, pulled)["applied"] is True
    fresh = ada.uid(next(label for label in ada.nodes() if label.startswith("A_")))
    bob.node("E", "E rests on A", state["goal"], dependencies=["A"])
    t = bob.push(origin)

    moved = ada.move_base_preview(origin, t)
    assert moved["unresolved"] == []
    applied = ada.apply(origin, moved)
    assert applied["ok"] is True and applied["applied"] is True, applied
    rows = ada.nodes()
    assert (rows["A"]["uid"], rows["A"]["content"]) == (a, A1)
    assert rows[ada.label_of(fresh)]["content"] == A2
    pending = {row["source"]: row for row in ada.draft(origin)["pending_sources"]}
    (unit,) = pending[t]["units"]
    assert sorted(
        (item["from"], item["to"]) for item in unit["substitutions"]
    ) == sorted([(state["bob_copy"], a), (a, fresh)])
    u = ada.push(origin)

    before = bob.nodes()
    preview = bob.pull_preview(origin, u)
    assert preview["choices"] == [] and preview["unresolved"] == []
    assert preview["plan"]["writes"] == {}
    assert bob.apply(origin, preview)["applied"] is True
    assert bob.nodes() == before
    assert (before["A"]["uid"], before["A"]["content"]) == (a, A2)


def test_the_collaborators_later_edit_to_their_copy_arrives_as_an_update(
    scenario: Scenario,
) -> None:
    """Ruling R37: Ada, having pulled R and then S, recorded that S's A′ is her
    A. Bob then edits his copy of her A, through the label his preview showed
    (ruling R39), and publishes T: Ada's Pull of T offers the edit as an update
    of her own A, not as an alternative under his uid."""
    state = _integration(scenario, pulled_r=True)
    ada, bob, origin, a, s = state["ada"], state["bob"], state["origin"], state["a"], state["s"]
    assert ada.apply(origin, ada.pull_preview(origin, s))["applied"] is True
    copy_label = bob.label_of(state["bob_copy"])
    before = set(bob.nodes())
    bob.node(copy_label, "A₁ as Bob revised it", state["goal"], update=True)
    assert set(bob.nodes()) == before
    assert bob.nodes()[copy_label]["content"] == "A₁ as Bob revised it"
    t = bob.push(origin)

    preview = ada.pull_preview(origin, t)

    choices = {choice["choice_id"]: choice for choice in preview["choices"]}
    update = choices[f"unit:node:{a}"]
    assert (update["kind"], update["selected"]) == ("update", f"{origin}:{t}")
    assert preview["unresolved"] == []
    assert preview["plan"]["writes"][f"node:{a}"]["content"] == "A₁ as Bob revised it"
    assert f"node:{state['bob_copy']}" not in preview["plan"]["writes"]


def test_a_revisit_of_the_integration_keeps_the_identity_its_pull_gave(
    scenario: Scenario,
) -> None:
    """Ruling R38: a Revisit sets aside decisions, not identity. Ada pulled S
    before R and took Bob's A₂ under a fresh uid; revisiting S aligns it there
    again rather than minting a second copy of it."""
    state = _integration(scenario, pulled_r=False)
    ada, origin, s = state["ada"], state["origin"], state["s"]
    assert ada.apply(origin, ada.pull_preview(origin, s))["applied"] is True
    before = ada.nodes()

    revisit = ada.pull_preview(origin, s, revisit=True)

    assert revisit["unresolved"] == []
    assert not any(
        payload.get("content") == A2
        for key, payload in revisit["plan"]["writes"].items()
        if key.startswith("node:")
    )
    assert ada.apply(origin, revisit)["applied"] is True
    assert ada.nodes() == before


def test_a_revisit_of_a_kept_both_source_offers_the_two_copies_again(
    scenario: Scenario,
) -> None:
    """Ruling R38: Ada kept both of R's reading of A. A Revisit of R re-opens
    that decision between her A and her copy of R's: the alternatives come
    back, neither copy is a recognized removal, and keeping both again keeps
    the copy already kept."""
    state = _diverged(scenario)
    ada, origin, a, r = state["ada"], state["origin"], state["a"], state["r"]
    copy = _keep_both(ada, origin, r, a, state["p"])
    before = ada.nodes()

    revisit = ada.pull_preview(origin, r, revisit=True)

    choices = {choice["choice_id"]: choice for choice in revisit["choices"]}
    offered = choices[f"unit:node:{a}"]
    assert offered["kind"] == "alternatives" and offered["selected"] is None
    assert offered["options"] == ["workspace", f"{origin}:{r}", "keep_both"]
    assert not any(choice_id.startswith("removal:") for choice_id in choices)
    applied = ada.apply(origin, revisit, {f"unit:node:{a}": "keep_both"})
    assert applied["ok"] is True and applied["applied"] is True, applied
    after = ada.nodes()
    assert set(after) == set(before)
    assert after[ada.label_of(copy)]["uid"] == copy
    assert (after["A"]["uid"], after["A"]["content"]) == (a, A1)


def _reopened(scenario: Scenario, answer: str) -> dict[str, Any]:
    """Ada keeps both of R's reading of A, then Revisits R and answers the
    re-opened decision with ``answer``: `workspace` or `incoming`."""
    state = _diverged(scenario)
    ada, origin, a, r = state["ada"], state["origin"], state["a"], state["r"]
    copy = _keep_both(ada, origin, r, a, state["p"])
    revisit = ada.pull_preview(origin, r, revisit=True)
    selected = "workspace" if answer == "workspace" else f"{origin}:{r}"
    applied = ada.apply(origin, revisit, {f"unit:node:{a}": selected})
    assert applied["ok"] is True and applied["applied"] is True, applied
    (unit,) = [
        u for row in ada.draft(origin)["pending_sources"] if row["source"] == r
        for u in row["units"]
    ]
    return {**state, "copy": copy, "unit": unit}


def _next_edit(state: dict[str, Any]) -> dict[str, Any]:
    """Bob revises his A and publishes it; Ada's preview of that checkpoint."""
    bob, origin = state["bob"], state["origin"]
    bob.node("A", "A₂, revised", state["goal"], update=True)
    later = bob.push(origin)
    return state["ada"].pull_preview(origin, later)


def _one_copy(state: dict[str, Any], content: str) -> None:
    """The one copy R41 leaves: A at the workspace's uid, the kept copy gone,
    and R's A recorded as continuing it beside the kept copy's removal."""
    ada, a, copy = state["ada"], state["a"], state["copy"]
    rows = ada.nodes()
    assert set(rows) == {"A", "B", "C", "D"}
    assert (rows["A"]["uid"], rows["A"]["content"]) == (a, content)
    assert [row["content"] for row in rows.values()].count(content) == 1
    unit = state["unit"]
    assert unit["disposition"] == "retained"
    assert identities(unit["substitutions"]) == [{"family": "node", "from": a, "to": a}]
    assert identities(unit["removals"]) == [{"family": "node", "id": copy, "decision": "deleted"}]


def test_a_reopened_keep_both_answered_workspace_leaves_the_workspaces_copy(
    scenario: Scenario,
) -> None:
    """Ruling R41: Ada Revisits R, whose reading of A she had kept beside her
    own, and keeps her own. The kept copy goes and R's A continues her A, so
    Bob's next edit of it is offered at her A, not at the removed copy. Her
    answer kept A₁ against R's A₂, so his revision of A₂ meets that decision
    as any declined change does: as alternatives."""
    state = _reopened(scenario, "workspace")
    _one_copy(state, A1)

    later = _next_edit(state)

    a, copy = state["a"], state["copy"]
    choices = {choice["choice_id"]: choice for choice in later["choices"]}
    offered = choices[f"unit:node:{a}"]
    assert offered["kind"] == "alternatives"
    assert not any(copy in choice_id for choice_id in choices)
    assert not any(key.endswith(copy) for key in later["plan"]["writes"])


def test_a_reopened_keep_both_answered_incoming_leaves_one_copy_of_the_reading(
    scenario: Scenario,
) -> None:
    """Ruling R41: taking R's reading into Ada's own A leaves one A₂, at her
    uid; the kept copy goes, and Bob's next edit arrives as an update of A."""
    state = _reopened(scenario, "incoming")
    _one_copy(state, A2)

    later = _next_edit(state)

    a, copy = state["a"], state["copy"]
    choices = {choice["choice_id"]: choice for choice in later["choices"]}
    update = choices[f"unit:node:{a}"]
    assert update["kind"] == "update" and update["selected"] is not None
    assert later["unresolved"] == []
    assert later["plan"]["writes"][f"node:{a}"]["content"] == "A₂, revised"
    assert not any(copy in choice_id for choice_id in choices)


def test_a_revisit_after_the_kept_copy_was_deleted_offers_the_workspaces_unit(
    scenario: Scenario,
) -> None:
    """Ruling R41: Ada kept both of R's reading, then deleted the kept copy. A
    Revisit of R offers her A against R's as alternatives, never her A's
    removal, and R's A does not come back under the vacated uid."""
    state = _diverged(scenario)
    ada, origin, a, r = state["ada"], state["origin"], state["a"], state["r"]
    copy = _keep_both(ada, origin, r, a, state["p"])
    ada.store.delete_node(label=ada.label_of(copy), actor="human", repair=True)
    assert set(ada.nodes()) == {"A", "B", "C", "D"}

    revisit = ada.pull_preview(origin, r, revisit=True)

    choices = {choice["choice_id"]: choice for choice in revisit["choices"]}
    offered = choices[f"unit:node:{a}"]
    assert offered["kind"] == "alternatives" and offered["selected"] is None
    assert offered["options"] == ["workspace", f"{origin}:{r}", "keep_both"]
    assert not any(choice_id.startswith("removal:") for choice_id in choices)
    assert not any(copy in choice_id for choice_id in choices)
    assert f"node:{copy}" not in revisit["plan"]["writes"]
    # Keeping both again keeps a fresh copy, which R's A continues.
    answers = {choice_id: "workspace" for choice_id in revisit["unresolved"]}
    applied = ada.apply(origin, revisit, {**answers, f"unit:node:{a}": "keep_both"})
    assert applied["ok"] is True and applied["applied"] is True, applied
    rows = ada.nodes()
    (fresh,) = [row["uid"] for label, row in rows.items() if label.startswith("A_")]
    assert fresh != copy and rows[ada.label_of(fresh)]["content"] == A2
    (unit,) = [
        u for row in ada.draft(origin)["pending_sources"] if row["source"] == r
        for u in row["units"]
    ]
    assert identities(unit["substitutions"]) == [{"family": "node", "from": a, "to": fresh}]

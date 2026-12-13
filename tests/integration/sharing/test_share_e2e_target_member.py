"""A member a record makes a substitution's target without renaming it.

A record naming a checkpoint E can hold `E.w → y` and nothing about the member
E itself holds as `y`: an alignment moved E's `w` onto the puller's `y`
(ruling R36), E's own `y` was displaced, and the puller declined it (ruling
R37 records a displaced unit only where the result holds it). These scenarios
write that combination through daemons, for graph units in one origin and,
with E's own `y` also the target of a rename in E's lineage, for files in one origin
and for graph units across two; and pin the answer `sharing.md` § `history.py`
states for it: the member no entry carries is held as itself. A file is its own
contribution unit, so there the substitution naming `y` lies under another
unit than E's `y`, whose own unit the puller's row records `rejected`.
"""

from __future__ import annotations

from typing import Any

from openphysics.sharing import bookkeeping
from openphysics.sharing.canonical import file_unit_id
from openphysics.sharing.history import lineage_substitutions
from openphysics.sharing.origin import OriginStore
from openphysics.sharing.types import FileAnchor

from share_e2e import Scenario, Workspace, identities

Y = "write-up/y.tex"


def _file(path: str) -> str:
    return file_unit_id(FileAnchor(kind="project"), path)


def _choice(preview: dict[str, Any], choice_id: str) -> dict[str, Any]:
    (choice,) = [c for c in preview["choices"] if c["choice_id"] == choice_id]
    return choice


def _declining_displaced(workspace: Workspace, origin: str, checkpoint: str) -> dict[str, Any]:
    """Pull ``checkpoint`` answering `workspace` on every addition of a unit an
    alignment displaced (named `<unit id>@<side>`); the preview applied."""
    preview = workspace.pull_preview(origin, checkpoint)
    answers = {
        choice["choice_id"]: "workspace"
        for choice in preview["choices"]
        if choice["kind"] == "addition" and "@" in choice["choice_id"]
    }
    assert answers, preview["choices"]
    applied = workspace.apply(origin, preview, answers)
    assert applied["ok"] is True and applied.get("applied") is True, applied
    return preview


def _row(workspace: Workspace, origin: str, source: str) -> dict[str, Any]:
    (row,) = [
        row for row in workspace.draft(origin)["pending_sources"] if row["source"] == source
    ]
    return row


def _substitutions(row: dict[str, Any]) -> set[tuple[str, str]]:
    return {
        (substitution["from"], substitution["to"])
        for unit in row["units"]
        for substitution in unit.get("substitutions", ())
    }


def _entry_substitutions(folder, checkpoint: str, source: str) -> set[tuple[str, str]]:
    manifest = OriginStore(folder).read_checkpoint(checkpoint).manifest
    (entry,) = [entry for entry in manifest.provenance if entry.source == source]
    return {
        (event.source_ref, str(event.local_ref))
        for disposition in entry.units
        for event in disposition.events
        if event.kind == "substitution"
    }


def _held(folder, workspace: Workspace, origin: str, checkpoint: str) -> dict[str, set[tuple[str, str]]]:
    draft = bookkeeping.read_draft(workspace.store, origin)
    return {
        source: {(event.source_ref, str(event.local_ref)) for event in events}
        for source, events in lineage_substitutions(OriginStore(folder), draft, checkpoint).items()
    }


def test_a_file_record_makes_the_target_of_a_rename_a_substitutions_target(
    scenario: Scenario,
) -> None:
    """Fay publishes F with y. Dan, holding his own y, keeps both of Fay's
    (`F.y → y_F8`) and publishes D. Ada moves to F and pulls D: D's copy of
    Fay's y aligns onto her y (`D.y_F8 → y`), D's own y is displaced and she
    declines it. Wes, holding his own y, publishes the root P. Ada keeps both of
    Wes's y (`P.y → y_P8`) and publishes E, whose y is the target of `D.y_F8 →
    y`. Wes pulls E: E's copy of his y aligns onto his y and E's own y is
    displaced; he declines it. His row holds `E.y_P8 → y` under the unit `y_P8`
    and E's y's own unit `rejected`, with no substitution from E's y. Wes
    publishes Q, which holds D's copy of Fay's y as Q's y."""
    fay, dan, ada, wes = scenario.workspaces_for("Fay", "Dan", "Ada", "Wes")
    folder = scenario.folder("group")
    origin = fay.create_origin(folder, label="Group", audience="collaborators")
    for workspace in (dan, ada, wes):
        assert workspace.attach(folder) == origin
    fay.write(Y, "Fay's y\n")
    f = fay.push(origin)
    dan.write(Y, "Dan's y\n")
    dan.pull(origin, f, {f"unit:research_file:{_file(Y)}": "keep_both"})
    d = dan.push(origin)
    dans_copy = f"write-up/y_{f[:8]}.tex"
    assert _entry_substitutions(folder, d, f) == {(_file(Y), _file(dans_copy))}

    ada.move_base(origin, f)
    _declining_displaced(ada, origin, d)
    assert _substitutions(_row(ada, origin, d)) == {(_file(dans_copy), _file(Y))}
    wes.write(Y, "Wes's y\n")
    p = wes.push(origin)
    ada.pull(origin, p, {f"unit:research_file:{_file(Y)}": "keep_both"})
    e = ada.push(origin)
    adas_copy = f"write-up/y_{p[:8]}.tex"
    assert _entry_substitutions(folder, e, d) == {(_file(dans_copy), _file(Y))}
    assert _entry_substitutions(folder, e, p) == {(_file(Y), _file(adas_copy))}

    _declining_displaced(wes, origin, e)
    row = _row(wes, origin, e)
    assert _substitutions(row) == {(_file(adas_copy), _file(Y))}
    assert {"family": "research_file", "id": _file(Y), "disposition": "rejected"} in identities(row["units"])
    assert (wes.root / Y).read_text() == "Wes's y\n"
    q = wes.push(origin)

    assert _held(folder, dan, origin, q) == {d: {(_file(dans_copy), _file(Y))}}


def test_a_graph_record_makes_the_target_of_a_rename_a_substitutions_target(
    scenario: Scenario,
) -> None:
    """Through two origins. In the group's: Ada publishes O with A; Carl
    revises A (C); Ada, with her own reading, keeps both of Carl's (`C.A →
    A_c`). In a second origin Ada shares with Wes: Ada publishes X1, Wes moves
    to it and revises A_c, then attaches the group's origin and publishes P, a
    root there. Ada keeps both of P's A_c (`P.A_c → w`) and publishes E, whose
    A_c is the target of `C.A → A_c`. Wes pulls E: E's w aligns onto his A_c,
    E's own A_c is displaced, and he declines it; he publishes Q. Q holds C's A
    as its A_c, so Carl's Pull of Q offers Wes's revision as an update of his
    A: E's A_c is held under its own identity, which Wes's A_c is."""
    ada, carl, wes = scenario.workspaces_for("Ada", "Carl", "Wes")
    group, second = scenario.folder("group"), scenario.folder("ada-and-wes")
    origin = ada.create_origin(group, label="Group", audience="collaborators")
    other = ada.create_origin(second, label="Ada and Wes", audience="collaborators")
    assert carl.attach(group) == origin
    goal = ada.goal("G")
    a = ada.node("A", "A0", goal)
    o = ada.push(origin)
    carl.move_base(origin, o)
    carl.node("A", "Carl's A", goal, update=True)
    c = carl.push(origin)
    ada.node("A", "Ada's A", goal, update=True)
    ada.pull(origin, c, {f"unit:node:{a}": "keep_both"})
    (a_c,) = [row["uid"] for row in ada.nodes().values() if row["content"] == "Carl's A"]

    x1 = ada.push(other)
    assert wes.attach(second) == other
    wes.move_base(other, x1)
    wes.node(wes.label_of(a_c), "Carl's A, revised by Wes", goal, update=True)
    assert wes.attach(group) == origin
    p = wes.push(origin)
    preview = ada.pull_preview(origin, p)
    assert preview["unresolved"] == [f"unit:node:{a_c}"]
    applied = ada.apply(origin, preview, {f"unit:node:{a_c}": "keep_both"})
    assert applied["ok"] is True and applied.get("applied") is True, applied
    (w,) = [
        row["uid"] for row in ada.nodes().values()
        if row["content"] == "Carl's A, revised by Wes"
    ]
    e = ada.push(origin)
    assert _entry_substitutions(group, e, c) == {(a, a_c)}
    assert _entry_substitutions(group, e, p) == {(a_c, w)}

    _declining_displaced(wes, origin, e)
    assert _substitutions(_row(wes, origin, e)) == {(w, a_c)}
    q = wes.push(origin)

    assert _held(group, carl, origin, q) == {c: {(a, a_c)}}
    preview = carl.pull_preview(origin, q)
    assert preview["unresolved"] == []
    assert _choice(preview, f"unit:node:{a}")["kind"] == "update"
    assert preview["plan"]["writes"][f"node:{a}"]["content"] == "Carl's A, revised by Wes"


def test_a_declined_displaced_copy_leaves_its_identity_a_substitutions_target(
    scenario: Scenario,
) -> None:
    """One origin, graph units. Ada keeps both of Bob's reading of A (`B1.A →
    A′`) and publishes P. Bob pulls P: P's A′ aligns onto his A and P's own A,
    Ada's reading, is displaced; he declines it. His row holds `P.A′ → A` and
    nothing about P's A."""
    ada, bob = scenario.workspaces_for("Ada", "Bob")
    folder = scenario.folder("group")
    origin = ada.create_origin(folder, label="Group", audience="collaborators")
    assert bob.attach(folder) == origin
    goal = ada.goal("G")
    a = ada.node("A", "A0", goal)
    bob.move_base(origin, ada.push(origin))
    bob.node("A", "Bob's A", goal, update=True)
    b1 = bob.push(origin)
    ada.node("A", "Ada's A", goal, update=True)
    ada.pull(origin, b1, {f"unit:node:{a}": "keep_both"})
    (kept,) = [row["uid"] for row in ada.nodes().values() if row["content"] == "Bob's A"]
    p = ada.push(origin)

    _declining_displaced(bob, origin, p)

    assert _substitutions(_row(bob, origin, p)) == {(kept, a)}
    assert {row["content"] for row in bob.nodes().values()} == {"Bob's A"}


def test_a_revision_reaches_the_file_a_kept_copy_was_aligned_back_onto(
    scenario: Scenario,
) -> None:
    """Dan keeps both of Fay's y (`F.y → y_F8`, under the unit y) and publishes
    D. Ada moves to F and pulls D: D's copy aligns back onto her y (`D.y_F8 →
    y`, under the unit y_F8), and she publishes. The workspace holds F's y as
    y, so Fay's revision of y is an update of it (sharing.md § `history.py`: a
    record that decides the member's unit holds a member it substitutes under
    the substitution's `local_ref`)."""
    fay, dan, ada = scenario.workspaces_for("Fay", "Dan", "Ada")
    folder = scenario.folder("group")
    origin = fay.create_origin(folder, label="Group", audience="collaborators")
    for workspace in (dan, ada):
        assert workspace.attach(folder) == origin
    fay.write(Y, "Fay's y\n")
    f = fay.push(origin)
    dan.write(Y, "Dan's y\n")
    dan.pull(origin, f, {f"unit:research_file:{_file(Y)}": "keep_both"})
    d = dan.push(origin)
    ada.move_base(origin, f)
    _declining_displaced(ada, origin, d)
    ada.push(origin)
    fay.write(Y, "Fay's y, revised\n")
    f2 = fay.push(origin)

    preview = ada.pull_preview(origin, f2)

    assert preview["unresolved"] == []
    assert _choice(preview, f"unit:research_file:{_file(Y)}")["kind"] == "update"

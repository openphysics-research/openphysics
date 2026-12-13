"""Reconciliation answers installed through the real operations (sharing.md § Reconciliation).

Every scenario runs through workspaces sharing one origin folder: a Push
through `publish.py`, and a Pull or Move Base preview built, answered and
installed through `operations.py`, so what a plan decides is what the
workspace holds afterwards.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.sharing import operations
from openphysics.sharing.canonical import file_unit_id
from openphysics.sharing.reconcile import apply_choices
from openphysics.sharing.types import FileAnchor
from openphysics.store.product_judgments import Product

from install_lab import Share, edges, node_rows
from sharing_lab import goal, node, paper, uid, write

pytestmark = pytest.mark.explicit_node_target


def _verdicts(store) -> dict[str, str]:
    with store.read_transaction() as connection:
        rows = connection.execute("SELECT judgment_id, verdict FROM product_judgments").fetchall()
    return {str(row["judgment_id"]): str(row["verdict"]) for row in rows}


def _judge_note(store, row, goal_id: str, verdict: str) -> str:
    note = f"literature/{row['folder']}/read.md"
    return store.judge_product(
        product_kind="file",
        product_ref=note,
        hash=store.live_product_hash(Product(kind="file", ref=note)),
        critic_role_set="writer-critic",
        verdict=verdict,
        feedback="f",
        round=0,
        target_id=goal_id,
        revision=0,
    )["judgment_id"]


# --- a verdict whose literature entry the scope omits -------------------------


def test_a_move_base_keeps_a_local_verdict_on_a_note_the_scope_omits(tmp_path: Path) -> None:
    """A Collaborators origin never carries restricted literature, so a local
    verdict on a do-not-build paper's note is carried with its round's Goal and
    kept, as one on a buildable paper's note is."""
    share = Share(tmp_path)
    ours = share.workspace("ours")
    g = goal(ours, "G")
    restricted = paper(ours, {"doi": "10.1/r"}, build_policy="do_not_build", note="restricted read")
    buildable = paper(ours, {"doi": "10.1/o"}, note="open read")
    earlier = _judge_note(ours, restricted, g, "WARNING")
    base = share.push(ours)
    theirs = share.workspace("theirs")
    share.move_base(theirs, base)
    goal(theirs, "Other")
    target = share.push(theirs)
    local = _judge_note(ours, restricted, g, "NOISSUE")
    control = _judge_note(ours, buildable, g, "MINOR")

    preview = share.preview_move_base(ours, target)

    assert preview.plan.unresolved == ()
    assert [ref for ref in preview.plan.deletions if ref.family == "product_judgment"] == []
    assert operations.apply_preview(ours, ours.paths, preview) is None
    assert {earlier, local, control} <= set(_verdicts(ours))


# --- support answers in a Move Base ------------------------------------------


def _support_across_a_move_base(tmp_path: Path, route: str):
    """The base holds A in G1 (and D in G2); the target adds B in G2 depending on
    A; the workspace deleted A. On the `carried` route the workspace also edited
    D, so G2 is carried and B arrives as local work; on the `adopted` route B is
    the target's outright."""
    share = Share(tmp_path)
    ours = share.workspace("ours")
    g1, g2 = goal(ours, "G1"), goal(ours, "G2")
    node(ours, "A", "a", g1)
    node(ours, "D", "d", g2)
    base = share.push(ours)
    theirs = share.workspace("theirs")
    share.move_base(theirs, base)
    node(theirs, "B", "b", g2, dependencies=["A"])
    target = share.push(theirs)
    a = uid(ours, "A")
    ours.delete_node(label="A", actor="human")
    if route == "carried":
        node(ours, "D", "d2", g2, update=True)
    preview = share.preview_move_base(ours, target)
    b = uid(theirs, "B")
    return share, ours, preview, a, b


@pytest.mark.parametrize("route", ["adopted", "carried"])
def test_an_include_answer_in_a_move_base_keeps_the_removed_unit_and_installs(
    tmp_path: Path, route: str
) -> None:
    """`include` of the unit the workspace removed decides its removal
    `kept_flagged`: the removal is offered no more, the target's copy is taken
    with the removal's concern, and the answered plan installs."""
    share, ours, preview, a, b = _support_across_a_move_base(tmp_path, route)
    support = f"support:node:{b}:node:{a}"
    assert preview.plan.choices[support].selected is None
    assert f"removal:node:{a}" in preview.plan.choices

    answered = apply_choices(preview.plan, {support: "include"})
    assert answered.unresolved == ()
    assert f"removal:node:{a}" not in answered.choices
    assert answered.choices[support].selected == "include"
    assert [(event.source_ref, event.decision) for event in answered.removals] == [
        (a, "kept_flagged")
    ]
    assert answered.writes[f"node_assessment:{a}"]["concern"]

    assert operations.apply_preview(ours, ours.paths, preview, {support: "include"}) is None
    rows = node_rows(ours)
    assert {"A", "B"} <= set(rows) and rows["A"]["flagged"]
    assert ("B", "A") in edges(ours)


@pytest.mark.parametrize("route", ["adopted", "carried"])
def test_an_exclude_answer_in_a_move_base_leaves_the_target_unit_out_and_installs(
    tmp_path: Path, route: str
) -> None:
    """`exclude` of the unit the target brings leaves it as the workspace holds
    it, absent here; the removal stands and the answered plan installs."""
    share, ours, preview, a, b = _support_across_a_move_base(tmp_path, route)
    support = f"support:node:{b}:node:{a}"

    answered = apply_choices(preview.plan, {support: "exclude"})
    assert answered.unresolved == ()
    assert f"node:{b}" not in answered.writes and f"node:{a}" not in answered.writes
    assert answered.choices[f"removal:node:{a}"].selected == "deleted"

    assert operations.apply_preview(ours, ours.paths, preview, {support: "exclude"}) is None
    assert {"A", "B"}.isdisjoint(node_rows(ours))


# --- a Revisit re-opening a keep-both -----------------------------------------


def _evidence(store) -> dict[str, dict[str, str | None]]:
    """Each annotation, review judgment and flag event, with the uid of the node it names."""
    tables = {
        "annotation": ("node_annotations", "uid"),
        "judgment": ("node_review_judgments", "judgment_id"),
        "flag": ("flag_history", "uid"),
    }
    found: dict[str, dict[str, str | None]] = {}
    with store.read_transaction() as connection:
        for kind, (table, key) in tables.items():
            rows = connection.execute(
                f"SELECT e.{key} AS id, n.uid AS node FROM {table} e "
                "LEFT JOIN nodes n ON n.node_id = e.node_id"
            ).fetchall()
            found[kind] = {str(row["id"]): row["node"] for row in rows}
    return found


def _kept_both_with_evidence(tmp_path: Path):
    """Bob edits X and annotates, judges and flags it, then pushes R; Ada edits
    X and keeps both at her Pull of R, so Bob's reading and his evidence sit on
    the kept copy. Answers the share, Ada's workspace, R, X's uid, the kept
    copy's uid and Bob's evidence ids."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    node(theirs, "X", "x0", g)
    node(theirs, "Y", "y0", g)
    first = share.push(theirs)
    ours = share.workspace("ours")
    share.pull(ours, first)
    before = _evidence(theirs)
    node(theirs, "X", "x theirs", g, update=True)
    theirs.annotate_node(label="X", content="Bob's note", actor="human")
    theirs.judge_node(label="X", verdict="NOISSUE", feedback="stands", role_set="reviewer", actor="agent")
    theirs.flag_node(label="X", reason="check the limit", actor="human")
    bob = {
        kind: next(iter(set(ids) - set(before[kind])))
        for kind, ids in _evidence(theirs).items()
    }
    pulled = share.push(theirs)
    node(ours, "X", "x ours", g, update=True)
    x = uid(ours, "X")
    share.pull(ours, pulled, {f"unit:node:{x}": "keep_both"})
    (copy,) = [row["uid"] for label, row in node_rows(ours).items() if label.startswith("X_")]
    return share, ours, pulled, x, copy, bob


def _substitutions(share, store, checkpoint: str) -> set[tuple[str, str]]:
    (row,) = [row for row in share.draft(store).pending_sources if row.source_checkpoint == checkpoint]
    return {
        (event.source_ref, event.local_ref)
        for unit in row.units
        for event in unit.events
        if event.kind == "substitution"
    }


def test_keeping_both_again_leaves_an_edited_reviewed_kept_copy_as_it_stands(
    tmp_path: Path,
) -> None:
    """R41: a Revisit answered `keep_both` keeps both copies and the identity
    events as they are, so Ada's edit and review of the kept copy survive."""
    share, ours, pulled, x, copy, _ = _kept_both_with_evidence(tmp_path)
    label = next(label for label, row in node_rows(ours).items() if row["uid"] == copy)
    node(ours, label, "x theirs, edited by Ada", _goal_of(ours, x), update=True)
    ours.judge_node(label=label, verdict="NOISSUE", feedback="stands", role_set="reviewer", actor="agent")
    held = node_rows(ours)[label]
    assert held["review_state"] == "local_verified"
    recorded = _substitutions(share, ours, pulled)

    preview = share.preview_pull(ours, pulled, revisit=True)
    assert preview.plan.unresolved == (f"unit:node:{x}",)
    answered = apply_choices(preview.plan, {f"unit:node:{x}": "keep_both"})
    assert [key for key in answered.writes if copy in key] == []

    assert operations.apply_preview(
        ours, ours.paths, preview, {f"unit:node:{x}": "keep_both"}
    ) is None
    assert node_rows(ours)[label] == held
    assert node_rows(ours)["X"]["content"] == "x ours"
    assert _substitutions(share, ours, pulled) == recorded


def test_keeping_both_again_leaves_an_edited_kept_file_at_its_kept_path(tmp_path: Path) -> None:
    """R41 for a file: the kept file keeps its path and Ada's edit, no third copy
    is written, and the recorded substitution still names the kept path."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    write(theirs, "write-up/intro.tex", "draft")
    first = share.push(theirs)
    ours = share.workspace("ours")
    share.pull(ours, first)
    write(theirs, "write-up/intro.tex", "their intro")
    pulled = share.push(theirs)
    write(ours, "write-up/intro.tex", "my intro")
    unit = f"unit:research_file:{file_unit_id(FileAnchor(kind='project'), 'write-up/intro.tex')}"
    share.pull(ours, pulled, {unit: "keep_both"})
    kept = f"write-up/intro_{pulled[:8]}.tex"
    write(ours, kept, "their intro, edited by Ada")
    recorded = _substitutions(share, ours, pulled)

    preview = share.preview_pull(ours, pulled, revisit=True)
    assert preview.plan.unresolved == (unit,)
    assert operations.apply_preview(ours, ours.paths, preview, {unit: "keep_both"}) is None

    written = sorted(path.name for path in (ours.paths.root / "write-up").iterdir())
    assert written == ["intro.tex", f"intro_{pulled[:8]}.tex"]
    assert (ours.paths.root / kept).read_text(encoding="utf-8") == "their intro, edited by Ada"
    assert _substitutions(share, ours, pulled) == recorded


@pytest.mark.parametrize("answer", ["keep_both", "incoming", "workspace"])
def test_a_revisit_decides_the_incoming_evidence_with_the_node(tmp_path: Path, answer: str) -> None:
    """The evidence Bob recorded about X, which Ada holds on the kept copy, is
    offered with X alone and follows its one decision: it stays on the kept copy
    when both are kept, moves to X with Bob's reading, and goes with the copy
    when Ada keeps her own reading, Bob's flag event excepted, which stays on X,
    the node the result holds."""
    share, ours, pulled, x, copy, bob = _kept_both_with_evidence(tmp_path)
    assert {kind: _evidence(ours)[kind][bob[kind]] for kind in bob} == {
        "annotation": copy, "judgment": copy, "flag": copy,
    }

    preview = share.preview_pull(ours, pulled, revisit=True)
    assert preview.plan.unresolved == (f"unit:node:{x}",)
    side = preview.plan.sources[0]
    chosen = side if answer == "incoming" else answer
    assert operations.apply_preview(ours, ours.paths, preview, {f"unit:node:{x}": chosen}) is None

    evidence = _evidence(ours)
    held = {kind: evidence[kind].get(bob[kind], "gone") for kind in bob}
    rows = {row["uid"]: row["content"] for row in node_rows(ours).values()}
    if answer == "keep_both":
        assert rows[x] == "x ours" and rows[copy] == "x theirs"
        assert held == {"annotation": copy, "judgment": copy, "flag": copy}
    elif answer == "incoming":
        assert rows[x] == "x theirs" and copy not in rows
        assert held == {"annotation": x, "judgment": x, "flag": x}
    else:
        assert rows[x] == "x ours" and copy not in rows
        assert held == {"annotation": "gone", "judgment": "gone", "flag": x}


def _goal_of(store, uid_: str) -> str:
    with store.read_transaction() as connection:
        return str(connection.execute("SELECT target_id FROM nodes WHERE uid = ?", (uid_,)).fetchone()[0])

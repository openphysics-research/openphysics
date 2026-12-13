"""A verified node's deletion crosses a Pull as any node's removal does.

One side repair-deletes a verified node with a verified and a provisional
dependent and pushes. The other side's Pull offers the removal as a choice
(a Pull never deletes by default), and answered `deleted` it leaves the node
gone and the direct dependents as the first side has them: provisional,
unreviewed, flagged, their edge to it removed (sharing.md §"Keep-both,
removals and support"). Answered `kept_flagged` it keeps the node, flagged,
with the same dependents and nothing depending on it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openphysics.sharing import operations
from openphysics.sharing.reconcile import apply_choices

from install_lab import Share, edges, node_rows, verify
from sharing_lab import goal, node, uid


def _emit(store, target, dependencies, *, content="draft"):
    return store.store_prenode(
        label_stem="live", description="live", content=content,
        dependencies=dependencies, target=target, actor="human",
    ).draft.draft_handle


def _draft_state(store, handle):
    with store.read_transaction() as conn:
        (declared,) = conn.execute(
            "SELECT declared_dependencies FROM draft_handles WHERE draft_handle = ?", (handle,),
        ).fetchone()
    draft = store.get_prenode(handle)
    return draft.dependencies, json.loads(declared), draft.repair_deleted_dependencies


def _direct_dependents(store) -> dict[str, tuple]:
    rows = node_rows(store)
    return {
        label: (rows[label]["status"], rows[label]["review_state"], rows[label]["flagged"],
                rows[label]["flag_reason"])
        for label in ("DV", "DP")
    }


def _pulled_deletion(tmp_path: Path):
    """Both sides hold `V` verified with `DV` verified and `DP` provisional on
    it; then `theirs` repair-deletes `V`, and `ours` previews the Pull."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    node(theirs, "V", "v0", g)
    node(theirs, "DV", "dv0", g, dependencies=["V"])
    node(theirs, "DP", "dp0", g, dependencies=["V"])
    verify(theirs, "V")
    verify(theirs, "DV")
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    v = uid(ours, "V")
    assert node_rows(ours)["V"]["status"] == "verified"
    assert node_rows(ours)["DV"]["status"] == "verified"

    theirs.delete_node(label="V", actor="human", repair=True)
    return theirs, ours, v, share.preview_pull(ours, share.push(theirs))


def test_a_pulled_verified_deletion_answered_kept_keeps_the_node_flagged_and_alone(
    tmp_path: Path,
) -> None:
    """Answered `kept_flagged`, the node stays, takes a direct concern and is no
    longer verified; its dependents arrive as the first side has them, so
    nothing depends on it."""
    theirs, ours, v, preview = _pulled_deletion(tmp_path)

    assert operations.apply_preview(ours, ours.paths, preview, {f"removal:node:{v}": "kept_flagged"}) is None

    kept = node_rows(ours)["V"]
    assert (kept["status"], kept["flagged"]) == ("provisional", 1)
    assert kept["flag_reason"].startswith("sharing kept this node")
    assert "V" not in node_rows(theirs)
    assert edges(ours) == edges(theirs) == set()
    assert _direct_dependents(ours) == _direct_dependents(theirs) == {
        "DV": ("provisional", "unreviewed", 1, "upstream deleted: V"),
        "DP": ("provisional", "unreviewed", 1, "upstream deleted: V"),
    }


def test_a_pulled_verified_deletion_answered_deleted_leaves_both_sides_equal(
    tmp_path: Path,
) -> None:
    theirs, ours, v, preview = _pulled_deletion(tmp_path)

    choice = preview.plan.choices[f"removal:node:{v}"]
    assert choice.selected is None
    assert set(choice.options) >= {"kept_flagged", "deleted"}
    assert operations.apply_preview(ours, ours.paths, preview, {f"removal:node:{v}": "deleted"}) is None

    assert "V" not in node_rows(ours)
    assert edges(ours) == edges(theirs) == set()
    assert _direct_dependents(ours) == _direct_dependents(theirs) == {
        "DV": ("provisional", "unreviewed", 1, "upstream deleted: V"),
        "DP": ("provisional", "unreviewed", 1, "upstream deleted: V"),
    }


def test_a_pulled_deletion_updates_a_retained_open_drafts_declaration(tmp_path: Path) -> None:
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    target = goal(theirs, "Goal")
    node(theirs, "V", "v", target)
    verify(theirs, "V")
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    handle = ours.store_prenode(
        label_stem="live", description="live", content="draft",
        dependencies=["V"], target=target, actor="human",
    ).draft.draft_handle
    v = uid(ours, "V")
    theirs.delete_node(label="V", actor="human")

    share.pull(ours, share.push(theirs), {f"removal:node:{v}": "deleted"})

    assert edges(ours) == set()
    with ours.read_transaction() as conn:
        (declared,) = conn.execute(
            "SELECT declared_dependencies FROM draft_handles WHERE draft_handle = ?", (handle,),
        ).fetchone()
    assert json.loads(declared) == []
    assert ours.get_prenode(handle).repair_deleted_dependencies == ["V"]


def test_a_stage_write_cannot_restore_an_input_removed_by_the_same_pull(tmp_path: Path) -> None:
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    target = goal(theirs, "Goal")
    removed = node(theirs, "V", "v", target)
    node(theirs, "K", "k", target)
    handle = _emit(theirs, target, ["K"])
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    _emit(ours, target, ["K", "V"])
    theirs.store_node(
        label="RESULT", description="product", content="result", draft_handle=handle,
        actor="human", override_review=True, variables_introduced=[], variables_used=[], assumptions=[],
    )
    theirs.delete_node(label="V", actor="human")

    checkpoint = share.push(theirs)
    share.pull(ours, checkpoint, {f"removal:node:{removed}": "deleted"})

    assert _draft_state(ours, handle) == (["K"], ["K"], ["V"])
    assert ours.get_prenode(handle).target_labels == ["RESULT"]
    assert share.pull(ours, checkpoint).noop
    witness = share.workspace("witness")
    share.pull(witness, share.push(ours))
    assert _draft_state(witness, handle) == (["K"], ["K"], ["V"])


def test_a_repaired_declaration_uses_the_surviving_inputs_final_label(tmp_path: Path) -> None:
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    target = goal(theirs, "Goal")
    removed = node(theirs, "V", "v", target)
    node(theirs, "OLD_NAME", "k", target)
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    handle = _emit(ours, target, ["v", "old name"])
    theirs.delete_node(label="V", actor="human")
    theirs.patch_config("workflow.labels_locked", False)
    theirs.rename_node(label="OLD_NAME", new_label="NEW_NAME", actor="human")

    share.pull(ours, share.push(theirs), {f"removal:node:{removed}": "deleted"})

    assert _draft_state(ours, handle) == (["NEW_NAME"], ["NEW_NAME"], ["V"])


@pytest.mark.parametrize(("statement", "removal", "keep_relationship"), [
    ("workspace", "deleted", False),
    ("incoming", "deleted", False),
    ("keep_both", "deleted", False),
    ("keep_both", "kept_flagged", False),
    ("keep_both", "kept_flagged", True),
    ("incoming", "kept_flagged", True),
])
def test_each_kept_draft_reads_its_own_edges_and_repair(
    tmp_path: Path, statement: str, removal: str, keep_relationship: bool,
) -> None:
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    target = goal(theirs, "Goal")
    removed = node(theirs, "V", "v", target)
    node(theirs, "K", "k", target)
    handle = _emit(theirs, target, ["V", "K"])
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    original_uid = uid(ours, handle)
    node(ours, "Z", "z", target)
    _emit(ours, target, ["V", "K", "Z"], content="ours")
    _emit(theirs, target, ["V", "K"], content="theirs")
    theirs.delete_node(label="V", actor="human", repair=True)
    checkpoint = share.push(theirs)
    preview = share.preview_pull(ours, checkpoint)
    node_choice = f"unit:node:{original_uid}"
    incoming = next(option for option in preview.plan.choices[node_choice].options if option.startswith("origin-"))
    answers = {
        f"removal:node:{removed}": removal,
        node_choice: incoming if statement == "incoming" else statement,
    }
    selected = apply_choices(preview.plan, answers)
    for key in selected.unresolved:
        assert key.endswith(":declared_dependencies")
        answers[key] = incoming if statement == "incoming" else "workspace"
    if keep_relationship:
        (relationship,) = [
            key for key in selected.choices if key.startswith(f"relationship:node:{original_uid}:")
        ]
        answers[relationship] = "workspace"

    assert operations.apply_preview(ours, ours.paths, preview, answers) is None

    assert uid(ours, handle) == original_uid
    dependencies, declared, losses = _draft_state(ours, handle)
    assert dependencies == (["K", "V", "Z"] if keep_relationship else ["K", "Z"])
    assert losses == ([] if keep_relationship else ["V"])
    if keep_relationship:
        assert sorted(declared) == dependencies
    else:
        assert declared == dependencies
    assert ours.get_prenode(handle).content == ("theirs" if statement == "incoming" else "ours")
    if statement == "keep_both":
        (copy,) = [draft for draft in ours.list_drafts() if draft.draft_handle != handle]
        assert copy.content == "theirs"
        assert _draft_state(ours, copy.draft_handle) == (["K"], ["K"], ["V"])
    assert share.pull(ours, checkpoint).noop

"""A prenode verdict holds the Stage it was cast on by `uid` (ruling R56).

Its published `product_ref` follows that Stage and reads null once the Stage is
gone, whichever Stage takes the handle later (data-model.md §"Published Unit
Families" / `product_judgment`); the closure carries it by the same Stage
(sharing.md §"Complete-Goal closure"); and the Stage helper gives every verdict
whose Stage is here the handle that Stage carries (§"Bulk helpers and their
order"). A handle is freed by the target delete, which removes an abandoned
Stage with its husk, and by an install's result that deletes a Stage: F10's
review, L1, reproduced here locally, at the helpers, and through a Pull.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openphysics.sharing.closure import contribution_closure
from openphysics.sharing.families import family_for
from openphysics.sharing.types import CaptureContext, UnitRef
from openphysics.store import OpenPhysicsStore, ensure_project

from install_lab import Share
from sharing_lab import goal


def _stage(store: OpenPhysicsStore, target: str, stem: str, content: str = "c") -> tuple[str, str]:
    """An open prenode and its Stage under ``target``: ``(handle, Stage uid)``."""
    handle = store.store_prenode(
        label_stem=stem, description="d", content=content, target=target,
        role_set="calculator", actor="agent",
    ).draft.draft_handle
    ((uid,),) = _rows(store, "SELECT uid FROM draft_handles WHERE draft_handle = ?", handle)
    return handle, uid


def _judge(store: OpenPhysicsStore, handle: str, target: str) -> str:
    """A closed-round Critic verdict on the prenode behind ``handle``; its id."""
    return store.judge_product(
        product_kind="prenode", product_ref=handle, hash=store.prenode_live_hash(handle),
        critic_role_set="calculator-critic", verdict="FATAL", feedback="wrong",
        round=0, target_id=target, revision=0,
    )["judgment_id"]


def _rows(store: OpenPhysicsStore, sql: str, *args: Any) -> list[tuple]:
    with store.read_transaction() as conn:
        return [tuple(row) for row in conn.execute(sql, args)]


def _published(store: OpenPhysicsStore, family: str, unit_id: str) -> dict[str, Any]:
    context = CaptureContext(store=store, paths=store.paths)
    return dict(family_for(family).serialize(context, unit_id))


def _row(store: OpenPhysicsStore, family: str, payload: dict[str, Any]) -> Any:
    return family_for(family).deserialize(payload)


def _revision(store: OpenPhysicsStore, key: str) -> int:
    return int(store.get_project_state_revision_snapshot()[key]["revision"])


def _goals_carried(store: OpenPhysicsStore, judgment_id: str) -> set[str]:
    context = CaptureContext(store=store, paths=store.paths)
    return {
        unit.unit_id
        for unit in contribution_closure(context, [UnitRef("product_judgment", judgment_id)])
        if unit.family == "goal"
    }


def test_a_verdict_on_a_deleted_stage_publishes_null_after_another_stage_takes_its_handle(
    tmp_path: Path,
) -> None:
    """The target delete removes the abandoned Stage and its husk, freeing the
    handle; a prenode emitted under another Goal takes it. The old verdict
    still says what it was cast against, and names no Stage: neither the new
    one nor the new one's Goal in the closure."""
    store = ensure_project(tmp_path / "project")
    first_goal = goal(store, "G1")
    handle, first = _stage(store, first_goal, "entropy bound", "old content")
    verdict = _judge(store, handle, first_goal)
    assert _published(store, "product_judgment", verdict)["product_ref"] == first
    store.mark_draft_resolved(draft_handle=handle, resolution_state="abandoned", note="n", actor="human")
    assert store.target_delete(first_goal, actor="human")["deleted"]

    second_goal = goal(store, "G2")
    again, second = _stage(store, second_goal, "entropy bound", "new content")
    assert again == handle and second != first
    fresh = _judge(store, again, second_goal)

    old = _published(store, "product_judgment", verdict)
    assert old["product_ref"] is None
    assert old["product_ref_snapshot"] == handle
    assert _rows(store, "SELECT stage_uid FROM product_judgments WHERE judgment_id = ?", verdict) == [(first,)]
    assert _published(store, "product_judgment", fresh)["product_ref"] == second
    assert second_goal not in _goals_carried(store, verdict)
    assert second_goal in _goals_carried(store, fresh)


def test_an_install_deleting_a_stage_and_writing_another_under_its_handle_rebinds_no_verdict(
    tmp_path: Path,
) -> None:
    """The helpers of one install: the result drops the held Stage and writes
    another Stage under the handle it held. The verdict cast on the first keeps
    its handle and names no Stage; nothing it publishes moved, so `briefs`
    stays."""
    store = ensure_project(tmp_path / "project")
    target = goal(store, "G")
    handle, first = _stage(store, target, "entropy bound")
    verdict = _judge(store, handle, target)
    other = {**_published(store, "stage", first), "uid": "stage-00000000000000f2"}
    briefs = _revision(store, "briefs")

    with store.atomic_write_batch():
        store.delete_shared_stages([first])
        store.apply_shared_stages([_row(store, "stage", other)])

    assert _rows(store, "SELECT uid, draft_handle FROM draft_handles") == [(other["uid"], handle)]
    published = _published(store, "product_judgment", verdict)
    assert published["product_ref"] is None
    assert published["product_ref_snapshot"] == handle
    assert _revision(store, "briefs") == briefs


def test_a_pull_that_deletes_a_stage_and_writes_another_under_its_handle_rebinds_no_verdict(
    tmp_path: Path,
) -> None:
    """The record's Pull: our Critic judges the collaborator's Stage; they
    abandon it, delete its Goal and emit the same stem under another Goal; our
    Pull deletes the first Stage and writes the second under the same handle.
    Our verdict was cast on the first and publishes it no longer, never the
    second."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    first_goal = goal(theirs, "G1")
    handle, first = _stage(theirs, first_goal, "entropy bound", "old")
    ours = share.workspace("ours")
    share.pull(ours, share.push(theirs))
    verdict = _judge(ours, handle, first_goal)
    assert _published(ours, "product_judgment", verdict)["product_ref"] == first

    theirs.mark_draft_resolved(draft_handle=handle, resolution_state="abandoned", note="n", actor="human")
    theirs.target_delete(first_goal, actor="human")
    again, second = _stage(theirs, goal(theirs, "G2"), "entropy bound", "new")
    assert again == handle
    share.pull(ours, share.push(theirs), {f"removal:goal:{first_goal}": "deleted"})

    assert _rows(ours, "SELECT uid, draft_handle FROM draft_handles") == [(second, handle)]
    published = _published(ours, "product_judgment", verdict)
    assert published["product_ref"] is None
    assert published["product_ref_snapshot"] == handle


def test_a_verdict_installed_before_its_stage_follows_the_stage_when_it_arrives(
    tmp_path: Path,
) -> None:
    """A verdict whose Stage this workspace does not hold records the Stage's
    `uid` all the same, names the handle it was cast against, and publishes no
    Stage. When the Stage arrives, under the handle this workspace gives it, the
    verdict is that Stage's and carries its handle, which moves `briefs`."""
    source = ensure_project(tmp_path / "source")
    target = goal(source, "G")
    handle, uid = _stage(source, target, "entropy bound")
    verdict = _judge(source, handle, target)
    destination = ensure_project(tmp_path / "destination")

    destination.apply_shared_product_judgments(
        [_row(destination, "product_judgment", _published(source, "product_judgment", verdict))]
    )
    assert _rows(destination, "SELECT product_ref, stage_uid FROM product_judgments") == [(handle, uid)]
    assert _published(destination, "product_judgment", verdict)["product_ref"] is None

    briefs = _revision(destination, "briefs")
    destination.apply_shared_goals([_row(destination, "goal", _published(source, "goal", target))])
    destination.apply_shared_stages(
        [_row(destination, "stage", {**_published(source, "stage", uid), "handle": f"{handle}_AB12CD34"})]
    )

    assert _rows(destination, "SELECT product_ref, stage_uid FROM product_judgments") == [
        (f"{handle}_AB12CD34", uid)
    ]
    assert _published(destination, "product_judgment", verdict)["product_ref"] == uid
    assert _revision(destination, "briefs") == briefs + 1


def test_two_stages_exchanging_handles_keep_their_own_verdicts(tmp_path: Path) -> None:
    """Each verdict holds its own Stage through the exchange and takes the
    handle that Stage is written under."""
    store = ensure_project(tmp_path / "project")
    target = goal(store, "G")
    first, first_uid = _stage(store, target, "first")
    second, second_uid = _stage(store, target, "second")
    on_first, on_second = _judge(store, first, target), _judge(store, second, target)
    briefs = _revision(store, "briefs")

    store.apply_shared_stages([
        _row(store, "stage", {**_published(store, "stage", first_uid), "handle": second}),
        _row(store, "stage", {**_published(store, "stage", second_uid), "handle": first}),
    ])

    assert dict(_rows(store, "SELECT judgment_id, stage_uid FROM product_judgments")) == {
        on_first: first_uid, on_second: second_uid
    }
    assert dict(_rows(store, "SELECT judgment_id, product_ref FROM product_judgments")) == {
        on_first: second, on_second: first
    }
    assert _published(store, "product_judgment", on_first)["product_ref"] == first_uid
    assert _published(store, "product_judgment", on_second)["product_ref"] == second_uid
    assert _revision(store, "briefs") == briefs + 1


def test_a_stage_written_under_the_handle_it_carries_moves_no_verdict(tmp_path: Path) -> None:
    """Only a verdict whose handle changes moves `briefs`: a held Stage that
    carries a verdict, written again under its own handle, leaves the verdict's
    row and `briefs` as they were."""
    store = ensure_project(tmp_path / "project")
    target = goal(store, "G")
    handle, uid = _stage(store, target, "entropy bound")
    _judge(store, handle, target)
    briefs = _revision(store, "briefs")

    store.apply_shared_stages(
        [_row(store, "stage", {**_published(store, "stage", uid), "description": "rewritten"})]
    )

    assert _rows(store, "SELECT draft_handle, description FROM draft_handles") == [(handle, "rewritten")]
    assert _rows(store, "SELECT product_ref, stage_uid FROM product_judgments") == [(handle, uid)]
    assert _revision(store, "briefs") == briefs


def test_only_a_prenode_verdict_records_a_stage(tmp_path: Path) -> None:
    """A target completion's verdict names its Goal by id and records no
    Stage."""
    store = ensure_project(tmp_path / "project")
    target = goal(store, "G")
    with store.read_transaction() as conn:
        digest = store._target_completion_hash_in_conn(conn, target_id=target, revision=0)
    judgment = store.judge_product(
        product_kind="target_completion", product_ref=target, hash=digest,
        critic_role_set="calculator-critic", verdict="NOISSUE", feedback="done",
        round=0, target_id=target, revision=0,
    )["judgment_id"]
    assert _rows(store, "SELECT stage_uid FROM product_judgments WHERE judgment_id = ?", judgment) == [(None,)]
    assert _published(store, "product_judgment", judgment)["product_ref"] == target

"""One payload read per physical side and scope of a signed preview attempt."""

from __future__ import annotations

import shutil
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

from openphysics.sharing import diff, operations, reconcile
from openphysics.sharing.canonical import canonical_json
from openphysics.sharing.closure import move_base_seed
from openphysics.sharing.materialize import materialize
from openphysics.sharing.origin import OriginStore
from openphysics.sharing.types import CaptureContext, ComparisonStates

from install_lab import Share, node_rows
from sharing_lab import Lab, goal, node, paper, uid, write


def _pair(tmp_path: Path):
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    g = goal(theirs, "G")
    node(theirs, "X", "x0", g)
    first = share.push(theirs)
    ours = share.workspace("ours")
    share.move_base(ours, first)
    return share, theirs, ours, g, first


def _count_reads(monkeypatch: pytest.MonkeyPatch):
    counts = Counter()
    real = diff._state_payloads

    def read(state):
        counts[(state.context.store.paths.db_path.resolve(), state.context.scope)] += 1
        return real(state)

    monkeypatch.setattr(diff, "_state_payloads", read)
    return counts


@pytest.mark.parametrize("operation", ["pull", "move_base", "pending_move_base"])
def test_each_physical_side_is_read_once_per_preview_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    share, theirs, ours, g, _ = _pair(tmp_path)
    node(theirs, "X", "x1", g, update=True)
    second = share.push(theirs)
    if operation == "pending_move_base":
        share.pull(ours, second)
        node(theirs, "X", "x2", g, update=True)
        second = share.push(theirs)
    counts = _count_reads(monkeypatch)
    metadata = Counter()
    for name in ("paper_placements", "_paper_folders"):
        real = getattr(diff, name)

        def reading(state, *, reader=real, kind=name):
            metadata[(kind, state.context.store.paths.db_path.resolve())] += 1
            return reader(state)

        monkeypatch.setattr(diff, name, reading)
    build = share.preview_pull if operation == "pull" else share.preview_move_base

    preview = build(ours, second)

    assert len(counts) == (4 if operation == "pending_move_base" else 3)
    assert set(counts.values()) == {1}
    assert len(metadata) == 2 * len(counts) and set(metadata.values()) == {1}
    assert preview.plan.unresolved == ()
    assert operations.apply_preview(ours, ours.paths, preview) is None
    assert node_rows(ours)["X"]["content"] == ("x2" if operation == "pending_move_base" else "x1")


@pytest.mark.parametrize("operation", ["pull", "move_base"])
def test_a_signed_retry_discards_every_prior_attempts_payloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    share, theirs, ours, g, _ = _pair(tmp_path)
    node(theirs, "X", "x theirs", g, update=True)
    second = share.push(theirs)
    node(ours, "X", "x ours", g, update=True)
    x = uid(ours, "X")
    counts = _count_reads(monkeypatch)
    answered = operations._answered
    seen = []

    def during_answer(workspace, plan, decided_against, carried, **kwargs):
        seen.append(plan.basis.workspace.get("node", x)["content"])
        if len(seen) == 1:
            # The first attempt has populated its read cache already.
            node(ours, "X", "x ours, edited", g, update=True)
        return answered(workspace, plan, decided_against, carried, **kwargs)

    monkeypatch.setattr(operations, "_answered", during_answer)
    build = share.preview_pull if operation == "pull" else share.preview_move_base

    preview = build(ours, second)

    assert seen == ["x ours", "x ours, edited"]
    assert len(counts) == 3 and set(counts.values()) == {2}
    choice = f"unit:node:{x}"
    assert preview.plan.unresolved == (choice,)
    assert operations.apply_preview(ours, ours.paths, preview, {choice: "workspace"}) is None
    assert node_rows(ours)["X"]["content"] == "x ours, edited"


def test_refresh_and_answer_input_reads_are_fresh_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    share, theirs, ours, g, _ = _pair(tmp_path)
    node(theirs, "X", "x theirs", g, update=True)
    second = share.push(theirs)
    node(ours, "X", "x ours", g, update=True)
    counts = _count_reads(monkeypatch)
    preview = share.preview_pull(ours, second)
    choice = f"unit:node:{uid(ours, 'X')}"
    node(ours, "X", "x ours, edited", g, update=True)

    refreshed = operations.refresh_preview(ours, ours.paths, preview, {choice: "workspace"})

    assert refreshed.choices == {} and refreshed.plan.unresolved == (choice,)
    assert refreshed.inputs[choice] != preview.inputs[choice]
    assert len(counts) == 3 and set(counts.values()) == {2}
    counts.clear()
    answered = operations.apply_preview(ours, ours.paths, refreshed)
    assert answered is not None and answered.inputs == refreshed.inputs
    assert counts == {(ours.paths.db_path.resolve(), ()): 1}


def test_same_checkpoint_id_different_materialization_generation_reads_its_own_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = Lab(tmp_path)
    store = lab.project("workspace")
    g = goal(store, "G")
    x = node(store, "X", "original", g)
    checkpoint = lab.publish(store)
    original = materialize(lab.origin, checkpoint, store.paths)
    another_root = tmp_path / "another-generation"
    shutil.copytree(original.root, another_root)
    another = replace(original, root=str(another_root), db_path=str(another_root / "materialized.db"))
    first = diff.comparable_checkpoint(original, ())
    second = diff.comparable_checkpoint(another, ())
    # A separate materialization generation of a modified source has the same
    # manifest id but a different local database. Emulate that content here.
    node(second.context.store, "X", "modified generation", g, update=True)
    counts = _count_reads(monkeypatch)
    reads = diff.StateReads()

    assert reads.payloads(first)["node"][x]["content"] == "original"
    assert reads.payloads(second)["node"][x]["content"] == "modified generation"
    assert reads.payloads(replace(first, label="comparison"))["node"][x]["content"] == "original"
    assert len(counts) == 2 and set(counts.values()) == {1}


def test_scope_and_containing_origin_are_part_of_read_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = Lab(tmp_path)
    store = lab.project("workspace")
    goal(store, "G")
    write(store, "user-notes/idea.md", "an idea")
    checkpoint = lab.publish(store, scope=("user_notes",))
    materialization = materialize(lab.origin, checkpoint, store.paths)
    broad = diff.comparable_checkpoint(materialization, ("user_notes",))
    narrow = diff.comparable_checkpoint(materialization, ())
    copied_origin = tmp_path / "copied-origin"
    shutil.copytree(lab.origin.root, copied_origin)
    another = replace(broad, origin=OriginStore(copied_origin))
    counts = _count_reads(monkeypatch)
    reads = diff.StateReads()

    assert reads.payloads(broad)["user_note_file"]
    assert "user_note_file" not in reads.payloads(narrow)
    assert reads.payloads(another) == reads.payloads(broad)
    assert sorted(counts.values()) == [1, 2]


def test_overlap_and_nested_mutations_do_not_poison_another_role(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    paper(mine, {"arxiv_id": "2501.00001"})
    paper(mine, {"doi": "10.1000/overlap"})
    theirs = lab.project("theirs")
    paper(theirs, {"arxiv_id": "2501.00001", "doi": "10.1000/overlap"}, note="a note")
    source = lab.checkpoint(mine, lab.publish(theirs))
    counts = _count_reads(monkeypatch)
    reads = diff.StateReads()
    before = reads.payloads(source)

    aligned = reconcile._side(source, reconcile._side(lab.workspace(mine)), reads=reads)
    assert aligned.apart and not aligned.get("literature_entry", next(iter(aligned.apart)))
    raw = reconcile._side(source, reads=reads)
    assert raw.get("literature_entry", next(iter(aligned.apart))) is not None
    assert raw.payloads["research_file"]
    changed = reads.payloads(source)
    entry = next(iter(changed["literature_entry"].values()))
    entry["identifiers"]["doi"] = "changed"
    next(iter(changed["research_file"].values()))["anchor"]["paper"] = "changed"
    placements = reads.papers(source)
    next(iter(placements.values()))[1]["doi"] = "changed"
    assert reads.payloads(source) == before
    assert next(iter(reads.papers(source).values()))[1]["doi"] == "10.1000/overlap"
    assert set(counts.values()) == {1}


def test_one_checkpoint_used_as_incoming_and_comparison_is_read_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = Lab(tmp_path)
    store = lab.project("workspace")
    g = goal(store, "G")
    node(store, "X", "x0", g)
    checkpoint = lab.publish(store)
    state = lab.checkpoint(store, checkpoint)
    counts = _count_reads(monkeypatch)

    plan = reconcile.plan_pull(
        lab.workspace(store), [state],
        comparison=[ComparisonStates(incoming=checkpoint, research=(checkpoint,))],
        states={checkpoint: state},
    )

    assert len(counts) == 2 and set(counts.values()) == {1}
    assert not plan.unresolved and not plan.writes


def test_a_failed_metadata_read_does_not_cache_a_partial_side(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = Lab(tmp_path)
    store = lab.project("workspace")
    g = goal(store, "G")
    x = node(store, "X", "old", g)
    state = lab.workspace(store)
    reads = diff.StateReads()
    counts = _count_reads(monkeypatch)
    folders = diff._paper_folders
    calls = []

    def interrupted(state):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("interrupted metadata read")
        return folders(state)

    monkeypatch.setattr(diff, "_paper_folders", interrupted)
    with pytest.raises(OSError, match="interrupted metadata"):
        reads.payloads(state)
    node(store, "X", "new", g, update=True)

    assert reads.payloads(state)["node"][x]["content"] == "new"
    assert counts == {(store.paths.db_path.resolve(), ()): 2}


def test_digest_and_seed_readers_borrow_without_copying_or_mutating_raw_payloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    share, theirs, ours, g, first = _pair(tmp_path)
    node(theirs, "X", "x theirs", g, update=True)
    second = share.push(theirs)
    node(ours, "X", "x ours", g, update=True)
    draft = share.draft(ours)
    workspace = diff.comparable_workspace(ours, ours.paths, ())
    base = materialize(share.origin, first, ours.paths)
    source = materialize(share.origin, second, ours.paths)
    reads = diff.StateReads()
    plan = reconcile.plan_pull(
        workspace, [diff.comparable_checkpoint(source, ())], reads=reads,
        comparison=[ComparisonStates(incoming=second, research=(first,))],
        states={first: diff.comparable_checkpoint(base, ())},
    )
    before = canonical_json(reads.borrow_payloads(workspace))
    published = canonical_json(reads.borrow_payloads(diff.comparable_checkpoint(base, ())))

    def no_owned_copy(*args):
        raise AssertionError("a read-only consumer copied the whole payload tree")

    monkeypatch.setattr(reads, "payloads", no_owned_copy)
    expected = lambda choice: {"compared": first}
    choice = f"unit:node:{uid(ours, 'X')}"
    resolved, inputs, kept = operations._answered(
        workspace, plan, expected, None, reads=reads
    )
    assert choice in inputs and not kept and resolved is plan
    assert operations._inputs(workspace, plan, expected, reads=reads) == inputs
    seed = move_base_seed(
        CaptureContext(store=ours, paths=ours.paths), draft, base, reads=reads
    )
    assert any(ref.unit_id == uid(ours, "X") for ref in seed)
    assert canonical_json(reads.borrow_payloads(workspace)) == before
    assert canonical_json(reads.borrow_payloads(diff.comparable_checkpoint(base, ()))) == published


def test_an_owned_payload_copy_isolates_nested_lists_and_retains_scalar_values(
    tmp_path: Path
) -> None:
    lab = Lab(tmp_path)
    store = lab.project("workspace")
    g = goal(store, "G")
    x = node(store, "X", "x0", g)
    y = node(store, "Y", "y0", g, dependencies=["X"])
    workspace = lab.workspace(store)
    reads = diff.StateReads()

    owned = reads.payloads(workspace)
    owned["node"][y]["dependencies"].clear()
    owned["node"][x]["label"] = "changed"
    owned["goal"][g]["deliverables"].append("changed")

    untouched = reads.payloads(workspace)
    assert untouched["node"][y]["dependencies"] == [x]
    assert untouched["node"][x]["label"] == "X"
    assert untouched["goal"][g]["deliverables"] == ["a result"]

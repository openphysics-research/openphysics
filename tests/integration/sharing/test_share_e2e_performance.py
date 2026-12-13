"""Timings of the sharing operations on projects of 1,000 and 10,000 nodes.

Gated: runs only with ``OPENPHYSICS_SHARING_PERF=1``, and alone (``-n 0``). For
each size Ada's project is filled by `share_e2e.populate`. In the test process,
through the library, the record times the capture, the Push (its preview, which
captures, and its confirmation), a cold and a warm materialization into Bob's
empty project, a Diff of Bob's project against the checkpoint, `plan_pull`
alone, and the Pull (preview and install); then, after Ada revises one node in
a hundred, the incremental Push, a Diff of two checkpoints, `plan_pull` and the
Pull. Then Bob revises another hundredth and publishes, Ada revises her own as
local work, and the record times her Move Base preview onto Bob's checkpoint
(design § 11's Goal-closure expansion), then its seed, its closure and its plan
each alone, with the seed's and the closure's sizes. The single-process phase
shares one origin handle, so its verified-object cache is warm from the Push.
Then each project gets its own daemon and the Push and the Pull run as
`openphysics share` commands, once alone and once while an MCP server process
reads the project the operation writes.

Each timed library operation reports its progress to a recording `Progress`
(`sharing.md` §Progress): the record keeps the stages it entered, with the
seconds spent in each and the counter it last reported, and the test asserts
the order every operation reports. Then a first Push into a new origin and a
first Pull of it into an empty workspace run through the daemons while the
progress route is polled once a second, as the panel polls it; the record keeps
what each poll observed.

The record is one JSON line prefixed ``SHARING_PERF`` on stdout, appended too
to the file ``OPENPHYSICS_SHARING_PERF_OUT`` names.
"""

from __future__ import annotations

import json
import os
import statistics
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from openphysics.sharing import bookkeeping, history, operations
from openphysics.sharing.capture import capture
from openphysics.sharing.closure import contribution_closure, move_base_seed
from openphysics.sharing.diff import comparable_checkpoint, comparable_workspace, diff_states
from openphysics.sharing.materialize import materialize
from openphysics.sharing.origin import OriginStore
from openphysics.sharing.publish import prepare_push, publish_attempt
from openphysics.sharing.reconcile import plan_move_base, plan_pull
from openphysics.sharing.types import CaptureContext
from openphysics.store import OpenPhysicsStore, ensure_project

from share_e2e import Daemon, Scenario, Workspace, populate, revise

pytestmark = [
    pytest.mark.sharing_perf,
    pytest.mark.skipif(
        os.environ.get("OPENPHYSICS_SHARING_PERF") != "1",
        reason="the sharing performance record runs only with OPENPHYSICS_SHARING_PERF=1",
    ),
]

READER = Path(__file__).with_name("share_e2e_reader.py")

#: The stages each operation reports, in order (`sharing.md` §Progress).
PUSH_CONFIRMATION = ["confirming", "writing_objects", "verifying", "writing_checkpoint", "recording"]
EXPECTED_STAGES: dict[str, list[str]] = {
    "push_preview": ["capturing", "building"],
    "push_confirm": PUSH_CONFIRMATION,
    "pull_first_preview": ["materializing", "comparing", "planning"],
    "pull_first_apply": ["materializing", "staging", "committing", "finishing"],
    "push_incremental_preview": ["capturing", "building"],
    "push_incremental_confirm": PUSH_CONFIRMATION,
    "pull_incremental_preview": ["materializing", "comparing", "planning"],
    "pull_incremental_apply": ["materializing", "staging", "committing", "finishing"],
    "move_base_preview": ["materializing", "comparing", "planning"],
}

#: The route's operations, their stages, and the stage an operation may report
#: again: a preview whose inputs moved between its two signature readings reads
#: them again from `comparing` (`sharing.md` §Progress).
POLLED_STAGES: dict[str, tuple[list[str], str | None]] = {
    "push_preview": (["capturing", "building"], None),
    "push": (PUSH_CONFIRMATION, None),
    "pull_preview": (["materializing", "comparing", "planning"], "comparing"),
    "pull": (["materializing", "staging", "committing", "finishing"], None),
}

#: The panel's poll cadence (`sharing.md` §Progress).
POLL_SECONDS = 1.0


class Stages:
    """A `Progress` recording every report with its time."""

    def __init__(self) -> None:
        self.reports: list[tuple[float, str, int | None, int | None]] = []

    def stage(
        self,
        name: str,
        *,
        done: int | None = None,
        total: int | None = None,
        detail: str | None = None,
    ) -> None:
        self.reports.append((time.perf_counter(), name, done, total))

    def entered(self) -> list[str]:
        order: list[str] = []
        for _, name, _, _ in self.reports:
            if not order or order[-1] != name:
                order.append(name)
        return order

    def summary(self, ended: float) -> list[list[Any]]:
        """Each stage entered: its name, the seconds until the next began (or the
        operation answered), its reports, and the counter it last reported."""
        spans: list[list[Any]] = []
        for at, name, done, total in self.reports:
            if spans and spans[-1][0] == name:
                span = spans[-1]
            else:
                if spans:
                    spans[-1][1] = at - spans[-1][1]
                span = [name, at, 0, None]
                spans.append(span)
            span[2] += 1
            if done is not None and total is not None:
                span[3] = [done, total]
        if spans:
            spans[-1][1] = ended - spans[-1][1]
        return [[name, round(seconds, 3), reports, counter] for name, seconds, reports, counter in spans]


class Record:
    """Named durations in seconds, with the facts the durations are about.

    Beside each duration, under `load`, the machine's one-minute load average
    as the block ended, so a run on a shared machine reads against its load.
    """

    def __init__(self, size: int) -> None:
        self.values: dict[str, Any] = {
            "size": size, "cores": os.cpu_count(), "stages": {}, "load": {}
        }
        self.progress: dict[str, Stages] = {}

    @contextmanager
    def timed(self, name: str) -> Iterator[None]:
        started = time.perf_counter()
        yield
        self.values[name] = round(time.perf_counter() - started, 3)
        self.values["load"][name] = round(os.getloadavg()[0], 2)

    @contextmanager
    def reported(self, name: str) -> Iterator[Stages]:
        """Time the block and keep the stages the operation in it reports."""
        stages = Stages()
        with self.timed(name):
            yield stages
        self.progress[name] = stages
        self.values["stages"][name] = stages.summary(time.perf_counter())


@contextmanager
def polling(daemon: Daemon, origin_id: str, record: Record, name: str) -> Iterator[None]:
    """Poll the origin's progress route every `POLL_SECONDS` while the block runs.

    The record keeps how many polls the route answered, the failures, and each
    active snapshot: seconds since the block began, the operation, the stage and
    its counter.
    """
    seen: list[list[Any]] = []
    failures: list[str] = []
    answered = 0
    stop = threading.Event()
    started = time.perf_counter()

    def poll() -> None:
        nonlocal answered
        while not stop.wait(POLL_SECONDS):
            try:
                snapshot = daemon.get(f"/sharing/origins/{origin_id}/progress")
            except Exception as exc:  # noqa: BLE001 - kept, and the test fails on it
                failures.append(repr(exc))
                continue
            answered += 1
            if snapshot.get("active"):
                seen.append([
                    round(time.perf_counter() - started, 2),
                    snapshot["operation"],
                    snapshot["stage"],
                    snapshot.get("done"),
                    snapshot.get("total"),
                ])

    poller = threading.Thread(target=poll, daemon=True)
    poller.start()
    try:
        yield
    finally:
        stop.set()
        poller.join(timeout=10)
        record.values[name] = {"answered": answered, "failures": failures, "seen": seen}


def _in_order(observed: list[str], expected: list[str], again: str | None = None) -> bool:
    """Whether the stages observed follow the order expected: a poll can miss a
    stage, never reorder two. ``again`` names the stage the operation may
    return to from a later one, and it is the only return allowed."""
    position = 0
    for stage in observed:
        if again is not None and stage == again and position > expected.index(again):
            position = expected.index(again)
            continue
        while position < len(expected) and expected[position] != stage:
            position += 1
        if position == len(expected):
            return False
    return True


@contextmanager
def reading(root: Path, origin_id: str, label: str, record: Record, name: str) -> Iterator[None]:
    """An MCP server process reading ``root`` for the length of the block."""
    stop, result = root.parent / f"{name}.stop", root.parent / f"{name}.json"
    process = subprocess.Popen(
        [sys.executable, str(READER), str(root), origin_id, label, str(stop), str(result)],
    )
    ready = result.with_suffix(".ready")
    deadline = time.monotonic() + 60
    while not ready.exists():
        assert process.poll() is None and time.monotonic() < deadline, "the reader did not start"
        time.sleep(0.05)
    time.sleep(0.5)
    try:
        yield
    finally:
        stop.write_text("stop", encoding="utf-8")
        process.wait(timeout=120)
    answer = json.loads(result.read_text(encoding="utf-8"))
    summary: dict[str, Any] = {"errors": answer["errors"]}
    for tool, samples in answer["samples"].items():
        ordered = sorted(samples)
        summary[tool] = {
            "calls": len(ordered),
            "p50": round(statistics.median(ordered), 4),
            "p95": round(ordered[int(0.95 * (len(ordered) - 1))], 4),
            "max": round(ordered[-1], 3),
        }
    record.values[name] = summary


def _folder_bytes(folder: Path) -> int:
    return sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())


@pytest.mark.parametrize("size", [1_000, 10_000])
def test_sharing_operations_at_scale(size: int, scenario: Scenario, tmp_path: Path) -> None:
    record = Record(size)
    ada_store = ensure_project(_root(tmp_path, "Ada"))
    with record.timed("build"):
        record.values["counts"] = populate(ada_store, size)
    folder = tmp_path / "folders" / "group"
    origin = OriginStore.create(folder, label="Group", audience="collaborators")
    origin_id = origin.identity().origin_id
    bookkeeping.attach_origin(ada_store, origin.identity(), folder)
    handle = bookkeeping.open_origin(ada_store, origin_id)

    # --- one process, through the library ---------------------------------
    context = CaptureContext(store=ada_store, paths=ada_store.paths, scope=(), origin_id=origin_id)
    with record.timed("capture"):
        snapshot = capture(context, tmp_path / "staging-capture")
    record.values["objects"] = len(snapshot.objects)
    record.values["database_bytes"] = snapshot.database.size
    first = _push(ada_store, handle, record, "push")
    record.values["origin_bytes"] = _folder_bytes(folder)
    record.values["manifest_bytes"] = (folder / "checkpoints" / first / "checkpoint.json").stat().st_size

    bob_store = ensure_project(_root(tmp_path, "Bob"))
    bookkeeping.attach_origin(bob_store, origin.identity(), folder)
    with record.timed("materialize_cold"):
        materialization = materialize(OriginStore(folder), first, bob_store.paths)
    with record.timed("materialize_warm"):
        materialize(OriginStore(folder), first, bob_store.paths)
    record.values["materialization_bytes"] = _folder_bytes(Path(materialization.root))
    with record.timed("diff_empty_workspace_vs_checkpoint"):
        diff_states(
            comparable_workspace(bob_store, bob_store.paths, ()),
            comparable_checkpoint(materialization, ()),
        )
    _plan(bob_store, origin_id, first, materialization, record, "plan_pull_first")
    _pull(bob_store, origin_id, first, record, "pull_first")

    revised = revise(ada_store, size, step=100, tag="second")
    record.values["revised"] = revised
    second = _push(ada_store, handle, record, "push_incremental")
    later = materialize(OriginStore(folder), second, bob_store.paths)
    with record.timed("diff_checkpoint_vs_checkpoint"):
        diff_states(comparable_checkpoint(materialization, ()), comparable_checkpoint(later, ()))
    _plan(bob_store, origin_id, second, later, record, "plan_pull_incremental")
    _pull(bob_store, origin_id, second, record, "pull_incremental")

    # A Move Base with carried local work: Bob's hundredth published, Ada's own
    # hundredth local, her base the incremental Push.
    revise(bob_store, size, step=100, tag="bob", offset=50)
    bobs = _publish(bob_store, bookkeeping.open_origin(bob_store, origin_id), "Bob")
    record.values["move_base_local"] = revise(ada_store, size, step=100, tag="ada-local")
    with record.reported("move_base_preview") as progress:
        moved = operations.preview_move_base(
            ada_store, ada_store.paths, origin_id, bobs, progress=progress
        )
    assert moved.plan is not None and moved.plan.unresolved == ()
    record.values["move_base_preview_carried"] = len(moved.carried)
    _move_base_parts(ada_store, origin_id, bobs, record)

    # --- each project behind its daemon, through `openphysics share` --------
    ada = Workspace(name="Ada", root=ada_store.paths.root, store=ada_store)
    bob = Workspace(name="Bob", root=bob_store.paths.root, store=bob_store)
    scenario.serve(ada)
    scenario.serve(bob)
    revise(ada_store, size, step=100, tag="third")
    with record.timed("cli_push"):
        third = ada.push(origin_id)
    with record.timed("cli_pull"):
        bob.pull(origin_id, third)
    revise(ada_store, size, step=100, tag="fourth")
    with reading(ada.root, origin_id, "G0N0", record, "reader_during_push"):
        with record.timed("cli_push_with_reader"):
            fourth = ada.push(origin_id)
    with reading(bob.root, origin_id, "G0N0", record, "reader_during_pull"):
        with record.timed("cli_pull_with_reader"):
            bob.pull(origin_id, fourth)

    # --- a first Push and a first Pull through the daemons, the route polled --
    fresh_folder = scenario.folder("group-2")
    fresh_origin = ada.create_origin(fresh_folder, label="Group 2", audience="collaborators")
    assert ada.daemon is not None
    with polling(ada.daemon, fresh_origin, record, "polled_first_push"):
        with record.timed("cli_push_first"):
            fifth = ada.push(fresh_origin)
    (carol,) = scenario.workspaces_for("Carol")
    assert carol.attach(fresh_folder) == fresh_origin
    assert carol.daemon is not None
    with polling(carol.daemon, fresh_origin, record, "polled_first_pull"):
        with record.timed("cli_pull_first"):
            carol.pull(fresh_origin, fifth)

    line = json.dumps(record.values, sort_keys=True)
    print(f"SHARING_PERF {line}")
    out = os.environ.get("OPENPHYSICS_SHARING_PERF_OUT")
    if out:
        with open(out, "a", encoding="utf-8") as handle_out:
            handle_out.write(line + "\n")
    assert record.values["reader_during_pull"]["errors"] == []
    assert record.values["reader_during_push"]["errors"] == []
    for name, expected in EXPECTED_STAGES.items():
        assert record.progress[name].entered() == expected, name
    # The per-object counters report once per batch and reach their totals: the
    # file objects and the database.
    written = record.values["stages"]["push_confirm"][1]
    assert written[0] == "writing_objects" and written[3] == [record.values["objects"] + 1] * 2
    assert written[2] >= (record.values["objects"] + 1) // 1024 + 1
    observed: dict[str, list[list[Any]]] = {operation: [] for operation in POLLED_STAGES}
    for polled in ("polled_first_push", "polled_first_pull"):
        assert record.values[polled]["failures"] == [], (polled, record.values[polled])
        for sample in record.values[polled]["seen"]:
            observed[sample[1]].append(sample)
    for operation, (stages, again) in POLLED_STAGES.items():
        order = [stage for _, _, stage, _, _ in observed[operation]]
        assert _in_order(order, stages, again), (operation, order)
    if size >= 10_000:
        # The Push's preview, which captures and builds its database, and the
        # Pull's preview and apply last seconds here: a poll that never lands, or
        # a route that answers nothing active, fails rather than passing on no
        # samples. The Push's confirmation writes the files and the database in
        # about one poll interval; its stages and counters are the library
        # record's, asserted above.
        for operation in ("push_preview", "pull_preview", "pull"):
            assert observed[operation], (operation, record.values["polled_first_push"], record.values["polled_first_pull"])


def _root(tmp_path: Path, name: str) -> Path:
    root = tmp_path / name
    root.mkdir()
    return root


def _push(store: OpenPhysicsStore, handle: OriginStore, record: Record, name: str) -> str:
    with record.reported(f"{name}_preview") as progress:
        attempt = prepare_push(
            store, store.paths, handle, collaborator_name="Ada", scope=(), progress=progress
        )
    with record.reported(f"{name}_confirm") as progress:
        checkpoint = publish_attempt(
            store, store.paths, handle, attempt.attempt_id, progress=progress
        )
    return checkpoint.checkpoint_id


def _publish(store: OpenPhysicsStore, handle: OriginStore, name: str) -> str:
    """A Push under ``name``, untimed."""
    attempt = prepare_push(store, store.paths, handle, collaborator_name=name, scope=())
    return publish_attempt(store, store.paths, handle, attempt.attempt_id).checkpoint_id


def _move_base_parts(
    store: OpenPhysicsStore, origin_id: str, checkpoint_id: str, record: Record
) -> None:
    """A Move Base preview's seed, closure and plan, each alone, over the inputs
    `preview_move_base` gives them; the preview left the target's and the base's
    materializations warm. The seed's and the closure's sizes are the expansion."""
    handle = bookkeeping.open_origin(store, origin_id)
    draft = bookkeeping.read_draft(store, origin_id)
    assert draft.base_checkpoint is not None and not draft.pending_sources
    target = materialize(handle, checkpoint_id, store.paths)
    base = materialize(handle, draft.base_checkpoint, store.paths)
    context = CaptureContext(
        store=store, paths=store.paths, scope=draft.scope, origin_id=origin_id
    )
    with record.timed("move_base_seed"):
        seed = move_base_seed(context, draft, base)
    with record.timed("move_base_closure"):
        carried = contribution_closure(context, seed)
    record.values["move_base_seed_units"] = len(seed)
    record.values["move_base_carried_units"] = len(carried)
    sides = [checkpoint_id, draft.base_checkpoint]
    held = {side: history.held_identities(handle, draft, side) for side in sides}
    with record.timed("move_base_plan"):
        plan_move_base(
            comparable_workspace(store, store.paths, draft.scope),
            comparable_checkpoint(target, draft.scope),
            comparable_checkpoint(base, draft.scope),
            carried,
            held=held,
        )


def _plan(
    store: OpenPhysicsStore, origin_id: str, checkpoint_id: str, materialization: Any,
    record: Record, name: str,
) -> None:
    """`plan_pull` alone, over the inputs `preview_pull` gives it."""
    handle = bookkeeping.open_origin(store, origin_id)
    draft = bookkeeping.read_draft(store, origin_id)
    comparison = history.comparison_states(handle, draft, checkpoint_id)
    states = {
        named: comparable_checkpoint(materialize(handle, named, store.paths), ())
        for named in comparison.research
    }
    sides = [checkpoint_id, *comparison.research]
    held = {side: history.held_identities(handle, draft, side) for side in sides}
    workspace = comparable_workspace(store, store.paths, ())
    incoming = comparable_checkpoint(materialization, ())
    with record.timed(name):
        plan_pull(
            workspace, [incoming], comparison=[comparison], states=states,
            held=held,
        )


def _pull(store: OpenPhysicsStore, origin_id: str, checkpoint_id: str, record: Record, name: str) -> None:
    with record.reported(f"{name}_preview") as progress:
        preview = operations.preview_pull(
            store, store.paths, origin_id, checkpoint_id, progress=progress
        )
    assert preview.plan is not None and preview.plan.unresolved == ()
    with record.reported(f"{name}_apply") as progress:
        assert operations.apply_preview(store, store.paths, preview, progress=progress) is None

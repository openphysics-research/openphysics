"""Two processes materializing one checkpoint from a cold cache.

The daemon and the MCP server both materialize (a Diff, a preview, the unit
read), so two builds of one checkpoint can overlap. Each worker here is a real
process: per round both wait at a barrier, the second waits a little longer —
staggered across the build's own duration, so one build can land anywhere in
the other — and both then materialize the checkpoint into one workspace whose
cache is empty, and read back what the materialization holds.

Both must succeed and read the whole checkpoint every round (sharing.md
§"Materialization cache and staging").
"""

from __future__ import annotations

import sqlite3
import time
from multiprocessing import get_context
from pathlib import Path
from typing import Any

from openphysics.project import ProjectPaths
from openphysics.sharing.materialize import materialize
from openphysics.sharing.origin import OriginStore
from openphysics.store import ensure_project
from openphysics.sharing.types import Materialization

from sharing_lab import Lab, goal, node, write

#: Rounds, each from a cold cache; the stagger cycles through eight offsets.
_ROUNDS = 16
_OFFSETS = 8

#: What the checkpoint carries: enough that a build takes a measurable while.
_NODES = 120
_FILES = 120


def _read_back(materialization: Materialization) -> dict[str, Any]:
    """What a reader of the finished materialization finds."""
    connection = sqlite3.connect(materialization.db_path)
    try:
        nodes = connection.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
        files = [
            row[0]
            for row in connection.execute("SELECT path FROM checkpoint_files ORDER BY path")
        ]
    finally:
        connection.close()
    return {"nodes": nodes, "files": files}


def _worker(
    origin_root: str, checkpoint_id: str, tasks: Any, barrier: Any, results: Any
) -> None:
    """Materialize the checkpoint once per task, after the barrier and a delay."""
    origin = OriginStore(Path(origin_root))
    while True:
        task = tasks.get()
        if task is None:
            return
        project_root, delay = task
        barrier.wait(timeout=120)
        time.sleep(delay)
        try:
            materialization = materialize(
                origin, checkpoint_id, ProjectPaths(Path(project_root))
            )
            results.put(("ok", _read_back(materialization)))
        except Exception as exc:  # the round's outcome, reported to the parent
            results.put(("error", f"{type(exc).__name__}: {exc}"))


def test_two_processes_materializing_one_checkpoint_both_read_it_whole(
    tmp_path: Path,
) -> None:
    lab = Lab(tmp_path)
    source = lab.project("source")
    target = goal(source, "Goal")
    for index in range(_NODES):
        node(source, f"N{index}", f"content {index}", target)
    for index in range(_FILES):
        write(source, f"write-up/part{index}.tex", f"body {index}\n" * 40)
    checkpoint_id = lab.publish(source)

    solo = ensure_project(tmp_path / "solo")
    started = time.monotonic()
    expected = _read_back(materialize(lab.origin, checkpoint_id, solo.paths))
    build_seconds = time.monotonic() - started
    assert expected["nodes"] == _NODES

    context = get_context("spawn")
    barrier = context.Barrier(2)
    results = context.Queue()
    queues = [context.Queue(), context.Queue()]
    workers = [
        context.Process(
            target=_worker,
            args=(str(lab.origin.root), checkpoint_id, queue, barrier, results),
        )
        for queue in queues
    ]
    for worker in workers:
        worker.start()
    outcomes: list[tuple[int, Any]] = []
    try:
        for round_index in range(_ROUNDS):
            workspace = ensure_project(tmp_path / f"workspace-{round_index}")
            stagger = build_seconds * 1.2 * (round_index % _OFFSETS) / _OFFSETS
            queues[0].put((str(workspace.paths.root), 0.0))
            queues[1].put((str(workspace.paths.root), stagger))
            for _ in workers:
                outcomes.append((round_index, results.get(timeout=120)))
    finally:
        for queue in queues:
            queue.put(None)
        for worker in workers:
            worker.join(timeout=30)
            if worker.is_alive():
                worker.terminate()

    failures = [
        (round_index, outcome)
        for round_index, outcome in outcomes
        if outcome != ("ok", expected)
    ]
    assert not failures, [
        (round_index, status, detail if status == "error" else {
            "nodes": detail["nodes"],
            "missing_files": sorted(set(expected["files"]) - set(detail["files"])),
        })
        for round_index, (status, detail) in failures
    ]

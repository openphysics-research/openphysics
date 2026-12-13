"""The dependency-cycle tripwire: the write path marks, the reconcile tick walks.

Nothing on a write path validates acyclicity, and nothing is going to — a cycle
is the owner's problem, not a refusal the agent should have to work around. So
the check runs behind the graph instead of in front of it: every dependency
write marks the label it rewrote, and the derivation-reconcile tick drains those
marks and walks their ancestor cone. Three properties, and a test each:

* every cycle a write surface can close is found, and named in the daemon log;
* a tick with nothing marked and nothing written costs nothing at all;
* a sweep that cannot finish keeps the dirt it took, so nothing is lost.

Plus the pin the walk exists for: the skip-edge chain that once made the
navigation walk quadratic must stay linear here too.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from pathlib import Path
from typing import Any

import pytest

from openphysics import daemon
from openphysics.errors import ValidationError
from openphysics.logging import read_log_records
from openphysics.service import BackendService
from openphysics.store import ensure_project


def _backend(project_root: Path) -> BackendService:
    ensure_project(project_root)
    return BackendService(project_root, process="daemon")


def _node(backend: BackendService, label: str, dependencies: list[str]) -> None:
    """Mint or rewrite one node — a cycle is closed by rewriting the node it
    started from, so this fixture writes on both paths."""
    backend.store.store_node(
        label=label,
        description="d",
        content="c",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        dependencies=dependencies,
        may_update=True,
    )


def _sweep(backend: Any, state: Any = None, *, state_moved: bool = True) -> Any:
    state = state if state is not None else daemon._CycleSweepState()
    daemon._cycle_sweep_once(backend, state, state_moved=state_moved)
    return state


def _cycle_records(backend: BackendService) -> list[dict[str, Any]]:
    return [
        record
        for record in read_log_records(backend.paths)
        if record["event"] == "dependency_cycle_detected"
    ]


class _CountingStore:
    """A store whose only observable behaviour is what the sweep asked it for."""

    def __init__(
        self,
        *,
        dirt: set[str] | None = None,
        revision: int = 0,
        edges: dict[str, list[str]] | None = None,
        fail_on_edges: bool = False,
    ) -> None:
        self._dirt = set(dirt or ())
        self.revision = revision
        self.edges = edges or {}
        self.fail_on_edges = fail_on_edges
        self.reads: list[str] = []

    def drain_dependency_dirt(self) -> set[str]:
        drained, self._dirt = self._dirt, set()
        return drained

    def restore_dependency_dirt(self, labels: Any) -> None:
        self._dirt.update(labels)

    def peek_dirt(self) -> set[str]:
        return set(self._dirt)

    def get_revision(self, key: str) -> int:
        self.reads.append(f"get_revision:{key}")
        return self.revision

    def load_dependency_edges(self) -> dict[str, list[str]]:
        self.reads.append("load_dependency_edges")
        if self.fail_on_edges:
            raise RuntimeError("database is locked")
        return dict(self.edges)


class _RecordingLogger:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    def degraded(self, level: str, component: str, event: str, message: str, **kwargs: Any) -> bool:
        self.calls.append((event, {"level": level, "message": message, **kwargs}))
        return True

    def recovered(self, component: str, event: str, message: str, **kwargs: Any) -> bool:
        self.calls.append((event, {"message": message, **kwargs}))
        return True


class _StubBackend:
    def __init__(self, store: _CountingStore) -> None:
        self.store = store
        self.logger = _RecordingLogger()


# --------------------------------------------------------------------------- #
# What the sweep finds.                                                        #
# --------------------------------------------------------------------------- #


def test_a_two_node_cycle_is_reported_with_its_path(project_root: Path) -> None:
    """The minimal cycle, closed the only way the write path allows: B is minted
    over A, then A is rewritten to depend on B."""
    backend = _backend(project_root)
    _node(backend, "A", [])
    _node(backend, "B", ["A"])
    _node(backend, "A", ["B"])

    _sweep(backend)

    assert [record["message"] for record in _cycle_records(backend)] == [
        "Dependency cycle in the research graph: A -> B -> A"
    ]


def test_a_long_chain_cycle_is_reported(project_root: Path) -> None:
    """A cycle whose closing edge is many hops from where the walk starts."""
    backend = _backend(project_root)
    _node(backend, "N0", [])
    for index in range(1, 12):
        _node(backend, f"N{index}", [f"N{index - 1}"])
    _node(backend, "N0", ["N11"])

    _sweep(backend)

    records = _cycle_records(backend)
    assert len(records) == 1
    cycle = records[0]["context"]["cycle"]
    assert cycle[0] == cycle[-1]
    assert len(cycle) == 13
    assert records[0]["context"]["length"] == 12


def test_a_self_dependency_is_reported(project_root: Path) -> None:
    """The store refuses a self-edge, and the sweep is the backstop that says so
    if one ever reaches the table another way."""
    backend = _backend(project_root)
    _node(backend, "A", [])

    with pytest.raises(ValidationError, match="cannot depend on themselves"):
        _node(backend, "A", ["A"])

    with backend.store._write_transaction() as conn:
        node_id = conn.execute(
            "SELECT node_id FROM nodes WHERE label = 'A'"
        ).fetchone()["node_id"]
        conn.execute(
            "INSERT OR IGNORE INTO dependencies (node_id, depends_on_node_id) VALUES (?, ?)",
            (node_id, node_id),
        )

    _sweep(backend)

    assert [record["context"]["cycle"] for record in _cycle_records(backend)] == [
        ["A", "A"]
    ]


def test_a_prenode_re_emission_cycle_is_reported(project_root: Path) -> None:
    """Re-emission rewrites an existing prenode's dependencies, and one prenode
    may depend on another — the one pairing the stable graph cannot rule out."""
    backend = _backend(project_root)
    backend.store.store_prenode(label_stem="pa", description="d", content="c")
    backend.store.store_prenode(
        label_stem="pb", description="d", content="c", dependencies=["draft:pa"]
    )
    backend.store.store_prenode(
        label_stem="pa", description="d2", content="c2", dependencies=["draft:pb"]
    )

    _sweep(backend)

    assert [record["context"]["cycle"] for record in _cycle_records(backend)] == [
        ["draft:PA", "draft:PB", "draft:PA"]
    ]


def test_the_log_event_carries_the_path_in_message_and_context(
    project_root: Path,
) -> None:
    """The operator's whole surface for this: one warning naming the loop."""
    backend = _backend(project_root)
    _node(backend, "A", [])
    _node(backend, "B", ["A"])
    _node(backend, "A", ["B"])

    _sweep(backend)

    record = _cycle_records(backend)[0]
    assert record["level"] == "warning"
    assert record["component"] == "daemon"
    assert record["message"] == "Dependency cycle in the research graph: A -> B -> A"
    assert record["context"] == {"cycle": ["A", "B", "A"], "length": 2}


def test_two_cycles_standing_at_once_are_both_reported(project_root: Path) -> None:
    """A sweep names every loop it finds. Reporting only the first would leave
    the second invisible until the first was repaired — and the tripwire exists
    because nobody is looking."""
    backend = _backend(project_root)
    for first, second in (("A", "B"), ("C", "D")):
        _node(backend, first, [])
        _node(backend, second, [first])
        _node(backend, first, [second])

    _sweep(backend)

    assert sorted(record["message"] for record in _cycle_records(backend)) == [
        "Dependency cycle in the research graph: A -> B -> A",
        "Dependency cycle in the research graph: C -> D -> C",
    ]


def test_two_loops_through_one_node_are_named_separately() -> None:
    """``A -> B -> A`` and ``A -> C -> A`` meet at a node but close over
    different edges, and an edge is what a repair removes."""
    store = _CountingStore(revision=1, edges={"A": ["B", "C"], "B": ["A"], "C": ["A"]})
    backend = _StubBackend(store)

    daemon._cycle_sweep_once(backend, daemon._CycleSweepState(), state_moved=True)

    assert sorted(payload["message"] for _event, payload in backend.logger.calls) == [
        "Dependency cycle in the research graph: A -> B -> A",
        "Dependency cycle in the research graph: A -> C -> A",
    ]


def test_repairing_one_cycle_retracts_that_one_and_leaves_the_other(
    project_root: Path,
) -> None:
    """Retraction is per cycle, not per clean sweep: the repaired loop closes on
    the sweep that proves it gone, and the loop still standing keeps its line."""
    backend = _backend(project_root)
    for first, second in (("A", "B"), ("C", "D")):
        _node(backend, first, [])
        _node(backend, second, [first])
        _node(backend, first, [second])
    state = _sweep(backend)

    _node(backend, "A", [])  # the repair
    _sweep(backend, state)

    cleared = [
        record["message"]
        for record in read_log_records(backend.paths)
        if record["event"] == "dependency_cycle_cleared"
    ]
    assert cleared == ["Dependency cycle no longer present: A -> B -> A"]
    assert state.reported == {"C -> D -> C"}
    # The loop that still stands is neither retracted nor re-logged.
    assert len(_cycle_records(backend)) == 2


def test_a_standing_cycle_is_logged_once_and_retracted_when_repaired(
    project_root: Path,
) -> None:
    """A tripwire, not an alarm: the same loop does not re-log every two seconds,
    and a full sweep that comes back clean closes the line out."""
    backend = _backend(project_root)
    _node(backend, "A", [])
    _node(backend, "B", ["A"])
    _node(backend, "A", ["B"])

    state = _sweep(backend)
    _sweep(backend, state)
    assert len(_cycle_records(backend)) == 1

    _node(backend, "A", [])
    _sweep(backend, state)

    cleared = [
        record
        for record in read_log_records(backend.paths)
        if record["event"] == "dependency_cycle_cleared"
    ]
    assert [record["message"] for record in cleared] == [
        "Dependency cycle no longer present: A -> B -> A"
    ]


# --------------------------------------------------------------------------- #
# What the write path marks, and what the sweep does with it.                  #
# --------------------------------------------------------------------------- #


def test_every_dependency_write_surface_marks_its_node(project_root: Path) -> None:
    """One seam under four tools: whichever way the edges were written, the
    label they belong to is marked."""
    backend = _backend(project_root)
    store = backend.store

    _node(backend, "A", [])
    assert store.drain_dependency_dirt() == {"A"}

    _node(backend, "Z", ["A"])
    store.drain_dependency_dirt()
    _node(backend, "Z", [])  # an update that rewires
    assert store.drain_dependency_dirt() == {"Z"}

    store.store_nodes_batch(
        [
            {
                "label": f"B{index}",
                "description": "d",
                "content": "c",
                "variables_introduced": [],
                "variables_used": [],
                "assumptions": [],
                "dependencies": ["A"],
            }
            for index in range(3)
        ]
    )
    assert store.drain_dependency_dirt() == {"B0", "B1", "B2"}

    store.store_prenode(label_stem="pa", description="d", content="c")
    assert store.drain_dependency_dirt() == {"draft:PA"}

    store.store_prenode(label_stem="pa", description="d2", content="c2")
    assert store.drain_dependency_dirt() == {"draft:PA"}


def test_a_clean_sweep_clears_the_dirt(project_root: Path) -> None:
    backend = _backend(project_root)
    _node(backend, "A", [])
    _node(backend, "B", ["A"])
    _node(backend, "C", ["B"])
    state = _sweep(backend)

    assert backend.store.drain_dependency_dirt() == set()
    assert state.graph_revision == backend.store.get_revision("graph")
    assert _cycle_records(backend) == []


def test_a_failing_sweep_keeps_the_dirt() -> None:
    """Losing dirt loses the only record of where to look. A sweep that cannot
    read the graph hands back everything it took and leaves the watermark where
    it was, so the next tick repeats the whole attempt."""
    store = _CountingStore(dirt={"A", "B"}, revision=7, fail_on_edges=True)
    backend = _StubBackend(store)
    state = daemon._CycleSweepState(graph_revision=3)

    with pytest.raises(RuntimeError):
        daemon._cycle_sweep_once(backend, state, state_moved=True)

    assert store.peek_dirt() == {"A", "B"}
    assert state.graph_revision == 3


def test_a_tick_with_no_dirt_and_nothing_written_reads_nothing() -> None:
    """The quiet case is the common case: with no pending sweep, marked label or
    change in the file signature, the sweep returns
    without opening the database."""
    store = _CountingStore(revision=7)
    backend = _StubBackend(store)
    state = daemon._CycleSweepState(graph_revision=7)

    daemon._cycle_sweep_once(backend, state, state_moved=False)

    assert store.reads == []
    assert backend.logger.calls == []


def test_a_tick_that_saw_a_write_it_did_not_make_stops_at_the_revision() -> None:
    """Some other file moved, but the graph did not: one counter read, and no
    walk behind it."""
    store = _CountingStore(revision=7)
    backend = _StubBackend(store)
    state = daemon._CycleSweepState(graph_revision=7)

    daemon._cycle_sweep_once(backend, state, state_moved=True)

    assert store.reads == ["get_revision:graph"]


def test_the_first_sweep_of_a_daemon_walks_the_whole_graph() -> None:
    """A daemon respawn starts with an empty marker, and the writes that landed
    while it was down are exactly the ones it has no marks for. The opening
    sweep therefore starts everywhere — affordable because it is one O(V+E)
    pass over an edge read that carries no node bodies."""
    store = _CountingStore(revision=4, edges={"A": ["B"], "B": ["A"], "C": []})
    backend = _StubBackend(store)
    state = daemon._CycleSweepState()

    daemon._cycle_sweep_once(backend, state, state_moved=False)

    assert store.reads == ["get_revision:graph", "load_dependency_edges"]
    assert [event for event, _ in backend.logger.calls] == ["dependency_cycle_detected"]
    assert state.graph_revision == 4


def test_a_graph_write_this_process_did_not_make_is_swept_in_full() -> None:
    """The agent's ``graph.*`` tools run in the MCP server process, whose marker
    this process cannot see. The ``graph`` revision is what it can see, and a
    revision that moved with nothing marked here means someone else wrote."""
    store = _CountingStore(revision=9, edges={"A": ["B"], "B": ["A"]})
    backend = _StubBackend(store)
    state = daemon._CycleSweepState(graph_revision=8)

    daemon._cycle_sweep_once(backend, state, state_moved=True)

    assert [event for event, _ in backend.logger.calls] == ["dependency_cycle_detected"]
    assert state.graph_revision == 9


# --------------------------------------------------------------------------- #
# Where the sweep runs.                                                        #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_the_reconcile_tick_runs_the_sweep(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No timer of its own: the sweep is a passenger on the derivation-reconcile
    tick, so it inherits that loop's gate, its backoff and its poke."""
    backend = _backend(project_root)
    _node(backend, "A", [])
    _node(backend, "B", ["A"])
    _node(backend, "A", ["B"])

    monkeypatch.setattr(daemon, "_reconcile_once", lambda _backend: None)
    monkeypatch.setattr(daemon, "_DERIVATION_RECONCILE_INTERVAL_SECONDS", 0.005)

    task = asyncio.create_task(daemon._reconcile_loop(backend))
    try:
        for _ in range(400):
            await asyncio.sleep(0.005)
            if _cycle_records(backend):
                break
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    assert [record["message"] for record in _cycle_records(backend)] == [
        "Dependency cycle in the research graph: A -> B -> A"
    ]


# --------------------------------------------------------------------------- #
# The pin.                                                                     #
# --------------------------------------------------------------------------- #


def test_the_sweep_is_linear_on_a_chain_with_shortcut_edges() -> None:
    """The topology that broke the read walk. Alternate paths used to multiply
    the frontier level over level; here the black set is shared across every
    start, so 500 starts over a 500-node chain are one pass, not five hundred.
    The bound is generous — the sweep runs in single-digit milliseconds."""
    size, skip = 500, 7
    edges = {
        f"N{index}": [f"N{other}" for other in (index - 1, index - skip) if other >= 0]
        for index in range(size)
    }
    store = _CountingStore(revision=1, edges=edges)
    backend = _StubBackend(store)

    started = time.perf_counter()
    daemon._cycle_sweep_once(backend, daemon._CycleSweepState(), state_moved=True)
    elapsed = time.perf_counter() - started

    assert elapsed < 2.0, elapsed
    assert backend.logger.calls == []


def test_the_sweep_finds_a_cycle_closed_across_the_shortcut_chain() -> None:
    """Same topology, one back edge: the walk must still terminate at once."""
    size, skip = 500, 7
    edges = {
        f"N{index}": [f"N{other}" for other in (index - 1, index - skip) if other >= 0]
        for index in range(size)
    }
    edges["N0"] = ["N499"]
    store = _CountingStore(revision=1, dirt={"N0"}, edges=edges)
    backend = _StubBackend(store)

    started = time.perf_counter()
    daemon._cycle_sweep_once(backend, daemon._CycleSweepState(graph_revision=1), state_moved=True)
    elapsed = time.perf_counter() - started

    assert elapsed < 2.0, elapsed
    event, payload = backend.logger.calls[0]
    assert event == "dependency_cycle_detected"
    assert payload["context"]["cycle"][0] == "N0"
    assert payload["context"]["cycle"][-1] == "N0"


def test_failed_sweep_of_an_external_write_retries_on_a_quiet_tick() -> None:
    store = _CountingStore(revision=2, edges={"A": ["A"]}, fail_on_edges=True)
    backend = _StubBackend(store)
    state = daemon._CycleSweepState(graph_revision=1)
    with pytest.raises(RuntimeError, match="locked"):
        _sweep(backend, state)
    store.fail_on_edges = False
    _sweep(backend, state, state_moved=False)
    assert [event for event, _ in backend.logger.calls] == ["dependency_cycle_detected"]
    store.reads.clear()
    _sweep(backend, state, state_moved=False)
    assert store.reads == []


def test_failed_dirt_drain_retries_without_restoring_unacquired_dirt(monkeypatch) -> None:
    store = _CountingStore(revision=2, edges={"A": ["A"]})
    backend = _StubBackend(store)
    state = daemon._CycleSweepState(graph_revision=1)

    def fail_drain():
        raise RuntimeError("dirt unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(store, "drain_dependency_dirt", fail_drain)
        patch.setattr(store, "restore_dependency_dirt", lambda _: pytest.fail("no dirt acquired"))
        with pytest.raises(RuntimeError, match="dirt unavailable"):
            _sweep(backend, state)

    _sweep(backend, state, state_moved=False)
    assert [event for event, _ in backend.logger.calls] == ["dependency_cycle_detected"]
    assert state.graph_revision == 2


@pytest.mark.asyncio
async def test_backed_off_loop_retries_a_failed_sweep_on_the_next_tick(monkeypatch) -> None:
    store = _CountingStore(revision=1)
    backend = _StubBackend(store)
    tick = 0
    reconciles = []
    reports = []

    async def gate(_backend):
        return {"graph.db": (store.revision, 0)}

    async def wait(_waiter, **_kwargs):
        nonlocal tick
        if any(event == "dependency_cycle_detected" for event, _ in backend.logger.calls):
            reports.append(tick)
        tick += 1
        if tick == 20:
            store.revision += 1
            store.edges = {"A": ["A"]}
            store.fail_on_edges = True
        if tick == 21:
            store.fail_on_edges = False
        if tick == 22:
            raise asyncio.CancelledError
        return False

    monkeypatch.setattr(daemon, "_read_input_gate", gate)
    monkeypatch.setattr(daemon, "_wait_for_tick", wait)
    monkeypatch.setattr(daemon, "_reconcile_once", lambda _: reconciles.append(tick))
    assert daemon._idle_backoff_multiple(20) == daemon._IDLE_BACKOFF_MAX_MULTIPLE
    with pytest.raises(asyncio.CancelledError):
        await daemon._reconcile_loop(backend)
    assert reports == [21]
    assert 20 in reconciles and 21 not in reconciles

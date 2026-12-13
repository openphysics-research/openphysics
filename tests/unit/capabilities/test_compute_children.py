"""The registry of compute children: one function starts them, one sweep stops
them.

``spawn`` records a child only where the process it got is running and a direct
child of this process, so a stand-in process object, whatever id it carries, is
never signalled. ``stop_all`` closes the registry, stops the recorded trees and
waits briefly for a spawn in flight, whose child's tree the spawn kills before
it stops counting. Every test runs against a registry of its own.
"""

from __future__ import annotations

import ast
import asyncio
import copy
import os
import pickle
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psutil
import pytest

import openphysics.capabilities as capabilities_package
from openphysics.capabilities import _compute_children

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the children are POSIX shell stand-ins"
)

#: A launcher that starts a child of its own, writes the child's id, and waits.
_TREE = 'sleep 30 & echo $! > "$1"; wait'
#: The same, both ignoring the termination.
_STUBBORN_TREE = "trap '' TERM; " + _TREE


@pytest.fixture(autouse=True)
def _own_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_compute_children, "_REGISTRY", _compute_children._Registry())


def _gone(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def _kill_if_alive(pid: int | None) -> None:
    if pid is not None and not _gone(pid):
        psutil.Process(pid).kill()


async def _wait_for_file(path: Path, bound: float = 5.0) -> int:
    deadline = time.monotonic() + bound
    while not path.exists() or not path.read_text().strip():
        if time.monotonic() > deadline:
            pytest.fail(f"{path.name} was never written")
        await asyncio.sleep(0.01)
    return int(path.read_text())


async def _wait_gone(pid: int, bound: float = 5.0) -> bool:
    deadline = time.monotonic() + bound
    while not _gone(pid):
        if time.monotonic() > deadline:
            return False
        await asyncio.sleep(0.01)
    return True


def test_a_running_child_is_recorded_and_its_tree_stopped(tmp_path: Path) -> None:
    """Fails where the sweep stops a recorded kernel at its root only, or
    misses a real kernel the filter for stand-ins must keep."""
    child_file = tmp_path / "child"

    async def scenario() -> tuple[int, int]:
        process = await _compute_children.spawn("sh", "-c", _TREE, "sh", str(child_file))
        child = await _wait_for_file(child_file)
        try:
            assert [handle.pid for handle in _compute_children._REGISTRY.children] == [
                process.pid
            ]
            await asyncio.to_thread(_compute_children.stop_all, 0.3)
            await asyncio.wait_for(process.wait(), 5)
            assert await _wait_gone(child)
            return process.pid, child
        finally:
            _kill_if_alive(child)

    asyncio.run(scenario())


def test_a_recorded_child_that_has_ended_is_not_signalled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fails where the sweep signals what it recorded without asking whether
    it still runs: the id may by then name another process."""
    stopped: list[list[Any]] = []
    monkeypatch.setattr(
        _compute_children._CONTROLLER,
        "terminate_trees",
        lambda processes, grace: stopped.append(list(processes)),
    )

    async def scenario() -> None:
        process = await _compute_children.spawn("sleep", "0.2")
        assert [handle.pid for handle in _compute_children._REGISTRY.children] == [
            process.pid
        ]
        await asyncio.wait_for(process.wait(), 5)
        _compute_children.stop_all(0.3)

    asyncio.run(scenario())
    assert stopped == []


def test_a_stand_in_naming_a_living_non_child_is_neither_recorded_nor_signalled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fails where the registry records whatever id a spawn hands back: the
    compute tests' stand-ins carry made-up ids, and a living process of that id
    would be killed by the sweep."""
    launcher = subprocess.run(
        ["sh", "-c", "sleep 30 >/dev/null 2>&1 & echo $!"],
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )
    bystander = int(launcher.stdout)
    try:
        assert psutil.Process(bystander).ppid() != os.getpid()

        async def fake_spawn(*args: Any, **kwargs: Any) -> Any:
            return SimpleNamespace(pid=bystander, returncode=None)

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

        async def scenario() -> Any:
            return await _compute_children.spawn("cmaple")

        stand_in = asyncio.run(scenario())
        assert stand_in.pid == bystander
        assert _compute_children._REGISTRY.children == []
        _compute_children.stop_all(0.3)
        assert not _gone(bystander)
    finally:
        _kill_if_alive(bystander)


@pytest.mark.parametrize(
    "stand_in",
    [
        object(),
        SimpleNamespace(returncode=None),
        SimpleNamespace(pid=None, returncode=None),
        SimpleNamespace(pid="1234", returncode=None),
        SimpleNamespace(pid=True, returncode=None),
        SimpleNamespace(pid=-5, returncode=None),
        SimpleNamespace(pid=0, returncode=None),
        SimpleNamespace(pid=10**12, returncode=None),
        SimpleNamespace(pid=os.getpid(), returncode=None),
    ],
    ids=["bare", "no-pid", "none", "text", "bool", "negative", "zero", "huge", "self"],
)
def test_a_stand_in_without_a_usable_running_id_does_not_fail_the_spawn(
    monkeypatch: pytest.MonkeyPatch, stand_in: Any
) -> None:
    """Fails where finding out whether a process object is a running child
    raises into the spawn, which the compute tests' stand-ins would hit."""
    async def fake_spawn(*args: Any, **kwargs: Any) -> Any:
        return stand_in

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    async def scenario() -> Any:
        return await _compute_children.spawn("wolframscript")

    assert asyncio.run(scenario()) is stand_in
    assert _compute_children._REGISTRY.children == []
    assert _compute_children._REGISTRY.in_flight == 0


def test_a_live_direct_child_whose_process_object_has_ended_is_not_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fails where the registry records a child its process object reports as
    ended: by the time of the sweep its id may name another process."""
    child = subprocess.Popen(["sleep", "30"])
    try:
        answers = iter(
            [
                SimpleNamespace(pid=child.pid, returncode=0),
                SimpleNamespace(pid=child.pid, returncode=None),
            ]
        )

        async def fake_spawn(*args: Any, **kwargs: Any) -> Any:
            return next(answers)

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

        async def scenario() -> None:
            await _compute_children.spawn("cmaple")
            assert _compute_children._REGISTRY.children == []
            await _compute_children.spawn("cmaple")
            assert [handle.pid for handle in _compute_children._REGISTRY.children] == [
                child.pid
            ]

        asyncio.run(scenario())
    finally:
        child.kill()
        child.wait()


def test_an_ended_child_is_dropped_when_the_next_is_recorded() -> None:
    """Fails where the registry keeps every child it ever recorded."""

    async def scenario() -> None:
        first = await _compute_children.spawn("sleep", "0.05")
        await asyncio.wait_for(first.wait(), 5)
        second = await _compute_children.spawn("sleep", "30")
        try:
            assert [handle.pid for handle in _compute_children._REGISTRY.children] == [
                second.pid
            ]
        finally:
            second.kill()
            await second.wait()

    asyncio.run(scenario())


class _CountingTime:
    """Stands in for the registry's ``time``: the clock is real, each sleep is
    counted."""

    def __init__(self) -> None:
        self.sleeps = 0
        self.monotonic = time.monotonic

    def sleep(self, seconds: float) -> None:
        self.sleeps += 1
        time.sleep(seconds)


@pytest.fixture
def counting_time(monkeypatch: pytest.MonkeyPatch) -> _CountingTime:
    clock = _CountingTime()
    monkeypatch.setattr(_compute_children, "time", clock)
    return clock


def test_a_spawn_that_raises_stops_counting(
    monkeypatch: pytest.MonkeyPatch, counting_time: _CountingTime
) -> None:
    """Fails where the in-flight count is ended only on a spawn that
    succeeds: one missing kernel executable would make every later sweep wait
    out its half second."""

    async def failing_spawn(*args: Any, **kwargs: Any) -> Any:
        raise FileNotFoundError(2, "No such file or directory", "cmaple")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", failing_spawn)

    async def scenario() -> None:
        await _compute_children.spawn("cmaple")

    with pytest.raises(FileNotFoundError):
        asyncio.run(scenario())
    assert _compute_children._REGISTRY.in_flight == 0
    _compute_children.stop_all()
    assert counting_time.sleeps == 0


def test_stop_all_stops_a_tree_once_however_often_it_is_called(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, counting_time: _CountingTime
) -> None:
    """Fails where a later call, at the same moment from another thread or
    after, stops the trees again or waits: the exit calls it from its claim
    and as an exit hook."""
    child_file = tmp_path / "child"
    stops: list[list[int]] = []
    real_terminate_trees = _compute_children._CONTROLLER.terminate_trees

    def recording_terminate_trees(processes: Any, grace: float) -> None:
        stops.append([process.pid for process in processes])
        real_terminate_trees(processes, grace)

    monkeypatch.setattr(
        _compute_children._CONTROLLER, "terminate_trees", recording_terminate_trees
    )

    async def scenario() -> None:
        process = await _compute_children.spawn(
            "sh", "-c", _STUBBORN_TREE, "sh", str(child_file)
        )
        child = await _wait_for_file(child_file)
        try:
            barrier = threading.Barrier(2)

            def call() -> None:
                barrier.wait()
                _compute_children.stop_all(0.1)

            threads = [threading.Thread(target=call) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                await asyncio.to_thread(thread.join, 5)
            _compute_children.stop_all(0.1)
            await asyncio.wait_for(process.wait(), 5)
            assert await _wait_gone(child)
            assert stops == [[process.pid]]
        finally:
            _kill_if_alive(child)

    asyncio.run(scenario())
    assert counting_time.sleeps == 0


def _held_spawn(release: Any) -> Any:
    """A ``create_subprocess_exec`` that starts the child and returns it only
    once ``release()`` is true."""
    real_spawn = asyncio.create_subprocess_exec

    async def held_spawn(*args: Any, **kwargs: Any) -> Any:
        process = await real_spawn(*args, **kwargs)
        while not release():
            await asyncio.sleep(0.005)
        return process

    return held_spawn


def test_only_the_call_that_closes_the_registry_waits_for_a_spawn_in_flight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, counting_time: _CountingTime
) -> None:
    """Fails where every call waits for the spawns in flight: a spawn that
    never returns would cost the exit a wait per call. Also fails where the
    wait has no bound."""
    child_file = tmp_path / "child"
    released = threading.Event()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _held_spawn(released.is_set))
    monkeypatch.setattr(_compute_children, "_IN_FLIGHT_WAIT_S", 0.05)
    sleeps: dict[str, int] = {}

    def sweeps() -> None:
        _compute_children.stop_all()
        sleeps["closing call"] = counting_time.sleeps
        _compute_children.stop_all()
        sleeps["later call"] = counting_time.sleeps - sleeps["closing call"]

    async def scenario() -> None:
        task = asyncio.create_task(
            _compute_children.spawn("sh", "-c", _TREE, "sh", str(child_file))
        )
        child = await _wait_for_file(child_file)
        try:
            await asyncio.wait_for(asyncio.to_thread(sweeps), 5)
            assert _compute_children._REGISTRY.in_flight == 1
            released.set()
            process = await asyncio.wait_for(task, 5)
            await asyncio.wait_for(process.wait(), 5)
            assert await _wait_gone(child)
        finally:
            released.set()
            _kill_if_alive(child)

    asyncio.run(scenario())
    assert sleeps["closing call"] > 0
    assert sleeps["later call"] == 0


def test_the_wait_for_spawns_in_flight_is_half_a_second() -> None:
    """Fails where the closing sweep waits other than half a second for the
    spawns in flight: longer, an exit with a spawn that never returns is
    delayed; shorter, a kernel whose spawn lands just after is left."""
    assert _compute_children._IN_FLIGHT_WAIT_S == 0.5


def test_a_spawn_in_flight_when_the_registry_closes_has_its_tree_killed_before_it_stops_counting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A child exists before ``create_subprocess_exec`` returns it. The spawn is
    held until the sweep has closed the registry. Fails where a late child is
    killed at its root only (its own child is left), where the spawn stops
    counting before the kill (the sweep returns first and the process leaves
    before the kill runs), and where the kill is made under the registry's
    lock."""
    child_file = tmp_path / "child"
    registry = _compute_children._REGISTRY
    order: list[str] = []
    real_terminate_trees = _compute_children._CONTROLLER.terminate_trees

    def recording_terminate_trees(processes: Any, grace: float) -> None:
        order.append("lock held" if registry.lock.locked() else "lock free")
        # A kill that takes a moment, so a sweep that stopped waiting early
        # returns inside it.
        time.sleep(0.05)
        real_terminate_trees(processes, grace)
        order.append("killed")

    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", _held_spawn(lambda: registry.closing)
    )
    monkeypatch.setattr(
        _compute_children._CONTROLLER, "terminate_trees", recording_terminate_trees
    )
    # The sweep's wait never runs out before the held spawn has landed.
    monkeypatch.setattr(_compute_children, "_IN_FLIGHT_WAIT_S", 30.0)

    def sweep() -> None:
        _compute_children.stop_all(0.3)
        order.append("stop_all returned")

    async def scenario() -> None:
        task = asyncio.create_task(
            _compute_children.spawn("sh", "-c", _TREE, "sh", str(child_file))
        )
        child = await _wait_for_file(child_file)
        try:
            sweeper = threading.Thread(target=sweep)
            sweeper.start()
            process = await asyncio.wait_for(task, 5)
            await asyncio.to_thread(sweeper.join, 5)
            await asyncio.wait_for(process.wait(), 5)
            assert await _wait_gone(child), "the late child's own child was left"
            with pytest.raises(_compute_children.ComputeChildrenClosing):
                await _compute_children.spawn("true")
        finally:
            registry.closing = True
            _kill_if_alive(child)

    asyncio.run(scenario())
    assert order == ["lock free", "killed", "stop_all returned"]
    assert registry.in_flight == 0


def test_a_late_kill_that_raises_does_not_fail_the_spawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fails where an error of the late kill reaches the spawn site, which
    would report a launch failure for a kernel that was started."""
    child_file = tmp_path / "child"
    registry = _compute_children._REGISTRY

    def failing_terminate_trees(processes: Any, grace: float) -> None:
        raise RuntimeError("the kill failed")

    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", _held_spawn(lambda: registry.closing)
    )
    monkeypatch.setattr(
        _compute_children._CONTROLLER, "terminate_trees", failing_terminate_trees
    )
    monkeypatch.setattr(_compute_children, "_IN_FLIGHT_WAIT_S", 30.0)

    async def scenario() -> None:
        task = asyncio.create_task(
            _compute_children.spawn("sh", "-c", _TREE, "sh", str(child_file))
        )
        child = await _wait_for_file(child_file)
        process = None
        try:
            sweeper = threading.Thread(target=_compute_children.stop_all)
            sweeper.start()
            process = await asyncio.wait_for(task, 5)
            await asyncio.to_thread(sweeper.join, 5)
            assert registry.in_flight == 0
        finally:
            registry.closing = True
            _kill_if_alive(child)
            if process is not None and process.returncode is None:
                process.kill()
                await process.wait()

    asyncio.run(scenario())


def test_a_late_stand_in_naming_a_living_non_child_is_not_killed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fails where the late kill is made without the direct-child rule: a
    stand-in returned after the registry closed would have the process its id
    names killed."""
    launcher = subprocess.run(
        ["sh", "-c", "sleep 30 >/dev/null 2>&1 & echo $!"],
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
    )
    bystander = int(launcher.stdout)
    stops: list[Any] = []
    try:

        async def closing_spawn(*args: Any, **kwargs: Any) -> Any:
            # The sweep begins while the spawn is in flight.
            _compute_children._REGISTRY.closing = True
            return SimpleNamespace(pid=bystander, returncode=None)

        monkeypatch.setattr(asyncio, "create_subprocess_exec", closing_spawn)
        monkeypatch.setattr(
            _compute_children._CONTROLLER,
            "terminate_trees",
            lambda processes, grace: stops.append(list(processes)),
        )

        async def scenario() -> Any:
            return await _compute_children.spawn("cmaple")

        assert asyncio.run(scenario()).pid == bystander
        assert stops == []
        assert not _gone(bystander)
    finally:
        _kill_if_alive(bystander)


def test_a_spawn_after_the_registry_closed_is_refused_with_its_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fails where a spawn begun after the sweep starts a kernel nothing will
    stop, refuses with something the spawn sites do not catch, or refuses with
    no reason for the evaluation's result to carry."""
    started: list[tuple[Any, ...]] = []

    async def fake_spawn(*args: Any, **kwargs: Any) -> Any:
        started.append(args)
        return SimpleNamespace(pid=None, returncode=None)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
    _compute_children.stop_all()

    async def scenario() -> None:
        await _compute_children.spawn("cmaple")

    with pytest.raises(_compute_children.ComputeChildrenClosing) as refused:
        asyncio.run(scenario())
    assert started == []
    assert isinstance(refused.value, Exception)
    assert str(refused.value) == "OpenPhysics is shutting down; no kernel was started."


def test_the_refusal_survives_a_copy_and_a_pickle_with_its_message() -> None:
    """Fails where the refusal's constructor takes no message: ``copy`` and
    ``pickle`` rebuild an exception from its ``args``, and raise instead."""
    _compute_children.stop_all()

    async def scenario() -> None:
        await _compute_children.spawn("cmaple")

    with pytest.raises(_compute_children.ComputeChildrenClosing) as refused:
        asyncio.run(scenario())
    for rebuilt in (copy.copy(refused.value), pickle.loads(pickle.dumps(refused.value))):
        assert type(rebuilt) is _compute_children.ComputeChildrenClosing
        assert str(rebuilt) == "OpenPhysics is shutting down; no kernel was started."


def test_the_exit_hook_is_registered_when_the_first_spawn_begins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A child exists before ``create_subprocess_exec`` returns it. Fails where
    the sweep becomes an exit hook only once a child is recorded: an ordinary
    exit while the first spawn is in flight then finds no hook and leaves that
    kernel. Fails as well where each spawn registers it again."""
    registered: list[Any] = []
    seen_at_spawn: list[list[Any]] = []
    monkeypatch.setattr(_compute_children, "_EXIT_HOOK_REGISTERED", False)
    monkeypatch.setattr(_compute_children.atexit, "register", registered.append)

    async def fake_spawn(*args: Any, **kwargs: Any) -> Any:
        seen_at_spawn.append(list(registered))
        return SimpleNamespace(pid=None, returncode=None)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)

    async def scenario() -> None:
        for _ in range(3):
            await _compute_children.spawn("cmaple")

    asyncio.run(scenario())
    assert seen_at_spawn == [[_compute_children.stop_all]] * 3
    assert registered == [_compute_children.stop_all]


def test_stop_trees_gives_the_grace_it_is_handed(tmp_path: Path) -> None:
    """Fails where the pools' tree stop hands the controller another grace: a
    tree that ignores the termination is then killed before the grace is
    out."""
    child_file = tmp_path / "child"
    launcher = subprocess.Popen(
        ["sh", "-c", _STUBBORN_TREE + "; exec sleep 30", "sh", str(child_file)],
        stdin=subprocess.DEVNULL,
    )
    child: int | None = None
    try:
        deadline = time.monotonic() + 5
        while not child_file.exists() or not child_file.read_text().strip():
            assert time.monotonic() < deadline, "the stand-in tree did not start"
            time.sleep(0.01)
        child = int(child_file.read_text())
        started = time.monotonic()
        _compute_children.stop_trees([psutil.Process(launcher.pid)], 0.3)
        elapsed = time.monotonic() - started
        assert launcher.wait(timeout=5) == -9
        assert elapsed >= 0.3
    finally:
        if launcher.poll() is None:
            launcher.kill()
            launcher.wait()
        _kill_if_alive(child)


def test_no_capability_module_starts_a_subprocess_but_through_the_registry() -> None:
    """Fails where a capability calls ``create_subprocess_exec`` itself: its
    child is never recorded, and the exit leaves it running."""
    root = Path(capabilities_package.__file__).parent
    registry_module = Path(_compute_children.__file__).resolve()
    callers: list[str] = []
    for path in sorted(root.rglob("*.py")):
        if path.resolve() == registry_module:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            name = None
            if isinstance(node, ast.Attribute):
                name = node.attr
            elif isinstance(node, ast.Name):
                name = node.id
            if name in {"create_subprocess_exec", "create_subprocess_shell"}:
                callers.append(f"{path.relative_to(root)}:{node.lineno}")
    assert callers == []

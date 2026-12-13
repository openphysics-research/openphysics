"""``ProcessTreeController.terminate_trees`` stops several process trees under
one grace period, stops a root alone where its children cannot be listed, and
leaves alone a handle whose process has ended.

The one-grace rule is held by a recording double of ``psutil``: every tree is
sent the termination, one wait covers them all with the grace, and the kill
comes after it. A run over real trees shows the same call stops them.

A stop waits by asking each process whether it still runs, and collects no
exit status: a child of an event loop that a stop ended is reported by the
loop with the signal it died of. A child that nothing else waits on shows
what the wait decides: the stop returns as soon as such a child has ended,
and the child's own ``wait()`` answers the signal it died of. The double's
answers to the question hold the rest: an ended process that is not yet
collected, and one the question finds gone, count as ended; one that cannot
be asked counts as alive and is killed after the grace.
"""

from __future__ import annotations

import asyncio
import signal
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psutil
import pytest

from openphysics.oscompat import ProcessTreeController

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the trees are POSIX shell stand-ins"
)

#: A launcher that ignores the termination, starts a child that ignores it as
#: well, writes the child's id and waits for it.
_STUBBORN_TREE = "trap '' TERM; sleep 30 & echo $! > \"$1\"; wait"


class _Calls:
    def __init__(self) -> None:
        self.log: list[tuple[Any, ...]] = []


class _FakeProcess:
    def __init__(
        self,
        calls: _Calls,
        pid: int,
        children: list[_FakeProcess] | None = None,
        *,
        running: bool = True,
        listing_error: type[BaseException] | None = None,
        liveness_error: type[BaseException] | None = None,
    ) -> None:
        self.calls = calls
        self.pid = pid
        self._children = children or []
        self._running = running
        self._listing_error = listing_error
        self._liveness_error = liveness_error

    def is_running(self) -> bool:
        if self._liveness_error is not None:
            raise self._liveness_error(self.pid)
        return self._running

    def children(self, recursive: bool = False) -> list[_FakeProcess]:
        if self._listing_error is not None:
            raise self._listing_error(self.pid)
        return list(self._children)

    def status(self) -> str:
        """Asked by the stop's wait; the double's processes never end."""
        self.calls.log.append(("status", self.pid))
        return psutil.STATUS_RUNNING

    def terminate(self) -> None:
        self.calls.log.append(("terminate", self.pid))

    def kill(self) -> None:
        self.calls.log.append(("kill", self.pid))


def _recording_psutil(calls: _Calls) -> Any:
    class _Psutil:
        NoSuchProcess = psutil.NoSuchProcess
        ZombieProcess = psutil.ZombieProcess
        AccessDenied = psutil.AccessDenied
        STATUS_ZOMBIE = psutil.STATUS_ZOMBIE

        @staticmethod
        def wait_procs(processes: list[_FakeProcess], timeout: float) -> tuple[list, list]:
            calls.log.append(("wait", sorted(process.pid for process in processes), timeout))
            return [], list(processes)

    return _Psutil


def test_two_trees_are_waited_for_once_under_one_grace() -> None:
    """Fails where each tree is given a grace of its own (two waits, twice the
    time), where the kill comes before the wait, and where the wait waits on a
    process instead of asking whether it still runs."""
    calls = _Calls()
    roots = [
        _FakeProcess(calls, 10, [_FakeProcess(calls, 11)]),
        _FakeProcess(calls, 20, [_FakeProcess(calls, 21)]),
    ]
    started = time.monotonic()
    ProcessTreeController(psutil_module=_recording_psutil(calls)).terminate_trees(roots, 0.4)
    elapsed = time.monotonic() - started

    assert not [entry for entry in calls.log if entry[0] == "wait"]
    asked = [index for index, entry in enumerate(calls.log) if entry[0] == "status"]
    first, last = asked[0], asked[-1]
    assert sorted(pid for _kind, pid in calls.log[:first]) == [10, 11, 20, 21]
    assert all(kind == "terminate" for kind, _ in calls.log[:first])
    assert all(kind == "status" for kind, _ in calls.log[first : last + 1])
    # Every round of the one wait asks all four.
    counts = {pid: 0 for pid in (10, 11, 20, 21)}
    for _kind, pid in calls.log[first : last + 1]:
        counts[pid] += 1
    assert len(set(counts.values())) == 1 and counts[10] > 1
    assert sorted(pid for _kind, pid in calls.log[last + 1 :]) == [10, 11, 20, 21]
    assert all(kind == "kill" for kind, _ in calls.log[last + 1 :])
    assert 0.4 <= elapsed < 0.7


@pytest.mark.parametrize(
    "error", [psutil.AccessDenied, psutil.ZombieProcess, psutil.NoSuchProcess]
)
def test_a_root_whose_children_cannot_be_listed_is_stopped_alone(
    error: type[BaseException],
) -> None:
    """Fails where a listing that raises skips the whole tree, root included,
    where ``terminate_tree`` stops the root."""
    calls = _Calls()
    root = _FakeProcess(calls, 10, [_FakeProcess(calls, 11)], listing_error=error)
    ProcessTreeController(psutil_module=_recording_psutil(calls)).terminate_trees([root], 0.0)
    assert calls.log == [("terminate", 10), ("status", 10), ("kill", 10)]


def test_a_root_whose_liveness_cannot_be_read_is_skipped() -> None:
    """Fails where an error in asking whether a root still runs escapes the
    call, or lets the root be signalled when its id may name another process."""
    calls = _Calls()
    root = _FakeProcess(calls, 10, liveness_error=psutil.NoSuchProcess)
    ProcessTreeController(psutil_module=_recording_psutil(calls)).terminate_trees([root], 0.0)
    assert calls.log == []


def test_an_ended_process_is_skipped() -> None:
    """Fails where a handle is signalled without asking whether its process
    still runs: its id may by then name another process."""
    calls = _Calls()
    ended = _FakeProcess(calls, 10, running=False)
    ProcessTreeController(psutil_module=_recording_psutil(calls)).terminate_trees([ended], 0.1)
    assert calls.log == []


def test_no_handles_waits_for_nothing() -> None:
    """Fails where nothing to stop still waits out the grace."""
    calls = _Calls()
    ProcessTreeController(psutil_module=_recording_psutil(calls)).terminate_trees([], 5.0)
    assert calls.log == []


class _AskedProcess(_FakeProcess):
    """A double whose answer to the stop's question changes after
    ``ends_after`` asks: ``"zombie"`` reports the status of an ended process
    that is not yet collected, an error class is raised by the question, and
    ``"denied"`` raises ``AccessDenied`` on every ask."""

    def __init__(self, calls: _Calls, pid: int, *, ends_after: int, answer: Any) -> None:
        super().__init__(calls, pid)
        self.asked = 0
        self.ends_after = ends_after
        self.answer = answer

    def status(self) -> str:
        self.asked += 1
        self.calls.log.append(("status", self.pid))
        if self.answer == "denied":
            raise psutil.AccessDenied(self.pid)
        if self.asked > self.ends_after:
            if self.answer == "zombie":
                return psutil.STATUS_ZOMBIE
            raise self.answer(self.pid)
        return psutil.STATUS_RUNNING


@pytest.mark.parametrize(
    "answer",
    ["zombie", psutil.NoSuchProcess, psutil.ZombieProcess],
    ids=["not-yet-collected", "no-such-process", "zombie-process"],
)
def test_a_stop_returns_once_every_process_has_ended_and_kills_nothing(answer: Any) -> None:
    """Fails where an ended process that is not yet collected, or one the
    question finds gone, counts as alive: the stop then waits out its whole
    grace and kills it. Fails as well where the stop sleeps the rest of the
    grace before it asks again."""
    calls = _Calls()
    roots = [
        _AskedProcess(calls, 10, ends_after=3, answer=answer),
        _AskedProcess(calls, 11, ends_after=1, answer=answer),
    ]
    started = time.monotonic()
    ProcessTreeController(psutil_module=_recording_psutil(calls)).terminate_trees(roots, 6.0)
    elapsed = time.monotonic() - started

    assert elapsed < 3.0
    assert not [entry for entry in calls.log if entry[0] == "kill"]
    assert [entry for entry in calls.log if entry[0] == "terminate"] == [
        ("terminate", 10),
        ("terminate", 11),
    ]


def test_a_process_that_cannot_be_asked_is_killed_after_the_grace() -> None:
    """Fails where a process the stop cannot ask counts as ended: it is then
    never killed."""
    calls = _Calls()
    root = _AskedProcess(calls, 10, ends_after=0, answer="denied")
    started = time.monotonic()
    ProcessTreeController(psutil_module=_recording_psutil(calls)).terminate_trees([root], 0.2)
    elapsed = time.monotonic() - started

    assert elapsed >= 0.2
    assert calls.log[0] == ("terminate", 10)
    assert calls.log[-1] == ("kill", 10)


def _start_stubborn_tree(child_file: Path) -> tuple[subprocess.Popen[bytes], int]:
    launcher = subprocess.Popen(["sh", "-c", _STUBBORN_TREE, "sh", str(child_file)])
    deadline = time.monotonic() + 5
    while not child_file.exists() or not child_file.read_text().strip():
        if time.monotonic() > deadline:
            launcher.kill()
            launcher.wait()
            pytest.fail("the stand-in tree did not start")
        time.sleep(0.01)
    return launcher, int(child_file.read_text())


def _gone(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def _wait_gone(pid: int, bound: float = 5.0) -> bool:
    deadline = time.monotonic() + bound
    while not _gone(pid):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.01)
    return True


class _ChildlessProcess(psutil.Process):
    """A real process whose tree is the process alone. Listing every child's
    tree is what takes a hundred stops past the unit budget, and the stop's
    wait is what is under test."""

    def children(self, recursive: bool = False) -> list[psutil.Process]:
        return []


_CHILDLESS_PSUTIL = SimpleNamespace(
    Process=_ChildlessProcess,
    NoSuchProcess=psutil.NoSuchProcess,
    ZombieProcess=psutil.ZombieProcess,
    AccessDenied=psutil.AccessDenied,
    STATUS_ZOMBIE=psutil.STATUS_ZOMBIE,
    wait_procs=psutil.wait_procs,
)


def test_a_hundred_children_of_an_event_loop_are_reported_with_the_signal_they_died_of() -> None:
    """Fails where the stop's wait collects a child of this process: the event
    loop then finds the child gone and reports exit code 255 in place of the
    termination, for some ten to twenty of a hundred stopped in worker threads
    with the grace."""

    async def scenario() -> list[int | None]:
        children: list[asyncio.subprocess.Process] = []
        try:
            for _ in range(100):
                children.append(
                    await asyncio.create_subprocess_exec(
                        "sleep", "30", stdin=subprocess.DEVNULL
                    )
                )
            controller = ProcessTreeController(psutil_module=_CHILDLESS_PSUTIL)
            await asyncio.gather(
                *(
                    asyncio.to_thread(controller.terminate_tree, child.pid, 0.5)
                    for child in children
                )
            )
            return [await asyncio.wait_for(child.wait(), 5) for child in children]
        finally:
            for child in children:
                if child.returncode is None:
                    with suppress(ProcessLookupError):
                        child.kill()
                    await child.wait()

    codes = asyncio.run(scenario())

    assert codes == [-signal.SIGTERM] * 100


def test_a_root_that_ignores_the_termination_is_killed_after_the_grace(tmp_path: Path) -> None:
    """Fails where the kill after the grace is missing, and where it comes
    before the grace has run out: the root and its child both ignore the
    termination."""
    child_file = tmp_path / "child"

    async def scenario() -> tuple[int | None, int, float]:
        launcher = await asyncio.create_subprocess_exec(
            "sh", "-c", _STUBBORN_TREE, "sh", str(child_file), stdin=subprocess.DEVNULL
        )
        child: int | None = None
        try:
            deadline = time.monotonic() + 5
            while not child_file.exists() or not child_file.read_text().strip():
                assert time.monotonic() < deadline, "the stand-in tree did not start"
                await asyncio.sleep(0.01)
            child = int(child_file.read_text())
            started = time.monotonic()
            await asyncio.to_thread(ProcessTreeController().terminate_tree, launcher.pid, 0.3)
            elapsed = time.monotonic() - started
            code = await asyncio.wait_for(launcher.wait(), 5)
            assert _wait_gone(child), f"child {child} outlived its tree's stop"
            return code, child, elapsed
        finally:
            if launcher.returncode is None:
                with suppress(ProcessLookupError):
                    launcher.kill()
                await launcher.wait()
            if child is not None and not _gone(child):
                with suppress(psutil.NoSuchProcess):
                    psutil.Process(child).kill()

    code, _child, elapsed = asyncio.run(scenario())

    assert code == -signal.SIGKILL
    assert elapsed >= 0.3


def _end(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is None:
        process.kill()
        process.wait()


def test_a_child_nothing_else_waits_on_is_stopped_well_inside_the_grace() -> None:
    """Fails where the stop collects the child (its own ``wait()`` then
    answers 0), and where an ended child that is not yet collected counts as
    alive: the stop then waits out its whole grace of five seconds."""
    children = [
        subprocess.Popen(["sleep", "30"], stdin=subprocess.DEVNULL) for _ in range(3)
    ]
    try:
        started = time.monotonic()
        ProcessTreeController().terminate_trees(
            [psutil.Process(child.pid) for child in children], 5.0
        )
        elapsed = time.monotonic() - started
        codes = [child.wait(timeout=5) for child in children]
    finally:
        for child in children:
            _end(child)

    assert elapsed < 2.5
    assert codes == [-signal.SIGTERM] * 3


def test_a_child_nothing_else_waits_on_that_ignores_the_termination_answers_the_kill() -> None:
    """Fails where the stop collects what it killed: the child's own
    ``wait()`` then answers 0."""
    child = subprocess.Popen(
        ["sh", "-c", "trap '' TERM; echo ready; exec sleep 30"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
    )
    try:
        assert child.stdout is not None
        assert child.stdout.readline() == b"ready\n"
        started = time.monotonic()
        ProcessTreeController().terminate_trees([psutil.Process(child.pid)], 0.3)
        elapsed = time.monotonic() - started
        code = child.wait(timeout=5)
    finally:
        _end(child)
        if child.stdout is not None:
            child.stdout.close()

    assert elapsed >= 0.3
    assert code == -signal.SIGKILL


def test_two_real_trees_that_ignore_the_termination_are_stopped(tmp_path: Path) -> None:
    """Fails where the kill after the grace is missing: both trees ignore the
    termination."""
    trees = [_start_stubborn_tree(tmp_path / f"child-{index}") for index in range(2)]
    try:
        handles = [psutil.Process(launcher.pid) for launcher, _ in trees]
        ProcessTreeController().terminate_trees(handles, 0.2)
        for launcher, child in trees:
            launcher.wait(timeout=5)
            assert _wait_gone(child), f"child {child} outlived its tree's stop"
    finally:
        for launcher, child in trees:
            if launcher.poll() is None:
                launcher.kill()
                launcher.wait()
            if not _gone(child):
                try:
                    psutil.Process(child).kill()
                except psutil.NoSuchProcess:
                    pass

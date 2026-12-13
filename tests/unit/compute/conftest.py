"""Every compute test starts its kernels through a registry of its own.

The tests replace ``asyncio.create_subprocess_exec`` with stand-ins, some of
which carry made-up process ids; a fresh registry per test keeps what one test
spawned, and a closing mark one test set, out of the next.

``real_pool_kernels`` serves the kernel pools' spawns real processes instead: a
shell that starts a child of its own, writes the child's id and waits. It
records every tree stop the pools ask of the registry, and ends, by process
id, whatever a test leaves running."""

from __future__ import annotations

import asyncio
import itertools
import signal
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

import psutil
import pytest

from openphysics.capabilities import _compute_children

#: A launcher that starts a child of its own, writes the child's id, and waits.
_POOL_TREE = 'if [ -n "$2" ]; then exec 3>"$2/held"; fi; sleep 30 & echo $! > "$1"; wait'


@pytest.fixture(autouse=True)
def _own_compute_children_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_compute_children, "_REGISTRY", _compute_children._Registry())


def _gone(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


class RealPoolKernels:
    """The processes the pools' spawns got, the tree stops they asked for, and
    the process ``kill()`` calls they made."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self._tmp_path = tmp_path
        self.started: list[tuple[asyncio.subprocess.Process, Path]] = []
        #: Each tree stop: the roots' process ids and the grace.
        self.stops: list[tuple[list[int], float]] = []
        #: The ids of the processes whose own ``kill()`` was called.
        self.own_kills: list[int] = []
        self._children: list[int] = []
        self._names = itertools.count()
        real_spawn = asyncio.create_subprocess_exec
        real_stop_trees = _compute_children.stop_trees

        async def spawn(*_command: Any, **_kwargs: Any) -> asyncio.subprocess.Process:
            # Named before the first await: spawns run side by side.
            child_file = self._tmp_path / f"pool-child-{next(self._names)}"
            process = await real_spawn(
                "sh",
                "-c",
                _POOL_TREE,
                "sh",
                str(child_file),
                (_kwargs.get("env") or {}).get("OPENPHYSICS_WOLFRAM_TEMP", ""),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            own_kill = process.kill

            def recording_kill() -> None:
                self.own_kills.append(process.pid)
                own_kill()

            process.kill = recording_kill  # type: ignore[method-assign]
            self.started.append((process, child_file))
            # The kernel is handed over once its tree stands: a stop that lists
            # the tree before the child exists cannot reach the child.
            deadline = time.monotonic() + 5
            while not child_file.exists() or not child_file.read_text().strip():
                assert time.monotonic() < deadline, f"{child_file.name} was never written"
                await asyncio.sleep(0.005)
            return process

        def recording_stop_trees(handles: list[psutil.Process], grace_seconds: float) -> None:
            self.stops.append((sorted(handle.pid for handle in handles), grace_seconds))
            real_stop_trees(handles, grace_seconds)

        monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
        monkeypatch.setattr(_compute_children, "stop_trees", recording_stop_trees)

    @property
    def pids(self) -> list[int]:
        return [process.pid for process, _ in self.started]

    async def children(self, bound: float = 5.0) -> list[int]:
        """The id of each launcher's child, once each has written it; one
        child per launcher."""
        deadline = time.monotonic() + bound
        children: list[int] = []
        for _process, child_file in self.started:
            while not child_file.exists() or not child_file.read_text().strip():
                assert time.monotonic() < deadline, f"{child_file.name} was never written"
                await asyncio.sleep(0.01)
            children.append(int(child_file.read_text()))
        assert len(set(children)) == len(self.started)
        self._children = children
        return children

    async def assert_all_gone(self, bound: float = 5.0) -> None:
        """Every launcher ended, and the event loop reports how: by the
        termination or the kill, or with 0 where its child died first and its
        ``wait`` returned. A stop that collected the launcher would leave the
        loop to report 255. Every launcher's child is gone."""
        children = await self.children()
        for process, _ in self.started:
            code = await asyncio.wait_for(process.wait(), bound)
            assert code in (0, -signal.SIGTERM, -signal.SIGKILL), (
                f"launcher {process.pid} ended with {code}"
            )
        deadline = time.monotonic() + bound
        for child in children:
            while not _gone(child):
                assert time.monotonic() < deadline, f"child {child} outlived its kernel's stop"
                await asyncio.sleep(0.01)

    def assert_none_alive(self, children: list[int]) -> None:
        """At this moment, with no wait: every launcher collected by the event
        loop, and none with 255, and every child in ``children`` gone."""
        for process, _ in self.started:
            assert process.returncode is not None, f"launcher {process.pid} is still running"
            assert process.returncode in (0, -signal.SIGTERM, -signal.SIGKILL), (
                f"launcher {process.pid} ended with {process.returncode}"
            )
        for child in children:
            assert _gone(child), f"child {child} outlived its kernel's stop"

    def stops_of(self, pid: int) -> list[float]:
        """The grace of each tree stop that named ``pid``."""
        return [grace for pids, grace in self.stops if pid in pids]

    def end_all(self) -> None:
        for pid in [*self.pids, *self._children]:
            if not _gone(pid):
                with suppress(psutil.NoSuchProcess):
                    psutil.Process(pid).kill()
        for _process, child_file in self.started:
            if child_file.exists() and child_file.read_text().strip():
                child = int(child_file.read_text())
                if not _gone(child):
                    with suppress(psutil.NoSuchProcess):
                        psutil.Process(child).kill()


@pytest.fixture
def real_pool_kernels(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    kernels = RealPoolKernels(tmp_path, monkeypatch)
    try:
        yield kernels
    finally:
        kernels.end_all()

"""Process tree control and RSS watchdogs."""

from __future__ import annotations

import asyncio
import os
import signal
import time
from dataclasses import dataclass
from typing import Any

import psutil


@dataclass(frozen=True, slots=True)
class MemoryWatchResult:
    exceeded: bool
    limit_bytes: int
    observed_bytes: int


@dataclass(slots=True)
class MemoryWatchState:
    """What a running watch has seen, written by the watch and read by its
    caller at any moment.

    ``peak_bytes`` is the largest RSS sample the watch took. ``verdict`` is the
    watch's result where it found the tree over its limit, stored before the
    watch stops the tree, and ``None`` until then.

    A watch ends on its own schedule: once the child is gone it returns at its
    next poll, up to a poll interval after the caller has finished reading the
    child's streams, and a watch that stops a tree returns only after the
    tree's grace. A caller that does not wait that long cancels the watch and
    reads what it decided here instead of from its return value.
    """

    peak_bytes: int = 0
    verdict: MemoryWatchResult | None = None


#: How often a tree stop asks whether the processes it signalled have ended.
_STOP_POLL_SECONDS = 0.01


@dataclass(frozen=True, slots=True)
class ProcessGroup:
    """A POSIX group created for an owned child with ``start_new_session``."""

    pid: int
    leader: psutil.Process | None

    def _signal(self, signum: int) -> bool:
        # A group can outlive its leader. If that PID now names another
        # process, the original group has also ended.
        if (
            self.leader is not None
            and not self.leader.is_running()
            and psutil.pid_exists(self.pid)
        ):
            return False
        try:
            os.killpg(self.pid, signum)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def is_running(self) -> bool:
        return self._signal(0)

    def terminate(self) -> None:
        self._signal(signal.SIGTERM)

    def kill(self) -> None:
        self._signal(signal.SIGKILL)


class ProcessTreeController:
    """Best-effort cross-platform process-tree helpers."""

    def __init__(self, *, psutil_module: Any = psutil) -> None:
        self._psutil = psutil_module

    def collect_rss_bytes(self, pid: int) -> int:
        try:
            root = self._psutil.Process(pid)
        except self._process_errors():
            return 0

        total = self._rss_for(root)
        try:
            children = root.children(recursive=True)
        except self._process_errors():
            children = []
        for child in children:
            total += self._rss_for(child)
        return total

    def terminate_tree(self, pid: int, grace_seconds: float = 0.5) -> None:
        """Terminate the tree rooted at ``pid``, wait out the grace, and kill
        what is still alive. The stop collects no process's exit status (see
        :meth:`_stop`)."""
        try:
            root = self._psutil.Process(pid)
        except self._process_errors():
            return

        try:
            children = root.children(recursive=True)
        except self._process_errors():
            children = []
        self._stop([*children, root], grace_seconds)

    def terminate_trees(self, processes: Any, grace_seconds: float = 0.5) -> None:
        """Terminate several process trees under one grace period.

        ``processes`` are tree roots or owned process groups. A group can be
        signalled after its leader exits. A root whose process has ended, or
        whose id now names another process, is skipped: the handle carries its creation
        time, so a recycled id is never signalled. Every tree is sent the
        termination at once, all of them are waited for together, and what is
        still alive when the grace runs out is killed, so the whole call costs
        one grace however many trees it stops. A root whose children cannot be
        listed is stopped alone. The stop collects no process's exit status
        (see :meth:`_stop`)."""
        targets: dict[int, Any] = {}
        for root in processes:
            if isinstance(root, ProcessGroup):
                targets.setdefault(root.pid, root)
                continue
            try:
                if not root.is_running():
                    continue
            except self._process_errors():
                continue
            try:
                children = root.children(recursive=True)
            except self._process_errors():
                children = []
            for process in [*children, root]:
                targets.setdefault(process.pid, process)
        members = list(targets.values())
        if not members:
            return
        self._stop(members, grace_seconds)

    def _stop(self, members: list[Any], grace_seconds: float) -> None:
        """Send every member the termination, wait for all of them under one
        grace, and kill those still alive after it.

        The wait asks each process whether it still runs and counts one that
        has ended and is not yet collected as gone. It never waits on a
        process: a wait collects a child of this process, and the event loop
        that started that child then finds it gone and reports a made-up exit
        status in place of the one it ended with."""
        for process in members:
            try:
                process.terminate()
            except self._process_errors():
                continue

        deadline = time.monotonic() + max(grace_seconds, 0.0)
        alive = [process for process in members if not self._ended(process)]
        while alive:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(_STOP_POLL_SECONDS, remaining))
            alive = [process for process in alive if not self._ended(process)]

        for process in alive:
            try:
                process.kill()
            except self._process_errors():
                continue

    def _ended(self, process: Any) -> bool:
        """Has ``process`` ended? One that has exited and is not yet collected
        has; so has one whose id now names another process."""
        try:
            if not process.is_running():
                return True
            if isinstance(process, ProcessGroup):
                return False
            return process.status() == getattr(self._psutil, "STATUS_ZOMBIE", "zombie")
        except self._gone_errors():
            return True
        except self._process_errors():
            # A process that cannot be asked counts as alive, and is killed
            # once the grace has run out.
            return False

    async def watch_rss_limit(
        self,
        pid: int,
        limit_bytes: int,
        *,
        poll_interval: float = 0.25,
        grace_seconds: float = 0.5,
        state: MemoryWatchState | None = None,
    ) -> MemoryWatchResult:
        """Sample the tree's RSS until the process is gone or a sample passes
        ``limit_bytes``; then store the verdict in ``state``, stop the tree and
        return the verdict."""
        if limit_bytes <= 0:
            return MemoryWatchResult(exceeded=False, limit_bytes=limit_bytes, observed_bytes=0)

        observed = 0
        while True:
            observed = self.collect_rss_bytes(pid)
            if state is not None and observed > state.peak_bytes:
                state.peak_bytes = observed
            if observed == 0 and not self._process_exists(pid):
                return MemoryWatchResult(
                    exceeded=False,
                    limit_bytes=limit_bytes,
                    observed_bytes=observed,
                )
            if observed > limit_bytes:
                verdict = MemoryWatchResult(
                    exceeded=True,
                    limit_bytes=limit_bytes,
                    observed_bytes=observed,
                )
                if state is not None:
                    state.verdict = verdict
                await asyncio.to_thread(self.terminate_tree, pid, grace_seconds)
                return verdict
            await asyncio.sleep(max(poll_interval, 0.01))

    def _rss_for(self, process: Any) -> int:
        try:
            return int(process.memory_info().rss)
        except self._process_errors():
            return 0

    def _process_exists(self, pid: int) -> bool:
        try:
            process = self._psutil.Process(pid)
            is_running = getattr(process, "is_running", None)
            return bool(is_running()) if callable(is_running) else True
        except self._process_errors():
            return False

    def _gone_errors(self) -> tuple[type[BaseException], ...]:
        return tuple(
            error
            for error in (
                getattr(self._psutil, "NoSuchProcess", None),
                getattr(self._psutil, "ZombieProcess", None),
            )
            if error is not None
        )

    def _process_errors(self) -> tuple[type[BaseException], ...]:
        return tuple(
            error
            for error in (
                getattr(self._psutil, "NoSuchProcess", None),
                getattr(self._psutil, "ZombieProcess", None),
                getattr(self._psutil, "AccessDenied", None),
            )
            if error is not None
        )

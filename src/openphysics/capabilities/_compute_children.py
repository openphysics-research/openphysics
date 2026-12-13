"""The compute kernels this process starts, the handle and the tree stop a pool
discards one by, and the sweep that stops them.

:func:`spawn` starts and records an asynchronous compute child. The synchronous
identity probe uses :func:`run`, which records its process group or launcher
in the same registry.
:func:`stop_all` closes the registry and stops the process tree of every
recorded child that is still running. A process that is ending calls it before
anything that can block, so a Mathematica or Maple kernel an evaluation is
using does not outlive the server that started it. It is also an exit hook, for
an ordinary interpreter exit.

:func:`child_handle` is the handle a kernel pool takes on a kernel when it
spawns it, and :func:`stop_trees` stops the process trees of such handles
under one grace: a pool stops a kernel it discards through the two wherever it
holds a handle on it.

A child exists before its subprocess constructor returns it, so a spawn is
counted as in flight from before that call until its child is recorded. A spawn
that returns after the registry has closed has its child's tree killed at once,
before it stops counting, and :func:`stop_all` waits a short while for the
spawns in flight. The lock is held for bookkeeping only: nothing waits, awaits
or signals a process under it.
"""

from __future__ import annotations

import asyncio
import atexit
import os
import subprocess
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from typing import Any

import psutil

from ..oscompat import ProcessTreeController
from ..oscompat.process import ProcessGroup

#: The longest :func:`stop_all` waits for the spawns in flight to land.
_IN_FLIGHT_WAIT_S = 0.5
_IN_FLIGHT_POLL_S = 0.01
_PROBE_REAP_S = 0.1

_CONTROLLER = ProcessTreeController()


#: The refusal's message, which an evaluation's failure result carries as its
#: error.
_CLOSING_MESSAGE = "OpenPhysics is shutting down; no kernel was started."


class ComputeChildrenClosing(Exception):
    """A spawn refused because this process is ending.

    An ``Exception``, so a spawn site treats it as a spawn that failed."""


class _Registry:
    """The recorded children, the closing mark and the spawns in flight."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.closing = False
        self.in_flight = 0
        self.children: list[psutil.Process | ProcessGroup] = []


_REGISTRY = _Registry()


async def spawn(*argv: Any, **kwargs: Any) -> Any:
    """Start a compute child, as :func:`asyncio.create_subprocess_exec` does.

    Raises :class:`ComputeChildrenClosing` once the registry is closing. The
    child is recorded when it is a running direct child of this process; a
    process object that is not (a stand-in, an id that names another process,
    one without a usable id) is returned unrecorded. Where the registry closed
    while the spawn was in flight, the child's process tree is killed at once
    and the child returned to the caller, which sees it end."""
    with _starting_child() as registry:
        process = await asyncio.create_subprocess_exec(*argv, **kwargs)
        _record_or_kill(registry, process)
        return process


def run(
    argv: Sequence[str],
    *,
    timeout: float,
    grace_seconds: float,
    env: Mapping[str, str],
    deadline: float | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a bounded synchronous compute probe with both streams captured."""
    # OS-TEST(windows): Without a job object, the registry uses the live tree.
    own_group = os.name == "posix"
    with _starting_child() as registry:
        process = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            start_new_session=own_group,
        )
        handle = _record_or_kill(registry, process, own_group=own_group)
    try:
        stdout, stderr = process.communicate(timeout=_time_left(timeout, deadline))
    except BaseException as exc:
        stop_deadline = None if deadline is None else deadline - _PROBE_REAP_S
        try:
            if handle is not None:
                stop_trees([handle], _time_left(grace_seconds, stop_deadline))
            else:
                process.kill()
        except Exception:
            with suppress(OSError):
                process.kill()
        if isinstance(exc, subprocess.TimeoutExpired):
            # A timeout in communicate's final wait may carry no output, even
            # after both pipes were read. Retrying retains its pipe buffers.
            with suppress(OSError, ValueError, subprocess.SubprocessError):
                exc.output, exc.stderr = process.communicate(
                    timeout=_time_left(_PROBE_REAP_S, deadline)
                )
        raise
    finally:
        with registry.lock:
            if handle in registry.children:
                registry.children.remove(handle)
        # OS-TEST(windows): A reader thread can still be waiting on a pipe
        # inherited outside the live tree. Its EOF closes that pipe.
        if os.name == "posix":
            process.stdout.close()
            process.stderr.close()
        process.poll()
    return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)


def _time_left(maximum: float, deadline: float | None) -> float:
    if deadline is None:
        return maximum
    return max(0.0, min(maximum, deadline - time.monotonic()))


@contextmanager
def _starting_child() -> Iterator[_Registry]:
    registry = _REGISTRY
    with registry.lock:
        if registry.closing:
            raise ComputeChildrenClosing(_CLOSING_MESSAGE)
        _register_exit_hook()
        registry.in_flight += 1
    try:
        yield registry
    finally:
        with registry.lock:
            registry.in_flight -= 1


def stop_all(grace_seconds: float = 0.5) -> None:
    """Close the registry and stop every recorded child that is still running.

    The children's process trees are terminated under one grace period and
    killed after it. Then the call that closed the registry waits, for at most
    half a second, until no spawn is in flight; a spawn that lands in that time
    has its child's tree killed by :func:`spawn`. Every later call, from this
    thread or another, finds the registry closed and nothing recorded, and
    returns at once."""
    registry = _REGISTRY
    with registry.lock:
        if registry.closing:
            return
        registry.closing = True
        recorded = registry.children
        registry.children = []
        in_flight = registry.in_flight
    running = [child for child in recorded if _is_running(child)]
    if running:
        _CONTROLLER.terminate_trees(running, grace_seconds)
    if in_flight:
        deadline = time.monotonic() + _IN_FLIGHT_WAIT_S
        while time.monotonic() < deadline:
            with registry.lock:
                if registry.in_flight == 0:
                    return
            time.sleep(_IN_FLIGHT_POLL_S)


def child_handle(process: Any) -> psutil.Process | None:
    """A handle on ``process`` where it is running and a direct child of this
    process, else ``None``; never raises. Taken when a kernel is spawned, it
    names that process and no other for as long as the caller keeps it: the
    handle carries the process's creation time."""
    return _own_running_child(process)


def stop_trees(handles: list[psutil.Process | ProcessGroup], grace_seconds: float) -> None:
    """Stop the process trees rooted at ``handles`` under one grace period:
    the termination, then a kill of what is still alive after it. An exited
    root is skipped, while an owned group can outlive its leader. Blocks for
    up to the grace, so a caller on an event loop runs it in a worker thread."""
    _CONTROLLER.terminate_trees(handles, grace_seconds)


_EXIT_HOOK_REGISTERED = False


def _register_exit_hook() -> None:
    """Make :func:`stop_all` an exit hook, once, when the first spawn begins.
    Exit hooks run last-registered first, so it runs ahead of every hook
    registered before the first spawn, the kernel pools' among them: those
    stop an idle kernel's tree with no grace, or kill its launcher alone where
    they hold no handle on it, and the sweep has to find each tree while its
    root is still there."""
    global _EXIT_HOOK_REGISTERED
    if _EXIT_HOOK_REGISTERED:
        return
    _EXIT_HOOK_REGISTERED = True
    atexit.register(stop_all)


def _record_or_kill(
    registry: _Registry, process: Any, *, own_group: bool = False
) -> psutil.Process | ProcessGroup | None:
    leader = _own_running_child(process)
    handle = ProcessGroup(process.pid, leader) if own_group else leader
    if handle is None:
        return None
    with registry.lock:
        if not registry.closing:
            registry.children = [
                child for child in registry.children if _is_running(child)
            ]
            registry.children.append(handle)
            return handle
    try:
        _CONTROLLER.terminate_trees([handle], 0.0)
    except Exception:
        pass
    return handle


def _own_running_child(process: Any) -> psutil.Process | None:
    """A handle on ``process`` where it is running and a direct child of this
    process, else ``None``; never raises."""
    try:
        if process.returncode is not None:
            return None
        pid = process.pid
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
            return None
        handle = psutil.Process(pid)
        if handle.ppid() != os.getpid():
            return None
        return handle
    except Exception:
        return None


def _is_running(handle: psutil.Process | ProcessGroup) -> bool:
    try:
        return bool(handle.is_running())
    except Exception:
        return False

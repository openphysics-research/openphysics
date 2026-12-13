"""Two real daemon processes racing one project's first initialization.

The design accepts this window rather than eliminating it: two windows can each
spawn a pre-init daemon against the same folder — neither writes anything
durable, so neither publishes a lock — and both can submit
``POST /project/initialize`` before either has. What bounds the damage is
published per property: the lock rides the store-create step rather than the
end of the route, and the loser of the lock race detects the takeover and
reaps itself after draining.

Every one of those properties is pinned on its own elsewhere. This drives two
real daemons through the race and asserts the conjunction: one lock survives
and it is a live daemon's, the other exits with ``stop_reason ==
"lock_changed"``, and the surviving daemon still serves a consistent readiness
envelope.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

import httpx

import pytest

from openphysics.daemon_runtime import READY_PREFIX


@pytest.fixture(autouse=True)
def _hermetic_identity(hermetic_identity_env: None) -> None:
    """The daemons these tests spawn run init's compose in their own processes,
    out of reach of the in-process probe stub; the environment seam reaches
    them."""


# Wall-clock ceilings on the spawned daemons. Two concurrent inits each walk the
# real host capability screen and a full compose pass, and they contend for the
# same disk, so these are sized for a loaded machine rather than for the
# operation's own cost.
READY_TIMEOUT_SECONDS = 90.0
SHUTDOWN_TIMEOUT_SECONDS = 45.0
INITIALIZE_TIMEOUT_SECONDS = 300.0
REAP_TIMEOUT_SECONDS = 180.0
# Fast enough that the loser observes the takeover while the test is still
# watching, slow enough to be an ordinary poll rather than a spin.
LOCK_CHECK_INTERVAL_SECONDS = 0.2

_INIT_PAYLOAD = {"provider": "claude_code", "assistant_orchestrator": "split"}


@dataclass
class Daemon:
    process: subprocess.Popen[str]
    ready: dict[str, Any]

    @property
    def pid(self) -> int:
        return int(self.ready["pid"])

    @property
    def base(self) -> str:
        return f"http://{self.ready['host']}:{self.ready['port']}"

    @property
    def auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.ready['token']}"}


@contextmanager
def _spawn_daemon(project_root: Path) -> Iterator[Daemon]:
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "openphysics.daemon",
            "--project-root",
            str(project_root),
            "--host",
            "127.0.0.1",
            "--port",
            "0",
            "--idle-timeout-seconds",
            "0",
            "--lock-check-interval-seconds",
            str(LOCK_CHECK_INTERVAL_SECONDS),
            "--log-level",
            "warning",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=os.environ.copy(),
        text=True,
        bufsize=1,
    )
    try:
        deadline = time.monotonic() + READY_TIMEOUT_SECONDS
        assert process.stdout is not None
        record: dict[str, Any] | None = None
        while record is None and time.monotonic() < deadline:
            line = process.stdout.readline()
            if not line:
                if process.poll() is not None:
                    raise AssertionError(
                        f"daemon exited before ready line; rc={process.returncode}"
                    )
                time.sleep(0.05)
                continue
            if line.startswith(READY_PREFIX):
                record = json.loads(line[len(READY_PREFIX) :])
        assert record is not None, "daemon did not print its ready line"
        yield Daemon(process=process, ready=record)
    finally:
        if process.poll() is None:
            process.send_signal(signal.SIGTERM)
            try:
                process.wait(timeout=SHUTDOWN_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=SHUTDOWN_TIMEOUT_SECONDS)


def _stop_reasons(project_root: Path) -> dict[int, str]:
    """``pid -> stop_reason`` from every ``daemon_stopped`` record in the log.

    Both daemons write the one project log (under its own lock), and each
    record carries the writing daemon's pid in its context, so the loser's exit
    is identified without depending on which process wrote last.
    """
    log_path = project_root / ".openphysics" / "logs" / "openphysics.jsonl"
    if not log_path.exists():
        return {}
    reasons: dict[int, str] = {}
    for line in log_path.read_text(encoding="utf-8").splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if record.get("event") != "daemon_stopped":
            continue
        context = record.get("context") or {}
        if "pid" in context and "stop_reason" in context:
            reasons[int(context["pid"])] = str(context["stop_reason"])
    return reasons


def test_two_daemons_racing_a_first_init_leave_one_lock_and_one_project(
    tmp_path: Path,
) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    payload = dict(_INIT_PAYLOAD)
    daemon_path = project_root / ".openphysics" / "daemon.json"

    with ExitStack() as stack:
        first = stack.enter_context(_spawn_daemon(project_root))
        second = stack.enter_context(_spawn_daemon(project_root))
        # The premise of the race: both are up and neither has published a lock,
        # because a pre-init daemon has no project to publish one for.
        assert not daemon_path.exists()
        assert first.pid != second.pid

        outcomes: dict[int, Any] = {}
        release = threading.Barrier(3)

        def submit(daemon: Daemon) -> None:
            release.wait()
            try:
                reply = httpx.post(
                    f"{daemon.base}/project/initialize",
                    json=payload,
                    headers=daemon.auth,
                    timeout=INITIALIZE_TIMEOUT_SECONDS,
                )
                outcomes[daemon.pid] = reply.json()
            except Exception as exc:  # the loser may reap mid-reply
                outcomes[daemon.pid] = exc

        workers = [
            threading.Thread(target=submit, args=(daemon,))
            for daemon in (first, second)
        ]
        for worker in workers:
            worker.start()
        release.wait()
        for worker in workers:
            worker.join(timeout=INITIALIZE_TIMEOUT_SECONDS)
            assert not worker.is_alive(), "an initialize request never returned"

        # Exactly one lock, and it names one of the two daemons.
        assert daemon_path.exists()
        lock = json.loads(daemon_path.read_text(encoding="utf-8"))
        assert lock["pid"] in {first.pid, second.pid}
        winner, loser = (
            (first, second) if lock["pid"] == first.pid else (second, first)
        )

        # The loser detects the takeover and reaps itself; the winner is still up.
        assert loser.process.wait(timeout=REAP_TIMEOUT_SECONDS) is not None
        assert winner.process.poll() is None
        assert _stop_reasons(project_root).get(loser.pid) == "lock_changed"

        # The reaped daemon leaves the surviving record alone: after its cleanup
        # the lock is still the winner's, byte for byte.
        assert json.loads(daemon_path.read_text(encoding="utf-8")) == lock

        # The winner's own init reports a completed project, and the daemon the
        # lock points at is the one answering.
        assert outcomes[winner.pid]["initialized"] is True
        health = httpx.get(f"{winner.base}/health", timeout=30.0).json()
        assert health["initialized"] is True
        assert (health["pid"], health["port"]) == (lock["pid"], lock["port"])

        # The readiness envelope the extension polls is served, and it agrees
        # with the project the race left behind rather than with a half-screened
        # one: the project row reports the initialized tree, and the provider is
        # the one both payloads asked for.
        readiness = httpx.get(
            f"{winner.base}/readiness", headers=winner.auth, timeout=120.0
        ).json()
        checks = readiness.get("checks")
        assert isinstance(checks, list) and checks
        assert readiness.get("provider") == _INIT_PAYLOAD["provider"]
        assert Path(readiness["project_root"]) == project_root
        project_check = next(row for row in checks if row.get("id") == "project")
        assert ".openphysics/ initialized" in project_check["message"]

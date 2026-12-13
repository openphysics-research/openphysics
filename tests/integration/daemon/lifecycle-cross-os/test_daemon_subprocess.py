"""Subprocess-based daemon lifecycle tests.

These tests spawn `python -m openphysics.daemon` as a real OS process,
read the READY line from stdout, parse the lock file, exercise the
three named endpoints (`/health`, `/readiness`,
`/project/initialize`), and verify SIGTERM cleanup. Coverage:

- daemon binds an OS port and prints the READY line
- /health responds before /project/initialize (pre-init mode)
- /project/initialize creates the .openphysics/ tree, the v6 schema
  tables (communications, targets, paper_notes), and the daemon.json
  lock file
- SIGTERM unlinks daemon.json
- a two-daemons-race-for-init subcase: when a second daemon publishes
  its lock over the first, the first daemon's monitor notices the
  lock-file change and exits within the lock-check interval
"""

from __future__ import annotations

import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import httpx

from openphysics.daemon_runtime import READY_PREFIX
import pytest

from openphysics.project import project_fingerprint


@pytest.fixture(autouse=True)
def _hermetic_identity(hermetic_identity_env: None) -> None:
    """The spawned daemon composes in its own process, out of reach of the
    in-process probe stub; the environment seam reaches it."""


# Wall-clock ceilings on a spawned daemon. Every operation below finishes in
# well under a second on an idle machine; the caps are sized so a loaded one
# still clears them and only a genuine hang trips them.
HEALTH_TIMEOUT_SECONDS = 90.0
SHUTDOWN_TIMEOUT_SECONDS = 45.0
LOCK_CLEANUP_WAIT_SECONDS = 15.0
# Ceilings on the HTTP calls to that daemon: a plain read, and the initialize
# route, which builds the project tree and the schema.
READ_TIMEOUT_SECONDS = 30.0
INITIALIZE_TIMEOUT_SECONDS = 90.0

# Step 1 bedrock fields required by ``POST /project/initialize`` per
# ``daemon-api-contract.md`` §Project Lifecycle.
_INIT_PAYLOAD = {
    "provider": "claude_code",
    "assistant_orchestrator": "split",
}


def _auth(ready: dict) -> dict[str, str]:
    """Bearer headers from the READY line — the spawned daemon enforces its
    per-process token on every route except ``/health``."""
    return {"Authorization": f"Bearer {ready['token']}"}


def _readiness_record(process: subprocess.Popen[str], timeout: float = HEALTH_TIMEOUT_SECONDS) -> dict:
    deadline = time.monotonic() + timeout
    assert process.stdout is not None
    while time.monotonic() < deadline:
        line = process.stdout.readline()
        if not line:
            if process.poll() is not None:
                raise AssertionError(
                    f"daemon exited before ready line; rc={process.returncode}"
                )
            time.sleep(0.05)
            continue
        if line.startswith(READY_PREFIX):
            return json.loads(line[len(READY_PREFIX) :])
    raise AssertionError("daemon did not print READY line within timeout")


@contextmanager
def _spawn_daemon(
    project_root: Path,
    *,
    lock_check_interval_seconds: float = 0.2,
    idle_timeout_seconds: float = 0.0,
    extra_env: dict[str, str] | None = None,
) -> Iterator[tuple[subprocess.Popen[str], dict]]:
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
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
            str(idle_timeout_seconds),
            "--lock-check-interval-seconds",
            str(lock_check_interval_seconds),
            "--log-level",
            "warning",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
        bufsize=1,
    )
    try:
        record = _readiness_record(process)
        yield process, record
    finally:
        if process.poll() is None:
            process.send_signal(signal.SIGTERM)
            try:
                process.wait(timeout=SHUTDOWN_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=SHUTDOWN_TIMEOUT_SECONDS)


def _wait_for_lock(daemon_path: Path, *, timeout: float = HEALTH_TIMEOUT_SECONDS) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if daemon_path.exists():
            return json.loads(daemon_path.read_text(encoding="utf-8"))
        time.sleep(0.05)
    raise AssertionError(f"daemon lock file did not appear: {daemon_path}")


def _wait_for_lock_gone(daemon_path: Path, *, timeout: float = LOCK_CLEANUP_WAIT_SECONDS) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not daemon_path.exists():
            return
        time.sleep(0.05)
    raise AssertionError(f"daemon lock file was not cleaned up: {daemon_path}")


def test_daemon_subprocess_health_endpoint(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()

    with _spawn_daemon(project_root) as (process, ready):
        port = ready["port"]
        assert ready["host"] == "127.0.0.1"
        assert ready["initialized"] is False
        assert ready["pid"] == process.pid
        assert ready["project_root"] == str(project_root.resolve())
        assert "started_at" in ready and ready["started_at"]

        response = httpx.get(f"http://127.0.0.1:{port}/health", timeout=READ_TIMEOUT_SECONDS)
        response.raise_for_status()
        body = response.json()
        assert body["ok"] is True
        # Unauthenticated route: identity is a salted digest, never the path.
        assert "project_root" not in body
        assert body["project_fingerprint"] == project_fingerprint(
            project_root, body["fingerprint_salt"]
        )
        assert body["initialized"] is False
        assert body["pid"] == process.pid
        assert body["port"] == port


def test_daemon_subprocess_initialize_writes_lock_and_schema(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    daemon_path = project_root / ".openphysics" / "daemon.json"
    db_path = project_root / ".openphysics" / "graph.db"
    config_path = project_root / ".openphysics" / "config.json"

    with _spawn_daemon(project_root) as (process, ready):
        port = ready["port"]
        assert not daemon_path.exists(), "lock must not exist before initialize"

        response = httpx.post(
            f"http://127.0.0.1:{port}/project/initialize",
            json=_INIT_PAYLOAD,
            headers=_auth(ready),
            timeout=INITIALIZE_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        body = response.json()
        assert body["initialized"] is True

        assert config_path.exists()
        assert db_path.exists()

        lock = _wait_for_lock(daemon_path)
        assert lock["pid"] == process.pid
        assert lock["port"] == port
        assert lock["host"] == "127.0.0.1"
        assert lock["project_root"] == str(project_root.resolve())
        assert lock["started_at"] == ready["started_at"]

        with sqlite3.connect(db_path) as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
        for required in ("communications", "targets", "paper_notes", "nodes"):
            assert required in tables, f"v6 schema missing {required}"
        assert "session_briefs" not in tables, "session_briefs must be retired"

    _wait_for_lock_gone(daemon_path)


def test_daemon_subprocess_readiness_endpoint(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()

    with _spawn_daemon(project_root) as (_process, ready):
        port = ready["port"]
        # Pre-init: /readiness rejects with 409 (ProjectNotInitializedError).
        pre = httpx.get(
            f"http://127.0.0.1:{port}/readiness", headers=_auth(ready), timeout=READ_TIMEOUT_SECONDS
        )
        assert pre.status_code == 409

        httpx.post(
            f"http://127.0.0.1:{port}/project/initialize",
            json=_INIT_PAYLOAD,
            headers=_auth(ready),
            timeout=INITIALIZE_TIMEOUT_SECONDS,
        ).raise_for_status()

        # Post-init: /readiness returns the docs-mandated object envelope.
        post = httpx.get(
            f"http://127.0.0.1:{port}/readiness", headers=_auth(ready), timeout=READ_TIMEOUT_SECONDS
        )
        post.raise_for_status()
        body = post.json()
        assert isinstance(body, dict)
        assert body["project_root"] == str(project_root.resolve())
        assert "provider" in body
        assert body["overall_status"] in {"ready", "warning", "blocking", "unknown"}
        assert isinstance(body["checks"], list)
        assert isinstance(body["setup_actions"], list)


def test_daemon_subprocess_two_daemons_race_for_init_lock(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    daemon_path = project_root / ".openphysics" / "daemon.json"

    with _spawn_daemon(project_root, lock_check_interval_seconds=0.1) as (first, ready_first):
        httpx.post(
            f"http://127.0.0.1:{ready_first['port']}/project/initialize",
            json=_INIT_PAYLOAD,
            headers=_auth(ready_first),
            timeout=INITIALIZE_TIMEOUT_SECONDS,
        ).raise_for_status()
        lock_first = _wait_for_lock(daemon_path)
        assert lock_first["pid"] == first.pid

        # A second daemon spawned against the same project sees the
        # project as already initialized, publishes its own lock at
        # startup, and overwrites the first lock. The first daemon's
        # monitor task notices the lock no longer matches its own
        # record and exits.
        with _spawn_daemon(project_root, lock_check_interval_seconds=0.1) as (
            second,
            ready_second,
        ):
            assert ready_second["initialized"] is True
            lock_second = _wait_for_lock(daemon_path)
            assert lock_second["pid"] == second.pid
            assert lock_second["pid"] != lock_first["pid"]

            deadline = time.monotonic() + SHUTDOWN_TIMEOUT_SECONDS
            while first.poll() is None and time.monotonic() < deadline:
                time.sleep(0.1)
            assert first.poll() is not None, (
                "first daemon should exit when its lock is replaced"
            )

            # Second daemon's lock survived the first daemon's cleanup
            # because cleanup_lock only unlinks when the file still
            # matches its own record (the first daemon's record no
            # longer matches the on-disk lock at exit time).
            assert daemon_path.exists()
            still = json.loads(daemon_path.read_text(encoding="utf-8"))
            assert still["pid"] == second.pid

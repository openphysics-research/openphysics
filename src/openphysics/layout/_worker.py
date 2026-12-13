"""Detached layout supervisor; both this process and its native child own the gate."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

# Execute by absolute script path so a caller-supplied cwd/PYTHONPATH cannot
# prevent the supervisor from importing its installed package.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import psutil

from openphysics.layout.execution import JobFiles, _adopt_gate, _popen_with_gate, write_immutable


@dataclass
class Capture:
    total: int = 0
    error: str | None = None


def _creation_time(pid: int) -> float | None:
    try:
        return psutil.Process(pid).create_time()
    except psutil.Error:
        # The native child can exit before this diagnostic query. The inherited
        # gate, not this optional identity, is the exclusion authority.
        return None


def _capture(stream: BinaryIO, output: BinaryIO, limit: int, state: Capture) -> None:
    stored = 0
    try:
        while block := stream.read(64 * 1024):
            state.total += len(block)
            part = block[:max(limit - stored, 0)]
            if part and state.error is None:
                try:
                    output.write(part)
                    stored += len(part)
                except OSError as error:
                    state.error = str(error)[:4096]
                    # Still drain the pipe; a full pipe must not deadlock the child.
        try:
            output.flush()
            os.fsync(output.fileno())
        except OSError as error:
            state.error = str(error)[:4096]
    except OSError as error:
        state.error = str(error)[:4096]
    finally:
        stream.close()


def run(gate_fd: int, launch: Path) -> int:
    supervisor_begin = time.monotonic()
    record = json.loads(launch.read_bytes())
    files = JobFiles.for_generation(launch.parent, record["generation"])
    identity = {
        "version": 1,
        "generation": files.generation,
        "worker_pid": os.getpid(),
        "worker_create_time": _creation_time(os.getpid()),
        "native_pid": None,
        "native_create_time": None,
    }
    native: subprocess.Popen[bytes] | None = None
    captures = (Capture(), Capture())
    threads: list[threading.Thread] = []
    returncode = None
    elapsed_ms = None
    error = None
    spawn_error = None
    try:
        with files.stdout.open("xb") as stdout, files.stderr.open("xb") as stderr:
            options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
            native_begin = time.monotonic()
            native = _popen_with_gate(
                gate_fd, record["argv"], stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options,
            )
            identity["native_pid"] = native.pid
            identity["native_create_time"] = _creation_time(native.pid)
            for stream, output, capture in zip(
                (native.stdout, native.stderr), (stdout, stderr), captures, strict=True,
            ):
                assert stream is not None
                thread = threading.Thread(
                    target=_capture, args=(stream, output, record["max_log_bytes"], capture),
                )
                thread.start()
                threads.append(thread)
            try:
                write_immutable(files.started, json.dumps(identity).encode("utf-8"))
            except OSError as failure:
                error = str(failure)[:4096]
            returncode = native.wait()
            elapsed_ms = (time.monotonic() - native_begin) * 1000
            for thread in threads:
                thread.join()
    except Exception as failure:
        error = str(failure)[:4096]
        if native is None and isinstance(failure, OSError):
            spawn_error = {"errno": failure.errno,
                           "winerror": getattr(failure, "winerror", None),
                           "filename": failure.filename}
        if native is not None:
            # Never announce completion while a native child remains alive.
            if native.poll() is None:
                native.kill()
            returncode = native.wait()
            elapsed_ms = (time.monotonic() - native_begin) * 1000
            for thread in threads:
                thread.join()
    error = error or captures[0].error or captures[1].error
    completion = {
        **identity,
        "returncode": returncode,
        "error": error,
        "spawn_error": spawn_error,
        "elapsed_ms": elapsed_ms,
        "supervisor_elapsed_ms": (time.monotonic() - supervisor_begin) * 1000,
        "stdout_bytes": captures[0].total,
        "stderr_bytes": captures[1].total,
        "stdout_truncated": captures[0].total > record["max_log_bytes"],
        "stderr_truncated": captures[1].total > record["max_log_bytes"],
    }
    write_immutable(files.completion, json.dumps(completion).encode("utf-8"))
    return 0 if returncode == 0 and error is None else 1


if __name__ == "__main__":
    gate = _adopt_gate(int(sys.argv[1]))
    try:
        status = run(gate, Path(sys.argv[2]))
    finally:
        os.close(gate)
    raise SystemExit(status)

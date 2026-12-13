"""Private temporary files and directories owned by local Wolfram launches."""

from __future__ import annotations

import atexit
import logging
import os
import re
import shutil
import stat
import tempfile
import threading
import time
import uuid
from pathlib import Path

import psutil

from openphysics.daemon_runtime import process_at_start_time

# Match only names this module allocates. The timestamp is in whole seconds,
# the same precision as the engine record. A .part file is a staged payload.
_OWNER = r"(?P<pid>[1-9][0-9]{0,9})-(?P<birth>[0-9]{1,12})-"
_KERNEL = re.compile("k-" + _OWNER + r"[a-z0-9_]{8}")
_PROGRAM = re.compile(
    r"(?:_evaluate_program_|_pool_payload_|_capture_wrapper_[a-zA-Z0-9_-]+_)"
    + _OWNER + r"[0-9a-f]{32}\.wl(?:\.part)?"
)
_lock = threading.Lock()
_owned: dict[Path, int] = {}
_fallback_pid: int | None = None


def _owner() -> str:
    return f"{os.getpid()}-{int(psutil.Process().create_time())}-"


def program_path(runtime: Path, prefix: str) -> Path:
    try:
        owner = _owner()
    except (OSError, psutil.Error):
        owner = ""  # Still usable and removed on exit. A later sweep leaves it.
    path = runtime / f"{prefix}{owner}{uuid.uuid4().hex}.wl"
    with _lock:
        _owned[path] = os.getpid()
    return path


def unsupported_character(runtime: Path) -> str | None:
    physical = Path(os.path.realpath(runtime)).as_posix()
    return next((c for c in physical if not (c.isalpha() or c in "0123456789._-/+@=,:")), None)


def kernel_directory(runtime: Path) -> Path | None:
    global _fallback_pid
    try:
        runtime = Path(os.path.realpath(runtime))
        # OS-TEST(windows), OS-TEST(macos): the front end uses TMPDIR in a
        # shell command on Linux. Check the native path spelling and length.
        if unsupported_character(runtime) is None:
            runtime.mkdir(parents=True, exist_ok=True)
            path = Path(tempfile.mkdtemp(prefix=f"k-{_owner()}", dir=runtime))
            with _lock:
                _owned[path] = os.getpid()
            return path
    except (OSError, ValueError, psutil.Error):
        pass
    with _lock:
        if _fallback_pid == os.getpid():
            return None
        _fallback_pid = os.getpid()
    logging.getLogger(__name__).warning(
        "Wolfram could not use a private temporary directory under %s. "
        "The sandbox grants no temporary read or write root for this launch.", runtime
    )
    return None


def remove(path: Path | None, *, retry: bool = False) -> None:
    if path is None:
        return
    for delay in ((0, 0.02, 0.1) if retry else (0,)):
        if delay:
            time.sleep(delay)
        try:
            mode = path.lstat().st_mode
            if path.is_junction():
                path.rmdir()
            elif stat.S_ISDIR(mode) and _KERNEL.fullmatch(path.name):
                shutil.rmtree(path)
            else:
                path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            continue
        with _lock:
            _owned.pop(path, None)
        return


@atexit.register
def remove_own_files() -> None:
    with _lock:
        paths = [path for path, pid in _owned.items() if pid == os.getpid()]
    for path in paths:
        remove(path)
        if path.name.startswith("_pool_payload_"):
            remove(path.with_suffix(".wl.part"))


def sweep(runtime: Path) -> None:
    """Remove recognizable leftovers only when the creating PID is gone."""
    try:
        if not stat.S_ISDIR(runtime.lstat().st_mode) or runtime.is_junction():
            return
        owners: dict[tuple[int, int], bool] = {}
        for path in runtime.iterdir():
            match = _KERNEL.fullmatch(path.name) or _PROGRAM.fullmatch(path.name)
            if match is None:
                continue
            key = int(match["pid"]), int(match["birth"])
            if key not in owners:
                owners[key] = process_at_start_time(*key).status == "absent"
            if owners[key]:
                try:
                    mode = path.lstat().st_mode
                except FileNotFoundError:
                    continue
                if stat.S_ISLNK(mode) or stat.S_ISDIR(mode) == (match.re is _KERNEL):
                    remove(path)
    except OSError:
        return


def start_sweep(runtime: Path) -> None:
    """Run best-effort cleanup independently of the server's event loop."""

    def run() -> None:
        try:
            sweep(runtime)
        except Exception:
            logging.getLogger(__name__).debug("Wolfram runtime cleanup failed.", exc_info=True)

    try:
        threading.Thread(target=run, name="wolfram-runtime-sweep", daemon=True).start()
    except (OSError, RuntimeError):
        pass

"""Cross-process file-backed state for INSPIRE / arXiv rate limiters.

Each instance of ``TokenBucket`` or ``MinIntervalLimiter`` is per-process.
Concurrent OpenPhysics projects (each with its own daemon) to
share INSPIRE / arXiv quotas so two daemons running side-by-side don't
collectively exceed upstream's per-IP cadence.

We persist the limiter state under the user XDG cache
(``StandardDirs.app_cache_dir("openphysics")/ratelimit/<name>.json``) and
serialize read-modify-write with ``fcntl.flock`` (POSIX). The lock
holder owns the limiter for the duration of the take() call — concurrent
takers from other processes block on the lock, perform the same
read-modify-write, and either consume a token (bucket) or wait the
remaining interval (interval limiter).

Atomic file replacement keeps readers consistent if the writer aborts
mid-write.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from pathlib import Path
from typing import Iterator

from openphysics.oscompat import StandardDirs, detect_platform_profile


_APP_NAME = "openphysics"
_RATELIMIT_SUBDIR = "ratelimit"


def ratelimit_dir() -> Path:
    """Return the user-cache directory used for shared limiter state."""
    profile = detect_platform_profile()
    dirs = StandardDirs(profile)
    return dirs.app_cache_dir(_APP_NAME) / _RATELIMIT_SUBDIR


def state_file(name: str) -> Path:
    """Path to the file backing ``<name>``'s shared state."""
    return ratelimit_dir() / f"{name}.json"


def _read_state(path: Path) -> dict[str, float]:
    if not os.path.isfile(path):
        return {}
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return {k: float(v) for k, v in data.items() if isinstance(v, (int, float))}


def _write_state(path: Path, state: dict[str, float]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


@contextlib.contextmanager
def _flock_or_lockfile(path: Path) -> Iterator[None]:
    """Yield with an exclusive cross-process lock held on ``path``.

    POSIX path uses ``fcntl.flock``; non-POSIX falls back to a polling
    lockfile next to the state file. Both paths block until acquired.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import fcntl  # type: ignore[import-not-found]
    except ImportError:  # pragma: no cover — non-POSIX
        lockfile = path.with_suffix(path.suffix + ".lock")
        while True:
            try:
                fd = os.open(str(lockfile), os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
                break
            except FileExistsError:
                time.sleep(0.05)
        try:
            yield
        finally:
            try:
                os.close(fd)
            finally:
                with contextlib.suppress(OSError):
                    os.unlink(lockfile)
        return

    lockfile = path.with_suffix(path.suffix + ".lock")
    fd = os.open(str(lockfile), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def take_token(state_path: Path, *, capacity: int, refill_rate: float) -> float:
    """Atomically take one token; return seconds to wait if none available.

    Returns ``0.0`` on success; a positive float for "no token; sleep this
    long and retry."
    """
    with _flock_or_lockfile(state_path):
        state = _read_state(state_path)
        tokens = state.get("tokens", float(capacity))
        last = state.get("last_refill", time.time())
        now = time.time()
        # Wall-clock (time.time), NOT monotonic: this state file is shared across
        # processes, and monotonic's reference point is only comparable within a
        # single process (so a monotonic value written by one process is
        # meaningless to another). Cap elapsed at a sane upper bound so a stale
        # state file, or a backward clock step (NTP), can't compute a huge refill
        # credit — the ``max(0.0, ...)`` also floors a backward step at zero.
        elapsed = max(0.0, min(now - last, capacity / max(refill_rate, 1e-9)))
        tokens = min(float(capacity), tokens + elapsed * refill_rate)
        if tokens >= 1.0:
            tokens -= 1.0
            _write_state(state_path, {"tokens": tokens, "last_refill": now})
            return 0.0
        wait = (1.0 - tokens) / max(refill_rate, 1e-9)
        # Don't write — let the next attempt re-read and refill.
        return wait


def claim_min_interval(state_path: Path, *, min_interval_s: float) -> float:
    """Atomically claim the limiter; return seconds remaining to wait.

    Returns ``0.0`` if the interval has already passed; a positive float
    otherwise (the caller sleeps + retries).
    """
    with _flock_or_lockfile(state_path):
        state = _read_state(state_path)
        last = state.get("last_request", 0.0)
        now = time.time()  # wall-clock: comparable across processes (see take_token)
        # Floor elapsed at 0 so a backward clock step (NTP) cannot inflate the
        # wait beyond ``min_interval_s``.
        elapsed = max(0.0, now - last)
        wait = min_interval_s - elapsed
        if wait <= 0:
            _write_state(state_path, {"last_request": now})
            return 0.0
        return wait

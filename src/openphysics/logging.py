"""Per-project operational logging for OpenPhysics."""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from .oscompat import FileLock
from .project import ProjectPaths


LogLevel = Literal["debug", "info", "warning", "error"]
LoggingProfile = Literal["diagnostic", "verbose"]
ProcessName = Literal["daemon", "mcp"]

_PROFILE_ORDER: dict[LoggingProfile, int] = {
    "diagnostic": 0,
    "verbose": 1,
}


def _utc_timestamp() -> str:
    return datetime.now(tz=UTC).isoformat().replace("+00:00", "Z")


def _json_safe(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    return value


class ProjectLogger:
    """Shared per-project JSONL logger with cross-process append safety."""

    def __init__(
        self,
        paths: ProjectPaths,
        *,
        process: ProcessName,
        stderr: Any | None = None,
    ) -> None:
        self.paths = paths
        self.process = process
        self._stderr = stderr or sys.stderr
        self._active_degraded_keys: set[str] = set()
        self._last_stderr_at: float = 0.0

    def debug(
        self,
        component: str,
        event: str,
        message: str,
        *,
        context: dict[str, Any] | None = None,
        profile: LoggingProfile = "diagnostic",
    ) -> bool:
        return self._emit(
            level="debug",
            component=component,
            event=event,
            message=message,
            context=context,
            profile=profile,
        )

    def info(
        self,
        component: str,
        event: str,
        message: str,
        *,
        context: dict[str, Any] | None = None,
        profile: LoggingProfile = "diagnostic",
    ) -> bool:
        return self._emit(
            level="info",
            component=component,
            event=event,
            message=message,
            context=context,
            profile=profile,
        )

    def warning(
        self,
        component: str,
        event: str,
        message: str,
        *,
        context: dict[str, Any] | None = None,
        profile: LoggingProfile = "diagnostic",
    ) -> bool:
        return self._emit(
            level="warning",
            component=component,
            event=event,
            message=message,
            context=context,
            profile=profile,
        )

    def error(
        self,
        component: str,
        event: str,
        message: str,
        *,
        context: dict[str, Any] | None = None,
        profile: LoggingProfile = "diagnostic",
    ) -> bool:
        return self._emit(
            level="error",
            component=component,
            event=event,
            message=message,
            context=context,
            profile=profile,
        )

    def degraded(
        self,
        level: LogLevel,
        component: str,
        event: str,
        message: str,
        *,
        context: dict[str, Any] | None = None,
        dedupe_key: Any | None = None,
        profile: LoggingProfile = "diagnostic",
    ) -> bool:
        key = self._dedupe_token(dedupe_key if dedupe_key is not None else {"event": event, "context": context or {}})
        if key in self._active_degraded_keys:
            return False
        emitted = self._emit(
            level=level,
            component=component,
            event=event,
            message=message,
            context=context,
            profile=profile,
        )
        if emitted:
            self._active_degraded_keys.add(key)
        return emitted

    def recovered(
        self,
        component: str,
        event: str,
        message: str,
        *,
        context: dict[str, Any] | None = None,
        dedupe_key: Any | None = None,
        profile: LoggingProfile = "diagnostic",
    ) -> bool:
        key = self._dedupe_token(dedupe_key if dedupe_key is not None else {"event": event, "context": context or {}})
        if key not in self._active_degraded_keys:
            return False
        emitted = self._emit(
            level="info",
            component=component,
            event=event,
            message=message,
            context=context,
            profile=profile,
        )
        if emitted:
            self._active_degraded_keys.discard(key)
        return emitted

    def _emit(
        self,
        *,
        level: LogLevel,
        component: str,
        event: str,
        message: str,
        context: dict[str, Any] | None,
        profile: LoggingProfile,
    ) -> bool:
        if not self._should_emit(profile):
            return False
        record = {
            "ts": _utc_timestamp(),
            "level": level,
            "process": self.process,
            "component": component,
            "event": event,
            "message": message,
            "context": _json_safe(context or {}),
        }
        payload = (json.dumps(record, sort_keys=True) + "\n").encode("utf-8")
        try:
            self._write_payload(payload)
        except Exception as exc:
            self._stderr_fallback(
                f"[openphysics logger] failed to write {event}: {type(exc).__name__}: {exc}"
            )
            return False
        return True

    def _write_payload(self, payload: bytes) -> None:
        self.paths.logs_dir.mkdir(parents=True, exist_ok=True)
        with FileLock(self.paths.log_lock_path, timeout_seconds=self._lock_timeout_seconds()).acquire() as _handle:
            self._rotate_if_needed(len(payload))
            with self.paths.log_path.open("ab") as active:
                active.write(payload)
                active.flush()

    def _rotate_if_needed(self, payload_size: int) -> None:
        threshold_bytes = max(1, self._max_file_mb() * 1024 * 1024)
        active_path = self.paths.log_path
        if not active_path.exists():
            return
        current_size = active_path.stat().st_size
        if current_size + payload_size <= threshold_bytes:
            return

        archive_path = self._next_archive_path()
        os.replace(active_path, archive_path)
        self._enforce_retention()

    def _next_archive_path(self) -> Path:
        stamp = _utc_timestamp().replace(":", "-")
        base_name = f"openphysics-{stamp}.jsonl"
        candidate = self.paths.logs_dir / base_name
        if not candidate.exists():
            return candidate
        index = 1
        while True:
            candidate = self.paths.logs_dir / f"openphysics-{stamp}-{index:03d}.jsonl"
            if not candidate.exists():
                return candidate
            index += 1

    def _enforce_retention(self) -> None:
        keep = max(0, self._keep_archives())
        archives = sorted(self.paths.logs_dir.glob("openphysics-*.jsonl"))
        if len(archives) <= keep:
            return
        for path in archives[: len(archives) - keep]:
            path.unlink(missing_ok=True)

    def _dedupe_token(self, value: Any) -> str:
        return json.dumps(_json_safe(value), sort_keys=True, default=str)

    def _logging_config(self) -> dict[str, Any]:
        try:
            return dict(self.paths.load_config().get("logging", {}))
        except Exception:
            return {}

    def _profile(self) -> LoggingProfile:
        value = str(self._logging_config().get("profile", "diagnostic"))
        return value if value in _PROFILE_ORDER else "diagnostic"

    def _should_emit(self, profile: LoggingProfile) -> bool:
        return _PROFILE_ORDER[self._profile()] >= _PROFILE_ORDER[profile]

    def _max_file_mb(self) -> int:
        try:
            return int(self._logging_config().get("max_file_mb", 10))
        except (TypeError, ValueError):
            return 10

    def _keep_archives(self) -> int:
        try:
            return int(self._logging_config().get("keep_archives", 5))
        except (TypeError, ValueError):
            return 5

    def _lock_timeout_seconds(self) -> float:
        try:
            timeout_ms = int(self._logging_config().get("lock_timeout_ms", 250))
        except (TypeError, ValueError):
            timeout_ms = 250
        return max(timeout_ms, 1) / 1000

    def _stderr_cooldown_seconds(self) -> float:
        try:
            return max(float(self._logging_config().get("stderr_cooldown_seconds", 30)), 0.0)
        except (TypeError, ValueError):
            return 30.0

    def _stderr_fallback(self, message: str) -> None:
        now = time.monotonic()
        if now - self._last_stderr_at < self._stderr_cooldown_seconds():
            return
        self._last_stderr_at = now
        try:
            self._stderr.write(message.rstrip() + "\n")
            self._stderr.flush()
        except Exception:
            pass


class NullProjectLogger:
    """No-op logger for contexts that should remain side-effect free."""

    def debug(self, *args: Any, **kwargs: Any) -> bool:
        return False

    def info(self, *args: Any, **kwargs: Any) -> bool:
        return False

    def warning(self, *args: Any, **kwargs: Any) -> bool:
        return False

    def error(self, *args: Any, **kwargs: Any) -> bool:
        return False

    def degraded(self, *args: Any, **kwargs: Any) -> bool:
        return False

    def recovered(self, *args: Any, **kwargs: Any) -> bool:
        return False


def read_log_records(paths: ProjectPaths, *, include_archives: bool = True) -> list[dict[str, Any]]:
    """Read structured log records, ignoring one truncated trailing line per file."""

    files: list[Path] = []
    if include_archives:
        files.extend(sorted(paths.logs_dir.glob("openphysics-*.jsonl")))
    if paths.log_path.exists():
        files.append(paths.log_path)

    records: list[dict[str, Any]] = []
    for path in files:
        lines = path.read_text(encoding="utf-8").splitlines()
        for index, line in enumerate(lines):
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                if index == len(lines) - 1:
                    continue
                raise
            if isinstance(payload, dict):
                records.append(payload)
    return records

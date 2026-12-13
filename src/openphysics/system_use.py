"""The install-level last-use stamp.

One small JSON file beside the user-global config
(``<config_root>/openphysics/last_use.json``) records when this user last
used OpenPhysics on this machine, across every project. Every
``workflow.get_status`` serve touches it; the serve reads it first, so the
derived serve keys see the state *before* this serve counted as use.

Use is measured in sittings, not serves. A sitting is a run of serves with
no gap longer than ``SITTING_WINDOW_SECONDS`` between them; the stamp keeps
the previous sitting's last touch as ``previous_sitting_ended_at`` and
advances it only when a new sitting opens. Every serve inside a sitting —
including the two main threads of a split-AO project, whichever opens
first — therefore reads the same gap, and a poke keyed on the gap fires on
each main's opening serve rather than on whichever thread happened to serve
first. A missing stamp is a first use: this user has never served a status
call on this machine.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from .global_config import GLOBAL_CONFIG_DIRNAME
from .oscompat.profile import PlatformProfile, detect_platform_profile

LAST_USE_FILENAME = "last_use.json"

# Serves closer together than this belong to one sitting.
SITTING_WINDOW_SECONDS = 6 * 3600
# A gap since the previous sitting at or beyond this is "a while": the
# refresher and staffing pokes fire. Three months, an unprincipled placeholder.
REFRESH_GAP_SECONDS = 90 * 86400


def last_use_path(profile: PlatformProfile | None = None) -> Path:
    """The stamp's path; ``profile`` is injectable so callers and tests can
    resolve any platform's location without touching the host."""
    resolved = profile or detect_platform_profile()
    return resolved.config_root / GLOBAL_CONFIG_DIRNAME / LAST_USE_FILENAME


@dataclass(frozen=True)
class SystemUse:
    """What the stamp said before this serve touched it."""

    first_use: bool
    gap_seconds: int | None  # seconds since the previous sitting ended; None on first use

    @property
    def refresh_due(self) -> bool:
        return self.first_use or (
            self.gap_seconds is not None and self.gap_seconds >= REFRESH_GAP_SECONDS
        )

    def as_meta(self) -> dict[str, Any]:
        return {"first_use": self.first_use, "gap_seconds": self.gap_seconds}


def _parse(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _read(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def read_system_use(path: Path | None = None, *, now: datetime | None = None) -> SystemUse:
    """The gap the current serve should reason about, without writing."""
    target = path or last_use_path()
    current = now or datetime.now(timezone.utc)
    data = _read(target)
    if data is None:
        return SystemUse(first_use=True, gap_seconds=None)
    last_touch = _parse(data.get("sitting_last_touch_at"))
    previous_end = _parse(data.get("previous_sitting_ended_at"))
    if last_touch is None:
        return SystemUse(first_use=True, gap_seconds=None)
    # Inside the current sitting the reference is the previous sitting's end;
    # once the window has elapsed the current sitting has become the previous.
    if (current - last_touch).total_seconds() > SITTING_WINDOW_SECONDS:
        previous_end = last_touch
    if previous_end is None:
        return SystemUse(first_use=True, gap_seconds=None)
    return SystemUse(
        first_use=False, gap_seconds=max(0, int((current - previous_end).total_seconds()))
    )


def touch_system_use(path: Path | None = None, *, now: datetime | None = None) -> None:
    """Record this serve. A new sitting rolls the old one into
    ``previous_sitting_ended_at``; a serve inside the sitting only advances
    ``sitting_last_touch_at``. Atomic replace; a write failure is ignored — the
    stamp is a convenience, never a gate."""
    target = path or last_use_path()
    current = now or datetime.now(timezone.utc)
    data = _read(target) or {}
    last_touch = _parse(data.get("sitting_last_touch_at"))
    previous_end = _parse(data.get("previous_sitting_ended_at"))
    if last_touch is not None and (current - last_touch).total_seconds() > SITTING_WINDOW_SECONDS:
        previous_end = last_touch
    payload = json.dumps(
        {
            "sitting_last_touch_at": current.isoformat(),
            "previous_sitting_ended_at": previous_end.isoformat() if previous_end else None,
        },
        indent=2,
        sort_keys=True,
    ) + "\n"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.with_name(f"{target.name}.{os.getpid()}.{uuid4().hex}.tmp")
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, target)
    except OSError:
        return

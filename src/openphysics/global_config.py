"""User-global config store.

The middle layer of the settings cascade — install-default → **user-global** →
project. A single sparse JSON file under the platform user-config directory
(``<config_root>/openphysics/config.json``), where ``config_root`` honors
``XDG_CONFIG_HOME`` on Linux, ``APPDATA`` on Windows, and Application Support on
macOS via :func:`oscompat.profile.detect_platform_profile`. The path is never
hard-coded per platform (data-model contract).

The store holds only the keys a user has set globally; when it is absent or
empty the cascade collapses to today's install-default → project behavior, so
introducing the layer is behavior-preserving until a global value is written.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

from .config_cascade import alias_legacy_workflow_keys, strip_legacy_workflow_keys
from .oscompat.profile import PlatformProfile, detect_platform_profile

GLOBAL_CONFIG_DIRNAME = "openphysics"
GLOBAL_CONFIG_FILENAME = "config.json"


def global_config_path(profile: PlatformProfile | None = None) -> Path:
    """The user-global config file path. ``profile`` is injectable so callers
    (and tests) can resolve any platform's location without touching the host."""
    resolved = profile or detect_platform_profile()
    return resolved.config_root / GLOBAL_CONFIG_DIRNAME / GLOBAL_CONFIG_FILENAME


def load_global_config(path: Path | None = None) -> dict[str, Any]:
    """Read the sparse user-global overrides. Missing, unreadable, or
    non-object content all resolve to ``{}`` (the cascade then ignores the
    layer) — a corrupt global file must never break project resolution.

    Renamed ``workflow.*`` leaves are aliased here, on the **raw** layer, before
    anything merges it: the alias must run per layer so a user-global value set
    under an old name still overrides the install default."""
    target = path or global_config_path()
    if not target.exists():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    return alias_legacy_workflow_keys(data, str(target))


def save_global_config(config: dict[str, Any], path: Path | None = None) -> None:
    """Persist the sparse user-global overrides via an atomic replace, skipping
    the write when the on-disk bytes already match (same discipline as the
    project config writer)."""
    target = path or global_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(strip_legacy_workflow_keys(config), indent=2, sort_keys=True) + "\n"
    try:
        if target.read_text(encoding="utf-8") == payload:
            return
    except OSError:
        pass
    tmp_path = target.with_name(f"{target.name}.{os.getpid()}.{uuid4().hex}.tmp")
    try:
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, target)
    finally:
        tmp_path.unlink(missing_ok=True)

"""Marker-driven authoring-mode detection.

Authoring mode is active when the daemon's target workspace is the
OpenPhysics install repo itself (the source library + schemas). It is
detected by the presence of a committed marker file at
``<root>/.openphysics-marker/marker.json``.

In authoring mode the daemon redirects all generated artifacts under
``<root>/.tmp/`` and reads/writes a daemon-generated test-fixture
``config.json`` from the same scratch directory; project-mode paths under
``<root>/.openphysics/`` are not touched, keeping source-authoring artifacts
isolated from project-mode state.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any


MARKER_DIR_NAME = ".openphysics-marker"
MARKER_FILENAME = "marker.json"
MARKER_KIND = "openphysics-source-root"
MARKER_VERSION = 1

TMP_DIR_NAME = ".tmp"
TMP_GENERATED_DIR_NAME = "generated"
TMP_AGENTS_DIR_NAME = "agents"
TMP_LOGS_DIR_NAME = "logs"
TMP_NATIVE_ROOT_DIR_NAME = "native"
TMP_CONFIG_FILENAME = "config.json"


def marker_path(root: Path) -> Path:
    return Path(root) / MARKER_DIR_NAME / MARKER_FILENAME


def detect_authoring_mode(root: Path | str) -> bool:
    """Return True if ``root`` carries a valid authoring-mode marker."""
    path = marker_path(Path(root))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return isinstance(data, dict) and data.get("kind") == MARKER_KIND


def tmp_dir(root: Path) -> Path:
    return Path(root) / TMP_DIR_NAME


def tmp_generated_dir(root: Path) -> Path:
    return tmp_dir(root) / TMP_GENERATED_DIR_NAME


def tmp_agents_dir(root: Path) -> Path:
    return tmp_dir(root) / TMP_AGENTS_DIR_NAME


def tmp_logs_dir(root: Path) -> Path:
    return tmp_dir(root) / TMP_LOGS_DIR_NAME


def tmp_native_root(root: Path) -> Path:
    """Where provider-native paths (.claude/, etc.) land in authoring mode.

    The install repo is not a research project, so we never write
    provider-native files at its root; everything lands inside ``.tmp/``
    so it's wiped between daemon runs.
    """
    return tmp_dir(root) / TMP_NATIVE_ROOT_DIR_NAME


def tmp_config_path(root: Path) -> Path:
    return tmp_dir(root) / TMP_CONFIG_FILENAME


def authoring_daemon_lock_path(root: Path) -> Path:
    return Path(root) / MARKER_DIR_NAME / "daemon.json"


def wipe_tmp(root: Path) -> None:
    """Recursively remove ``<root>/.tmp/``. Idempotent."""
    target = tmp_dir(Path(root))
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)


def prepare_tmp(root: Path) -> None:
    """Ensure ``<root>/.tmp/generated/`` exists. Idempotent."""
    tmp_generated_dir(Path(root)).mkdir(parents=True, exist_ok=True)


def write_default_test_config(root: Path) -> Path:
    """Write the daemon-generated test-fixture ``config.json`` if absent.

    The fixture seeds a default ``staff`` array with the orchestrator as the
    sole main entry plus default capability toggles. Authors may edit
    the file in-session; the next daemon startup discards their edits as
    part of the ``.tmp/`` wipe.
    """
    from .project import DEFAULT_CONFIG

    path = tmp_config_path(Path(root))
    if path.exists():
        return path
    prepare_tmp(root)
    payload: dict[str, Any] = json.loads(json.dumps(DEFAULT_CONFIG))
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path

"""Backend package version, and the frontend version this process was told."""

from __future__ import annotations

import os
from importlib import metadata


FRONTEND_VERSION_ENV = "OPENPHYSICS_FRONTEND_VERSION"


def installed_backend_version() -> str:
    """The installed ``openphysics`` distribution version, read at each call.

    An update replaces the distribution under a running process, so this can
    differ from :func:`backend_version`, which is the version the process is
    running. ``unknown`` when no distribution metadata is importable (a bare
    source tree run outside any install).
    """
    try:
        return metadata.version("openphysics")
    except metadata.PackageNotFoundError:
        return "unknown"


#: The distribution version read when this module was imported; ``unknown``
#: where that read fails in any way, as where no metadata is importable.
try:
    _RUNNING_BACKEND_VERSION = installed_backend_version()
except Exception:
    _RUNNING_BACKEND_VERSION = "unknown"


def backend_version() -> str:
    """The ``openphysics`` version this process is running.

    Read from the installed distribution once, when this module is imported,
    and returned unchanged for the life of the process, so an update installed
    under a running daemon or MCP server does not change what the process
    reports about itself. ``unknown`` when no distribution metadata is
    importable — callers surface the string as-is rather than failing version
    comparisons.
    """
    return _RUNNING_BACKEND_VERSION


def frontend_version() -> str | None:
    """The extension version stamped into this process's environment at spawn.

    ``None`` when the variable is unset or empty: a bare-CLI or MCP-spawned
    backend has no frontend to report, and an absent reading is the honest
    one — it means *unobserved*, not "no frontend".
    """
    return os.environ.get(FRONTEND_VERSION_ENV, "").strip() or None

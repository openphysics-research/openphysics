"""Backend-home resolution for the installed-app layout.

The backend home is the per-user directory holding the OpenPhysics runtime:
the app venv, the uv-managed CPython, the uv cache, the managed uv binary,
and the provision journal (``state.json``, written by the extension
bootstrap).

Resolution order:

1. ``OPENPHYSICS_BACKEND_HOME`` environment override (headless use, tests).
2. Derived from the running interpreter when it lives inside a backend home
   (``<home>/venv/{bin,Scripts}/python*``), validated by a ``state.json``
   sibling — a repo checkout's ``.venv`` never matches.
3. The platform data root: ``<data_root>/openphysics`` (``%LOCALAPPDATA%`` /
   ``~/Library/Application Support`` / ``$XDG_DATA_HOME``).
"""

from __future__ import annotations

import json
import os
import platform as platform_module
import sys
from pathlib import Path
from typing import Any, Mapping

from .dirs import StandardDirs
from .profile import detect_platform_profile
from .user_paths import expand_user

ENV_BACKEND_HOME = "OPENPHYSICS_BACKEND_HOME"
STATE_FILENAME = "state.json"
VENV_DIRNAME = "venv"
PYTHON_INSTALL_DIRNAME = "python"
CACHE_DIRNAME = "cache"


def default_backend_home(
    env: Mapping[str, str] | None = None,
    home: str | Path | None = None,
    *,
    system: str | None = None,
) -> Path:
    """The platform-default backend home (``<data_root>/openphysics``)."""
    profile = detect_platform_profile(env, home, system=system)
    return StandardDirs(profile).app_data_dir("openphysics")


def backend_home_from_interpreter(
    executable: str | Path | None = None,
) -> Path | None:
    """The backend home derived from an interpreter running inside it.

    The app venv lives at ``<home>/venv/``; the nearest ancestor named
    ``venv`` whose parent carries a ``state.json`` identifies the home.
    Returns ``None`` for any other interpreter (system Python, a project or
    repo-checkout ``.venv``) — a confident absent, not an error.
    """
    # uv's venv interpreter is normally a symlink to managed CPython. Follow
    # the invocation path's ancestors before resolving the candidate home;
    # resolving the executable first discards the venv that identifies it.
    exe = Path(os.path.abspath(executable if executable is not None else sys.executable))
    for parent in exe.parents:
        if parent.name == VENV_DIRNAME:
            candidate = parent.parent.resolve()
            if (candidate / STATE_FILENAME).is_file():
                return candidate
            return None
    return None


def resolve_backend_home(
    env: Mapping[str, str] | None = None,
    *,
    executable: str | Path | None = None,
    home: str | Path | None = None,
    system: str | None = None,
) -> Path:
    """Resolve the backend home per the documented precedence."""
    environment = os.environ if env is None else env
    override = environment.get(ENV_BACKEND_HOME)
    if override:
        return expand_user(override)
    derived = backend_home_from_interpreter(executable)
    if derived is not None:
        return derived
    return default_backend_home(environment, home, system=system)


def read_state(backend_home: Path) -> dict[str, Any] | None:
    """The provision journal as a dict, or ``None`` when absent/unreadable.

    Tolerant by design: the journal is written by the extension bootstrap,
    and a missing or malformed file must degrade to "no pointer", never
    raise into capability code paths.
    """
    try:
        raw = json.loads((backend_home / STATE_FILENAME).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    return raw if isinstance(raw, dict) else None


def managed_uv_path(
    env: Mapping[str, str] | None = None,
    *,
    executable: str | Path | None = None,
    home: str | Path | None = None,
    system: str | None = None,
) -> str | None:
    """The uv recorded in the backend install's provision journal.

    Reads ``state.json``'s ``uv_path`` (recorded at bootstrap as either an
    adequate system uv or the managed copy under ``<home>/bin/``) and
    validates it still exists. ``None`` when there is no journal or the
    pointer dangles — resolution then falls through to ``PATH``.
    """
    state = read_state(
        resolve_backend_home(env, executable=executable, home=home, system=system)
    )
    if state is None:
        return None
    uv_path = state.get("uv_path")
    if isinstance(uv_path, str) and uv_path and Path(uv_path).is_file():
        return uv_path
    return None


def containment_env(
    backend_home: Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    executable: str | Path | None = None,
    home: str | Path | None = None,
    system: str | None = None,
) -> dict[str, str]:
    """The environment every uv invocation for a project runs under.

    The Python twin of the bootstrap's ``uvEnv``
    (``openphysics-extension/src/bootstrap/uvRunner.ts``), pinned equal to it by
    ``tests/integration/install/cross-os-shared-venv/``. All uv state stays
    inside the backend home, user-level uv configuration cannot skew the run,
    the interpreter is the managed one, and no interpreter shim is linked into
    the user's bin directory. Windows additionally takes ``UV_LINK_MODE=copy``:
    a running Python process memory-maps native modules, so uv's default
    hardlinks would couple the live and cached copies to one locked NTFS file.

    ``{}`` when there is no provisioned backend home to contain anything —
    a source checkout or a headless setup — which leaves uv on its own
    defaults, as it is there today.
    """
    resolved = (
        Path(backend_home)
        if backend_home is not None
        else resolve_backend_home(env, executable=executable, home=home, system=system)
    )
    if read_state(resolved) is None:
        return {}
    from .profile import _normalize_system

    os_name = _normalize_system(system or platform_module.system())
    containment = {
        "UV_PYTHON_INSTALL_DIR": str(resolved / PYTHON_INSTALL_DIRNAME),
        "UV_CACHE_DIR": str(resolved / CACHE_DIRNAME),
        "UV_NO_CONFIG": "1",
        "UV_PYTHON_PREFERENCE": "only-managed",
        "UV_PYTHON_INSTALL_BIN": "0",
    }
    if os_name == "windows":
        containment["UV_LINK_MODE"] = "copy"
    return containment

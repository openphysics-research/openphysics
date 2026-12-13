"""Project virtual-environment interpreter resolution.

The research project's venv is ``<project_root>/.venv``; its interpreter is the
second availability axis (``venv_available``) for the open-source package
capabilities. The layout differs by OS — ``bin/python`` on POSIX,
``Scripts/python.exe`` on Windows — so the resolution routes through here rather
than being hard-coded at call sites.
"""

from __future__ import annotations

import platform as platform_module
from pathlib import Path

from .executables import find_executable
from .regular_files import path_kind


def resolve_uv(*, explicit_path: str | Path | None = None) -> str | None:
    """Resolve the ``uv`` executable, layered precedence:

    1. an ``explicit_path`` config override — **fails closed**: if set, it is used only
       when it exists, and resolution does *not* fall through to a lower layer;
    2. the uv recorded by the backend install's provision journal
       (``state.json`` ``uv_path`` — an adequate system uv, or the managed
       copy the install keeps under ``<backend home>/bin/``);
    3. ``uv`` on ``PATH`` (or the ``OPENPHYSICS_UV_PATH`` env override).

    Returns ``None`` when uv cannot be found; the Install action fails *clear*
    on ``None`` (no pip fallback — uv-created venvs carry no pip) and callers
    surface the backend-install repair path.
    """
    if explicit_path:
        # Fail closed: an explicit override is used as-is or not at all.
        resolved = find_executable("uv", explicit_path=explicit_path)
    else:
        resolved = _managed_uv_path() or find_executable("uv", env_var="OPENPHYSICS_UV_PATH")
    return str(Path(resolved).absolute()) if resolved else None


def _managed_uv_path() -> str | None:
    """The uv recorded by the backend install, or ``None`` (dev checkouts,
    headless setups without a provisioned backend home)."""
    from .apphome import managed_uv_path

    return managed_uv_path()


def project_venv_dir(project_root: str | Path) -> Path:
    """The conventional project venv directory: ``<project_root>/.venv``."""
    return Path(project_root) / ".venv"


def project_venv_interpreter_path(
    project_root: str | Path, *, system: str | None = None
) -> Path:
    """Where the project venv's interpreter lives, present or not.

    ``<root>/.venv/bin/python`` on POSIX, ``<root>/.venv/Scripts/python.exe`` on
    Windows. The location, not a resolution: callers that must tell "no
    environment at all" from "an environment whose interpreter no longer
    resolves" — a dangling symlink is what removing the backend leaves behind —
    need the path itself to ask. ``system`` is injectable for testing every
    platform without mutating the host.
    """
    os_name = (system or platform_module.system() or "").strip().lower()
    venv = project_venv_dir(project_root)
    if os_name.startswith("win"):
        return venv / "Scripts" / "python.exe"
    return venv / "bin" / "python"


def resolve_project_venv_interpreter(
    project_root: str | Path, *, system: str | None = None, raise_on_error: bool = False
) -> str | None:
    """Return the project venv's Python interpreter path when it can be used.

    A missing or unresolved interpreter returns ``None``. With
    ``raise_on_error``, an interpreter that could not be inspected raises the
    system error so a caller can explain the failure or leave the venv alone.
    Other callers use only a path that was found.
    """
    candidate = project_venv_interpreter_path(project_root, system=system)
    found = path_kind(candidate)
    if raise_on_error and found.error is not None:
        raise found.error
    return str(candidate) if found.is_file else None

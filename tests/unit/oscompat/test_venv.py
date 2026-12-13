"""Project-venv interpreter resolution."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openphysics.oscompat import (
    project_venv_dir,
    resolve_project_venv_interpreter,
    resolve_uv,
)


def test_project_venv_dir_is_dot_venv(tmp_path: Path) -> None:
    assert project_venv_dir(tmp_path) == tmp_path / ".venv"


def test_resolve_returns_none_when_no_venv(tmp_path: Path) -> None:
    # A confident absent (no venv), not an error — venv_available reads False.
    assert resolve_project_venv_interpreter(tmp_path) is None


def test_resolve_posix_interpreter(tmp_path: Path) -> None:
    interp = tmp_path / ".venv" / "bin" / "python"
    interp.parent.mkdir(parents=True)
    interp.write_text("#!/bin/sh\n")
    assert resolve_project_venv_interpreter(tmp_path, system="Linux") == str(interp)


def test_resolve_windows_interpreter(tmp_path: Path) -> None:
    interp = tmp_path / ".venv" / "Scripts" / "python.exe"
    interp.parent.mkdir(parents=True)
    interp.write_text("")
    assert resolve_project_venv_interpreter(tmp_path, system="Windows") == str(interp)


def test_resolve_none_when_interpreter_file_missing(tmp_path: Path) -> None:
    # A .venv dir with no interpreter file still resolves to None (nothing to probe).
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    assert resolve_project_venv_interpreter(tmp_path, system="Linux") is None


def test_resolve_uv_explicit_override_fails_closed(tmp_path: Path) -> None:
    """An explicit override is used as-is or not at all — no fall-through to PATH."""
    missing = tmp_path / "no-such-uv"
    assert resolve_uv(explicit_path=missing) is None
    real = tmp_path / "uv"
    real.write_text("")
    real.chmod(0o755)
    assert resolve_uv(explicit_path=real) == str(real)


def _backend_home_with_pointer(tmp_path: Path, uv_target: Path | None) -> Path:
    """A backend home whose journal records ``uv_target`` (created when given)."""
    home = tmp_path / "backend"
    home.mkdir(parents=True, exist_ok=True)
    if uv_target is not None:
        uv_target.parent.mkdir(parents=True, exist_ok=True)
        uv_target.write_text("")
        uv_target.chmod(0o755)
        recorded = uv_target
    else:
        recorded = home / "bin" / "uv"  # never created — a dangling pointer
    (home / "state.json").write_text(json.dumps({"uv_path": str(recorded)}))
    return home


def test_resolve_uv_uses_recorded_backend_pointer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Layer 2: the provision journal's recorded uv wins over PATH."""
    home = _backend_home_with_pointer(tmp_path, tmp_path / "backend" / "bin" / "uv")
    monkeypatch.setenv("OPENPHYSICS_BACKEND_HOME", str(home))
    monkeypatch.setenv("PATH", str(tmp_path / "empty-path-dir"))
    monkeypatch.delenv("OPENPHYSICS_UV_PATH", raising=False)
    assert resolve_uv() == str(home / "bin" / "uv")


def test_resolve_uv_dangling_pointer_falls_through_to_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _backend_home_with_pointer(tmp_path, uv_target=None)
    path_dir = tmp_path / "pathbin"
    path_uv = path_dir / "uv"
    path_uv.parent.mkdir()
    path_uv.write_text("")
    path_uv.chmod(0o755)
    monkeypatch.setenv("OPENPHYSICS_BACKEND_HOME", str(home))
    monkeypatch.setenv("PATH", str(path_dir))
    monkeypatch.delenv("OPENPHYSICS_UV_PATH", raising=False)
    assert resolve_uv() == str(path_uv)


def test_resolve_uv_explicit_override_beats_recorded_pointer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _backend_home_with_pointer(tmp_path, tmp_path / "backend" / "bin" / "uv")
    monkeypatch.setenv("OPENPHYSICS_BACKEND_HOME", str(home))
    explicit = tmp_path / "explicit-uv"
    explicit.write_text("")
    explicit.chmod(0o755)
    assert resolve_uv(explicit_path=explicit) == str(explicit)

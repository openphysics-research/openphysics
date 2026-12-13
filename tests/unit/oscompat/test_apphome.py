"""Backend-home resolution (installed-app layout)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import site
import subprocess
import sys

import pytest

from openphysics.oscompat import (
    backend_home_from_interpreter,
    default_backend_home,
    resolve_backend_home,
)
from openphysics.oscompat.apphome import (
    ENV_BACKEND_HOME,
    managed_uv_path,
    read_state,
)


def _provisioned_home(tmp_path: Path, *, windows: bool = False) -> tuple[Path, Path]:
    """A minimal backend home: ``<home>/venv/<layout>/python`` + state.json."""
    home = tmp_path / "backend"
    if windows:
        interpreter = home / "venv" / "Scripts" / "python.exe"
    else:
        interpreter = home / "venv" / "bin" / "python"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text("")
    (home / "state.json").write_text("{}")
    return home, interpreter


# ------------------------------------------------------------ default home


def test_default_home_windows_prefers_localappdata(tmp_path: Path) -> None:
    local = tmp_path / "AppData" / "Local"
    profile_home = default_backend_home(
        {"LOCALAPPDATA": str(local)}, tmp_path, system="Windows"
    )
    assert profile_home == local / "openphysics"


def test_default_home_macos_uses_application_support(tmp_path: Path) -> None:
    assert default_backend_home({}, tmp_path, system="Darwin") == (
        tmp_path / "Library" / "Application Support" / "openphysics"
    )


def test_default_home_linux_honors_xdg_data_home(tmp_path: Path) -> None:
    data = tmp_path / "xdg-data"
    assert default_backend_home(
        {"XDG_DATA_HOME": str(data)}, tmp_path, system="Linux"
    ) == data / "openphysics"


def test_default_home_linux_falls_back_to_local_share(tmp_path: Path) -> None:
    assert default_backend_home({}, tmp_path, system="Linux") == (
        tmp_path / ".local" / "share" / "openphysics"
    )


# ----------------------------------------------------- interpreter derivation


def test_derivation_finds_home_around_posix_interpreter(tmp_path: Path) -> None:
    home, interpreter = _provisioned_home(tmp_path)
    assert backend_home_from_interpreter(interpreter) == home


def test_derivation_finds_home_around_windows_layout(tmp_path: Path) -> None:
    home, interpreter = _provisioned_home(tmp_path, windows=True)
    assert backend_home_from_interpreter(interpreter) == home


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX venv interpreter symlinks")
def test_running_symlinked_venv_uses_its_custom_backend_home(tmp_path: Path) -> None:
    home = tmp_path / "custom backend"
    venv = home / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", "--symlinks", str(venv)],
                   check=True, capture_output=True, timeout=30)
    (home / "state.json").write_text("{}")
    interpreter = venv / "bin" / "python"
    assert interpreter.is_symlink()
    assert backend_home_from_interpreter(interpreter) == home
    env = os.environ.copy()
    env.pop(ENV_BACKEND_HOME, None)
    source = Path(__file__).resolve().parents[3] / "src"
    result = subprocess.run(
        [str(interpreter), "-c",
         "import json, sys; sys.path.insert(0, sys.argv[1]); "
         "sys.path.extend(json.loads(sys.argv[2])); "
         "from openphysics.oscompat import resolve_backend_home; "
         "print(resolve_backend_home())", str(source), json.dumps(site.getsitepackages())],
        env=env, cwd=tmp_path, check=True, capture_output=True, text=True, timeout=30,
    )
    assert Path(result.stdout.strip()) == home


def test_derivation_rejects_home_without_journal(tmp_path: Path) -> None:
    # A venv/ dir alone is not a backend home; state.json is the marker.
    interpreter = tmp_path / "backend" / "venv" / "bin" / "python"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text("")
    assert backend_home_from_interpreter(interpreter) is None


def test_derivation_rejects_repo_checkout_dot_venv(tmp_path: Path) -> None:
    interpreter = tmp_path / "repo" / ".venv" / "bin" / "python"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text("")
    (tmp_path / "repo" / "state.json").write_text("{}")
    assert backend_home_from_interpreter(interpreter) is None


# ------------------------------------------------------------- resolution


def test_env_override_wins(tmp_path: Path) -> None:
    override = tmp_path / "elsewhere"
    home, interpreter = _provisioned_home(tmp_path)
    resolved = resolve_backend_home(
        {ENV_BACKEND_HOME: str(override)}, executable=interpreter
    )
    assert resolved == override


def test_interpreter_derivation_beats_platform_default(tmp_path: Path) -> None:
    home, interpreter = _provisioned_home(tmp_path)
    assert resolve_backend_home({}, executable=interpreter) == home


def test_falls_back_to_platform_default(tmp_path: Path) -> None:
    resolved = resolve_backend_home(
        {}, executable=tmp_path / "python", home=tmp_path, system="Linux"
    )
    assert resolved == tmp_path / ".local" / "share" / "openphysics"


# ---------------------------------------------------------------- journal


def test_read_state_absent_is_none(tmp_path: Path) -> None:
    assert read_state(tmp_path) is None


def test_read_state_malformed_is_none(tmp_path: Path) -> None:
    (tmp_path / "state.json").write_text("{not json")
    assert read_state(tmp_path) is None


def test_read_state_non_dict_is_none(tmp_path: Path) -> None:
    (tmp_path / "state.json").write_text("[1, 2]")
    assert read_state(tmp_path) is None


def test_read_state_returns_dict(tmp_path: Path) -> None:
    (tmp_path / "state.json").write_text('{"schema": 1}')
    assert read_state(tmp_path) == {"schema": 1}


# ----------------------------------------------------------- uv pointer


def test_managed_uv_path_returns_recorded_uv(tmp_path: Path) -> None:
    home, _ = _provisioned_home(tmp_path)
    uv = home / "bin" / "uv"
    uv.parent.mkdir()
    uv.write_text("")
    (home / "state.json").write_text(json.dumps({"uv_path": str(uv)}))
    assert managed_uv_path({ENV_BACKEND_HOME: str(home)}) == str(uv)


def test_managed_uv_path_dangling_pointer_is_none(tmp_path: Path) -> None:
    home, _ = _provisioned_home(tmp_path)
    (home / "state.json").write_text(
        json.dumps({"uv_path": str(home / "bin" / "gone")})
    )
    assert managed_uv_path({ENV_BACKEND_HOME: str(home)}) is None


def test_managed_uv_path_without_journal_is_none(tmp_path: Path) -> None:
    assert managed_uv_path({ENV_BACKEND_HOME: str(tmp_path)}) is None


def test_managed_uv_path_without_pointer_key_is_none(tmp_path: Path) -> None:
    home, _ = _provisioned_home(tmp_path)
    (home / "state.json").write_text('{"schema": 1}')
    assert managed_uv_path({ENV_BACKEND_HOME: str(home)}) is None

"""The backend-home path contract, identical across languages and OSes.

The extension bootstrap (TypeScript, `openphysics-extension/src/bootstrap/paths.ts`)
writes the backend home; the Python side (`openphysics.oscompat.apphome`)
derives the same locations to find the recorded uv and serve headless use.
Both are pinned here against the same injected platform fixtures, so a drift
in either twin fails this suite on any development machine.

Node strips the TypeScript types on require, so the authored
`src/bootstrap/paths.ts` is what runs and what this pins — no build step. Skips
where `node` is absent or too old to strip types.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

import pytest

from openphysics.oscompat import default_backend_home
from openphysics.oscompat.apphome import resolve_backend_home

REPO_ROOT = Path(__file__).resolve().parents[4]
PATHS_MODULE = REPO_ROOT / "openphysics-extension" / "src" / "bootstrap" / "paths.ts"

#: Type stripping is unflagged from 22.18; before that requiring a `.ts` file
#: fails outright rather than reporting a drift between the twins.
_MIN_NODE = (22, 18)


@lru_cache(maxsize=1)
def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed; the cross-language contract needs it")
    version = subprocess.run(
        [node, "--version"], capture_output=True, text=True, timeout=60
    ).stdout.strip()
    match = re.match(r"v(\d+)\.(\d+)", version)
    if match is None or (int(match.group(1)), int(match.group(2))) < _MIN_NODE:
        pytest.skip(
            f"node {version} cannot strip TypeScript types; the cross-language "
            f"contract needs >= v{_MIN_NODE[0]}.{_MIN_NODE[1]}"
        )
    return node


def _node_text(script: str, *args: str) -> str:
    result = subprocess.run(
        [_node(), "-e", script, *args], capture_output=True, text=True
    )
    if result.returncode != 0:
        pytest.fail(f"the bootstrap modules failed under node:\n{result.stderr.strip()}")
    return result.stdout


CASES = [
    pytest.param(
        "Windows",
        "win32",
        {"LOCALAPPDATA": "C:/Users/Test User/AppData/Local"},
        "C:/Users/Test User",
        id="windows-localappdata",
    ),
    pytest.param("Darwin", "darwin", {}, "/Users/test", id="macos"),
    pytest.param(
        "Linux",
        "linux",
        {"XDG_DATA_HOME": "/data/xdg"},
        "/home/test",
        id="linux-xdg",
    ),
    pytest.param("Linux", "linux", {}, "/home/test", id="linux-fallback"),
    pytest.param(
        "Linux", "linux", {"XDG_DATA_HOME": "relative"}, "/home/test", id="linux-relative",
    ),
    pytest.param(
        "Linux", "linux", {"XDG_DATA_HOME": "~/data"}, "/home/test", id="linux-tilde",
    ),
    pytest.param(
        "Linux", "linux", {"XDG_DATA_HOME": "~op-nonexistent-account-48271/data"},
        "/home/test", id="linux-unknown-user",
    ),
    pytest.param(
        "Windows", "win32", {"LOCALAPPDATA": "relative", "APPDATA": "~/Roaming"},
        "C:/Users/Test User", id="windows-tilde-roaming",
    ),
    pytest.param("Windows", "win32", {}, "C:/Users/Test User", id="windows-default"),
]


def _node_default_home(platform: str, env: dict[str, str], home: str) -> str:
    script = (
        f"const p = require({json.dumps(str(PATHS_MODULE))});"
        "const fixture = JSON.parse(process.argv[1]);"
        "process.stdout.write(p.defaultBackendHome({"
        "platform: fixture.platform, arch: 'x64', env: fixture.env, homedir: fixture.home"
        "}));"
    )
    fixture = json.dumps({"platform": platform, "env": env, "home": home})
    return _node_text(script, fixture)


def _normalize(value: str | Path) -> str:
    # The TS side joins with the host separator; compare separator-insensitively
    # so the contract test runs on any dev OS.
    return str(value).replace("\\", "/")


@pytest.mark.parametrize(("py_system", "ts_platform", "env", "home"), CASES)
def test_default_backend_home_matches_across_languages(
    py_system: str, ts_platform: str, env: dict[str, str], home: str
) -> None:
    python_home = default_backend_home(env, home, system=py_system)
    node_home = _node_default_home(ts_platform, env, home)
    assert _normalize(python_home) == _normalize(node_home)


@pytest.mark.skipif(os.name != "posix", reason="POSIX account lookup")
def test_linux_home_fallback_and_named_account_match_across_languages(tmp_path: Path) -> None:
    import pwd

    account = pwd.getpwuid(os.getuid())
    for env in (
        {"HOME": "", "XDG_DATA_HOME": "~/data"},
        {"HOME": str(tmp_path), "XDG_DATA_HOME": "~/data"},
        {"HOME": str(tmp_path), "XDG_DATA_HOME": f"~{account.pw_name}/data"},
        {"HOME": str(tmp_path), "XDG_DATA_HOME": "~root/data"},
        {"HOME": str(tmp_path), "XDG_DATA_HOME": "~0/data"},
    ):
        python_home = default_backend_home(env, system="Linux")
        node_home = _node_default_home("linux", env, account.pw_dir)
        assert _normalize(python_home) == _normalize(node_home)


def test_env_override_matches_across_languages(tmp_path: Path) -> None:
    override = str(tmp_path / "custom-backend")
    python_home = resolve_backend_home(
        {"OPENPHYSICS_BACKEND_HOME": override}, executable=tmp_path / "nope"
    )
    script = (
        f"const p = require({json.dumps(str(PATHS_MODULE))});"
        "process.stdout.write(p.resolveBackendHome({"
        "platform: 'linux', arch: 'x64',"
        f"env: {{OPENPHYSICS_BACKEND_HOME: {json.dumps(override)}}},"
        "homedir: '/home/test'}));"
    )
    assert _normalize(python_home) == _normalize(_node_text(script))


def test_layout_names_match_the_distribution_contract() -> None:
    """The layout dir names are contract (distribution.md §Backend Layout)."""
    script = (
        f"const p = require({json.dumps(str(PATHS_MODULE))});"
        "const l = p.backendLayout('/h/openphysics', {platform: 'linux', arch: 'x64', env: {}, homedir: '/h'});"
        "process.stdout.write(JSON.stringify(l));"
    )
    layout = json.loads(_node_text(script))
    assert layout["venvDir"].endswith("/venv")
    assert layout["stagingVenvDir"].endswith("/venv.staging")
    assert layout["previousVenvDir"].endswith("/venv.prev")
    assert layout["stateFile"].endswith("/state.json")
    assert layout["uvExecutable"].endswith("/bin/uv")

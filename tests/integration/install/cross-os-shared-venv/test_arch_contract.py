"""The architecture readings and the uv environment, identical across languages.

The bootstrap (TypeScript) provisions the backend's CPython and the daemon
(Python) provisions the project's, and both must resolve the same hardware and
run uv under the same containment. A drift in either twin would put a
translated interpreter, or an unsupervised uv cache, on one side only — so the
two are pinned here against the same injected platform fixtures.

Node strips the TypeScript types on require, so the authored
`src/bootstrap/*.ts` is what runs and what this pins — no build step. Skips
where `node` is absent or too old to strip types.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

import pytest

from openphysics.oscompat.apphome import containment_env
from openphysics.oscompat.arch import hardware_architecture, python_request

REPO_ROOT = Path(__file__).resolve().parents[4]
BOOTSTRAP_SRC = REPO_ROOT / "openphysics-extension" / "src" / "bootstrap"
PATHS_MODULE = BOOTSTRAP_SRC / "paths.ts"
UV_RUNNER_MODULE = BOOTSTRAP_SRC / "uvRunner.ts"

#: Type stripping is unflagged from 22.18; before that requiring a `.ts` file
#: fails outright rather than reporting a drift between the twins.
_MIN_NODE = (22, 18)

PYTHON_MINOR = "3.12"

#: One row per (platform, process arch, Windows env, macOS sysctl) the two
#: languages must agree on, including the two translated cells the field
#: report is about.
CASES = [
    pytest.param("Linux", "linux", "x86_64", "x64", {}, None, id="linux-x86_64"),
    pytest.param("Linux", "linux", "aarch64", "arm64", {}, None, id="linux-aarch64"),
    pytest.param("Darwin", "darwin", "x86_64", "x64", {}, None, id="macos-intel"),
    pytest.param("Darwin", "darwin", "arm64", "arm64", {}, "1", id="macos-apple-silicon"),
    pytest.param(
        "Darwin", "darwin", "x86_64", "x64", {}, "1", id="macos-x86_64-under-rosetta"
    ),
    pytest.param(
        "Windows",
        "win32",
        "AMD64",
        "x64",
        {"PROCESSOR_ARCHITECTURE": "AMD64"},
        None,
        id="windows-x64",
    ),
    pytest.param(
        "Windows",
        "win32",
        "ARM64",
        "arm64",
        {"PROCESSOR_ARCHITECTURE": "ARM64"},
        None,
        id="windows-arm64",
    ),
    pytest.param(
        "Windows",
        "win32",
        "AMD64",
        "x64",
        {"PROCESSOR_ARCHITECTURE": "AMD64", "PROCESSOR_ARCHITEW6432": "ARM64"},
        None,
        id="windows-x64-under-emulation",
    ),
]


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


def _node_json(script: str, *args: str) -> object:
    result = subprocess.run(
        [_node(), "-e", script, *args], capture_output=True, text=True
    )
    if result.returncode != 0:
        pytest.fail(f"the bootstrap modules failed under node:\n{result.stderr.strip()}")
    return json.loads(result.stdout)


def _node_arch(
    ts_platform: str, ts_arch: str, env: dict[str, str], sysctl: str | None
) -> dict[str, object]:
    script = (
        f"const p = require({json.dumps(str(PATHS_MODULE))});"
        "const f = JSON.parse(process.argv[1]);"
        "const host = {platform: f.platform, arch: f.arch, env: f.env, homedir: '/home/test',"
        " probe: {sysctl: () => f.sysctl ?? undefined}};"
        "process.stdout.write(JSON.stringify({"
        "  hardware: p.hardwareArchitecture(host) ?? null,"
        f"  request: p.pythonRequest({json.dumps(PYTHON_MINOR)}, host) ?? null,"
        "  triple: p.uvTriple(host) ?? null"
        "}));"
    )
    fixture = json.dumps(
        {"platform": ts_platform, "arch": ts_arch, "env": env, "sysctl": sysctl}
    )
    return _node_json(script, fixture)  # type: ignore[return-value]


@pytest.mark.parametrize(
    ("py_system", "ts_platform", "py_machine", "ts_arch", "env", "sysctl"), CASES
)
def test_hardware_and_request_match_across_languages(
    py_system: str,
    ts_platform: str,
    py_machine: str,
    ts_arch: str,
    env: dict[str, str],
    sysctl: str | None,
) -> None:
    node = _node_arch(ts_platform, ts_arch, env, sysctl)
    assert node["hardware"] == hardware_architecture(
        system=py_system, machine=py_machine, env=env, sysctl=lambda _name: sysctl
    )
    assert node["request"] == python_request(
        PYTHON_MINOR,
        system=py_system,
        machine=py_machine,
        env=env,
        sysctl=lambda _name: sysctl,
    )
    # Every supported cell composes both; the pair is what the bootstrap and
    # the daemon each hand uv.
    assert node["hardware"] is not None
    assert node["request"] is not None
    assert node["triple"] is not None


def test_the_daemons_uv_environment_equals_the_bootstraps(tmp_path: Path) -> None:
    """One containment environment, two callers.

    `uvEnv` is what the bootstrap runs uv under; `containment_env` is what the
    daemon runs it under for a project. They must be the same environment, or
    the project venv would be built from a different interpreter set, cached
    somewhere else, or linked into the user's bin directory.
    """
    home = tmp_path / "openphysics"
    home.mkdir()
    # The journal is what makes a directory a provisioned backend home.
    (home / "state.json").write_text(json.dumps({"schema": 1}), encoding="utf-8")

    script = (
        f"const p = require({json.dumps(str(PATHS_MODULE))});"
        f"const r = require({json.dumps(str(UV_RUNNER_MODULE))});"
        "const host = {platform: 'linux', arch: 'x64', env: {}, homedir: '/home/test'};"
        "process.stdout.write(JSON.stringify("
        f"  r.uvEnv(p.backendLayout({json.dumps(str(home))}, host))"
        "));"
    )
    assert _node_json(script) == containment_env(home, system="Linux")


def test_windows_adds_the_link_mode_the_bootstrap_installs_under(tmp_path: Path) -> None:
    """The one difference: uv's Windows hardlink default couples a live venv's
    native modules to the cache through one locked NTFS file."""
    home = tmp_path / "openphysics"
    home.mkdir()
    (home / "state.json").write_text(json.dumps({"schema": 1}), encoding="utf-8")
    assert containment_env(home, system="Windows")["UV_LINK_MODE"] == "copy"
    assert "UV_LINK_MODE" not in containment_env(home, system="Linux")


def test_no_provisioned_home_leaves_uv_on_its_own_defaults(tmp_path: Path) -> None:
    """A source checkout or headless setup has nothing to contain."""
    assert containment_env(tmp_path / "not-a-backend-home") == {}

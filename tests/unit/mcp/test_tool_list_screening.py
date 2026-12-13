"""The MCP server's tool list is screened without a kernel and without the network.

Building the tool list asks each enabled capability for its MCP tools, which are
gated on the host screen. That screen reads only the checks that resolve an
executable or read a file (``host_screening_checks``): the Mathematica kernel
identity probe and the Literature reachability requests are readiness, which the
server computes after it listens. A capability with no MCP tool is not screened
at all. Leaving those checks out changes no verdict, because none of them is
ever ``blocking``; the agreement test holds every built-in capability to that.
The build records the tool ids it registered, and the startup handshake posts
them to the daemon on a thread of its own while the server listens.
"""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from openphysics.capabilities import _compute_children
from openphysics.capabilities import base as base_module
from openphysics.capabilities import julia as julia_module
from openphysics.capabilities import mathematica as mathematica_module
from openphysics.capabilities import python as python_module
from openphysics.capabilities.base import screen_availability
from openphysics.capabilities.literature.capability import LiteratureCapability
from openphysics.mcp import server
from openphysics.service import BackendService

#: The real compute probe runner, taken before the suite's hermetic
#: fixture replaces it, so the stand-in launchers below are what runs.
_REAL_RUN = _compute_children.run

_IDENTITY_PAYLOAD = (
    '{"version":"14.0.0 for Linux x86 (64-bit)",'
    '"version_number":14.0,"release_number":0,'
    '"system_id":"Linux-x86-64",'
    '"kernel_command_path":"/mock/WolframKernel"}'
)

_TOOL_NAMES = ("wolframscript", "pdflatex", "julia", "git", "cmaple")


def _write_script(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _stand_in_bin(directory: Path, condition: str) -> Path:
    """A directory of stand-in host tools: none (``absent``), tools that answer
    (``present``), or tools that exit non-zero with no output (``failing``)."""
    directory.mkdir(parents=True, exist_ok=True)
    if condition == "absent":
        return directory
    for name in _TOOL_NAMES:
        if condition == "failing":
            _write_script(directory / name, "exit 1\n")
        elif name == "wolframscript":
            _write_script(
                directory / name,
                f"printf '%s\\n' '{mathematica_module._KERNEL_IDENTITY_MARKER}"
                f"{_IDENTITY_PAYLOAD}'\n",
            )
        else:
            _write_script(directory / name, f"echo '{name} 1.0'\n")
    return directory


#: The executable each capability with an operating mode is routed to: its
#: binary path in ``binary`` mode, the first word of its command in ``script``
#: mode, and a dormant path in ``auto`` mode.
_ROUTED_TOOLS = {"mathematica": "wolframscript", "maple": "cmaple", "latex": "pdflatex"}


def _no_ambient_kernel(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No route but the test's own: no launcher named by the environment, no
    WolframScript settings file, no Maple root."""
    for name in (
        "WOLFRAMSCRIPT_PATH",
        "WOLFRAMSCRIPT",
        "WOLFRAMSCRIPT_KERNELPATH",
        "WOLFRAM_INSTALLATION_DIRECTORY",
        "MATHEMATICA_HOME",
        "WOLFRAM_HOME",
        "MAPLE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(
        "WOLFRAMSCRIPT_CONFIGURATIONPATH", str(tmp_path / "no-wolframscript.conf")
    )


def _initialized(project_root: Path, monkeypatch: pytest.MonkeyPatch, bin_dir: Path) -> BackendService:
    monkeypatch.setenv("PATH", str(bin_dir))
    backend = BackendService(project_root, process="mcp")
    backend.initialize_project()
    return backend


def _configure(
    backend: BackendService,
    *,
    mode: str,
    targets: dict[str, Path],
    enabled: bool = True,
) -> None:
    """Every capability on (or off), and each capability with an operating mode
    in ``mode``, routed to its target."""
    ids = [capability.capability_id for capability in backend.capabilities.list()]

    def patch(config: dict) -> dict:
        capabilities = config.setdefault("capabilities", {})
        for capability_id in ids:
            capabilities.setdefault(capability_id, {})["enabled"] = enabled
        for capability in backend.capabilities.list():
            override = capability.definition.override
            if override is None:
                continue
            target = str(targets[capability.capability_id])
            entry = capabilities[capability.capability_id]
            entry["operating_mode"] = mode
            entry[override.path_key] = target if mode != "script" else None
            entry[override.command_key] = [target] if mode == "script" else []
        return config

    backend.paths.update_config(patch)
    backend.invalidate_runtime_state("capabilities")
    backend.invalidate_host_topology()


@pytest.mark.parametrize("mode", ["binary", "auto"])
def test_building_the_server_starts_no_kernel_and_makes_no_request(
    mode: str, project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Literature reachability cache the initialization filled is emptied
    before the build, so a screening that asked for the reachability rows would
    make the requests."""
    _no_ambient_kernel(monkeypatch, tmp_path)
    bin_dir = _stand_in_bin(tmp_path / "bin", "present")
    backend = _initialized(project_root, monkeypatch, bin_dir)
    _configure(
        backend,
        mode=mode,
        targets={capability_id: bin_dir / name for capability_id, name in _ROUTED_TOOLS.items()},
    )
    literature = backend.capabilities.get("literature")
    assert isinstance(literature, LiteratureCapability)
    literature._reachability_cache.clear()

    calls: list[str] = []

    def no_kernel(command, **kwargs):
        calls.append("kernel identity probe")
        pytest.fail("building the tool list started a kernel")

    def no_request(self, service_id, label, url):
        calls.append(f"reachability probe of {service_id}")
        pytest.fail("building the tool list made a network request")

    def no_banner(*args, **kwargs):
        calls.append("version banner")
        pytest.fail("building the tool list ran an interpreter's version banner")

    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", no_kernel)
    monkeypatch.setattr(LiteratureCapability, "_probe_service", no_request)
    for module in (python_module, julia_module):
        monkeypatch.setattr(module, "probe_executable_usable", no_banner)
        monkeypatch.setattr(module, "probe_executable_version", no_banner)

    registered: list[str] = []

    class _Recorder:
        def __init__(self, name: str) -> None:
            self.name = name

        def tool(self, *, name: str, description: str, structured_output: bool):
            registered.append(name)
            return lambda handler: handler

    built = server.create_mcp_server(service=backend, mcp_factory=_Recorder)

    assert calls == []
    assert "cap.mathematica.evaluate" in registered
    assert "lit.search_inspire" in registered
    assert built._openphysics_tool_ids == sorted(registered)


class _Backend:
    def __init__(self, root: Path) -> None:
        self.paths = SimpleNamespace(root=root)

    def initialized(self) -> bool:
        return False


def _run_main_with_a_blocked_handshake(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, built: object
) -> tuple[list[str], list[dict]]:
    """Run ``main()`` with a server whose ``run`` waits for the handshake to be
    blocked inside ``post_to_daemon``, records that it was reached, and then
    releases it. Returns what happened, in order, and what was posted."""
    from openphysics.hooks import _post

    events: list[str] = []
    posted: list[dict] = []
    entered = threading.Event()
    release = threading.Event()
    done = threading.Event()

    def blocked_post(path: str, payload: dict, *, cwd_hint: str | None) -> None:
        entered.set()
        release.wait(timeout=3)
        posted.append({"path": path, **payload})
        done.set()

    class _Run:
        def run(self) -> None:
            assert entered.wait(timeout=10), "the handshake never started"
            if not done.is_set():
                events.append("run reached while the handshake is blocked")
            release.set()
            assert done.wait(timeout=10), "the handshake never finished"

    for name, value in vars(built).items():
        setattr(_Run, name, value)

    monkeypatch.setattr(_post, "post_to_daemon", blocked_post)
    monkeypatch.setattr(server, "BackendService", lambda *a, **k: _Backend(tmp_path))
    monkeypatch.setattr(server, "create_mcp_server", lambda service=None: _Run())
    monkeypatch.setattr(server, "_resolve_harness_version", lambda backend: None)
    monkeypatch.setattr(server, "_prewarm_readiness", lambda backend: None)
    monkeypatch.setattr(server, "_start_parent_watchdog", lambda parent_pid, backend: None)
    monkeypatch.setattr(server, "_REGISTERED_TOOL_IDS", None)

    assert server.main(["--project-root", str(tmp_path)]) == 0
    return events, posted


def test_the_server_listens_while_the_handshake_posts_the_registered_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def not_computed(backend: object) -> list[str]:
        pytest.fail("the handshake recomputed the ids the build registered")

    monkeypatch.setattr(server, "_registered_tool_ids", not_computed)
    built = SimpleNamespace(_openphysics_tool_ids=["graph.get_node", "lit.search_inspire"])

    events, posted = _run_main_with_a_blocked_handshake(tmp_path, monkeypatch, built)

    assert events == ["run reached while the handshake is blocked"]
    [handshake] = posted
    assert handshake["path"] == "/mcp/handshake"
    assert handshake["tools"] == ["graph.get_node", "lit.search_inspire"]


def test_a_server_that_recorded_no_ids_posts_the_ids_computed_from_the_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "_registered_tool_ids", lambda backend: ["computed.tool"])

    events, posted = _run_main_with_a_blocked_handshake(
        tmp_path, monkeypatch, SimpleNamespace()
    )

    assert events == ["run reached while the handshake is blocked"]
    [handshake] = posted
    assert handshake["tools"] == ["computed.tool"]


@pytest.mark.parametrize("enabled", [True, False], ids=["enabled", "disabled"])
@pytest.mark.parametrize("mode", ["auto", "binary", "script"])
def test_every_screening_row_is_a_row_of_the_full_host_checks(
    mode: str,
    enabled: bool,
    project_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """For every built-in capability, in each operating mode, with the host
    tools on the ``PATH`` or not and each routed executable present, absent or
    broken: every row the screening reads is a row of the full host checks, word
    for word, and every row it leaves out is not ``blocking``. So the two lists
    give one verdict."""
    _no_ambient_kernel(monkeypatch, tmp_path)
    backend = _initialized(
        project_root, monkeypatch, _stand_in_bin(tmp_path / "setup-bin", "present")
    )
    monkeypatch.setattr(_compute_children, "run", _REAL_RUN)
    monkeypatch.delenv("OPENPHYSICS_TEST_HERMETIC", raising=False)
    usability_cache: dict = {}
    monkeypatch.setattr(base_module, "_usability_cache", usability_cache)

    on_path = {
        True: _stand_in_bin(tmp_path / "on-path", "present"),
        False: _stand_in_bin(tmp_path / "not-on-path", "absent"),
    }
    target_dirs = {
        "present": _stand_in_bin(tmp_path / "target-present", "present"),
        "broken": _stand_in_bin(tmp_path / "target-broken", "failing"),
        "absent": tmp_path / "target-absent",
    }

    capabilities = backend.capabilities.list()
    assert {capability.capability_id for capability in capabilities} >= {
        "mathematica",
        "maple",
        "latex",
        "python",
        "julia",
        "git",
        "cartography",
        "literature",
    }
    assert {
        capability.capability_id
        for capability in capabilities
        if capability.definition.override is not None
    } == set(_ROUTED_TOOLS)

    for launcher_on_path, bin_dir in on_path.items():
        for target, target_dir in target_dirs.items():
            condition = (mode, enabled, launcher_on_path, target)
            monkeypatch.setenv("PATH", str(bin_dir))
            usability_cache.clear()
            _configure(
                backend,
                mode=mode,
                enabled=enabled,
                targets={
                    capability_id: target_dir / name
                    for capability_id, name in _ROUTED_TOOLS.items()
                },
            )
            for capability in backend.capabilities.list():
                assert capability.enabled() is enabled, (capability.capability_id, condition)
                screening = capability.host_screening_checks()
                full = capability.host_readiness_checks()
                where = (capability.capability_id, *condition)
                for row in screening:
                    assert row in full, (*where, row)
                for row in full:
                    if row not in screening:
                        assert row.status != "blocking", (*where, row)
                assert screen_availability(screening) == screen_availability(full), where

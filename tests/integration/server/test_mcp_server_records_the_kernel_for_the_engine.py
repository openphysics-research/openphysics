"""An engine takes the Wolfram kernel a real MCP server process identified.

No kernel runs: the project's Mathematica route is a stand-in launcher that
refuses the identity probe's program and answers every other invocation with
the stream a Wolfram 13.2.1 kernel wrote for an inline call. An engine in this
process and a real ``python -m openphysics.mcp.server`` over pipes share one
project. Both probes fail; the server's first evaluation writes the record
``cas_kernel_identity:mathematica``, and at its next snapshot the engine's row
is ready with the version, its composed skill names it, each process has
logged one probe failure, and no run of compose passes follows.

The server's environment is the process-exit tests' (proxies naming a closed
local port, no harness binary), and the engine's literature probes are
answered here, so nothing leaves the host.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from openphysics.capabilities import _compute_children
from openphysics.logging import read_log_records
from tests.integration.server.server_process import Session, _child_env

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="a stand-in launcher run through its shebang"
)

#: What a Wolfram 13.2.1 kernel wrote for an inline call: the stand-in
#: launcher answers every call with it.
_RECORDED_INLINE_STREAM = (
    Path(__file__).resolve().parents[2]
    / "unit"
    / "compute"
    / "capture_streams"
    / "i01_inline.stdout"
)

#: How long the server may take to end once its stdin is closed.
_EXIT_BOUND_S = 30.0
_REAL_PROBE_RUN = _compute_children.run


def _streaming_launcher(directory: Path, stream: Path) -> tuple[Path, Path]:
    """A launcher that refuses the identity probe's program and answers every
    other invocation with ``stream``, starting no kernel. It writes ``probe``
    or ``call`` to the log it returns, one line per invocation."""
    directory.mkdir(parents=True, exist_ok=True)
    log = directory / "invocations.log"
    launcher = directory / "wolframscript"
    launcher.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "probe = any('__OPENPHYSICS_KERNEL_IDENTITY__' in a for a in sys.argv[1:])\n"
        f"with open({str(log)!r}, 'a') as handle:\n"
        "    handle.write(('probe' if probe else 'call') + '\\n')\n"
        "if probe:\n"
        "    sys.stderr.write('the identity program is refused\\n')\n"
        "    sys.exit(1)\n"
        f"with open({str(stream)!r}, 'rb') as recorded:\n"
        "    sys.stdout.buffer.write(recorded.read())\n",
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    return launcher, log


def _invocations(log: Path) -> list[str]:
    return log.read_text(encoding="utf-8").split() if log.exists() else []


def _the_engine_s_probe_reaches_the_launcher(
    monkeypatch: pytest.MonkeyPatch, launcher: Path
) -> None:
    """The suite answers the identity probe's program in this process with a
    kernel of its own; here the engine's probe runs the stand-in launcher, as
    the server's does, and every other program is answered as before."""
    answered = _compute_children.run

    def run(command, **kwargs):
        runner = _REAL_PROBE_RUN if command and command[0] == str(launcher) else answered
        return runner(command, **kwargs)

    monkeypatch.setattr(_compute_children, "run", run)


def _initialized_project(
    project_root: Path, monkeypatch: pytest.MonkeyPatch, mathematica: dict
) -> None:
    """An initialized project whose Mathematica settings are ``mathematica``.
    The initialization's host screen runs no identity probe, and the store of
    routes it left is cleared."""
    from openphysics.capabilities import mathematica as mathematica_module
    from openphysics.service import BackendService

    with monkeypatch.context() as patched:
        patched.setattr(
            mathematica_module, "_probe_kernel_identity", lambda command, **kwargs: None
        )
        BackendService(project_root).initialize_project()
        config_path = project_root / ".openphysics" / "config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        capabilities = config.setdefault("capabilities", {})
        capabilities["mathematica"] = {**capabilities.get("mathematica", {}), **mathematica}
        config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    mathematica_module._reset_substitution_route_cache_for_tests()


def _server_environment() -> dict[str, str]:
    """The process-exit tests' environment, with the identity probe the
    server's own."""
    env = _child_env()
    env.pop("OPENPHYSICS_TEST_HERMETIC", None)
    env.pop("OPENPHYSICS_TEST_MATHEMATICA_IDENTITY", None)
    return env


def _literature_probes_stay_on_the_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine computes whole readiness reports in this process, and a
    report asks INSPIRE and arXiv whether they answer. Each such probe is
    answered here, with a healthy row."""
    from openphysics.capabilities.literature.capability import LiteratureCapability
    from openphysics.common import ReadyCheck

    def answered(self, service_id: str, label: str, url: str) -> ReadyCheck:
        return ReadyCheck(
            id=f"capability_literature_{service_id}_reachable",
            label=f"{label} reachability",
            status="ready",
            message=f"{label} is reachable (answered by the test).",
        )

    monkeypatch.setattr(LiteratureCapability, "_probe_service", answered)


def _wait_until(condition, what: str, bound: float = 60.0) -> None:
    deadline = time.monotonic() + bound
    while not condition():
        assert time.monotonic() < deadline, f"{what} did not happen within {bound:.0f} s"
        time.sleep(0.1)


def _log_rows(paths, event: str) -> list[dict]:
    return [row for row in read_log_records(paths) if row["event"] == event]


def _rendered_skill_texts(project_root: Path) -> list[str]:
    """Every Markdown file the compose rendered under the project, the logs'
    directory aside."""
    texts = []
    for path in project_root.rglob("*.md"):
        if "logs" in path.parts:
            continue
        texts.append(path.read_text(encoding="utf-8", errors="replace"))
    return texts


def test_an_engine_takes_the_kernel_a_server_process_identified_from_its_record(
    project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openphysics.capabilities.base import kernel_identity_state_key
    from openphysics.project import ProjectPaths
    from openphysics.service import BackendService

    _literature_probes_stay_on_the_host(monkeypatch)
    launcher, log = _streaming_launcher(tmp_path / "route", _RECORDED_INLINE_STREAM)
    _the_engine_s_probe_reaches_the_launcher(monkeypatch, launcher)
    _initialized_project(
        project_root,
        monkeypatch,
        {
            "enabled": True,
            "operating_mode": "script",
            "wolframscript_command": [str(launcher)],
            "ram_limit_mb": 0,
        },
    )
    paths = ProjectPaths(project_root)
    engine = BackendService(project_root, process="daemon")

    def kernel_row(envelope: dict) -> dict:
        return {check["id"]: check for check in envelope["checks"]}[
            "capability_mathematica_kernel"
        ]

    def manifests() -> int:
        return len(engine.store.list_provider_artifact_manifest_summaries())

    engine.compose_skills()
    assert kernel_row(engine.readiness())["status"] == "warning"
    assert _invocations(log) == ["probe"]

    with (tmp_path / "server-stderr.log").open("wb") as stderr:
        proc = subprocess.Popen(
            [sys.executable, "-m", "openphysics.mcp.server", "--project-root", str(project_root)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
            env=_server_environment(),
            cwd=project_root,
        )
        try:
            session = Session(proc)
            session.initialize()
            # The readiness computation the server's start begins logs its
            # probe's failure before the evaluation gives the route its
            # identity.
            _wait_until(
                lambda: any(
                    row["process"] == "mcp"
                    for row in _log_rows(paths, "capability_probe_failed")
                ),
                "the server's readiness computation",
            )
            is_error, text = session.call("cap.mathematica.evaluate", {"expression": "1+1"})
            assert not is_error, text
            record = engine.store.get_state_value(kernel_identity_state_key("mathematica"))
            assert record is not None and record["version"] == "13.2.1"
            assert record["source"] == "evaluation"
        finally:
            if proc.poll() is None:
                assert proc.stdin is not None
                proc.stdin.close()
                try:
                    proc.wait(timeout=_EXIT_BOUND_S)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
    assert proc.returncode is not None

    after = engine.readiness()
    row = kernel_row(after)
    assert (row["status"], row["message"]) == ("ready", "Using Wolfram kernel 13.2.1.")
    _wait_until(lambda: not engine._compose_seam_busy(), "the engine's compose pass")
    settled = manifests()
    for _ in range(3):
        envelope = engine.readiness()
        skills = {check["id"]: check for check in envelope["checks"]}["skills"]
        assert skills["status"] == "ready", skills
    assert not engine._compose_seam_busy()
    assert manifests() == settled
    assert any(
        "Mathematica 13.2.1 for symbolic algebra" in text
        for text in _rendered_skill_texts(project_root)
    )
    assert _invocations(log).count("probe") == 2
    assert _invocations(log).count("call") == 1
    failed = _log_rows(paths, "capability_probe_failed")
    assert sorted(row["process"] for row in failed) == ["daemon", "mcp"]
    # The engine logs its recovery at the readiness computation that took the
    # record. The server logs its own at its next readiness computation, which
    # nothing asks it for before it ends.
    recovered = sorted(
        (row["process"], row["context"]["source"])
        for row in _log_rows(paths, "capability_probe_recovered")
    )
    assert recovered.count(("daemon", "record")) == 1
    assert set(recovered) <= {("daemon", "record"), ("mcp", "evaluation")}

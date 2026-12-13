"""Smoke harness driver for OpenPhysics.

Scripted end-to-end runner — no LLM. Builds a target workspace in a tmp dir
(per `repo-layout.md`), drives the openphysics CLI / daemon / MCP surface
via subprocess + HTTP, and asserts SQLite state and filesystem layout.

Scenario coverage:
    - daemon lifecycle + project init layout invariants.
    - MCP tool dispatch round-trips.
    - brief/report DB wiring.
    - two-step wizard, headless-vs-extension parity.
    - phase orchestration / state machine transitions.
    - adversarial review pipeline.
    - Mathematica + LaTeX + cluster-graph.
    - cross-provider readiness.
    - QUICK-START.md regression.

Run from the repo root::

    python tests/smoke/runner.py [--scenario NAME] [-v]

Exits non-zero on first failing assertion. Scenarios self-clean their tmp
workspaces unless ``--keep-workspace`` is passed.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable


@dataclass
class SmokeWorkspace:
    """A scratch workspace constructed on demand."""

    root: Path
    keep: bool = False
    daemon_proc: subprocess.Popen[bytes] | None = field(default=None, repr=False)

    def db_path(self) -> Path:
        return self.root / ".openphysics" / "graph.db"

    def config_path(self) -> Path:
        return self.root / ".openphysics" / "config.json"

    def daemon_path(self) -> Path:
        return self.root / ".openphysics" / "daemon.json"

    def assert_layout(self) -> None:
        """Verify post-init layout matches `repo-layout.md` §Gitignored runtime."""
        for relative in (
            ".openphysics",
            ".openphysics/graph.db",
            ".openphysics/config.json",
            ".openphysics/generated",
            ".openphysics/logs",
        ):
            target = self.root / relative
            assert target.exists(), f"missing post-init path: {relative}"

    def query(self, sql: str, params: tuple = ()) -> list[tuple]:
        with sqlite3.connect(self.db_path()) as conn:
            return list(conn.execute(sql, params).fetchall())


@contextlib.contextmanager
def fresh_workspace(*, keep: bool = False) -> Iterator[SmokeWorkspace]:
    """Yield a scratch workspace; remove it on exit unless ``keep`` is set."""
    workspace_root = Path(tempfile.mkdtemp(prefix="openphysics-smoke-"))
    workspace = SmokeWorkspace(root=workspace_root, keep=keep)
    try:
        yield workspace
    finally:
        if workspace.daemon_proc is not None and workspace.daemon_proc.poll() is None:
            workspace.daemon_proc.terminate()
            try:
                workspace.daemon_proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                workspace.daemon_proc.kill()
        if not workspace.keep:
            shutil.rmtree(workspace_root, ignore_errors=True)


_REPO_ROOT = Path(__file__).resolve().parents[2]


def _openphysics_cli() -> Path:
    """Locate the openphysics CLI from the project venv."""
    candidates = [
        _REPO_ROOT / ".venv" / "bin" / "openphysics",
        _REPO_ROOT / ".venv" / "Scripts" / "openphysics.exe",
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise RuntimeError(
        "openphysics CLI not found in project venv; run `uv sync` (or equivalent) first."
    )


# Wall-clock ceiling for a single CLI invocation. Sized for a loaded machine —
# the commands themselves finish in seconds, so the cap only catches a hang.
CLI_TIMEOUT_SECONDS = 120.0


def run_cli(
    workspace: SmokeWorkspace, *args: str, timeout: float = CLI_TIMEOUT_SECONDS
) -> subprocess.CompletedProcess[str]:
    """Invoke ``openphysics`` against the workspace via the project venv."""
    cmd = [str(_openphysics_cli()), *args]
    return subprocess.run(
        cmd,
        cwd=workspace.root,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


# ----------------------------------------------------------- scenario registry

Scenario = Callable[["SmokeRunner", SmokeWorkspace], None]
_REGISTRY: dict[str, Scenario] = {}


def scenario(name: str) -> Callable[[Scenario], Scenario]:
    def _decorate(func: Scenario) -> Scenario:
        if name in _REGISTRY:
            raise RuntimeError(f"duplicate smoke scenario: {name}")
        _REGISTRY[name] = func
        return func
    return _decorate


# ------------------------------------------------------------------- scenarios


@scenario("layout-invariants")
def scenario_layout_invariants(runner: "SmokeRunner", workspace: SmokeWorkspace) -> None:
    """Run `openphysics init` and assert the post-init filesystem layout."""
    result = run_cli(workspace, "init", str(workspace.root))
    assert result.returncode == 0, (
        f"openphysics init failed (rc={result.returncode}): "
        f"stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    workspace.assert_layout()


@scenario("mcp-dispatch")
def scenario_mcp_dispatch(runner: "SmokeRunner", workspace: SmokeWorkspace) -> None:
    """Round-trip representative MCP tools through the registered dispatch path.

    The dispatcher at ``src/openphysics/mcp/server.py`` collects every
    ``@mcp_tool`` declaration into a registry and wraps each handler with
    the same ``BackendService`` injection FastMCP uses at runtime. This
    scenario exercises that wiring against a real initialized project so
    the smoke gate covers the claim that the MCP boundary is wired
    end-to-end — not just that the per-namespace unit tests pass.

    Tools covered: ``target.propose`` + ``target.get_target`` (target-write surface),
    ``comm.write_brief`` + ``comm.get_brief`` (communications + active-brief binding),
    ``comm.write_report`` (active-brief backend-fill path), and
    ``graph.get_frontier`` (universal graph-walking tool).
    """
    result = run_cli(workspace, "init", str(workspace.root))
    assert result.returncode == 0, (
        f"openphysics init failed (rc={result.returncode}): "
        f"stdout={result.stdout!r} stderr={result.stderr!r}"
    )

    from openphysics.mcp.server import _enabled_tools, _wrap_for_fastmcp, build_registry
    from openphysics.service import BackendService

    backend = BackendService(workspace.root, process="mcp")
    enabled = _enabled_tools(build_registry(), backend)
    handlers = {
        metadata.tool_id: _wrap_for_fastmcp(metadata, handler, backend)
        for metadata, handler in enabled
    }

    def dispatch(tool_id: str, **kwargs) -> str:
        if tool_id not in handlers:
            raise AssertionError(f"tool not enabled in registry: {tool_id}")
        # Every wrapped handler is now ``async def``; drive it to completion.
        return asyncio.run(handlers[tool_id](**kwargs))

    # The formatting pass routes
    # every wrapped MCP handler through an ``openphysics.formatting.format_*``,
    # so these dispatches return agent-facing prose, not JSON envelopes. Ids
    # needed to chain calls are extracted from the emitting formatter's template
    # (regex anchored to it, so a template change surfaces here); every durable
    # fact is asserted against SQLite ground truth via ``workspace.query``, not
    # against the prose.

    # target.propose -> ``formatting.target.format_target_propose``:
    #   "Proposed target `{label}`." — labels, never internal ids, in agent
    #   output; the id for chaining comes from SQLite.
    propose_text = dispatch("target.propose", label="Smoke target")
    proposed = re.match(
        r"Proposed target `Smoke target`\.", propose_text
    )
    assert proposed is not None, f"target.propose off-template: {propose_text!r}"
    id_rows = workspace.query(
        "SELECT id FROM targets WHERE label = ?", ("Smoke target",)
    )
    assert len(id_rows) == 1, f"proposed target row not persisted: {id_rows!r}"
    target_id = id_rows[0][0]

    # target.get_target -> ``formatting.target.format_target_get_target``:
    #   first line "Target ({type}): `{label}`"; addressed by label.
    get_target_text = dispatch("target.get_target", label="Smoke target")
    assert re.match(
        r"Target \(\w+\): `Smoke target`$", get_target_text.splitlines()[0]
    ), f"target.get_target off-template: {get_target_text!r}"

    # comm.write_brief -> ``formatting.comm.format_comm_write_brief`` (_row_id):
    #   "Brief written: {id} {role_set} r{round} target=`{target_label}`."
    #   A trailing "\nWARNING: ..." line is appended because the draft target is
    #   not dispatchable (expected); the first line carries the durable record.
    write_brief_text = dispatch(
        "comm.write_brief",
        role_set="calculator",
        payload={
            "success_criteria": ["dispatch round-trip"],
            "failure_modes": ["DO NOT skip the round-trip"],
        },
        target_label="Smoke target",
        round=0,
    )
    brief_match = re.match(
        r"Brief written: (?P<id>\S+) calculator r0 target=`[^`]+`\.$",
        write_brief_text.splitlines()[0],
    )
    assert brief_match is not None, f"comm.write_brief off-template: {write_brief_text!r}"
    brief_id = brief_match["id"]
    assert workspace.query(
        "SELECT kind, target_id, round, role_set FROM communications WHERE id = ?",
        (brief_id,),
    ) == [("brief", target_id, 0, "calculator")], f"brief row not persisted: {brief_id}"

    # comm.get_brief -> ``formatting.comm.format_comm_get_brief``: first line
    #   "Brief:" (no row id — the subagent reader never addresses the brief).
    #   The read binds the process-local active brief (ACTIVE-BRIEF-HOOK-1)
    #   that comm.write_report fills from.
    get_brief_text = dispatch("comm.get_brief", brief_id=brief_id)
    assert get_brief_text.startswith("Brief:"), (
        f"comm.get_brief off-template: {get_brief_text!r}"
    )
    active = backend.get_active_brief()
    assert active is not None and active["id"] == brief_id, (
        f"active brief not bound to {brief_id}: {active!r}"
    )

    # comm.get_brief resolved the merged report checklist (brief criteria ∪ the
    # calculator role's predicate-satisfied baseline) and persisted it onto the
    # brief payload as ``resolved_success_criteria`` / ``resolved_failure_modes``
    # (communication-files.md §Reports). comm.write_report enforces coverage of
    # that merged set, so the report below must echo every item. Reading the
    # persisted set back (rather than hard-coding the calculator baseline) keeps
    # this scenario tracking the role file: it never rots when calculator.md's
    # baseline changes.
    (brief_payload_json,) = workspace.query(
        "SELECT payload_json FROM communications WHERE id = ?", (brief_id,)
    )[0]
    brief_payload = json.loads(brief_payload_json)
    resolved_success = brief_payload["resolved_success_criteria"]
    resolved_failure = brief_payload["resolved_failure_modes"]
    assert resolved_success and resolved_failure, (
        "get_brief did not persist a non-empty merged checklist onto the brief; "
        "the merged-checklist resolution (comm.get_brief) regressed: "
        f"{brief_payload!r}"
    )

    # A Calculator dispatch lands its evidence under the backend-filled
    # ``record_directory``, which comm.write_report records in the report's
    # artifacts as the directory plus its file count — the scan is
    # hook-independent, so writing here needs no session_artifact_records seed
    # and leaves the record dir non-empty (an empty one earns the
    # capture-discipline WARNING line).
    record_relative = brief_payload["record_directory"]
    artifact_path = workspace.root / record_relative / "smoke-derivation.md"
    artifact_path.parent.mkdir(parents=True, exist_ok=True)
    artifact_path.write_text("smoke", encoding="utf-8")

    # comm.write_report -> ``formatting.comm.format_comm_write_report`` (_row_id):
    #   "Report written: {id} {role_set} r{round} target=`{target_label}`. N artifacts recorded."
    #   role_set/target_id/round/brief_id are backend-filled from the active brief.
    write_report_text = dispatch(
        "comm.write_report",
        payload={
            "summary": "smoke pass",
            "success_criteria": [
                {"text": text, "checked": True} for text in resolved_success
            ],
            "failure_modes": [
                {"text": text, "checked": True} for text in resolved_failure
            ],
        },
    )
    assert re.match(
        r"Report written: report-\w+ calculator r0 target=`[^`]+`\. "
        r"1 artifact recorded\.$",
        write_report_text,
    ), f"comm.write_report off-template: {write_report_text!r}"

    report_rows = workspace.query(
        "SELECT role_set, brief_id, payload_json "
        "FROM communications WHERE kind = 'report'"
    )
    assert len(report_rows) == 1, f"expected exactly one report row: {report_rows!r}"
    report_role_set, report_brief_id, report_payload_json = report_rows[0]
    assert report_role_set == "calculator", f"report role_set: {report_role_set!r}"
    # The report answers our brief, which is bound to target_id above; the report
    # row itself carries only this correlation FK (target_id/round are
    # compute-over-store per the communications schema in store/migration.py).
    assert report_brief_id == brief_id, f"report brief_id: {report_brief_id!r}"
    report_payload = json.loads(report_payload_json)
    assert report_payload["_attribution_layer"] == "legacy", report_payload
    assert report_payload["artifacts"] == [
        {"kind": "record_dir", "ref": record_relative, "file_count": 1}
    ], report_payload

    # graph.get_frontier -> ``formatting.graph.format_frontier``:
    #   "No {kind} frontier nodes." over an empty graph. Ground truth: a
    #   freshly initialized project carries no graph nodes, so leaves is empty.
    frontier_text = dispatch("graph.get_frontier", kind="leaves")
    assert workspace.query("SELECT count(*) FROM nodes") == [(0,)], (
        "expected an empty graph on a freshly initialized project"
    )
    assert frontier_text == "No leaves frontier nodes.", (
        f"graph.get_frontier off-template: {frontier_text!r}"
    )


@scenario("extension-contract")
def scenario_extension_contract(runner: "SmokeRunner", workspace: SmokeWorkspace) -> None:
    """Verify the daemon surfaces the extension boots against.

    The ported VSCode extension consumes the locked daemon
    contract. This scenario asserts the boot
    surfaces — ``GET /health`` (connect probe) and ``GET /events`` (SSE
    subscription) — exist and respond on a freshly initialized project.
    End-to-end UI verification
    is a manual gate; the operator runs the checklist at
    ``tests/smoke/manual-extension-smoke.md``.
    """
    from fastapi.testclient import TestClient

    from openphysics.daemon import create_app

    result = run_cli(workspace, "init", str(workspace.root))
    assert result.returncode == 0, (
        f"openphysics init failed (rc={result.returncode}): "
        f"stdout={result.stdout!r} stderr={result.stderr!r}"
    )

    app = create_app(project_root=workspace.root)
    routes = {
        (method, route.path)
        for route in app.routes
        for method in (getattr(route, "methods", set()) or set())
    }
    for required in (
        ("GET", "/health"),
        ("GET", "/events"),
        ("GET", "/project/initialize/progress"),
    ):
        assert required in routes, f"daemon missing extension-required route: {required}"

    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body.get("initialized") is True

    # The wizard polls this while its Step-1 submit is open. This daemon ran no
    # initialization of its own, so it answers the cold shape.
    progress = client.get("/project/initialize/progress")
    assert progress.status_code == 200, progress.text
    assert progress.json() == {"active": False}


@scenario("quickstart-gui")
def scenario_quickstart_gui(runner: "SmokeRunner", workspace: SmokeWorkspace) -> None:
    """QUICK-START.md GUI track, backend side.

    Drives the exact daemon calls the extension's project wizard makes, in
    wizard order, so the doc's GUI steps cannot drift from a working backend
    flow. The machine-level bootstrap (backend download/provision) is covered
    by the extension's own test suite plus the os-compat manual checklists —
    it has no daemon surface to exercise here.
    """
    from fastapi.testclient import TestClient

    from openphysics.daemon import create_app

    client = TestClient(create_app(project_root=workspace.root))

    # QUICK-START GUI step: open a folder — daemon reports uninitialized.
    health = client.get("/health")
    assert health.status_code == 200, health.text
    assert health.json().get("initialized") is False
    assert health.json().get("version"), "health must carry the backend version"

    # QUICK-START GUI step: wizard Step 1 (provider + staffing shape).
    init = client.post(
        "/project/initialize",
        json={"provider": "claude_code", "assistant_orchestrator": "joint"},
    )
    assert init.status_code == 200, init.text
    assert init.json().get("initialized") is True

    # QUICK-START GUI step: readiness (harness + capabilities) surfaces.
    readiness = client.get("/readiness")
    assert readiness.status_code == 200, readiness.text

    # QUICK-START GUI step: wizard Step 2 (research question) commit. This is
    # the real submit the extension makes (backendClient.commitWizardStep2 ->
    # POST /project/wizard-step2/commit), NOT the validate-only /project/wizard
    # endpoint — so the research question is actually persisted, not just checked.
    draft = client.get("/project/wizard-state")
    assert draft.status_code == 200, draft.text
    assert draft.json().get("wizard_active") is True, "bootstrap already finished before commit"
    step2 = client.post(
        "/project/wizard-step2/commit",
        json={"research_question": "Compute the one-loop beta function of phi^4 theory."},
    )
    assert step2.status_code == 200, step2.text
    assert step2.json().get("ok") is True, step2.text
    # Finish Setup ended bootstrap: `wizard_active` is now false (a validate-only
    # call would not have flipped it).
    committed = client.get("/project/wizard-state")
    assert committed.status_code == 200, committed.text
    assert committed.json().get("wizard_active") is False, committed.text

    # The project is ready for the harness: layout, root guidance with the
    # USER RULES region, MCP routing, and rendered role files all exist.
    workspace.assert_layout()
    claude_md = workspace.root / "CLAUDE.md"
    assert claude_md.is_file(), "wizard flow must leave a root CLAUDE.md"
    assert "<!-- USER RULES -->" in claude_md.read_text(encoding="utf-8")
    assert (workspace.root / ".mcp.json").is_file(), "MCP routing missing"
    generated = workspace.root / ".openphysics" / "generated" / "claude_code"
    assert any(generated.rglob("*.md")), "no rendered claude_code artifacts"


def _clonable_checkout(workspace: SmokeWorkspace) -> Path:
    """A repository whose root is this tree, for `{{REPO_URL}}` to clone.

    A reader clones the published repository, whose root is this tree. Here
    that tree may be a subdirectory of a larger checkout, which `git clone`
    rejects, so this stands one up from the committed content — the same
    content a publish exports, so the scenario clones what a reader would.
    """
    stand_in = workspace.root / "origin"
    stand_in.mkdir()
    # `git archive` resolves its tree-ish against the repository root, so the
    # command runs there with this tree's path spelled out.
    toplevel = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    prefix = subprocess.run(
        ["git", "rev-parse", "--show-prefix"],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip().rstrip("/")
    archive = subprocess.run(
        ["git", "archive", f"HEAD:{prefix}" if prefix else "HEAD"],
        cwd=toplevel,
        capture_output=True,
        check=True,
    ).stdout
    subprocess.run(["tar", "-x", "-C", str(stand_in)], input=archive, check=True)
    for command in (
        ["git", "init", "--quiet", "--initial-branch", "main"],
        ["git", "add", "-A"],
        ["git", "-c", "user.name=smoke", "-c", "user.email=smoke@openphysics.invalid",
         "commit", "--quiet", "-m", "smoke checkout"],
    ):
        subprocess.run(command, cwd=stand_in, check=True, capture_output=True)
    return stand_in


@scenario("quickstart-headless")
def scenario_quickstart_headless(runner: "SmokeRunner", workspace: SmokeWorkspace) -> None:
    """QUICK-START.md headless track, verbatim.

    Extracts the fenced command block between the ``smoke:headless`` markers
    and executes it as one ``bash -euo pipefail`` script, with exactly the two
    substitutions the doc declares ({{REPO_URL}} → this checkout,
    {{PROJECT_DIR}} → a scratch project dir). A doc edit that breaks a command
    breaks this scenario.
    """
    doc = (_REPO_ROOT / "QUICK-START.md").read_text(encoding="utf-8")
    begin = "<!-- smoke:headless:begin -->"
    end = "<!-- smoke:headless:end -->"
    assert begin in doc and end in doc, "QUICK-START.md lost its smoke:headless markers"
    block = doc.split(begin, 1)[1].split(end, 1)[0]
    lines = [line for line in block.splitlines() if not line.strip().startswith("```")]
    script = "\n".join(lines).strip()
    assert script, "empty headless command block in QUICK-START.md"

    project_dir = workspace.root / "first-project"
    clone_parent = workspace.root / "checkout"
    clone_parent.mkdir()
    script = script.replace("{{REPO_URL}}", str(_clonable_checkout(workspace))).replace(
        "{{PROJECT_DIR}}", str(project_dir)
    )
    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        cwd=clone_parent,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert result.returncode == 0, (
        f"headless quickstart block failed (rc={result.returncode}):\n"
        f"stdout: {result.stdout[-1500:]}\nstderr: {result.stderr[-1500:]}"
    )

    # The block leaves a working project with the warm-up target persisted.
    db_path = project_dir / ".openphysics" / "graph.db"
    assert db_path.is_file(), "headless quickstart produced no project database"
    with sqlite3.connect(db_path) as conn:
        (count,) = conn.execute("SELECT count(*) FROM targets").fetchone()
    assert count == 1, f"expected the proposed warm-up target, found {count}"


# ---------------------------------------------------------------------- runner


@dataclass
class SmokeRunner:
    verbose: bool = False
    keep_workspace: bool = False
    failures: list[str] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)

    def notice(self, message: str) -> None:
        self.notices.append(message)
        if self.verbose:
            print(f"  · {message}", file=sys.stderr)

    def fail(self, scenario_name: str, exc: BaseException) -> None:
        self.failures.append(f"{scenario_name}: {exc!r}")
        if self.verbose:
            print(f"  ✗ {scenario_name}: {exc!r}", file=sys.stderr)

    def run(self, scenario_names: list[str] | None = None) -> int:
        targets = list(_REGISTRY.items())
        if scenario_names:
            unknown = [n for n in scenario_names if n not in _REGISTRY]
            if unknown:
                print(f"unknown scenarios: {unknown}", file=sys.stderr)
                return 2
            targets = [(n, _REGISTRY[n]) for n in scenario_names]
        for name, fn in targets:
            if self.verbose:
                print(f"==> {name}", file=sys.stderr)
            start = time.perf_counter()
            try:
                with fresh_workspace(keep=self.keep_workspace) as workspace:
                    fn(self, workspace)
            except AssertionError as exc:
                self.fail(name, exc)
            except Exception as exc:  # noqa: BLE001 — harness-level catch
                self.fail(name, exc)
            else:
                if self.verbose:
                    elapsed = time.perf_counter() - start
                    print(f"  ✓ {name} ({elapsed:.2f}s)", file=sys.stderr)
        if self.failures:
            print("FAILED:", file=sys.stderr)
            for failure in self.failures:
                print(f"  - {failure}", file=sys.stderr)
            return 1
        if not targets:
            print("no scenarios ran", file=sys.stderr)
            return 2
        noun = "scenario" if len(targets) == 1 else "scenarios"
        print(
            f"ok ({len(targets)} {noun}: {', '.join(name for name, _ in targets)})",
            file=sys.stderr,
        )
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OpenPhysics smoke harness.")
    parser.add_argument("--scenario", action="append", dest="scenarios", default=None)
    parser.add_argument("--keep-workspace", action="store_true")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    runner = SmokeRunner(verbose=args.verbose, keep_workspace=args.keep_workspace)
    return runner.run(args.scenarios)


if __name__ == "__main__":
    raise SystemExit(main())

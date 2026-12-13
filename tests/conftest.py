from __future__ import annotations

import ctypes
import os
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

from openphysics.project import ProjectPaths


@dataclass
class AdvisoryProbeStubs:
    """Controls exposed by the default hermetic readiness-probe fixture."""

    http_head: MagicMock
    mathematica_identity_calls: list[tuple[str, ...]]


def _is_live_item(item: pytest.Item) -> bool:
    return "/tests/live/" in str(item.fspath).replace("\\", "/")


#: Test modules that drive real ``git`` — they build repositories and read back
#: what a commit captured, so a stub would retire the guarantee rather than test
#: it (chiefly: OpenPhysics commits into a directory that may be the user's own
#: repo with uncommitted work in it). git is a build-environment requirement
#: (`tools/build.sh` checks for it), so the release gate always runs
#: these; elsewhere they skip with a reason instead of a bare FileNotFoundError.
#: Whole modules: every test in them drives a repository.
_NEEDS_GIT_MODULES = (
    "tests/unit/capabilities/test_git.py",
    "tests/unit/capabilities/test_git_gitignore_failures.py",
    "tests/unit/mcp/test_git_round_commit.py",
    "tests/integration/daemon/test_git_auto_commit.py",
    "tests/contract/mcp-json-not-tracked/test_mcp_json_not_tracked.py",
)

#: Single tests inside modules whose other tests need no git — marked per test so
#: a git-less checkout keeps the rest of the module's coverage.
_NEEDS_GIT_TESTS: tuple[tuple[str, str], ...] = (
    (
        "tests/unit/service/test_config_group_surfaces.py",
        "test_a_valid_group_is_one_write_with_a_row_a_setting_and_one_commit",
    ),
)


def _needs_git_item(item: pytest.Item) -> bool:
    path = str(item.fspath).replace("\\", "/")
    if any(path.endswith(module) for module in _NEEDS_GIT_MODULES):
        return True
    return any(
        path.endswith(module) and item.name.startswith(test_name)
        for module, test_name in _NEEDS_GIT_TESTS
    )


def _git_installed() -> bool:
    return shutil.which("git") is not None


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--live",
        action="store_true",
        default=False,
        help=(
            "Run tests/live/* (real external services: wolframscript, "
            "arXiv, INSPIRE). Default-skipped because each test spawns "
            "real subprocesses / hits the network and adds seconds to "
            "the suite wall clock."
        ),
    )


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    skip = pytest.mark.skip(
        reason="tests/live/* require --live (spawn real subprocesses or hit network)"
    )
    skip_git = pytest.mark.skip(
        reason="git is not installed; these tests drive a real repository "
        "(git is required in the build environment, where they always run)"
    )
    git_present = _git_installed()
    for item in items:
        if _needs_git_item(item):
            item.add_marker(pytest.mark.needs_git)
            if not git_present:
                item.add_marker(skip_git)
        if not _is_live_item(item):
            continue
        item.add_marker(pytest.mark.live)
        if not config.getoption("--live"):
            item.add_marker(skip)


@pytest.hookimpl(tryfirst=True, optionalhook=True)
def pytest_xdist_auto_num_workers(config: pytest.Config) -> int | None:
    """Keep opt-in live tests serial unless the caller gives an explicit ``-n``."""
    if config.getoption("--live"):
        return 0
    return None


#: The number of finished tests between two calls of ``_release_freed_memory``.
_RELEASE_EVERY = 200
_finished_tests = 0


def _malloc_trim():
    """glibc's ``malloc_trim``, or ``None`` where the C library has none."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        return ctypes.CDLL(None).malloc_trim
    except (OSError, AttributeError):
        return None


_MALLOC_TRIM = _malloc_trim()


def _release_freed_memory() -> None:
    """Hand the memory this process has freed back to the system.

    glibc keeps freed memory in its arenas, so a process that runs thousands
    of tests grows with what they allocated and freed, beyond what it holds.
    """
    if _MALLOC_TRIM is not None:
        _MALLOC_TRIM(0)


def pytest_runtest_logfinish() -> None:
    """Release freed memory every ``_RELEASE_EVERY`` tests, in every process of a run."""
    global _finished_tests
    _finished_tests += 1
    if _finished_tests % _RELEASE_EVERY == 0:
        _release_freed_memory()


@pytest.fixture(autouse=True)
def _hermetic_advisory_probes(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> AdvisoryProbeStubs | None:
    """Keep ordinary tests off real literature readiness dependencies.

    A live-path item explicitly enabled with ``--live`` retains the production
    probes. Every other item sees deterministic healthy INSPIRE/arXiv results
    plus a healthy bounded Mathematica identity response.
    The dedicated probe tests can patch these same dependencies inside the test
    body; their narrower patches take precedence. Without the identity stub,
    every cold readiness service created by an ordinary test can start a real
    Wolfram kernel, which makes the hermetic suite host-dependent and dominates
    its wall time.
    """
    if request.config.getoption("--live") and _is_live_item(request.node):
        return None

    http_head = MagicMock(
        name="hermetic_literature_http_head",
        return_value=SimpleNamespace(status_code=200),
    )
    monkeypatch.setattr(httpx, "head", http_head)

    from openphysics.capabilities import _compute_children

    real_run = _compute_children.run
    mathematica_identity_calls: list[tuple[str, ...]] = []

    def hermetic_compute_probe(cmd, **kwargs):
        if not any("__OPENPHYSICS_KERNEL_IDENTITY__" in part for part in cmd):
            return real_run(cmd, **kwargs)
        mathematica_identity_calls.append(tuple(cmd))
        payload = f"__OPENPHYSICS_KERNEL_IDENTITY__{HERMETIC_IDENTITY_PAYLOAD}\n"
        return subprocess.CompletedProcess(cmd, 0, stdout=payload, stderr="")

    monkeypatch.setattr(_compute_children, "run", hermetic_compute_probe)
    return AdvisoryProbeStubs(
        http_head=http_head,
        mathematica_identity_calls=mathematica_identity_calls,
    )


@pytest.fixture
def advisory_probe_stubs(
    _hermetic_advisory_probes: AdvisoryProbeStubs | None,
) -> AdvisoryProbeStubs:
    """Expose the default probe mocks to tests that need assertions/overrides."""
    if _hermetic_advisory_probes is None:
        pytest.fail("advisory_probe_stubs is unavailable to an enabled live test")
    return _hermetic_advisory_probes


#: The healthy Wolfram kernel-identity payload the hermetic harness injects —
#: the same one ``_hermetic_advisory_probes`` returns from its in-process
#: compute probe stub, so both mechanisms describe one machine.
HERMETIC_IDENTITY_PAYLOAD = (
    '{"version":"14.0.0 for Linux x86 (64-bit)",'
    '"version_number":14.0,"release_number":0,'
    '"system_id":"Linux-x86-64",'
    '"kernel_command_path":"/mock/WolframKernel"}'
)


@pytest.fixture
def hermetic_identity_env(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Make the Mathematica identity probe hermetic across a subprocess boundary.

    ``_hermetic_advisory_probes`` replaces the probe runner in *this* process,
    which a test driving the real ``openphysics`` binary never enters. These two
    environment variables reach the child (and its own transient daemon) the way
    ``CODEX_HOME`` and ``XDG_CONFIG_HOME`` already do, so a marginal real kernel
    probe cannot make two runs of the same command compose different bytes.

    Opt-in by request; the install suite takes it for every test through its own
    directory-scoped autouse fixture. A test overrides
    ``OPENPHYSICS_TEST_MATHEMATICA_IDENTITY`` in its own body (to ``fail``, or to
    a distinctive version) — the same ``monkeypatch`` instance, applied after
    this one.
    """
    if request.config.getoption("--live") and _is_live_item(request.node):
        return
    monkeypatch.setenv("OPENPHYSICS_TEST_HERMETIC", "1")
    monkeypatch.setenv(
        "OPENPHYSICS_TEST_MATHEMATICA_IDENTITY", HERMETIC_IDENTITY_PAYLOAD
    )


#: A stand-in for a uv-built project interpreter: it answers ``--version`` the
#: way the usability probe expects and refuses everything else, so the package
#: probes read the confident absent a fresh environment really carries.
_STUB_VENV_INTERPRETER = """#!/bin/sh
case "$1" in
  --version) echo "Python 3.12.0"; exit 0 ;;
esac
exit 1
"""


@pytest.fixture(autouse=True)
def _no_project_venv_creation(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep ordinary tests from building a real project Python environment.

    Project initialization, the daemon's startup derivations, a Python-capability
    enable and the Install action all create ``<project>/.venv`` through
    ``uv venv`` — a subprocess that may download a CPython build, and that
    writes into the developer's backend home. That is the behavior under test in
    a handful of places and a slow host dependency everywhere else, exactly like
    the readiness probes above. A test that exercises creation marks itself
    ``@pytest.mark.creates_project_venv`` and drives the real thing (against a
    recorded fake uv); every other test gets this stand-in.

    The stand-in still *creates* an interpreter, because the state every other
    test should see is the one production leaves behind: a project whose Python
    capability is on has an environment. Skipping outright would leave every
    test project carrying a standing ``capability_python_venv`` warning that no
    real project has.
    """
    if request.node.get_closest_marker("creates_project_venv"):
        return
    from openphysics.capabilities.python import PythonConfig
    from openphysics.oscompat import project_venv_dir, resolve_project_venv_interpreter
    from openphysics.service import BackendService

    def _stub(self, *, trigger: str) -> dict[str, object]:
        if self.paths.authoring_mode or not self.initialized():
            return {"status": "skipped", "reason": "test_harness"}
        # Through the resolution production uses, not a copy of it: the stored
        # config carries `capabilities.python.enabled` only when something
        # wrote it, and the install default is on — a hand-rolled
        # `.get("enabled", False)` reads every ordinary project as disabled.
        config = PythonConfig.from_capabilities(
            self.get_settings().get("capabilities") or {}
        )
        if not config.enabled:
            return {"status": "skipped", "reason": "disabled"}
        if resolve_project_venv_interpreter(self.paths.root) is not None:
            return {"status": "skipped", "reason": "exists"}
        interpreter = project_venv_dir(self.paths.root) / (
            "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
        )
        interpreter.parent.mkdir(parents=True, exist_ok=True)
        interpreter.write_text(_STUB_VENV_INTERPRETER, encoding="utf-8")
        interpreter.chmod(0o755)
        # As the real creation does: the interpreter the capability reports,
        # the environment its probes run under, and its readiness rows all just
        # changed, and the host snapshot is cached.
        self.invalidate_host_topology()
        return {"status": "created", "request": "test-harness"}

    monkeypatch.setattr(BackendService, "ensure_project_venv", _stub)


#: The banner the stand-in ``julia`` prints for ``--version``.
JULIA_STAND_IN_BANNER = "julia version 1.11.0"

#: A stand-in for the host's ``julia``: it answers ``--version`` with
#: :data:`JULIA_STAND_IN_BANNER` and refuses everything else.
_JULIA_STAND_IN = f"""#!/bin/sh
case "$1" in
  --version) echo "{JULIA_STAND_IN_BANNER}"; exit 0 ;;
esac
exit 1
"""

#: The bound on the stand-in's own run when the session puts it in place.
_JULIA_STAND_IN_RUN_BOUND_S = 60.0

#: Why the session's stand-in ``julia`` is not in place, where it is not.
_JULIA_STAND_IN_ABSENCE = pytest.StashKey[str]()


def _julia_stand_in_unanswered(stand_in: Path) -> str | None:
    """Why ``julia`` on ``PATH`` is not ``stand_in`` printing its banner when
    run once, or ``None`` where it is."""
    if shutil.which("julia") != str(stand_in):
        return "julia on PATH did not resolve to the stand-in"
    try:
        completed = subprocess.run(
            [str(stand_in), "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_JULIA_STAND_IN_RUN_BOUND_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "the stand-in did not answer"
    if completed.returncode != 0 or completed.stdout.strip() != JULIA_STAND_IN_BANNER:
        return "the stand-in did not answer"
    return None


@pytest.fixture(scope="session", autouse=True)
def julia_stand_in(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Path | None]:
    """Put a stand-in ``julia`` first on ``PATH`` for the whole session.

    The stand-in gives the suite a resolved interpreter and a predictable version
    on any host. The test process and the daemon, server or command it starts
    all inherit the same ``PATH``. Session scope puts the stand-in in place
    before module and function fixtures run.

    It yields the stand-in's path where it is in place: on a POSIX host, outside
    ``--live``, with ``PATH`` set, where ``julia`` then resolves to the stand-in
    and the stand-in, run once, prints its banner. Everywhere else ``PATH`` is
    left as it was, it yields ``None``, and ``julia_stand_in_absence`` says
    why. A test that sets its own ``PATH``, interpreter or probe keeps doing so.
    """
    stash = request.config.stash
    if os.name != "posix":
        absence = "this host is not POSIX"
    elif request.config.getoption("--live"):
        absence = "the session runs with --live"
    elif "PATH" not in os.environ:
        absence = "no PATH in the environment"
    else:
        absence = None
    if absence is not None:
        stash[_JULIA_STAND_IN_ABSENCE] = absence
        yield None
        return
    try:
        directory = tmp_path_factory.mktemp("julia-stand-in")
        stand_in = directory / "julia"
        stand_in.write_text(_JULIA_STAND_IN, encoding="utf-8")
        stand_in.chmod(0o755)
    except OSError:
        stash[_JULIA_STAND_IN_ABSENCE] = "the stand-in's directory or file could not be made"
        yield None
        return
    if os.pathsep in str(directory):
        stash[_JULIA_STAND_IN_ABSENCE] = "the base temp's path holds the PATH separator"
        yield None
        return
    with pytest.MonkeyPatch.context() as patch:
        parts = (str(directory), os.environ["PATH"])
        patch.setenv("PATH", os.pathsep.join(part for part in parts if part))
        absence = _julia_stand_in_unanswered(stand_in)
        if absence is None:
            yield stand_in
            return
    stash[_JULIA_STAND_IN_ABSENCE] = absence
    yield None


@pytest.fixture(scope="session")
def julia_stand_in_absence(
    request: pytest.FixtureRequest, julia_stand_in: Path | None
) -> str | None:
    """Why the stand-in ``julia`` is not in place this session, or ``None``
    where it is."""
    return request.config.stash.get(_JULIA_STAND_IN_ABSENCE, None)


@pytest.fixture(scope="session")
def julia_stand_in_banner() -> str:
    """The line the stand-in ``julia`` prints for ``--version``."""
    return JULIA_STAND_IN_BANNER


@pytest.fixture(autouse=True)
def _isolate_codex_home(monkeypatch, tmp_path_factory):
    """Init now runs ``provider.setup_actions()`` on the first-init
    transition; the Codex adapter writes to ``$CODEX_HOME/config.toml``.
    Redirect ``CODEX_HOME`` to a per-test scratch dir so init-running
    tests cannot pollute the developer's real ``~/.codex``.
    """
    scratch = tmp_path_factory.mktemp("codex-home")
    monkeypatch.setenv("CODEX_HOME", str(scratch))


@pytest.fixture(autouse=True)
def _isolate_global_config(monkeypatch, tmp_path_factory):
    """The user-global config layer (dep #86) resolves to a real per-user path
    (``XDG_CONFIG_HOME`` / ``%APPDATA%`` / Application Support). Redirect it to a
    per-test scratch file so the suite never reads or writes the developer's
    actual global config; an absent file ⇒ the cascade collapses to
    install-default -> project, the pre-#86 behavior every other test assumes.
    """
    from openphysics import global_config

    scratch_dir = tmp_path_factory.mktemp("op-global-config")
    scratch = scratch_dir / "openphysics" / "config.json"
    monkeypatch.setattr(global_config, "global_config_path", lambda profile=None: scratch)
    # Subprocess inits (e.g. the CLI-shim parity test) do not inherit the in-process
    # monkeypatch above. XDG_CONFIG_HOME redirects their global-config resolution to
    # the same empty scratch (config_root honors it on Linux), so a subprocess cannot
    # read the developer's real ~/.config/openphysics/config.json.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(scratch_dir))


@pytest.fixture(autouse=True)
def _isolate_system_use(monkeypatch, tmp_path_factory):
    """The install-level last-use stamp (``system_use``) lives beside the
    user-global config. Redirect it to a per-test scratch file written as an
    established user — a sitting open now, the previous one a day ago — so
    the refresher and staffing pokes stay off unless a test ages or removes
    the stamp itself, and the developer's real stamp is never read or touched.
    """
    import json
    from datetime import datetime, timedelta, timezone

    from openphysics import system_use

    scratch = tmp_path_factory.mktemp("op-system-use") / "openphysics" / "last_use.json"
    scratch.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    scratch.write_text(
        json.dumps(
            {
                "sitting_last_touch_at": now.isoformat(),
                "previous_sitting_ended_at": (now - timedelta(days=1)).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(system_use, "last_use_path", lambda profile=None: scratch)


@pytest.fixture(autouse=True)
def _isolate_mathematica_substitution_route_cache():
    """Keep the process's store of resolved Wolfram routes test-local.

    The reset intentionally refuses to disturb active owners/waiters, so a test
    that leaks route-resolution work fails instead of making another test race
    against a silently cleared in-flight entry.
    """
    module_name = "openphysics.capabilities.mathematica"
    mathematica = sys.modules.get(module_name)
    if mathematica is not None:
        mathematica._reset_substitution_route_cache_for_tests()
    yield
    mathematica = sys.modules.get(module_name)
    if mathematica is not None:
        mathematica._reset_substitution_route_cache_for_tests()


#: An ``OPENPHYSICS_OPENCODE_PATH`` that names no file. ``find_executable``
#: fails closed on an override (``oscompat/executables.py``), so no test finds
#: the machine's own ``opencode`` on ``PATH``.
_NO_OPENCODE_EXECUTABLE = "/nonexistent/openphysics-tests/opencode"

#: The version each ``opencode_major`` seed stands for.
_OPENCODE_SEED_VERSIONS: dict[int, tuple[int, int, int]] = {
    1: (1, 18, 26),
    2: (2, 1, 2),
}


@pytest.fixture(autouse=True)
def _pin_opencode_version(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
):
    """Keep the OpenCode version memo off the machine's binary and test-local.

    The memo (``providers/opencode/probe.py``) is module-level, so a probed
    version survives an adapter rebuild; without a reset it would leak between
    tests, and without a seed the first test to render OpenCode would ask
    whichever ``opencode`` the machine has. Every test therefore starts with no
    binary to find, ``OPENCODE_DB=:memory:`` (so the evidence ladder reads no
    developer database), an empty memo, and a wildcard 1.x verdict that answers
    every executable without an entry of its own — which is what runs the
    OpenCode 1 test modules against the OpenCode 1 class unchanged. A test or
    module marked ``@pytest.mark.opencode_major(2)`` is seeded with a 2.x
    verdict instead; ``opencode_stub`` seeds an executable's own entry, which
    wins over the wildcard.
    """
    if request.config.getoption("--live") and _is_live_item(request.node):
        yield
        return
    from openphysics.providers.opencode import probe

    marker = request.node.get_closest_marker("opencode_major")
    major = int(marker.args[0]) if marker is not None and marker.args else 1
    monkeypatch.setenv("OPENPHYSICS_OPENCODE_PATH", _NO_OPENCODE_EXECUTABLE)
    monkeypatch.setenv("OPENCODE_DB", ":memory:")
    probe.reset_version_memo()
    probe.seed_version_memo(None, _OPENCODE_SEED_VERSIONS[major], evidence="test")
    yield
    probe.reset_version_memo()


@dataclass
class OpenCodeStub:
    """An executable the resolver finds, answering the probes with fixed text.

    ``calls`` records every subcommand asked of it, through the adapter's
    runner or readiness's.
    """

    executable: Path
    banner: str | None
    database: Path | None
    calls: list[tuple[str, ...]]


@pytest.fixture
def opencode_stub(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory):
    """A factory for an ``opencode`` the version resolver finds.

    ``opencode_stub(major)`` writes an executable file of its own, points
    ``OPENPHYSICS_OPENCODE_PATH`` at it, and answers through the probe runner
    (``probe.run_opencode`` and the readiness module's name for it):
    ``--version`` with ``banner`` (by default ``opencode v2.1.2`` for 2,
    ``1.18.26`` for 1, nothing for ``None``) and the database-path subcommand
    of that major with ``database``. With ``seed`` (the default) it seeds its
    own memo entry from the banner, which wins over the wildcard; without it
    the resolver probes the stub.
    """
    from openphysics.providers.opencode import probe, readiness

    def make(
        major: int | None = 2,
        *,
        banner: str | None | type[Ellipsis] = ...,
        database: Path | None = None,
        seed: bool = True,
    ) -> OpenCodeStub:
        if banner is ...:
            banner = {1: "1.18.26", 2: "opencode v2.1.2"}.get(major)  # type: ignore[arg-type]
        directory = tmp_path_factory.mktemp("opencode-stub")
        executable = directory / "opencode"
        executable.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        executable.chmod(0o755)
        stub = OpenCodeStub(
            executable=executable, banner=banner, database=database, calls=[]
        )
        arm = probe.DATABASE_PATH_ARGS_V2 if major == 2 else probe.DATABASE_PATH_ARGS

        def run(args, *, executable, timeout=probe.PROBE_TIMEOUT_SECONDS):
            asked = tuple(str(arg) for arg in args)
            stub.calls.append(asked)
            if asked == probe.VERSION_ARGS:
                answer = stub.banner
            elif asked == arm and stub.database is not None:
                answer = str(stub.database)
            else:
                answer = None
            return probe.ProbeResult(
                args=asked,
                returncode=0 if answer is not None else 1,
                stdout=f"{answer}\n" if answer is not None else "",
                stderr="",
                timed_out=False,
            )

        monkeypatch.setenv("OPENPHYSICS_OPENCODE_PATH", str(executable))
        monkeypatch.setattr(probe, "run_opencode", run)
        monkeypatch.setattr(readiness, "run_opencode", run)
        if seed:
            version = probe.parse_opencode_version(banner or "")
            probe.seed_version_memo(
                executable, version, major=major if version is None else None
            )
        return stub

    return make


#: The harness's stand-in target for node writes whose subject is not targeting.
#: Every node and prenode belongs to a target, so every creating write names one;
#: a test about labels, flags, dependencies or the queue has no target of its own
#: to name, and this is the one it gets. Created `completed` and inactive, with
#: its completion FYI dismissed: a completed target is the state curation runs in
#: and the one the queue reads as unblocked, so the harness row leaves the
#: surfaces around a node write reading as they did when such a node carried no
#: target at all. A test whose subject *is* the loop names its own target.
HARNESS_TARGET_ID = "target-deadbeefdeadbeef"
HARNESS_TARGET_LABEL = "Harness default target"


@pytest.fixture(autouse=True)
def _harness_node_target(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Supply :data:`HARNESS_TARGET_ID` to creating node writes that name none.

    A test-harness default, not a store one: `store_prenode` and `store_node`
    refuse a create with no target, and this wrapper answers for the caller the
    way a brief or the extension's target picker answers for a real one. The
    target row is created on first use in whichever project the write addresses.

    Scope is deliberately narrow: only a *create* is filled in — an update keeps
    the target its node already carries, and a write that names a `target` or a
    `draft_handle` is left exactly as the test wrote it. A test that is *about*
    the requirement marks itself `@pytest.mark.explicit_node_target` and sees the
    unwrapped writers.
    """
    if request.node.get_closest_marker("explicit_node_target"):
        return
    from openphysics.errors import ProjectNotInitializedError
    from openphysics.store import OpenPhysicsStore

    def ensure_target(store) -> str:
        """Create the harness target once per project, writing only its own rows.

        Written directly rather than through ``target_create``: that writer logs a
        `create` row to `change_log` and bumps `targets_revision`, and a test
        reading either would then be reading the harness's own bookkeeping.
        """
        from openphysics.common import utc_now
        from openphysics.store.targets import _target_label_key

        with store._write_transaction() as conn:
            exists = conn.execute(
                "SELECT 1 FROM targets WHERE id = ?", (HARNESS_TARGET_ID,)
            ).fetchone()
            if exists is not None:
                return HARNESS_TARGET_ID
            now = utc_now()
            conn.execute(
                """
                INSERT INTO targets (
                    id, label, label_key, type, deliverables, state, active,
                    created_at, last_modified_at
                ) VALUES (?, ?, ?, 'essential', ?, 'completed', 0, ?, ?)
                """,
                (
                    HARNESS_TARGET_ID,
                    HARNESS_TARGET_LABEL,
                    _target_label_key(HARNESS_TARGET_LABEL),
                    '["harness deliverable"]',
                    now,
                    now,
                ),
            )
            # The completion FYI this row would otherwise raise in every inbox.
            conn.execute(
                "INSERT OR IGNORE INTO attention_acks (item_id) VALUES (?)",
                (f"target_completed:{HARNESS_TARGET_ID}",),
            )
        return HARNESS_TARGET_ID

    def label_exists(store, label) -> bool:
        from openphysics.common import normalize_label

        if not isinstance(label, str):
            return False
        with store._connect() as conn:
            return (
                conn.execute(
                    "SELECT 1 FROM nodes WHERE label = ?", (normalize_label(label),)
                ).fetchone()
                is not None
            )

    # An uninitialized project (no database file) or one whose schema has not
    # been created: leave the payload alone and let the writer give its own
    # refusal. Anything else is a real store failure and must surface as itself.
    absent = (ProjectNotInitializedError, sqlite3.OperationalError)

    def fill(store, item: dict) -> dict:
        """Add the harness target to one ``store_node`` payload that needs it."""
        if item.get("target") is not None or item.get("draft_handle") is not None:
            return item
        try:
            if label_exists(store, item.get("label")):
                return item
            return {**item, "target": ensure_target(store)}
        except absent:
            return item

    store_prenode = OpenPhysicsStore.store_prenode
    store_node = OpenPhysicsStore.store_node
    store_nodes_batch = OpenPhysicsStore.store_nodes_batch

    def wrapped_store_prenode(self, **kwargs):
        if kwargs.get("target") is None:
            try:
                kwargs["target"] = ensure_target(self)
            except absent:
                pass
        return store_prenode(self, **kwargs)

    def wrapped_store_node(self, **kwargs):
        return store_node(self, **fill(self, kwargs))

    def wrapped_store_nodes_batch(self, nodes, **kwargs):
        filled = [
            fill(self, item) if isinstance(item, dict) else item for item in nodes
        ]
        return store_nodes_batch(self, filled, **kwargs)

    monkeypatch.setattr(OpenPhysicsStore, "store_prenode", wrapped_store_prenode)
    monkeypatch.setattr(OpenPhysicsStore, "store_node", wrapped_store_node)
    monkeypatch.setattr(
        OpenPhysicsStore, "store_nodes_batch", wrapped_store_nodes_batch
    )


@pytest.fixture()
def project_root(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    (root / ".git").mkdir()
    return root


@pytest.fixture()
def chmod():
    """Change file modes for a test and restore the surviving paths."""
    if not hasattr(os, "geteuid") or os.geteuid() == 0:
        pytest.skip("permission bits bind a POSIX process that is not root")
    changed: list[tuple[Path, int]] = []

    def change(path: Path, mode: int) -> None:
        changed.append((path, path.stat().st_mode & 0o7777))
        path.chmod(mode)

    yield change
    for path, mode in reversed(changed):
        try:
            path.chmod(mode)
        except FileNotFoundError:
            pass


@pytest.fixture()
def project_paths(project_root: Path) -> ProjectPaths:
    return ProjectPaths(project_root)


def bind_brief(
    store,
    *,
    session_id: str,
    target_id: str,
    role_set: str = "calculator",
    round: int = 0,
    revision: int = 0,
) -> dict:
    """Bind ``session_id`` to a brief dispatched for ``(target_id, revision, round)``.

    The store-level equivalent of one dispatch: `comm.get_brief` binds the
    session to the brief it served, and the prenode-emitting MCP tools read the
    target off that binding. A test that only needs its emission to have a loop
    binds here instead of composing a staffing and driving the whole brief flow.
    """
    brief = store.upsert_communication(
        kind="brief",
        role_set=role_set,
        target_id=target_id,
        revision=revision,
        round=round,
        payload={"success_criteria": ["x"], "failure_modes": ["DO NOT y"]},
    )
    store.bind_active_brief(
        session_id=session_id, brief_id=brief["id"], staffing_snapshot="[]"
    )
    return brief


@pytest.fixture()
def make_curatable():
    """Fixture wrapper around :func:`_make_curatable`."""
    return _make_curatable


def _make_curatable(store, draft_handle: str, *, critic: str = "calculator-critic") -> None:
    """Satisfy the promotion gate for ``draft_handle``: APPROVE it and complete
    its target.

    ``store_node(draft_handle=...)`` refuses a prenode that is not
    Critic-APPROVED or whose target is still running its loop. Tests that curate
    only to reach some *other* subject — resolution-target ordering, husk reads,
    change-log collapsing — state that precondition through this helper instead
    of restating the judge/close/complete dance, so the gate's shape lives in one
    place if it changes again.
    """
    from openphysics.workflow.transitions import (
        draft_to_ready,
        inflight_to_completed,
        queued_to_inflight,
        ready_to_queued,
    )

    # Accept the caller's spelling: `store_prenode` normalizes `label_stem` into
    # the canonical handle, and tests pass either form.
    draft_handle = store._normalize_draft_handle(draft_handle)
    with store._connect() as conn:
        row = conn.execute(
            "SELECT node_id, target_id, revision FROM nodes WHERE label = ?",
            (draft_handle,),
        ).fetchone()
    if row is None:
        raise AssertionError(f"no prenode for draft handle {draft_handle!r}")
    # The prenode's own loop: the revision-scoped judgment reads match a verdict
    # to it, so the verdict and its closing report are written under the same
    # pair the emission recorded.
    target_id, revision = row["target_id"], row["revision"]

    store.judge_product(
        product_kind="prenode",
        product_ref=draft_handle,
        hash=store.prenode_live_hash(draft_handle),
        critic_role_set=critic,
        verdict="NOISSUE",
        feedback="approved for curation",
        round=0,
        target_id=target_id,
        revision=revision,
    )
    report = store.upsert_communication(
        kind="report",
        role_set=critic,
        target_id=target_id,
        revision=revision,
        round=0,
        payload={"summary": "round 0 closed"},
    )
    store.close_round_judgments(
        critic_role_set=critic,
        round=0,
        target_id=target_id,
        revision=revision,
        report_id=report["id"],
    )
    # Curation runs on a completed target. Walk the real edges so the fixture
    # cannot drift from the state machine. Idempotent: several prenodes on one
    # target each call this, and the first completes it for the rest.
    state = store.target_get(target_id)["state"]
    if state == "completed":
        return
    # `draft → ready` requires deliverables; fixtures rarely set them because
    # they are testing something else. Written directly: `target_update` would
    # bump the revision and desync it from the prenode's emission revision,
    # which is the very pairing this helper exists to keep intact.
    if not store.target_get(target_id).get("deliverables"):
        with store._write_transaction() as conn:
            conn.execute(
                "UPDATE targets SET deliverables = ? WHERE id = ?",
                ('["fixture deliverable"]', target_id),
            )
    path = {
        "draft": (draft_to_ready, ready_to_queued, queued_to_inflight),
        "ready": (ready_to_queued, queued_to_inflight),
        "queued": (queued_to_inflight,),
        "inflight": (),
    }
    for step in path[state]:
        step.apply(store, target_id, actor="system")
    inflight_to_completed.apply(store, target_id, actor="system")


def legacy_staffing_to_staff(staffing: dict) -> list[dict]:
    """Translate the legacy role-keyed staffing dict to a v2 staff list.

    Used by tests written against the old shape so they can pass the new
    schema to :func:`compose_instruction_bundles` without rewriting their
    assertions wholesale. Each ``"main"`` role becomes its own main staff
    member (split-AO, the default shape); each ``"subagent"`` role becomes its
    own subagent entry; ``"disabled"`` roles are dropped.
    """
    if not isinstance(staffing, dict):
        return []
    main_roles = sorted(
        r for r, c in staffing.items()
        if isinstance(c, dict) and c.get("assignment") == "main"
    )
    sub_roles = sorted(
        r for r, c in staffing.items()
        if isinstance(c, dict) and c.get("assignment") == "subagent"
    )
    members: list[dict] = []
    for r in main_roles:
        cfg = staffing.get(r, {})
        members.append({
            "uid": f"test-main-{r}",
            "slot": "main",
            "enabled": True,
            "roles": [r],
            "model": cfg.get("model"),
            "effort": cfg.get("effort"),
        })
    for r in sub_roles:
        cfg = staffing.get(r, {})
        members.append({
            "uid": f"test-sub-{r}",
            "slot": "subagent",
            "enabled": True,
            "roles": [r],
            "model": cfg.get("model"),
            "effort": cfg.get("effort"),
        })
    return members


def compose_staffing(backend, *subagent_roles: str) -> None:
    """Staff the given author subagent roles (plus a main Orchestrator) and compose.

    Produces a provider-artifact manifest whose ``bundle_subscriptions`` carry the
    composed staff members' role-set keys — including the Critic staff members the
    composer induces from each author. Any backend path that resolves a stored
    role-set key against the running composition needs this: notably the #60
    ``reviews``-grounded author/critic classification reached by
    ``comm.write_report`` and ``workflow.get_status``. Tests that store-insert
    brief/report rows directly (bypassing ``comm.write_brief``'s own manifest
    guard) must compose the matching staffing first, or those keys are
    unresolvable.
    """
    staff = [{"uid": "test-main", "slot": "main", "enabled": True, "roles": ["orchestrator"]}]
    for role in subagent_roles:
        staff.append(
            {"uid": f"test-sub-{role}", "slot": "subagent", "enabled": True, "roles": [role]}
        )
    backend.update_staff_setting(staff)
    backend.compose_skills()

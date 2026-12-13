"""Python capability — the project's own Python environment.

Info-only (mirrors :mod:`openphysics.capabilities.latex.version`): no
``ComputeBackend`` and no MCP tool surface. The agent runs Python via the
harness-native ``Bash`` tool; this capability supplies the
``{{python:version}}`` substitution so role bundles can name the interpreter
the project has access to.

The interpreter is the project venv's, always. The daemon creates
``<project>/.venv`` at initialization and on enable
(:meth:`openphysics.service.BackendService.ensure_project_venv`), the Install
action installs into it, and ``requirements.txt`` records it — so probing or
advertising anything else would hide installed packages or name an interpreter
the packages are not in. With no venv the capability reports nothing rather
than falling back: a project with no environment would otherwise read as ready,
and the fallback with the widest reach — the daemon's own ``sys.executable`` —
would point the agent at OpenPhysics's runtime environment.

Configuration:
- ``capabilities.python.enabled`` — default ``True``.
- ``capabilities.python.interpreter`` — an override, default ``None``: the base
  interpreter the venv is *built from*, consulted at creation and by the
  host-screen readiness row, never at run time.
"""

from __future__ import annotations

import os
import platform as platform_module
import re
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from openphysics.common import ReadyCheck
from openphysics.logging import ProjectLogger
from openphysics.oscompat import (
    find_executable,
    probe_executable_version,
    project_executable_path,
    project_venv_dir,
    resolve_project_venv_interpreter,
)
from openphysics.project import DEFAULT_CONFIG, ProjectPaths

from .base import (
    CapabilityDefinition,
    CapabilityPlugin,
    NamedExecutable,
    PackagePresence,
    host_executable_check,
    inspection_reason,
    probe_executable_usable,
    probe_package_presence,
    python_package_probe_argv,
)


_PYTHON_VERSION_RE = re.compile(r"\bPython\s+(\d+(?:\.\d+)+)")


def _python_defaults() -> dict[str, Any]:
    return dict(DEFAULT_CONFIG["capabilities"]["python"])


@dataclass(slots=True)
class PythonConfig:
    enabled: bool = True
    #: The base interpreter the project venv is built from; ``None`` (the
    #: install default) means the backend's own managed CPython build.
    interpreter: str | None = None

    @classmethod
    def from_project(cls, paths: ProjectPaths) -> "PythonConfig":
        return cls.from_capabilities(
            paths.load_config().get("capabilities", {})
        )

    @classmethod
    def from_capabilities(cls, capabilities: Any) -> "PythonConfig":
        """Build from a project ``capabilities`` settings block.

        Honors ``capabilities.python.interpreter`` / ``.enabled``. The
        interpreter override is kept as it was written — a path or a name uv
        resolves — and an unset one stays ``None`` rather than becoming the
        string ``"None"``.
        """
        raw = _python_defaults()
        section = (capabilities or {}).get("python", {}) if capabilities else {}
        raw.update(section or {})
        override = raw.get("interpreter")
        return cls(
            enabled=bool(raw.get("enabled", True)),
            interpreter=str(override) if override else None,
        )


def _config_from_context(context: Any) -> PythonConfig:
    """Resolve the effective :class:`PythonConfig` for a compose context.

    Prefers the context's ``capabilities`` settings (the source of truth during
    compose), falls back to its ``paths`` (disk config), then to defaults for a
    bare zero-context call.
    """
    if context is None:
        return PythonConfig()
    capabilities = getattr(context, "capabilities", None)
    if capabilities:
        return PythonConfig.from_capabilities(capabilities)
    paths = getattr(context, "paths", None)
    if paths is not None:
        return PythonConfig.from_project(paths)
    return PythonConfig()


#: Why the last venv creation for a project root failed, when one did. Kept in
#: process memory rather than the store: the daemon both writes it (creation
#: runs there) and reads it (readiness is served there), and it describes an
#: attempt, not durable project state.
_VENV_CREATE_FAILURES: dict[str, str] = {}
#: Guards both module-level records below. They are written from creation and
#: rebuild workers and read from whichever thread serves readiness, the same
#: several-writers-one-reader shape the counters in ``service.py`` each hold a
#: lock for.
_VENV_RECORDS_LOCK = threading.Lock()


def record_venv_create_failure(project_root: str | Path, detail: str | None) -> None:
    """Record — or, with ``detail`` ``None``, clear — why creation last failed."""
    key = str(Path(project_root))
    with _VENV_RECORDS_LOCK:
        if detail is None:
            _VENV_CREATE_FAILURES.pop(key, None)
        else:
            _VENV_CREATE_FAILURES[key] = detail


def venv_create_failure(project_root: str | Path) -> str | None:
    """The recorded creation failure for ``project_root``, or ``None``."""
    with _VENV_RECORDS_LOCK:
        return _VENV_CREATE_FAILURES.get(str(Path(project_root)))


#: Project roots whose environment is being rebuilt in **this** process. In
#: process memory for the same reason the creation failures are, and correctly
#: so: a rebuild cannot outlive the process running it, so a restart that clears
#: this set is stating the truth. It is what tells a rebuild in flight — whose
#: snapshot record is expected to be there — from one that stopped partway,
#: which is the whole point of recording the snapshot durably.
_VENV_REBUILDS_IN_FLIGHT: set[str] = set()


def set_venv_rebuild_in_flight(project_root: str | Path, in_flight: bool) -> None:
    """Mark ``project_root``'s environment rebuild as running, or finished."""
    key = str(Path(project_root))
    with _VENV_RECORDS_LOCK:
        if in_flight:
            _VENV_REBUILDS_IN_FLIGHT.add(key)
        else:
            _VENV_REBUILDS_IN_FLIGHT.discard(key)


def venv_rebuild_in_flight(project_root: str | Path) -> bool:
    """Whether this process is rebuilding ``project_root``'s environment."""
    with _VENV_RECORDS_LOCK:
        return str(Path(project_root)) in _VENV_REBUILDS_IN_FLIGHT


#: How long a project environment's own architecture reading is reused. It is a
#: subprocess against an interpreter whose build does not change under a running
#: daemon; the TTL matches the usability probe's so a readiness burst spawns
#: once.
_VENV_ARCHITECTURE_TTL_SECONDS = 300.0
_venv_architecture_cache: dict[str, tuple[str | None, float]] = {}


def venv_architecture(interpreter: str, *, ttl: float | None = None) -> str | None:
    """The architecture ``interpreter`` was built for, in uv's spelling.

    A venv's ``bin/python`` links to its base build, so what this reads is the
    base build's architecture. ``None`` when the probe does not answer, or
    answers something outside the families uv carries — a caller comparing it
    against the hardware then has nothing to say rather than a false mismatch.

    Its own subprocess. ``probe_executable_usable`` already spawns this
    interpreter, but with ``--version``, which prints no architecture, and it
    returns a bare bool; that helper is shared with Julia and LaTeX, so widening
    it is not a local change.
    """
    from openphysics.oscompat.arch import normalize_architecture

    window = _VENV_ARCHITECTURE_TTL_SECONDS if ttl is None else ttl
    now = time.monotonic()
    cached = _venv_architecture_cache.get(interpreter)
    if cached is not None and (now - cached[1]) < window:
        return cached[0]
    raw = probe_executable_version(
        interpreter, args=("-c", "import platform; print(platform.machine())")
    )
    resolved = normalize_architecture(raw)
    _venv_architecture_cache[interpreter] = (resolved, now)
    return resolved


def clear_venv_architecture_cache() -> None:
    """Drop the cached architecture readings (test/invalidation seam)."""
    _venv_architecture_cache.clear()


def _resolve_interpreter(project_root: str | Path | None) -> str | None:
    """The interpreter this capability reports and probes: the project venv's.

    ``None`` when the project has no venv — a **confident absent**. The override
    is not consulted here: it is the venv's *build* input, not a run-time
    interpreter. Neither is ``PATH``, which retires the ``python3`` probe that
    on a Mac without the Command Line Tools would run the developer-tools stub,
    nor ``sys.executable``, which is OpenPhysics's own runtime.

    ``project_root`` is ``None`` for a bare zero-context call, which behaves as
    if there were no venv.
    """
    if project_root is None:
        return None
    return resolve_project_venv_interpreter(project_root)


def _parse_python_version(raw: str) -> str | None:
    match = _PYTHON_VERSION_RE.search(raw)
    return match.group(1) if match else None


def venv_access_failure(error: OSError) -> str:
    return f"{error.filename} could not be accessed ({inspection_reason(error)})."


def get_version(context: Any = None) -> dict[str, Any] | None:
    """Context-aware substitution callable for ``{{python:version}}``.

    Resolves the project venv's interpreter from the compose ``context`` and
    shells out to ``<interpreter> --version``. Returns
    ``{"version", "raw", "path", "command"}`` or ``None`` if the capability is
    disabled, there is no venv, or the banner cannot be parsed. ``command`` is
    the invocation composed content advertises: the absolute path, which is
    what the agent's ``Bash`` can invoke.
    """
    config = _config_from_context(context)
    if not config.enabled:
        return None
    paths = getattr(context, "paths", None)
    interpreter = _resolve_interpreter(getattr(paths, "root", None))
    if not interpreter:
        return None
    raw = probe_executable_version(interpreter)
    if not raw:
        return None
    version = _parse_python_version(raw)
    if version is None:
        return None
    return {
        "version": version,
        "raw": raw,
        "path": interpreter,
        "command": interpreter,
    }


def format_version_for_skill(payload: dict[str, Any] | None) -> str:
    """Formatter for ``{{python:version}}``: ``"<abs-path> (Python X.Y.Z)"``.

    Always the absolute path: the environment is the project venv, whose
    interpreter is on no PATH, and composed content has to name a command the
    agent's ``Bash`` can invoke.
    """
    if not payload:
        return "unavailable"
    version = payload.get("version")
    command = payload.get("command")
    if not isinstance(version, str) or not version:
        return "unavailable"
    if not isinstance(command, str) or not command:
        return "unavailable"
    return f"{command} (Python {version})"


def get_uv_command(context: Any = None) -> dict[str, Any] | None:
    """Substitution callable for ``{{python:uv_command}}``.

    An agent shells out through the harness ``Bash`` tool, where only ``PATH``
    exists — it cannot see the uv the backend install recorded, so a machine with
    no PATH uv looks uv-less to the agent even when one is resolvable. This
    surfaces the resolved invocation into composed content: a bare ``uv`` when it
    is on PATH, else the absolute path.

    Returns ``{"path", "on_path", "command"}``, or ``None`` when the capability
    is disabled or no uv resolves. Never raises: an uncaught exception in a
    substitution callable is a compose-breaking ``substitution_source_error``,
    not a graceful degrade.
    """
    try:
        config = _config_from_context(context)
        if not config.enabled:
            return None
        from ..oscompat import resolve_uv

        configured = None
        paths = getattr(context, "paths", None)
        if paths is not None:
            integration = (paths.load_config().get("integration") or {})
            value = integration.get("uv_path")
            if value:
                configured = project_executable_path(
                    str(value), getattr(paths, "root", None), explicit=True,
                )
        resolved = resolve_uv(explicit_path=configured)
        if not resolved:
            return None
        found_on_path = shutil.which("uv")
        on_path = found_on_path is not None and str(Path(found_on_path).absolute()) == resolved
        return {
            "path": resolved,
            "on_path": on_path,
            "command": "uv" if on_path else resolved,
        }
    except Exception:  # noqa: BLE001 — a substitution callable must not raise
        return None


def format_uv_command_for_skill(payload: dict[str, Any] | None) -> str:
    """Formatter for ``{{python:uv_command}}``.

    Absent uv renders the literal ``uv``, so composed prose still reads as an
    instruction ("run `uv venv …`") and the accompanying fallback sentence covers
    the machine that has none.
    """
    if not payload:
        return "uv"
    command = payload.get("command")
    if not isinstance(command, str) or not command:
        return "uv"
    return command


class PythonCapability(CapabilityPlugin):
    """Built-in Python capability wrapper (info-only)."""

    definition = CapabilityDefinition(
        capability_id="python",
        display_name="Python",
        description="Use your local Python 3 for numeric work and scripting.",
        tool_surface=(),
        instruction_blocks=(),
        provider_constraints=(
            "Runs on the project's own Python environment, built from the "
            "OpenPhysics runtime's CPython.",
        ),
    )

    def __init__(
        self,
        paths: ProjectPaths,
        config: PythonConfig | None = None,
        *,
        store: Any | None = None,
        logger: ProjectLogger | None = None,
    ) -> None:
        self.paths = paths
        # Live config (read per access) so a config change (e.g. `interpreter`)
        # takes effect without an MCP restart; an injected config pins the value.
        self._config_override = config
        # The unfinished-rebuild record is durable state in SQLite, because the
        # failure it reports is a daemon that stopped mid-rebuild. Absent for a
        # capability built outside the service (tests, embedding callers): the
        # row then reports what it can see on disk alone.
        self.store = store
        self.logger = logger or ProjectLogger(paths, process="daemon")

    @property
    def config(self) -> PythonConfig:
        return self._config_override or PythonConfig.from_project(self.paths)

    def enabled(self) -> bool:
        return self.config.enabled

    def resolve_interpreter(self) -> str | None:
        """The absolute interpreter path child package probes run under.

        The child-availability join (``service._derive_capability_active``) uses
        this for both the probe interpreter and the cache key. It is the venv's
        interpreter, which is where Install puts the packages — so ``available``
        and ``venv_available`` coincide for Python, and both axes describe the
        one environment there is.
        """
        return _resolve_interpreter(self.paths.root)

    def package_present(self, package: str) -> PackagePresence:
        """Find-don't-load presence of ``package`` under the resolved interpreter.

        Three-way (present / confident-absent / error→fail-open), TTL-cached on the
        probe argv. ``ABSENT`` when there is no venv: a missing environment is a
        known state, not a probe error, so the child does not fail open into
        rendering content about a package that cannot be there
        (:meth:`venv_package_present` is the same rule on the same interpreter).
        """
        interpreter = self.resolve_interpreter()
        if not interpreter:
            return PackagePresence.ABSENT
        return probe_package_presence(python_package_probe_argv(interpreter, package))

    def resolve_venv_interpreter(self) -> str | None:
        """The project ``.venv`` interpreter path, or ``None`` when there is no venv.

        The venv availability axis: ``<project_root>/.venv/bin/python`` (POSIX) or
        ``Scripts/python.exe`` (Windows). ``None`` is a **confident absent** (no venv),
        distinct from a probe error — so ``venv_available`` is False, not fail-open.
        It is the same resolution :meth:`resolve_interpreter` makes, because the
        venv is the environment.
        """
        return _resolve_interpreter(self.paths.root)

    def venv_package_present(self, package: str) -> PackagePresence:
        """Find-don't-load presence of ``package`` under the project ``.venv``.

        ``ABSENT`` when there is no venv (no interpreter to probe) — a confident
        absent, so ``venv_available`` reads False. Otherwise the same three-way probe
        as :meth:`package_present`, keyed on the venv-interpreter probe argv.
        """
        interpreter = self.resolve_venv_interpreter()
        if not interpreter:
            return PackagePresence.ABSENT
        return probe_package_presence(python_package_probe_argv(interpreter, package))

    def install_package_commands(
        self, package: str, *, uv_path: str
    ) -> list[list[str]]:
        """The command the Install action runs to add ``package`` to the project
        ``.venv``: ``uv pip install`` into it.

        Always targets the venv (never the system interpreter). ``uv_path`` is the
        resolved uv executable (:func:`oscompat.resolve_uv`). The venv dir is
        ``<project_root>/.venv``; creating it is
        :meth:`~openphysics.service.BackendService.ensure_project_venv`'s job, on
        the one path initialization also uses, so the environment is built from
        the backend's CPython however it comes to exist.
        """
        venv_dir = str(project_venv_dir(self.paths.root))
        return [[uv_path, "pip", "install", "--python", venv_dir, package]]

    def disabled_readiness_checks(self) -> list[ReadyCheck]:
        return [
            ReadyCheck(
                id="capability_python_disabled",
                label="Python",
                status="ready",
                message="Python capability is disabled for this project.",
            )
        ]

    def host_readiness_checks(self) -> list[ReadyCheck]:
        return [self._base_interpreter_check(), self._project_environment_check()]

    def _base_interpreter_check(self) -> ReadyCheck:
        """The host screen: the interpreter the project environment is built from.

        A ``blocking`` result here screens the capability out of the wizard and
        Settings, so only a host dependency the user supplied can block. With no
        override there is none — the base is the backend's own managed build,
        which is present by construction. With one, it is a host executable and
        is screened as every other one is.
        """
        override = self.config.interpreter
        if not override:
            return ReadyCheck(
                id="capability_python_executable",
                label="Python interpreter",
                status="ready",
                message="Python runs on the OpenPhysics runtime's own build for this machine.",
            )
        candidate = project_executable_path(override, self.paths.root)
        resolved = find_executable(candidate)
        if resolved:
            resolved = str(Path(resolved).absolute())
        screened = host_executable_check(
            check_id="capability_python_executable",
            label="Python interpreter",
            name=override,
            resolved=resolved,
            # Deterministic, side-effect-free, tens of milliseconds, and the
            # same flag on every platform — the interpreter family can
            # afford to answer "and it runs" rather than only "it exists".
            usable=probe_executable_usable(resolved) if resolved else None,
            install_hint="Install Python 3, or set the interpreter in Settings → Capabilities.",
            named=NamedExecutable(override, candidate=candidate),
            unusable_remedy=(
                "Repair the Python install, or point the interpreter at a "
                "working one in Settings → Capabilities."
            ),
        )
        if screened.status != "ready":
            return screened
        # The shared helper's ready message names the interpreter as the one in
        # use; here it is the base the environment is built from, which is a
        # different fact and takes effect at a different moment.
        return ReadyCheck(
            id="capability_python_executable",
            label="Python interpreter",
            status="ready",
            message=(
                f"Using the interpreter override at {resolved} as the base for "
                "the project's Python environment; a change takes effect when "
                "`.venv` is rebuilt."
            ),
        )

    def _project_environment_check(self) -> ReadyCheck:
        """The project venv. Never ``blocking``: the daemon creates it, so its
        absence is work outstanding rather than a host dependency the user has
        to supply, and screening the capability out over it would remove the
        Install button that repairs it."""
        label = "Python environment"
        try:
            interpreter = resolve_project_venv_interpreter(self.paths.root, raise_on_error=True)
        except OSError as exc:
            return ReadyCheck(
                id="capability_python_venv",
                label=label,
                status="warning",
                message=venv_access_failure(exc),
            )
        if interpreter is None and not os.path.exists(project_venv_dir(self.paths.root)):
            return ReadyCheck(
                id="capability_python_venv",
                label=label,
                status="warning",
                message=(
                    "The project's Python environment has not been created yet; "
                    "enable the Python capability or press Install under "
                    "Settings → Capabilities."
                ),
                # What the last creation attempt said, when one ran and failed.
                remedy=venv_create_failure(self.paths.root),
            )
        # An environment that is there and does not answer. Its interpreter may
        # not resolve at all — a dangling symlink is what removing the backend
        # leaves behind — or resolve and fail to
        # run. Both are the same thing to the user, and the same remedy.
        if interpreter is None or not probe_executable_usable(interpreter):
            return ReadyCheck(
                id="capability_python_venv",
                label=label,
                status="warning",
                message=(
                    "The project's Python environment no longer runs. "
                    "Reinstalling OpenPhysics restores it with its packages; "
                    "otherwise delete `.venv` and re-enable the Python "
                    "capability, or point the interpreter override at a "
                    "working Python in Settings → Capabilities."
                ),
            )
        # Past the broken-environment branches: from here the environment
        # resolves and runs, and everything below is about an environment that
        # works but is not what it should be.
        unfinished = self._unfinished_rebuild_check(label)
        if unfinished is not None:
            return unfinished
        translated = self._translated_environment_check(label, interpreter)
        if translated is not None:
            return translated
        return ReadyCheck(
            id="capability_python_venv",
            label=label,
            status="ready",
            message=f"Using the project's Python environment at {interpreter}.",
        )

    def _unfinished_rebuild_check(self, label: str) -> ReadyCheck | None:
        """A rebuild that recorded a package snapshot and never cleared it.

        The window this exists for is the one past the recreation: the
        environment is there, resolves, runs and reads as ready while holding
        none of the packages, and the snapshot that would let the user finish by
        hand is undiscoverable. A rebuild running right now has the same record,
        so the in-process flag is what tells the two apart.
        """
        store = self.store
        if store is None or venv_rebuild_in_flight(self.paths.root):
            return None
        try:
            snapshot = store.venv_rebuild_snapshot()
        except Exception:
            return None
        if not snapshot:
            return None
        return ReadyCheck(
            id="capability_python_venv",
            label=label,
            status="warning",
            message=(
                "A rebuild of the project's Python environment did not finish, "
                "so its packages have not been reinstalled. The recorded list "
                f"is at {snapshot}; rebuilding again reinstalls from it."
            ),
        )

    def _translated_environment_check(
        self, label: str, interpreter: str
    ) -> ReadyCheck | None:
        """An environment built against a foreign-architecture CPython.

        It keeps working and runs translated, so this is advisory and comes
        last: a broken environment's architecture is not the user's problem, and
        a warning that displaced the repair instruction would be a regression.

        In practice a macOS and Windows affordance. ``hardware_architecture``
        reads true hardware on both — ``sysctl hw.optional.arm64``,
        ``PROCESSOR_ARCHITEW6432`` — from inside a translated process; on Linux
        it falls through to this process's own ``platform.machine()``, because
        Linux has no transparent translation layer of that kind, and a
        foreign-architecture venv there fails to exec and is caught by the
        does-not-run branch above.
        """
        from openphysics.oscompat.arch import hardware_architecture

        built = venv_architecture(interpreter)
        hardware = hardware_architecture()
        if built is None or hardware is None or built == hardware:
            return None
        if not (hardware == "aarch64" and built == "x86_64"):
            # The only translation OpenPhysics ships a story for: an x86_64
            # build on arm64 hardware. Anything else is a pairing no released
            # platform translates, and naming a remedy for it would be a guess.
            return None
        system = (platform_module.system() or "").strip().lower()
        if system == "darwin":
            message = (
                "The project's Python environment (`.venv`) was built on an "
                "Intel (x86_64) Python, so it runs through Rosetta translation "
                "and is slower than it needs to be. Rebuild it on the native "
                "build under Settings \u2192 Capabilities."
            )
        elif system == "windows":
            message = (
                "The project's Python environment (`.venv`) was built on an x64 "
                "Python, so it runs through emulation and is slower than it "
                "needs to be. Rebuild it on the native build under "
                "Settings \u2192 Capabilities."
            )
        else:
            return None
        return ReadyCheck(
            id="capability_python_venv", label=label, status="warning", message=message
        )

"""Julia capability — detects the user's installed Julia interpreter.

Info-only (mirrors :mod:`openphysics.capabilities.latex.version`): no
``ComputeBackend`` and no MCP tool surface. The agent runs Julia via the
harness-native ``Bash`` tool; this capability supplies the
``{{julia:version}}`` substitution so role bundles can name the
interpreter the project has access to.

Configuration:
- ``capabilities.julia.enabled`` — default ``True``.
- ``capabilities.julia.interpreter`` — name resolved on PATH;
  default ``"julia"``.
"""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from io import BufferedReader
from pathlib import Path
from typing import Any

from openphysics.common import ReadyCheck
from openphysics.logging import ProjectLogger
from openphysics.oscompat import find_executable, probe_executable_version, project_executable_path
from openphysics.oscompat.regular_files import UNREADABLE, open_regular_file, path_kind
from openphysics.project import DEFAULT_CONFIG, ProjectPaths
from openphysics.providers.codex_toml import CodexTomlRefused, read_toml_file

from .base import (
    CapabilityDefinition,
    CapabilityPlugin,
    NamedExecutable,
    PackagePresence,
    host_executable_check,
    probe_executable_usable,
)


_JULIA_VERSION_RE = re.compile(r"\bjulia\s+version\s+(\d+(?:\.\d+)+)", re.IGNORECASE)


def julia_project_package_presence(
    project_root: str | Path, package: str
) -> PackagePresence:
    """Three-way presence of ``package`` in the project's Julia environment.

    Julia's reproducibility unit is the project environment, so "present" means
    **declared in ``<project_root>/Project.toml`` ``[deps]``** — what
    ``Pkg.add --project`` records — not merely loadable through the stacked global
    environments (`Base.find_package` under a bare ``--project`` also searches
    ``@v#.#``, so a depot-global package would read present without ever being
    recorded in the Manifest). Read as a TOML parse through the guarded reader of
    :mod:`openphysics.providers.codex_toml` — no Julia spawn, so no startup cost
    and nothing to cache.

    A ``Project.toml`` that is no regular file, one that went away before it was
    read, and a missing ``[deps]`` entry are a confident ``ABSENT`` (Install
    creates/records it). A file that cannot be inspected is ``ERROR``
    (fail-open), and so is one the reader refuses: one that cannot be read, is
    over the reader's size limit, begins with a byte-order mark, is not UTF-8,
    holds a key of more dotted parts or a line of more dots than its limits, or
    is no valid TOML. A declared package missing from the depot still reads
    present — the skill body carries the ``Pkg.instantiate`` fallback for that
    case.
    """
    project_file = Path(project_root) / "Project.toml"
    found = path_kind(project_file)
    if found.kind == UNREADABLE:
        return PackagePresence.ERROR
    if not found.is_file:
        return PackagePresence.ABSENT
    try:
        data = read_toml_file(project_file)
    except CodexTomlRefused:
        return PackagePresence.ERROR
    if data is None:
        return PackagePresence.ABSENT
    deps = data.get("deps")
    if not isinstance(deps, dict):
        return PackagePresence.ABSENT
    return PackagePresence.PRESENT if package in deps else PackagePresence.ABSENT


def _julia_defaults() -> dict[str, Any]:
    return dict(DEFAULT_CONFIG["capabilities"]["julia"])


@dataclass(slots=True)
class JuliaConfig:
    enabled: bool = True
    interpreter: str = "julia"

    @classmethod
    def from_project(cls, paths: ProjectPaths) -> "JuliaConfig":
        return cls.from_capabilities(paths.load_config().get("capabilities", {}))

    @classmethod
    def from_capabilities(cls, capabilities: Any) -> "JuliaConfig":
        """Build from a project ``capabilities`` settings block.

        Honors ``capabilities.julia.interpreter`` / ``.enabled`` (the
        compose context passes this so the ``{{julia:version}}`` token reflects a
        configured interpreter override rather than the default).
        """
        raw = _julia_defaults()
        section = (capabilities or {}).get("julia", {}) if capabilities else {}
        raw.update(section or {})
        return cls(
            enabled=bool(raw.get("enabled", True)),
            interpreter=str(raw.get("interpreter", "julia")),
        )


def _config_from_context(context: Any) -> JuliaConfig:
    """Resolve the effective :class:`JuliaConfig` for a compose context."""
    if context is None:
        return JuliaConfig()
    capabilities = getattr(context, "capabilities", None)
    if capabilities:
        return JuliaConfig.from_capabilities(capabilities)
    paths = getattr(context, "paths", None)
    if paths is not None:
        return JuliaConfig.from_project(paths)
    return JuliaConfig()


def _parse_julia_version(raw: str) -> str | None:
    match = _JULIA_VERSION_RE.search(raw)
    return match.group(1) if match else None


def _is_juliaup_launcher(resolved: str) -> bool:
    """Recognise the real julialauncher file and copies of it in its directory."""
    # OS-TEST(windows): Confirm the layout of julialauncher.exe and the Store alias.
    name = "julialauncher.exe" if os.name == "nt" else "julialauncher"
    try:
        candidate = Path(os.path.realpath(resolved))
        candidate_info = os.stat(candidate)
        if not stat.S_ISREG(candidate_info.st_mode):
            return False
        if os.path.normcase(candidate.name) == name:
            return True
        launcher = candidate.with_name(name)
        launcher_info = os.stat(launcher)
        if not stat.S_ISREG(launcher_info.st_mode):
            return False
        if candidate_info.st_ino and os.path.samestat(candidate_info, launcher_info):
            return True
        if candidate_info.st_size != launcher_info.st_size:
            return False
        with (
            BufferedReader(open_regular_file(candidate)[0]) as source,
            BufferedReader(open_regular_file(launcher)[0]) as reference,
        ):
            while block := source.read(64 * 1024):
                if block != reference.read(len(block)):
                    return False
            return not reference.read(1)
    except (OSError, ValueError):
        return False


def get_version(context: Any = None) -> dict[str, Any] | None:
    """Context-aware substitution callable for ``{{julia:version}}``."""
    config = _config_from_context(context)
    if not config.enabled:
        return None
    root = getattr(getattr(context, "paths", None), "root", None)
    value = project_executable_path(config.interpreter, root)
    executable = find_executable(value)
    if not executable:
        return None
    if _is_juliaup_launcher(executable):
        return {"launcher": "juliaup"}
    raw = probe_executable_version(executable)
    if not raw:
        return None
    version = _parse_julia_version(raw)
    if version is None:
        return None
    return {
        "interpreter": executable if os.path.isabs(value) else config.interpreter,
        "version": version,
        "raw": raw,
    }


def format_version_for_skill(payload: dict[str, Any] | None) -> str:
    """Formatter for ``{{julia:version}}`` — ``"julia X.Y.Z"``."""
    if not payload:
        return "unavailable"
    if payload.get("launcher") == "juliaup":
        return "juliaup (launcher version not checked)"
    interpreter = payload.get("interpreter")
    version = payload.get("version")
    if not isinstance(interpreter, str) or not interpreter:
        return "unavailable"
    if not isinstance(version, str) or not version:
        return "unavailable"
    return f"{interpreter} {version}"


class JuliaCapability(CapabilityPlugin):
    """Built-in Julia capability wrapper (info-only)."""

    definition = CapabilityDefinition(
        capability_id="julia",
        display_name="Julia",
        description="Use your local Julia for numeric and symbolic computation.",
        tool_surface=(),
        instruction_blocks=(),
        provider_constraints=(
            "Requires a local Julia interpreter on PATH.",
        ),
    )

    def __init__(
        self,
        paths: ProjectPaths,
        config: JuliaConfig | None = None,
        *,
        logger: ProjectLogger | None = None,
    ) -> None:
        self.paths = paths
        # Live config (read per access) so a config change (e.g. `interpreter`)
        # takes effect without an MCP restart; an injected config pins the value.
        self._config_override = config
        self.logger = logger or ProjectLogger(paths, process="daemon")

    @property
    def config(self) -> JuliaConfig:
        return self._config_override or JuliaConfig.from_project(self.paths)

    def enabled(self) -> bool:
        return self.config.enabled

    def resolve_interpreter(self) -> str | None:
        """The absolute Julia interpreter path child package probes run under."""
        candidate = project_executable_path(self.config.interpreter, self.paths.root)
        resolved = find_executable(candidate)
        return str(Path(resolved).absolute()) if resolved else None

    def package_present(self, package: str) -> PackagePresence:
        """Declared-in-project-env presence of ``package``.

        Delegates to :func:`julia_project_package_presence` — a ``Project.toml``
        ``[deps]`` read, not an interpreter probe — so "present" means "recorded in
        the project environment" (the reproducibility unit the no-venv decision rests
        on). The interpreter is not consulted; parent availability separately gates
        the child on the executable being resolvable.
        """
        return julia_project_package_presence(self.paths.root, package)

    def install_package_commands(self, package: str) -> list[list[str]] | None:
        """The commands the Install action runs to add ``package`` to the project's
        Julia environment: ``Pkg.add`` under ``--project=<project_root>``.

        Julia is a no-venv capability — packages install into the shared depot but
        the add is recorded in the project ``Project.toml``/``Manifest.toml``
        (reproducible selection; the same ``[deps]`` entry the availability probe
        reads). Julia provisions through its own interpreter, not uv. The package
        name is passed via ``ARGS`` — never interpolated into Julia source — and the
        user's ``startup.jl`` is kept out of the run. ``None`` when the interpreter
        cannot be resolved."""
        interpreter = self.resolve_interpreter()
        if not interpreter:
            return None
        project_root = str(self.paths.root)
        return [[
            interpreter,
            f"--project={project_root}",
            "--startup-file=no",
            "--history-file=no",
            "-e",
            "using Pkg; Pkg.add(ARGS[1])",
            package,
        ]]

    def disabled_readiness_checks(self) -> list[ReadyCheck]:
        return [
            ReadyCheck(
                id="capability_julia_disabled",
                label="Julia",
                status="ready",
                message="Julia capability is disabled for this project.",
            )
        ]

    def host_readiness_checks(self) -> list[ReadyCheck]:
        resolved = self.resolve_interpreter()
        usable = None
        if resolved and not _is_juliaup_launcher(resolved):
            usable = probe_executable_usable(resolved)
        return [
            host_executable_check(
                check_id="capability_julia_executable",
                label="Julia interpreter",
                name=self.config.interpreter,
                resolved=resolved,
                usable=usable,
                install_hint="Install Julia, or set the interpreter in Settings → Capabilities.",
                named=NamedExecutable.from_project(self.config.interpreter, self.paths.root),
                unusable_remedy=(
                    "Repair the Julia install, or point the interpreter at a "
                    "working one in Settings → Capabilities."
                ),
            )
        ]

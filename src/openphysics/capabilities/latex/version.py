"""LaTeX capability — detects the engine and drives the compile loop.

The ``cap.latex.*`` MCP surface is server-side: ``new_latex_document`` scaffolds
a paper directory from the bundled skeleton, and ``compile_latex`` runs the
multi-pass pdflatex/bibtex loop with the right flags and returns the parsed log.
The agent never hand-drives the engine — the capability deliberately exposes no
engine name or version, only the tools. There is no ``ComputeBackend``; the
engine runs under ``subprocess`` in the source directory.
"""

from __future__ import annotations

import errno
import hashlib
import math
import os
import re
import shutil
import stat
import subprocess
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Iterator

from openphysics.common import ReadyCheck
from openphysics.errors import OpenPhysicsError
from openphysics.logging import ProjectLogger
from openphysics.oscompat import FileLock, FileLockTimeout, find_executable, project_executable_path
from openphysics.oscompat.regular_files import ABSENT_ERRNOS, NotRegularFileError, open_regular_file, path_kind
from openphysics.project import DEFAULT_CONFIG, ProjectPaths

from ..base import (
    CapabilityDefinition,
    CapabilityOverrideDescriptor,
    CapabilityPlugin,
    CapabilityTool,
    NamedExecutable,
    coerce_command,
    effective_operating_mode,
    host_executable_check,
    inspection_reason,
    normalize_operating_mode,
    probe_executable_usable,
    resolve_with_override,
)
from .log_check import is_clean, parse_log, unwrap_log


_SUPPORTED_LATEX_ENGINES: tuple[str, ...] = ("pdflatex", "xelatex", "lualatex")

# Plain-TeX papers compile under the plain format, not a LaTeX one. `pdftex` is
# the engine every TeX install ships for it, beside the LaTeX engines.
_PLAIN_TEX_ENGINE = "pdftex"


def _latex_defaults() -> dict[str, Any]:
    return dict(DEFAULT_CONFIG["capabilities"]["latex"])


# A document's name is one folder name and a TeX job name: ASCII letters,
# digits and `_ + - . , =`, the characters arXiv takes in a file name. It leads
# with a letter or a digit, so never with `-`, which the engine would read as
# an option, and it never ends in `.`, which a folder's name on Windows cannot.
_DOCUMENT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_+.,=-]*")
_DOCUMENT_NAME_MAX_LENGTH = 64

# Names Windows reserves for devices in every folder, with any extension: the
# part of a name before its first `.`, case-folded, is compared with them.
_WINDOWS_DEVICE_NAMES = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{digit}" for digit in range(10)),
        *(f"lpt{digit}" for digit in range(10)),
    }
)

# The marker that holds an empty folder of the skeleton in git and in the wheel.
_SKELETON_MARKER = ".gitkeep"


@dataclass(frozen=True, slots=True)
class _DocumentPlan:
    """What one ``new_document`` call writes, decided before it writes."""

    argument: str
    name: str | None
    skeleton: Path
    folder: Path
    tex: Path
    copies: tuple[str, ...]
    # The missing folders above a named document's own, deepest first: the
    # ones its parent ``mkdir`` creates and a failed copy removes again.
    created_above: tuple[Path, ...]
    text: str
    bibliography: str


def _entries_by_folded_name(folder: Path) -> dict[str, str]:
    """The entries of ``folder`` by case-folded name, a dangling link included."""
    held: dict[str, str] = {}
    for entry in sorted(os.listdir(folder)):
        held.setdefault(entry.casefold(), entry)
    return held


def _name_taken_message(path: str, entry: str) -> str:
    return (
        f"{path!r} already holds {entry!r}; a name has to differ from every "
        "entry there by more than its case."
    )


def _copy_skeleton_directory(source: Path, dest: Path) -> None:
    """Copy the contents into a new directory using ordinary creation modes."""
    for name in os.listdir(source):
        if name == _SKELETON_MARKER:
            continue
        child = source / name
        target = dest / name
        if os.path.isdir(child):
            target.mkdir()
            _copy_skeleton_directory(child, target)
        else:
            shutil.copyfile(child, target)


def _copy_skeleton_entry(source: Path, dest: Path) -> None:
    """Copy one top-level skeleton entry whole, or leave ``dest`` as it is.

    ``dest`` is created exclusively, so an entry of that name that appeared
    after the call decided, a link included, is left alone. An entry this call
    created and could not finish is removed again: it is whole or absent.
    """
    if os.path.isdir(source):
        try:
            os.mkdir(dest)
        except FileExistsError:
            return
        try:
            _copy_skeleton_directory(source, dest)
        except BaseException:
            shutil.rmtree(dest, ignore_errors=True)
            raise
        return
    with open(source, "rb") as reader:
        try:
            writer = open(dest, "xb")
        except FileExistsError:
            return
        try:
            with writer:
                shutil.copyfileobj(reader, writer)
        except BaseException:
            dest.unlink(missing_ok=True)
            raise


def _write_new_text(path: Path, text: str) -> None:
    """Write ``text`` to a file that must not exist yet, a link included."""
    handle = open(path, "x", encoding="utf-8")
    try:
        with handle:
            handle.write(text)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


@dataclass(slots=True)
class LatexConfig:
    enabled: bool = True
    engine: str = "pdflatex"
    operating_mode: str = "auto"
    latex_path: str | None = None
    latex_command: list[str] | None = None
    compile_timeout: int = 120
    plain_tex_engine_path: str | None = None

    @classmethod
    def from_project(cls, paths: ProjectPaths) -> "LatexConfig":
        raw = _latex_defaults()
        raw.update(paths.load_config().get("capabilities", {}).get("latex", {}))
        plain_engine = raw.get("plain_tex_engine_path")
        return cls(
            enabled=bool(raw.get("enabled", True)),
            engine=str(raw.get("engine", "pdflatex")),
            operating_mode=normalize_operating_mode(raw.get("operating_mode")),
            latex_path=raw.get("latex_path"),
            latex_command=coerce_command(raw.get("latex_command")),
            compile_timeout=int(raw.get("compile_timeout", 120)),
            plain_tex_engine_path=str(plain_engine) if plain_engine else None,
        )

    def effective_mode(self) -> tuple[str, str | None]:
        """Return the operating mode in force, plus any degradation warning."""
        return effective_operating_mode(
            self.operating_mode, path=self.latex_path, command=self.latex_command
        )


class LatexCapability(CapabilityPlugin):
    """Built-in LaTeX capability wrapper.

    The ``cap.latex.*`` tool surface is server-side: ``compile_latex`` runs the
    multi-pass compile loop (engine + bibtex, the correct flags) and returns the
    parsed log, and ``new_latex_document`` scaffolds a paper directory from the
    bundled skeleton. The daemon owns the engine invocation so the agent never
    hand-drives ``pdflatex`` through Bash.
    """

    definition = CapabilityDefinition(
        capability_id="latex",
        display_name="LaTeX",
        description="Compile LaTeX and render math with a TeX engine or a routing command.",
        tool_surface=(
            CapabilityTool(
                name="compile_latex",
                description=(
                    "Compile a project ``.tex`` through the multi-pass "
                    "pdflatex/bibtex loop and return the parsed log (errors, "
                    "unresolved refs/cites, warnings, bad boxes). A plain-TeX "
                    "source compiles under pdftex instead. Success keeps the PDF "
                    "and clears auxiliary files. The run's log is kept on failure "
                    "or when it reports warnings or bad boxes."
                ),
                surface="mcp",
            ),
            CapabilityTool(
                name="new_latex_document",
                description=(
                    "Scaffold a LaTeX document in a project-relative folder, "
                    "under its own name where one is given, from the "
                    "OpenPhysics house-style template, with the consolidated "
                    "``references.bib`` wired in."
                ),
                surface="mcp",
            ),
        ),
        instruction_blocks=(),
        provider_constraints=(
            "Requires a runnable LaTeX engine or a routing command.",
        ),
        override=CapabilityOverrideDescriptor(
            path_key="latex_path",
            command_key="latex_command",
            binary_label="LaTeX engine binary",
        ),
    )

    def __init__(
        self,
        paths: ProjectPaths,
        config: LatexConfig | None = None,
        *,
        logger: ProjectLogger | None = None,
    ) -> None:
        self.paths = paths
        # Live config (read per access) so a config change (engine, timeout,
        # latex_path/command) takes effect without an MCP restart; an injected
        # config pins the value.
        self._config_override = config
        self.logger = logger or ProjectLogger(paths, process="daemon")

    @property
    def config(self) -> LatexConfig:
        return self._config_override or LatexConfig.from_project(self.paths)

    def enabled(self) -> bool:
        return self.config.enabled

    def disabled_readiness_checks(self) -> list[ReadyCheck]:
        return [
            ReadyCheck(
                id="capability_latex_disabled",
                label="LaTeX",
                status="ready",
                message="LaTeX capability is disabled for this project.",
            )
        ]

    def host_readiness_checks(self) -> list[ReadyCheck]:
        mode, mode_warning = self.config.effective_mode()
        engine = self.config.engine
        if mode == "auto":
            engine = os.path.basename(engine)
            if os.name == "nt" and engine.lower().endswith(".exe"):
                engine = engine[:-4].lower()
        if engine not in _SUPPORTED_LATEX_ENGINES:
            return [
                ReadyCheck(
                    id="capability_latex_engine_unsupported",
                    label="LaTeX engine",
                    status="warning",
                    message=(
                        f"Configured engine {self.config.engine!r} is not supported. "
                        f"Choose one of: {', '.join(_SUPPORTED_LATEX_ENGINES)}."
                    ),
                )
            ]

        resolved = self.resolve_executable()
        # `<engine> --version` is a deterministic, side-effect-free read, so the
        # engine answers "and it runs" rather than only "it exists" — but only
        # under a *local* engine. In `script` mode `argv[0]` is the user's
        # routing command and running it would cost a round trip to whatever it
        # fronts on every readiness poll, so script mode reports ready when
        # argv[0] resolves and probes no further. Respecting
        # the override means probing what it selected, and not probing when the
        # contract says the check stops at resolution.
        checks = [
            host_executable_check(
                check_id="capability_latex_executable",
                label="LaTeX engine",
                name=self.config.engine,
                resolved=resolved,
                usable=(
                    probe_executable_usable(resolved)
                    if resolved and mode != "script"
                    else None
                ),
                install_hint=(
                    "Set a binary path or routing command in Settings → Capabilities, "
                    "or install TeX Live."
                ),
                unusable_remedy=(
                    "Repair the TeX install, or set a working binary path or "
                    "routing command in Settings → Capabilities."
                ),
                named=self._named_engine(mode),
            )
        ]
        if mode_warning:
            checks.append(
                ReadyCheck(
                    id="capability_latex_operating_mode",
                    label="LaTeX operating mode",
                    status="warning",
                    message=mode_warning,
                )
            )
        if mode == "script":
            checks.append(
                ReadyCheck(
                    id="capability_latex_sandbox",
                    label="LaTeX shell-escape",
                    status="warning",
                    message=(
                        "-no-shell-escape is passed to the custom command, but enforcement "
                        "is delegated to it."
                    ),
                )
            )
        return checks

    def _named_engine(self, mode: str) -> NamedExecutable | None:
        """The configured executable value read by the effective mode."""
        if mode == "binary":
            return NamedExecutable.from_project(str(self.config.latex_path), self.paths.root, explicit=True)
        if mode == "script":
            command = self.config.latex_command or []
            return NamedExecutable.from_project(command[0], self.paths.root) if command else None
        return NamedExecutable.from_project(self.config.engine, self.paths.root)

    def resolve_executable(self) -> str | None:
        """Resolve the engine using the effective operating-mode override.

        ``auto`` resolves the configured engine path or name, ``binary`` uses the
        explicit override, and ``script`` resolves the routing command's ``argv[0]``.
        """
        config = self.config
        mode, _ = config.effective_mode()
        root = self.paths.root
        return resolve_with_override(
            mode=mode,
            command=config.latex_command,
            binary_resolver=lambda: find_executable(
                config.engine,
                explicit_path=project_executable_path(config.latex_path or "", root, explicit=True),
            ),
            auto_resolver=lambda: find_executable(project_executable_path(config.engine, root)),
            project_root=root,
        )

    def resolve_plain_tex_engine(self) -> str | None:
        """Resolve ``pdftex``, the engine plain-TeX papers compile under.

        `capabilities.latex.plain_tex_engine_path` is an explicit path, so it
        wins and fails closed — the resolution rule every executable in this
        codebase follows (`oscompat.find_executable`). A user who names a
        binary means that binary; silently preferring a different one found on
        PATH would make the setting unreachable on exactly the hosts that have
        a `pdftex` to find.

        Discovered otherwise, in order:

        1. the configured LaTeX engine's own bindir — a TeX install ships
           `pdftex` beside `pdflatex`, so the engine the project already
           resolved names the toolchain the user means;
        2. `pdftex` on PATH.

        Step 1 applies only under the `auto` and `binary` operating modes. Under
        `script` the resolved executable is the user's routing command, which
        fronts a toolchain elsewhere and has no bindir worth a sibling lookup;
        plain-TeX work is not routed through the override command in this
        version, so a script-mode project resolves through PATH or not at all.
        """
        configured = self.config.plain_tex_engine_path
        if configured:
            return find_executable(
                _PLAIN_TEX_ENGINE,
                explicit_path=project_executable_path(configured, self.paths.root, explicit=True),
            )
        mode, _ = self.config.effective_mode()
        if mode != "script":
            resolved = self.resolve_executable()
            if resolved:
                sibling = Path(resolved).parent / _PLAIN_TEX_ENGINE
                if os.path.isfile(sibling):
                    return str(sibling)
        resolved = find_executable(_PLAIN_TEX_ENGINE)
        return str(Path(resolved).absolute()) if resolved else None

    def plain_tex_engine_not_inspected(self) -> tuple[str, str] | None:
        """``(path, reason)`` where ``capabilities.latex.plain_tex_engine_path``
        is set and its expansion could not be inspected, else ``None``: the
        path as configured, and the reason the system gave."""
        configured = self.config.plain_tex_engine_path
        if not configured:
            return None
        candidate = project_executable_path(configured, self.paths.root, explicit=True)
        error = path_kind(candidate).error
        if error is None:
            return None
        return configured, inspection_reason(error)

    def engine_argv(self) -> list[str] | None:
        """The full engine invocation prefix, or ``None`` when unresolvable.

        ``resolve_executable`` answers the single path readiness and host-screening
        key on; the *invocation* is the whole command vector. A multi-token routing
        command (``["ssh", "host", "pdflatex"]``) must reach the engine intact —
        the override contract is
        ``[*<user command tokens>, *<the flags OpenPhysics would pass the engine>]``
        so the tokens after ``argv[0]``
        are carried here rather than dropped. In ``auto``/``binary`` mode the vector
        is just the resolved binary.
        """
        resolved = self.resolve_executable()
        if resolved is None:
            return None
        mode, _ = self.config.effective_mode()
        if mode == "script":
            return [resolved, *list(self.config.latex_command or [])[1:]]
        return [resolved]

    _COMPILE_FLAGS = ("-interaction=nonstopmode", "-no-shell-escape")
    # The `.log` is deliberately absent: it is the only file that attributes a
    # reported bad box or warning to a source file and line, and the parsed
    # report the tool returns carries neither. It gets its own conditional at
    # the success branch below.
    _AUX_SUFFIXES = (
        ".aux",
        ".bbl",
        ".blg",
        ".out",
        ".toc",
        ".fls",
        ".fdb_latexmk",
    )
    _MAX_PASSES = 4

    def compile(self, path: str) -> dict[str, Any]:
        """Compile a project ``.tex`` and return a structured result.

        The file's TeX format decides the engine. A LaTeX source runs the
        configured LaTeX engine; a plain-TeX source runs `pdftex` under the
        plain format, with harvmac's page-size prompt answered ahead of time.
        A source that is neither is refused by name — compiling an
        unclassifiable file as LaTeX produces a wall of errors about the wrong
        format, which reads as a broken document rather than a misrouted one.

        Runs the engine in the source directory with ``-no-shell-escape`` and
        clears the previous log before each engine pass. BibTeX needs a readable
        auxiliary file that names readable databases. The engine runs at most
        four passes. Success requires exit status zero on the last pass, a PDF
        on disk, and a clean log from that pass that reports writing the PDF.
        Success clears aux artifacts and retains the log if it carries warnings
        or bad boxes. Failure preserves an earlier PDF and leaves the failed
        pass's log, if it wrote one.
        """
        from openphysics.errors import NotFoundError, ValidationError

        from .tex_format import LATEX, PLAIN_TEX, classify_source

        tex = self._resolve_under_root(path)
        if tex.suffix != ".tex":
            raise ValidationError(f"compile path {path!r} must end in .tex.")
        found = path_kind(tex)
        if found.error is not None:
            raise OpenPhysicsError(
                f"The .tex file at {path!r} could not be accessed "
                f"({inspection_reason(found.error)})."
            )
        if not found.is_file:
            raise NotFoundError(f"No .tex file at {path!r}.")

        try:
            source = tex.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            if exc.errno in ABSENT_ERRNOS:
                raise NotFoundError(f"No .tex file at {path!r}.") from exc
            raise OpenPhysicsError(
                f"The .tex file at {path!r} could not be accessed ({inspection_reason(exc)})."
            ) from exc
        tex_format = classify_source(source)
        notes: list[str] = []
        prelude: str | None = None
        if tex_format == LATEX:
            engine_argv = self.engine_argv()
            if engine_argv is None:
                return {"ok": False, "error": "engine_not_found"}
            engine_name = self.config.engine
        elif tex_format == PLAIN_TEX:
            engine = self.resolve_plain_tex_engine()
            if engine is None:
                return {
                    "ok": False,
                    "error": "plain_tex_engine_not_found",
                    "detail": self._plain_tex_engine_hint(),
                }
            engine_argv = [engine]
            engine_name = _PLAIN_TEX_ENGINE
        else:
            return {
                "ok": False,
                "error": "unsupported_format",
                "detail": (
                    f"{path} is neither a LaTeX document nor a plain-TeX one, so "
                    "there is no engine to compile it with. A LaTeX document "
                    "declares \\documentclass (or \\documentstyle) and opens "
                    "\\begin{document}; a plain-TeX one uses TeX's own "
                    "primitives and ends with \\bye. If this file is meant to be "
                    "\\input by another, compile that one instead."
                ),
            }
        workdir = tex.parent
        base = tex.stem
        aux = workdir / f"{base}.aux"
        log = workdir / f"{base}.log"
        pdf = workdir / f"{base}.pdf"
        engine_cmd = [*engine_argv, *self._COMPILE_FLAGS]
        env = self._compile_env(workdir)
        passes = 0

        def run(cmd: list[str]) -> int:
            # Capability tools run in a stdio MCP server. TeX/BibTeX must see
            # EOF, never the server's long-lived JSON-RPC input pipe.
            return subprocess.run(
                cmd,
                cwd=str(workdir),
                timeout=self.config.compile_timeout,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                env=env,
            ).returncode

        exit_status = 0

        def engine_pass() -> tuple[dict[str, Any], str]:
            nonlocal passes, exit_status
            self._clear_previous_log(log)
            exit_status = run(engine_cmd)
            passes += 1
            return self._read_report(log)

        def compile_passes(prelude_skipped: bool) -> dict[str, Any]:
            try:
                report, log_text = engine_pass()
                if self._should_run_bibtex(aux, workdir, notes):
                    bibtex = find_executable("bibtex")
                    if bibtex is None:
                        notes.append("bibtex not found on PATH — citations left unresolved.")
                    else:
                        bib_status = run([str(Path(bibtex).absolute()), base])
                        if bib_status:
                            notes.append(f"BibTeX exited with status {bib_status}.")
                            return self._failure(
                                {"engine": engine_name, "passes": passes, "report": report}, log, notes
                            )
                        report, log_text = engine_pass()
                while report["rerun_advised"] and passes < self._MAX_PASSES:
                    report, log_text = engine_pass()

                verdict = {"engine": engine_name, "passes": passes, "report": report}
                if exit_status:
                    notes.append(f"The TeX engine exited with status {exit_status}.")
                elif is_clean(report):
                    if not self._log_reports_pdf(log_text, pdf):
                        notes.append(f"The LaTeX run did not report writing {self._rel(pdf)!r}.")
                    elif not os.path.isfile(pdf):
                        notes.append(f"The LaTeX run left no PDF at {self._rel(pdf)!r}.")
                    else:
                        self._clean_aux(workdir, base)
                        result = {"ok": True, **verdict, "pdf": self._rel(pdf)}
                        if report["bad_boxes"] or report["other_warnings"]:
                            result["log_path"] = self._rel(log)
                        else:
                            self._discard(log)
                        return result
                interactive = self._interactive_stop(log_text, prelude_skipped=prelude_skipped)
                if interactive is not None:
                    verdict["error"] = "interactive_prompt"
                    verdict["detail"] = interactive
                return self._failure(verdict, log, notes)
            except subprocess.TimeoutExpired:
                return self._failure({"error": "timeout", "passes": passes}, log, notes)
            except OpenPhysicsError as exc:
                notes.append(str(exc))
                return self._failure({"engine": engine_name, "passes": passes}, log, notes)

        key = hashlib.sha256(os.fsencode(os.path.normcase(self._rel(pdf)))).hexdigest()
        recovery = self.paths.latex_compile_dir / key
        backup = recovery / "previous.pdf"
        staged_restore = pdf.with_name(f".openphysics-pdf-{key}.tmp")
        restore_marker = recovery / "restore-pending"
        with ExitStack() as compile_scope:
            try:
                compile_scope.enter_context(self._compile_lock(recovery, notes))
            except FileLockTimeout:
                return {"ok": False, "notes": ["Another LaTeX compile is still running for this paper."]}
            except OSError as exc:
                if path_kind(pdf).exists or path_kind(backup).exists:
                    return {"ok": False, "notes": [
                        f"The LaTeX recovery files could not be accessed ({inspection_reason(exc)})."
                    ]}
                backup = None

            original_pdf = None
            if backup is not None:
                try:
                    pending = backup.with_name("pending.pdf")
                    self._discard_pdf_backup(pending)
                    if os.path.isfile(restore_marker):
                        self._discard_pdf_backup(staged_restore)
                        restore_marker.unlink()
                    stored = path_kind(backup, follow_symlinks=False)
                    if stored.error is not None:
                        raise stored.error
                    if stored.exists and not stored.is_file:
                        raise NotRegularFileError(errno.EINVAL, "not a regular file", backup)
                    if not stored.exists:
                        current = path_kind(pdf)
                        if current.error is not None:
                            raise current.error
                        if current.is_file:
                            original_pdf = os.stat(pdf)
                            try:
                                shutil.copy2(pdf, pending)
                                os.replace(pending, backup)
                            except OSError:
                                self._discard_recovery_file(pending, notes)
                                raise
                        else:
                            backup = None
                except OSError as exc:
                    notes.append(
                        f"The previous PDF at {self._rel(pdf)!r} could not be preserved "
                        f"({inspection_reason(exc)})."
                    )
                    return self._failure({"engine": engine_name, "passes": passes}, log, notes)

            if tex_format == PLAIN_TEX:
                prelude = self._write_plain_tex_prelude(tex, source, key, notes)
            if prelude is not None:
                # The prelude comes first, so the job name must come from the paper.
                engine_cmd.extend([f"-jobname={base}", rf"\input{{{prelude}}}\input{{{tex.name}}}"])
            else:
                engine_cmd.append(tex.name)

            result = None
            try:
                result = compile_passes(bool(notes))
            finally:
                try:
                    if backup is not None:
                        try:
                            if (result is None or not result["ok"]) and not self._same_pdf(pdf, original_pdf):
                                self._restore_pdf(backup, pdf, staged_restore, restore_marker)
                        except OSError as exc:
                            if result is not None:
                                location = backup.relative_to(self.paths.root).as_posix()
                                notes.append(
                                    f"The previous PDF at {self._rel(pdf)!r} could not be restored "
                                    f"({inspection_reason(exc)}). The recovery copy was kept at {location!r}."
                                )
                        else:
                            self._discard_recovery_file(backup, notes)
                finally:
                    self._discard_prelude(workdir, prelude)
        if notes:
            result["notes"] = notes
        return result

    @contextmanager
    def _compile_lock(self, recovery: Path, notes: list[str]) -> Iterator[None]:
        recovery.mkdir(mode=0o700, parents=True, exist_ok=True)
        announcement = recovery / "deadline"
        pending = recovery / "deadline.tmp"
        budget = (self._MAX_PASSES + 1) * self.config.compile_timeout
        deadline = time.monotonic() + budget
        lock = FileLock(recovery / "compile.lock", timeout_seconds=0)
        expired = None
        with ExitStack() as scope:
            while True:
                try:
                    scope.enter_context(lock.acquire())
                    break
                except FileLockTimeout:
                    try:
                        holder_deadline = float(announcement.read_text(encoding="ascii"))
                    except (OSError, ValueError):
                        holder_deadline = deadline
                    if not math.isfinite(holder_deadline):
                        holder_deadline = deadline
                    # The lock can be acquired by another process just before
                    # it publishes its deadline. Confirm an expired one on the
                    # next attempt.
                    overdue = time.monotonic() >= holder_deadline
                    if overdue and expired == holder_deadline:
                        raise
                    expired = holder_deadline if overdue else None
                    time.sleep(0.01)
            pending.unlink(missing_ok=True)
            with pending.open("x", encoding="ascii") as output:
                output.write(str(time.monotonic() + budget))
            try:
                os.replace(pending, announcement)
            finally:
                pending.unlink(missing_ok=True)
            try:
                yield
            finally:
                self._discard_recovery_file(announcement, notes)

    def _discard_recovery_file(self, path: Path, notes: list[str]) -> None:
        try:
            self._discard_pdf_backup(path)
        except OSError as exc:
            location = path.relative_to(self.paths.root).as_posix()
            notes.append(
                f"The LaTeX recovery file {location!r} could not be removed ({inspection_reason(exc)})."
            )

    @staticmethod
    def _discard_pdf_backup(backup: Path) -> None:
        try:
            backup.unlink(missing_ok=True)
        except PermissionError:
            # copy2 preserves the read-only attribute, which blocks unlink on Windows.
            if os.name != "nt" or os.path.islink(backup) or not os.path.isfile(backup):
                raise
            backup.chmod(stat.S_IWRITE)
            backup.unlink()

    def _restore_pdf(self, backup: Path, pdf: Path, staged: Path, marker: Path) -> None:
        # Publish the restored bytes by rename on the PDF's filesystem.
        if os.path.lexists(staged):
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), staged)
        marker.touch(exist_ok=False)
        created = False
        try:
            with backup.open("rb") as source, staged.open("xb") as destination:
                created = True
                shutil.copyfileobj(source, destination)
            shutil.copystat(backup, staged)
            os.replace(staged, pdf)
        finally:
            if created:
                self._discard_pdf_backup(staged)
            marker.unlink()

    @staticmethod
    def _same_pdf(pdf: Path, original: os.stat_result | None) -> bool:
        try:
            current = os.stat(pdf)
        except OSError:
            return False
        return (
            original is not None
            and os.path.samestat(current, original)
            and current.st_size == original.st_size
            and current.st_mtime_ns == original.st_mtime_ns
            and current.st_ctime_ns == original.st_ctime_ns
        )

    @staticmethod
    def _log_reports_pdf(text: str, pdf: Path) -> bool:
        name = re.escape(pdf.name)
        return re.search(rf'(?m)^Output written on "?(?:\./)?{name}"? \(', unwrap_log(text)) is not None

    def new_document(self, path: str, name: str | None = None) -> dict[str, Any]:
        r"""Scaffold a LaTeX document from the OpenPhysics skeleton.

        ``path`` is the project-relative folder the document lives in, and it
        may exist. Without ``name`` the document is ``<path>/main.tex``: each
        top-level entry of the skeleton is copied whole where ``path`` holds no
        entry of that name and left alone where it does. With ``name`` the
        document is ``<path>/<name>/<name>.tex``, in a folder the call makes,
        holding the whole skeleton. The ``.tex`` file is written last, and its
        ``\bibliography`` line names the consolidated
        ``literature/references`` relative to the document's folder.

        Every refusal is decided before anything is written, and nothing that
        exists is replaced: an entry the call creates is created exclusively,
        so of two calls at once the second meets the refusal. A named copy that
        fails removes the folder it made and the folders above it the call
        created; an unnamed one removes the entry it was copying, so a second
        call completes the document. The skeleton is the project's own at
        ``.openphysics/templates/paper-skeleton`` when that holds a
        ``main.tex``, else the bundled master.
        """
        plan = self._plan_document(path, name)
        self._write_document(plan)
        return {
            "path": self._rel(plan.folder),
            "main": self._rel(plan.tex),
            "bibliography": plan.bibliography,
        }

    def _plan_document(self, path: str, name: str | None) -> "_DocumentPlan":
        """Decide every refusal of ``new_document`` and what it writes."""
        from openphysics.errors import ConflictError, NotFoundError, ValidationError

        target = self._resolve_under_root(path)
        root = Path(os.path.realpath(self.paths.root))
        if target == root:
            raise ValidationError(
                f"{path!r} is the project root; a document needs a folder of its own."
            )
        deepest = target
        while True:
            found = path_kind(deepest)
            if found.error is not None:
                raise self._document_path_error(path, found.error) from found.error
            if found.exists or os.path.islink(deepest):
                break
            deepest = deepest.parent
        if not found.is_dir:
            raise ValidationError(f"{path!r} runs through an entry that is not a folder.")

        if name is not None:
            if (
                not isinstance(name, str)
                or len(name) > _DOCUMENT_NAME_MAX_LENGTH
                or _DOCUMENT_NAME.fullmatch(name) is None
                or name.endswith(".")
            ):
                raise ValidationError(
                    f"name {name!r} must consist of letters, digits and the "
                    "characters '_ + - . , =', start with a letter or a digit, "
                    "not end in '.', and be at most 64 characters long."
                )
            if name.casefold().split(".", 1)[0] in _WINDOWS_DEVICE_NAMES:
                raise ValidationError(f"name {name!r} is a device name on Windows.")

        skeleton = self._skeleton_root()
        if not os.path.isfile(skeleton / "main.tex"):
            raise NotFoundError("OpenPhysics paper skeleton is unavailable.")
        try:
            entries = tuple(
                sorted(entry for entry in os.listdir(skeleton) if entry != _SKELETON_MARKER)
            )
        except OSError as exc:
            if skeleton == self._project_skeleton():
                raise self._skeleton_access_error(skeleton, exc) from exc
            raise
        if name is not None:
            folded_entries = {entry.casefold() for entry in entries}
            if (
                name.casefold() in folded_entries
                or f"{name}.tex".casefold() in folded_entries
            ):
                raise ValidationError(f"name {name!r} is an entry of the document skeleton.")

        try:
            held = _entries_by_folded_name(target) if deepest == target else {}
        except OSError as exc:
            raise self._document_path_error(path, exc) from exc
        copies = tuple(entry for entry in entries if entry != "main.tex")
        if name is None:
            folder = target
            tex = target / "main.tex"
            if "main.tex" in held:
                existing = target / held["main.tex"]
                raise ConflictError(f"Refusing to overwrite existing {self._rel(existing)!r}.")
            copies = tuple(entry for entry in copies if entry.casefold() not in held)
            created_above: tuple[Path, ...] = ()
        else:
            if name.casefold() in held:
                raise ConflictError(_name_taken_message(path, held[name.casefold()]))
            folder = target / name
            tex = folder / f"{name}.tex"
            missing: list[Path] = []
            ancestor = target
            while ancestor != deepest:
                missing.append(ancestor)
                ancestor = ancestor.parent
            created_above = tuple(missing)

        bibliography = os.path.relpath(
            root / self.paths.literature_dir.relative_to(self.paths.root) / "references",
            start=folder,
        ).replace(os.sep, "/")
        for destination in (folder, tex):
            found = path_kind(destination)
            if found.error is not None:
                raise self._document_path_error(self._rel(destination), found.error) from found.error
        try:
            text = (skeleton / "main.tex").read_text(encoding="utf-8")
        except OSError as exc:
            if skeleton == self._project_skeleton():
                raise self._skeleton_access_error(skeleton, exc) from exc
            raise
        self._preflight_skeleton_copies(skeleton, folder, copies)
        return _DocumentPlan(
            argument=path,
            name=name,
            skeleton=skeleton,
            folder=folder,
            tex=tex,
            copies=copies,
            created_above=created_above,
            text=text.replace("<OPENPHYSICS_BIB>", bibliography),
            bibliography=bibliography,
        )

    def _preflight_skeleton_copies(self, skeleton: Path, folder: Path, copies: tuple[str, ...]) -> None:
        pending = [(skeleton / entry, folder / entry) for entry in reversed(copies)]
        while pending:
            source, destination = pending.pop()
            error = path_kind(destination).error
            if error is not None:
                raise self._document_path_error(self._rel(destination), error) from error
            try:
                found = path_kind(source)
                if found.error is not None:
                    raise found.error
                if found.is_dir:
                    with os.scandir(source) as listing:
                        names = sorted(entry.name for entry in listing if entry.name != _SKELETON_MARKER)
                    pending.extend((source / name, destination / name) for name in reversed(names))
                else:
                    handle, _ = open_regular_file(source)
                    with handle:
                        handle.read(1)
            except OSError as exc:
                if skeleton == self._project_skeleton():
                    raise self._skeleton_access_error(source, exc) from exc
                raise self._document_path_error(self._rel(destination), exc) from exc

    def _write_document(self, plan: "_DocumentPlan") -> None:
        """Write what ``_plan_document`` decided, creating and never replacing."""
        from openphysics.errors import ConflictError

        if plan.name is None:
            plan.folder.mkdir(parents=True, exist_ok=True)
            for entry in plan.copies:
                _copy_skeleton_entry(plan.skeleton / entry, plan.folder / entry)
            try:
                _write_new_text(plan.tex, plan.text)
            except FileExistsError:
                raise ConflictError(
                    f"Refusing to overwrite existing {self._rel(plan.tex)!r}."
                ) from None
            return

        parent = plan.folder.parent
        parent.mkdir(parents=True, exist_ok=True)
        try:
            os.mkdir(plan.folder)
        except FileExistsError:
            held = _entries_by_folded_name(parent)
            entry = held.get(plan.folder.name.casefold(), plan.folder.name)
            raise ConflictError(_name_taken_message(plan.argument, entry)) from None
        try:
            for entry in plan.copies:
                _copy_skeleton_entry(plan.skeleton / entry, plan.folder / entry)
            _write_new_text(plan.tex, plan.text)
        except BaseException:
            shutil.rmtree(plan.folder, ignore_errors=True)
            for created in plan.created_above:
                try:
                    os.rmdir(created)
                except OSError:
                    break
            raise

    def _resolve_under_root(self, path: str) -> Path:
        """Resolve a project-relative path, refusing root escapes."""
        from openphysics.errors import ValidationError

        candidate = Path(os.path.realpath(self.paths.root / path))
        try:
            candidate.relative_to(Path(os.path.realpath(self.paths.root)))
        except ValueError as exc:
            raise ValidationError(f"path {path!r} is outside the project root.") from exc
        return candidate

    @staticmethod
    def _document_path_error(path: str, error: OSError) -> OpenPhysicsError:
        return OpenPhysicsError(
            f"The document path {path!r} could not be accessed ({inspection_reason(error)})."
        )

    def _project_skeleton(self) -> Path:
        return self.paths.templates_dir / "paper-skeleton"

    def _skeleton_access_error(self, skeleton: Path, error: OSError) -> OpenPhysicsError:
        path = skeleton.relative_to(self.paths.root).as_posix()
        return OpenPhysicsError(
            f"The paper skeleton at {path!r} could not be accessed ({inspection_reason(error)})."
        )

    def _skeleton_root(self) -> Path:
        """Paper-skeleton source: project-local override, else bundled master."""
        override = self._project_skeleton()
        found = path_kind(override / "main.tex")
        if found.error is not None:
            raise self._skeleton_access_error(override, found.error) from found.error
        if found.is_file:
            return override
        from openphysics.skills.roots import builtin_root

        return builtin_root("templates")[0] / "paper-skeleton"

    def _compile_env(self, workdir: Path) -> dict[str, str]:
        """Process env for the engine: the bundled ``bst/`` and the vendored tree.

        The two pull in opposite directions, deliberately. The bundled ``bst/``
        is *prepended*: it carries the styles OpenPhysics's own paper skeleton
        is written against, and those must be the ones a project compiles with.
        The vendored TeX tree is *appended*, behind the default-expansion
        marker: it exists only to rescue a source that needs a file the user
        does not have, and a user's own copy of that file must win.
        """
        from openphysics.capabilities.child_env import child_environment
        from openphysics.capabilities.tex_inputs import apply_texinputs
        from openphysics.skills.roots import builtin_root

        env = child_environment()
        bst = builtin_root("templates")[0] / "bst"
        if os.path.isdir(bst):
            env["BSTINPUTS"] = f"{bst}{os.pathsep}{env.get('BSTINPUTS', '')}"
        return apply_texinputs(env, workdir)

    _PLAIN_TEX_PRELUDE_STEM = "openphysics-plain-prelude"

    def _write_plain_tex_prelude(self, tex: Path, text: str, key: str, notes: list[str]) -> str | None:
        r"""Write the plain-TeX compile prelude beside ``tex``; return its stem.

        harvmac asks the terminal `big or little (b/l)?` through `\read-1`, and
        under `-interaction=nonstopmode` a terminal read is fatal however stdin
        is arranged — nonstopmode forbids terminal reads outright. The prelude
        answers the question before it is asked. A source that does not load
        harvmac needs no prelude at all.
        """
        from openphysics.capabilities.literature.plain_tex_probe import (
            source_loads_harvmac,
        )

        if not source_loads_harvmac(text):
            return None
        stem = f"{self._PLAIN_TEX_PRELUDE_STEM}-{key}"
        prelude = tex.parent / f"{stem}.tex"
        try:
            found = path_kind(prelude)
            if found.error is not None:
                raise found.error
            _write_new_text(
                prelude,
                "% --- OpenPhysics plain-TeX compile prelude (auto-generated) ---\n"
                "\\catcode`\\@=11\n"
                "\\def\\read-1 to\\answ{\\global\\def\\answ{b }}\n"
                "\\catcode`\\@=12\n",
            )
        except FileExistsError:
            notes.append(
                f"OpenPhysics skipped the plain-TeX prelude because {self._rel(prelude)!r} already exists."
            )
            return None
        except OSError as exc:
            notes.append(
                f"OpenPhysics skipped the plain-TeX prelude because {self._rel(prelude)!r} "
                f"could not be accessed ({inspection_reason(exc)})."
            )
            return None
        return stem

    def _discard_prelude(self, workdir: Path, prelude: str | None) -> None:
        if prelude is None:
            return
        try:
            (workdir / f"{prelude}.tex").unlink()
        except FileNotFoundError:
            pass

    def _plain_tex_engine_hint(self) -> str:
        """Why no plain-TeX engine was found, and what would supply one."""
        not_inspected = self.plain_tex_engine_not_inspected()
        if not_inspected is not None:
            path, reason = not_inspected
            return (
                "This document is plain TeX, which compiles under pdftex rather "
                "than a LaTeX engine, and the pdftex named by "
                f"capabilities.latex.plain_tex_engine_path, {path}, could not be "
                f"accessed ({reason})."
            )
        mode, _ = self.config.effective_mode()
        if mode == "script":
            return (
                "This document is plain TeX, which compiles under pdftex rather "
                "than a LaTeX engine. The LaTeX capability is in script mode, "
                "and OpenPhysics does not route plain-TeX work through a custom "
                "routing command: it needs a local pdftex. Install one, or name "
                "it with capabilities.latex.plain_tex_engine_path in the project "
                "config."
            )
        return (
            "This document is plain TeX, which compiles under pdftex rather than "
            "a LaTeX engine, and no pdftex was found beside the configured engine "
            "or on PATH. A full TeX Live install ships one; otherwise name it "
            "with capabilities.latex.plain_tex_engine_path in the project config."
        )

    def _interactive_stop(self, text: str, *, prelude_skipped: bool) -> str | None:
        r"""The diagnostic for a compile that stopped at a prompt, or ``None``.

        A TeX child never has a terminal: its stdin is closed so that a prompt
        is a deterministic stop rather than a hang. The cost is that the stop
        reads like an ordinary error in the log, and the remedy is nothing like
        one — no edit to the document fixes it.
        """
        from openphysics.capabilities.literature.plain_tex_probe import (
            log_shows_interactive_stop,
        )

        if not log_shows_interactive_stop(text):
            return None
        if prelude_skipped:
            return "TeX stopped at an interactive prompt. A TeX child has no terminal to answer from."
        return (
            "TeX stopped at an interactive prompt. OpenPhysics answers harvmac's "
            "own page-size prompt ahead of the compile, but this source asks "
            "something else, and a TeX child never has a terminal to answer "
            "from. Give the question a fixed answer in the source itself."
        )

    def _rel(self, path: Path) -> str:
        return str(path.relative_to(Path(os.path.realpath(self.paths.root))))

    def _open_log(self, log: Path) -> BinaryIO | None:
        try:
            return open_regular_file(log)[0]
        except OSError as exc:
            if isinstance(exc, NotRegularFileError) or (
                exc.errno in ABSENT_ERRNOS and os.path.islink(log)
            ):
                raise OpenPhysicsError(f"The compile log at {self._rel(log)!r} is not a regular file.") from exc
            if exc.errno in ABSENT_ERRNOS:
                return None
            raise self._log_access_error(log, exc) from exc

    def _log_access_error(self, log: Path, error: OSError) -> OpenPhysicsError:
        return OpenPhysicsError(
            f"The compile log at {self._rel(log)!r} could not be accessed ({inspection_reason(error)})."
        )

    def _clear_previous_log(self, log: Path) -> None:
        handle = self._open_log(log)
        if handle is None:
            return
        handle.close()
        try:
            self._discard(log)
        except OSError as exc:
            raise self._log_access_error(log, exc) from exc

    def _read_report(self, log: Path) -> tuple[dict[str, Any], str]:
        handle = self._open_log(log)
        if handle is None:
            raise OpenPhysicsError(
                f"The LaTeX run left no log at {self._rel(log)!r}."
            )
        try:
            with handle:
                text = handle.read().decode("utf-8", errors="replace")
        except OSError as exc:
            raise self._log_access_error(log, exc) from exc
        return parse_log(text), text

    def _should_run_bibtex(self, aux: Path, workdir: Path, notes: list[str]) -> bool:
        """Run bibtex only when the aux cites a database that actually exists.

        A fresh project has no ``references.bib`` until the first paper lands,
        so a missing database is a skip-with-note, never a hard failure.
        """
        try:
            handle, _ = open_regular_file(aux)
            with handle:
                aux_text = handle.read().decode("utf-8", errors="replace")
        except OSError as exc:
            if exc.errno not in ABSENT_ERRNOS and not isinstance(exc, NotRegularFileError):
                notes.append(
                    f"OpenPhysics skipped BibTeX because {aux.name!r} could not be accessed "
                    f"({inspection_reason(exc)})."
                )
            return False
        databases = re.findall(r"\\bibdata\{([^}]*)\}", aux_text)
        names = [n.strip() for group in databases for n in group.split(",") if n.strip()]
        if not names:
            return False
        missing: list[str] = []
        inaccessible = False
        for name in sorted(set(names)):
            bib = workdir / (name if name.endswith(".bib") else f"{name}.bib")
            try:
                handle, _ = open_regular_file(bib)
                with handle:
                    handle.read(1)
            except OSError as exc:
                if exc.errno in ABSENT_ERRNOS or isinstance(exc, NotRegularFileError):
                    missing.append(name)
                else:
                    inaccessible = True
                    notes.append(
                        f"OpenPhysics skipped BibTeX because {os.path.relpath(bib, workdir)!r} "
                        f"could not be accessed ({inspection_reason(exc)})."
                    )
        if missing:
            notes.append(
                "bibliography skipped: database not found (" + ", ".join(sorted(missing)) + ")."
            )
        return not (missing or inaccessible)

    def _clean_aux(self, workdir: Path, base: str) -> None:
        for suffix in self._AUX_SUFFIXES:
            self._discard(workdir / f"{base}{suffix}")

    @staticmethod
    def _discard(path: Path) -> None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass

    def _failure(
        self, result: dict[str, Any], log: Path, notes: list[str]
    ) -> dict[str, Any]:
        result["ok"] = False
        if os.path.isfile(log):
            result["log_path"] = self._rel(log)
        if notes:
            result["notes"] = notes
        return result

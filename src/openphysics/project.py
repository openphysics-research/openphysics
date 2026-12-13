"""Project path and config helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

# Stable seed UID for the bootstrap main staff member. Using a fixed UUID makes
# the default config deterministic across fresh-project initializations and
# avoids spurious diff churn in tests that compare config snapshots; the user
# is free to delete and recreate the entry, which generates a new UID.
_BOOTSTRAP_MAIN_UID = "00000000-0000-4000-8000-000000000001"

from . import global_config
from .config_cascade import (
    alias_legacy_workflow_keys,
    deep_diff,
    deep_merge_layers,
    resolve_with_provenance,
    strip_legacy_workflow_keys,
)
from .oscompat import FileLock, expand_user
from .errors import InstallInProgressError
from .vocab import (
    KNOWLEDGE_SOURCE_STRICTNESS,
    PROVIDER,
    VERDICT,
)


# Default staff roster. The Orchestrator and Assistant are seeded on one merged
# main member — the joint-AO default. (Split-AO is the same two roles on two
# separate main members; the dashboard staffing control rewrites between the
# shapes. There is no stored ``mode``.) The merged member's role order matches
# ``rewrite_main_staff("joint")`` (canonical ``_MAIN_ROLE_ORDER``: orchestrator,
# assistant) so a joint init via the wizard and this raw default agree. Every
# author role a default project composes is seeded as its own independent
# subagent so a fresh project can dispatch real work immediately; the four
# critics are induced from their authors by the composer and are never staffed
# directly. The Cartographer is staffed by hand, alongside enabling
# ``capabilities.cartography``.
_DEFAULT_AUTHOR_SUBAGENT_ROLES: tuple[str, ...] = (
    "scout",
    "analyst",
    "digester",
    "calculator",
    "coder",
    "curator",
    "reviewer",
    "editor",
    "writer",
)


def _seed_staff_uid(index: int) -> str:
    """Deterministic seed UID for a default staff member (valid UUIDv4 shape)."""
    return f"00000000-0000-4000-8000-{index:012d}"


_DEFAULT_STAFF: list[dict[str, Any]] = [
    {
        "uid": _BOOTSTRAP_MAIN_UID,
        "slot": "main",
        "enabled": True,
        "roles": ["orchestrator", "assistant"],
        "model": None,
        "effort": None,
    },
    *(
        {
            "uid": _seed_staff_uid(index),
            "slot": "subagent",
            "enabled": True,
            "roles": [role],
            "model": None,
            "effort": None,
        }
        for index, role in enumerate(_DEFAULT_AUTHOR_SUBAGENT_ROLES, start=2)
    ),
]


DEFAULT_CONFIG: dict[str, Any] = {
    "provider": PROVIDER.default,
    # Project content. Empty until the user (or the Assistant on their behalf)
    # sets it. Present here so the generic config path can validate and write
    # them like any other leaf — without an entry, `patch_config` rejects the
    # path outright and the only writer is the dedicated project-content method.
    "research_question": "",
    "conventions": [],
    # True until the bootstrap wizard's Finish Setup flips it. The completion
    # signal is this flag, not `research_question`-presence: the fields are
    # written live during bootstrap, so a value-derived signal would report the
    # wizard finished the moment its first field landed.
    "wizard_active": True,
    "capability_host_screened": False,
    "staff": _DEFAULT_STAFF,
    # Which staffing preset a seeding of the roster began with, once
    # ``service.seed_default_staffing`` has run: the preset id, written before
    # the roster, or "custom" for a roster that was already customized when
    # the seeding first looked at it. None until then. The seeding never runs
    # twice on a project, so a user who later resets every member to inherit
    # keeps that choice.
    "staff_seeded_preset": None,
    # The daemon's per-harness memory of the subagent roster, keyed by provider
    # then by member role-set key over ``model`` / ``effort``. A provider switch
    # saves the outgoing harness's values here and restores the incoming
    # harness's. The flat ``staff[].model`` / ``effort`` values are always the
    # active provider's; this leaf holds the others. Daemon-written: the generic
    # config patch refuses it on both write surfaces.
    "staff_memory": {},
    "integration": {
        "transcript_reading": True,
        "auto_whitelist_tools": True,
        # Set true only when the user records a consent choice with "don't ask
        # again" checked; the first-run wizard shows its consent zone only while
        # this is false.
        "suppress_consent_prompt": False,
        # User-asserted guarantee that the harness dispatches subagents strictly
        # serially. False (the default) is fail-closed: the id-less
        # active-brief path assumes parallel dispatch and refuses to bind a second
        # id-less subagent while one is open. True lets the id-less path supersede
        # a prior open binding (safe only under genuine serial dispatch). Claude
        # Code and Codex are parallel-capable, so it stays false for them; set it
        # true only on a harness you know runs subagents one at a time.
        "serial_dispatch": False,
        # May a subagent install packages beyond the listed capabilities into the
        # project venv (uv pip install / uv run --with)? A reproducibility-discipline
        # knob surfaced in the Calculator/Coder role bundles — not a security
        # boundary (those roles already run arbitrary code through unsandboxed
        # Bash). Default on (permissive): the agent may add and record deps unless
        # the user turns it off.
        "allow_adhoc_dependencies": True,
        # Explicit path to the uv executable (resolve_uv layer 1 — used as-is or
        # not at all, no fall-through when set but missing). Null resolves via the
        # bundled-uv hook then PATH.
        "uv_path": None,
    },
    "capabilities": {
        "mathematica": {
            "enabled": True,
            "operating_mode": "auto",
            "wolframscript_path": None,
            "wolframscript_command": [],
            "trusted_library_dirs": [],
            "sandbox_enabled": True,
            "restricted_symbols": [
                "Run",
                "RunProcess",
                "StartProcess",
                "SystemOpen",
                "CreateFile",
                "CreateTemporary",
                "CreateArchive",
                "ExtractArchive",
                "CreateDirectory",
                "DeleteFile",
                "RenameFile",
                "CopyFile",
                "CopyDirectory",
                "DeleteDirectory",
                "Encode",
                "Save",
                "DumpSave",
                "WriteString",
                "Write",
                "WriteLine",
                "BinaryWrite",
                # ZIP and XLSX exports stop at the guard on J/Link's InstallJava.
                "OpenTemporary",
                "OpenRead",
                "OpenWrite",
                "OpenAppend",
                "Put",
                "PutAppend",
                "Import",
                "Export",
                "ReadString",
                "ReadList",
                "Read",
                "BinaryRead",
                "BinaryReadList",
                "FindList",
                "FilePrint",
                "URLRead",
                "URLFetch",
                "URLExecute",
                "URLDownload",
                "URLSave",
                "CloudGet",
                "CloudPut",
                "CloudImport",
                "CloudExport",
                "SendMail",
                "SocketConnect",
                # The backend enforces process rules even if a saved list omits Run.
                #
                # The filesystem probes `FileNames`, `FileType`, `DirectoryQ`
                # and `FileExistsQ`, and the metadata oracles `Environment`,
                # `GetEnvironment`, `SystemInformation`, `FileByteCount` and
                # `FileDate`, are deliberately NOT here: Wolfram's own code calls
                # them, so rebinding any of them breaks an *allowed* operation.
                # Live-kernel verified: with a probe rebound,
                # `Import[<trusted path>, "Text"]` throws the sandbox tag instead
                # of returning content (WL 14.3; `Import` reaches the probes on
                # its own internal paths, which are under no trusted root), and
                # with `Environment` rebound an `Export` of a plot to PNG, SVG or
                # PDF is refused (WL 13.2). The nine are refused by the source
                # pre-scan instead (`_PRESCAN_ONLY_SYMBOLS`) and are never
                # rebound, whatever this list names. Re-run those checks on a WL
                # version bump.
                "RunThrough",
            ],
            "timeout_seconds": 300,
            "ram_limit_mb": 4096,
            "max_concurrent": 4,
            # Kernels started ahead of demand and held waiting for a payload, so
            # an evaluation skips the kernel start-up. Each pooled kernel serves
            # one evaluation and is then discarded; a replacement is spawned in
            # the background. The pool starts on the first evaluation and is
            # gone `idle_timeout_seconds` after the last one, unless `always_on`
            # keeps it standing. `poll_hz` is how often a waiting kernel checks
            # for its payload.
            "kernel_pool": {
                "enabled": False,
                "always_on": False,
                "count": 4,
                "idle_timeout_seconds": 900,
                "poll_hz": 20,
            },
        },
        "maple": {
            "enabled": True,
            "operating_mode": "auto",
            "maple_path": None,
            "maple_command": [],
            "trusted_library_dirs": [],
            "sandbox_enabled": True,
            "restricted_symbols": [
                "system",
                "ssystem",
                "fopen",
                "writeto",
                "appendto",
                "FileTools",
                "Sockets",
                "HTTP",
                "define_external",
                "Compiler",
            ],
            "timeout_seconds": 60,
            "ram_limit_mb": 4096,
            "max_concurrent": 4,
            # Kernels started ahead of demand and held waiting on stdin, so an
            # evaluation skips the kernel start-up. Each pooled kernel serves one
            # evaluation and is then discarded; a replacement is spawned in the
            # background. The pool starts on the first evaluation and is gone
            # `idle_timeout_seconds` after the last one, unless `always_on` keeps
            # it standing.
            "kernel_pool": {
                "enabled": False,
                "always_on": False,
                "count": 4,
                "idle_timeout_seconds": 900,
                "poll_hz": 20,
            },
        },
        "latex": {
            "enabled": True,
            "engine": "pdflatex",
            "operating_mode": "auto",
            "latex_path": None,
            "latex_command": [],
            "compile_timeout": 120,
            "plain_tex_engine_path": None,
        },
        "python": {
            "enabled": True,
            # An override, not a resolution: the base interpreter the project
            # venv is built from. Null means the backend's own managed CPython.
            "interpreter": None,
        },
        # Child capabilities of python (composed into python.md via
        # composes_capabilities). No own executable — availability is the
        # parent-AND-package-probe join.
        "sympy": {
            "enabled": True,
        },
        "mpmath": {
            "enabled": True,
        },
        "julia": {
            "enabled": True,
            "interpreter": "julia",
        },
        # Child capabilities of julia. Julia is a no-venv capability:
        # packages resolve through the project env (Project.toml [deps]).
        "symbolics": {
            "enabled": True,
        },
        "diffeq": {
            "enabled": True,
        },
        "git": {
            "enabled": True,
            "executable": "git",
            # Committer identity. The flag wins: while it is on the two fields are
            # kept but not applied, and the repo inherits the host's identity.
            # Null fields fall back to the OpenPhysics placeholder.
            "use_global_identity": True,
            "user_name": None,
            "user_email": None,
        },
        "literature": {
            "enabled": True,
            "scholar_enabled": False,
            "default_build_policy": "buildable",
            "user_agent": None,
            "inspire_rate_tokens": 14,
            "arxiv_min_interval_s": 3.0,
            "search_default_limit": 20,
            "citation_result_limit": 100,
            "include_abstracts": False,
            "default_max_authors": 20,
            "max_pdf_pages": 200,
            "request_deadline_s": 30.0,
            "inspire_concurrency": 2,
            "arxiv_concurrency": 1,
            "citation_page_size": 250,
            "citation_max_pages": 4,
            "citation_inter_page_delay_s": 0.2,
            "reachability_ttl_s": 60.0,
            "reachability_failure_ttl_s": 10.0,
            "reachability_timeout_s": 3.0,
            "citation_window": 8,
        },
        "cartography": {
            "enabled": False,
            "suggest_when_unclustered_count_exceeds": 50,
        },
    },
    "workflow": {
        "flag_repair_mode": False,
        "auto_node_edits": False,
        "auto_flag_clearing": False,
        "auto_target": False,
        "auto_guidance": False,
        "full_auto": False,
        "labels_locked": True,
        "make_plan_if_none_present": True,
        "knowledge_source_strictness": KNOWLEDGE_SOURCE_STRICTNESS.default,
        "max_rounds": 4,
        "verdict_threshold": VERDICT.default,
        "review_threshold": VERDICT.default,
    },
    "digester": {
        "notes_enabled": True,
        "emit_prenodes": True,
    },
    "curator": {
        "poke_when_approved_prenodes_exceeds": 10,
    },
    "summaries": {
        # Display caps for subscription / workflow-status summary payloads.
        # Lists are truncated to these caps; each payload also carries the full
        # count, so a renderer can surface overflow above the cap.
        "prenode_queue_display_cap": 25,
        "verification_frontier_display_cap": 10,
        "review_blockers_display_cap": 10,
        "pending_closure_display_cap": 10,
        "flagged_display_cap": 10,
        "recent_delegation_events_display_cap": 10,
        "unclustered_display_cap": 25,
        # Rows per page of the ``graph.get_nodes_by_status``,
        # ``graph.get_topology``, ``target.list_targets`` and
        # ``share.list_contents`` listings; the render points at the next page
        # rather than truncating.
        "nodes_by_status_page_size": 50,
        # Characters of a node's description shown per line of a
        # ``graph.get_subgraph`` walk; the elision names what it dropped and
        # ``graph.get_node`` serves the whole field. A dense cone is hundreds
        # of lines, so the per-line spend is what decides the render's size.
        "subgraph_description_display_cap": 120,
        "context_description_display_cap": 120,
    },
    "search_weights": {},
    "logging": {
        "profile": "diagnostic",
        "max_file_mb": 10,
        "keep_archives": 5,
        "lock_timeout_ms": 250,
        "stderr_cooldown_seconds": 30,
    },
}


# The config cascade (install-default -> user-global -> project) is implemented
# in config_cascade.py + global_config.py; ProjectPaths resolves it below.


def resolve_project_root_path(value: str | Path) -> Path:
    """Resolve a project root explicitly named to the MCP server."""
    return expand_user(value).resolve()


def find_project_root(start: str | Path | None = None) -> Path:
    """Return the project root for the current workspace.

    Two markers make a directory a root: ``.openphysics`` in project mode, and
    ``.openphysics-marker/marker.json`` in authoring mode (which keeps no
    ``.openphysics/`` at all — the same test :attr:`ProjectPaths.authoring_mode`
    applies). The nearest ancestor carrying either one wins, so a root nested
    inside an outer repository resolves to the root, not to the outer
    repository. The first ``.git`` ancestor is the fallback that covers
    initialization, the one moment a project root exists before its marker does;
    the start directory is the fallback when the walk carries neither marker.
    """
    from .authoring_mode import detect_authoring_mode

    current = Path(start or os.getcwd()).resolve()
    git_root: Path | None = None
    for candidate in [current, *current.parents]:
        if (candidate / ".openphysics").is_dir() or detect_authoring_mode(candidate):
            return candidate
        if git_root is None and (candidate / ".git").exists():
            git_root = candidate
    return git_root or current


# Working-directory naming. The shared per-(target, revision) working directory is
# named by the target's label (human-legible), while its identity is carried by a
# hidden stamp file inside it (`comm_tools._resolve_shared_dir`), not by the name —
# so a target rename or a human folder-rename never orphans the work. The record
# directory and the git milestone tag keep the stable `<hexid>` segment (they are
# per-round/immutable and never renamed). All derived mechanically — no LLM.

_WORKING_DIR_SLUG_MAX = 64
_RESERVED_DEVICE_NAMES = frozenset(
    {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def canonical_project_key(root: Path | str) -> str:
    """The canonical spelling of a project root, as both sides hash it.

    ``realpath`` so two spellings of one project agree, and ``normcase``
    because Windows compares paths case-insensitively while a digest cannot.
    This step is inherently platform-specific: the same input canonicalizes
    differently on Linux, macOS, and Windows, so it is checked per platform
    rather than pinned to a constant.
    """

    return os.path.normcase(os.path.realpath(str(root)))


def fingerprint_digest(canonical_key: str, salt: str) -> str:
    """Hash an already-canonical project key under ``salt``.

    Split out from :func:`project_fingerprint` so the cross-language pin can
    fix the digest itself, which is identical everywhere, instead of routing a
    literal path through platform-specific canonicalization.
    """

    return hashlib.sha256(f"{salt}\0{canonical_key}".encode("utf-8")).hexdigest()


def project_fingerprint(root: Path | str, salt: str) -> str:
    """A salted digest identifying a project root without disclosing it.

    ``/health`` is the one unauthenticated daemon route — a client must be able
    to tell "is this daemon mine?" before it holds the token. Publishing the
    absolute path answered that question but also handed the researcher's
    filesystem layout to anything that could reach the port. The digest answers
    the same question for a client that already knows its own root.

    The salt is fresh per response, so a digest cannot be precomputed against a
    dictionary of likely paths. An online guess can still be confirmed one
    request at a time, so this hides the path — it is not a secret.
    """

    return fingerprint_digest(canonical_project_key(root), salt)


def health_payload_identifies(payload: object, root: Path | str) -> bool:
    """Whether a ``/health`` body identifies the daemon serving ``root``.

    The identity half of every client's daemon discovery: the CLI shim and the
    advisory hooks both ask it, so the check lives with the digest it verifies
    rather than being restated per caller. A payload that omits either field, or
    whose digest is computed for another root, does not identify this project.
    """

    if not isinstance(payload, dict):
        return False
    salt = payload.get("fingerprint_salt")
    reported = payload.get("project_fingerprint")
    if not isinstance(salt, str) or not isinstance(reported, str):
        return False
    if not reported.isascii():
        return False
    try:
        expected = project_fingerprint(root, salt)
    except UnicodeEncodeError:
        # A JSON string can contain an unpaired surrogate, which has no UTF-8 digest.
        return False
    return secrets.compare_digest(reported, expected)


def target_dir_faithful_slug(label: str) -> str:
    """A faithful, cross-platform-safe single path segment from a target label.

    Unlike a lossy slug, this sanitizes only genuinely path-unsafe characters, so
    two distinct labels stay distinct directory names (labels are unique among
    live targets). Control chars and ``:<>"|?*/\\`` collapse to ``_``; whitespace
    runs fold to a single ``-``; the result is stripped of leading/trailing
    ``. _-`` (no hidden-dir or trailing-dot/space hazard), length-capped, and
    guarded against Windows reserved device names. Empty input yields ``target``.
    The output is always a safe single segment: no separators, no ``..``, non-empty.
    """
    cleaned = "".join(
        "_" if (ord(ch) < 32 or ch in ':<>"|?*/\\') else ch
        for ch in label.strip()
    )
    cleaned = re.sub(r"\s+", "-", cleaned).strip(". _-")
    if len(cleaned) > _WORKING_DIR_SLUG_MAX:
        cleaned = cleaned[:_WORKING_DIR_SLUG_MAX].strip(". _-")
    if not cleaned:
        return "target"
    if cleaned.split(".", 1)[0].upper() in _RESERVED_DEVICE_NAMES:
        cleaned = f"{cleaned}_"
    return cleaned


def target_dir_id(target_id: str) -> str:
    """The id segment of a record-directory name (and the git milestone tag).

    Strips the conventional ``target-`` prefix so the segment reads ``<hexid>``
    rather than ``target-<hexid>``. A caller-supplied id without that prefix is
    used verbatim; uniqueness rides on the id itself. Used by the immutable
    per-round record directory and the ``target/<hexid>.<rev>`` tag — not by the
    label-named shared working directory.
    """
    return target_id.removeprefix("target-")


def target_working_dir_name(target_id: str, revision: int, label: str) -> str:
    """Per-(target, revision) shared-working-dir name: ``<label-slug>.<rev>``.

    Named by the target label (legible); identity lives in the dir's hidden stamp
    file, so a rename never orphans the work. The revision segment makes each
    target-revision a fresh working tree. The ``target_id`` argument is unused in
    the name (identity is the stamp) but kept in the signature for call-site
    symmetry with the id-anchored record/tag naming.
    """
    return f"{target_dir_faithful_slug(label)}.{int(revision)}"


def record_working_dir_name(
    target_id: str, revision: int, round: int, *, critic: bool
) -> str:
    """Immutable per-round record name: ``<hexid>.<rev>_R<n>`` (``-critic`` sibling).

    No label slug and no global counter: ``(target, revision, round, role)``
    already identifies a per-round record directory uniquely.
    """
    suffix = "-critic" if critic else ""
    return f"{target_dir_id(target_id)}.{int(revision)}_R{round}{suffix}"


# Parsed project override layer behind the settings cascade, keyed by config
# path and stamped with the file's ``(mtime_ns, size)``. A single request
# resolves settings dozens of times; the merge that
# :meth:`ProjectPaths._load_config_unlocked` runs on top still builds a fresh
# structure per call, so what a caller receives is unchanged. The user-global
# layer stays uncached — it is written from paths that cannot reach this
# invalidation, and reading it is one stat on the common absent-file case.
_CONFIG_LAYER_CACHE: dict[str, tuple[tuple[int, int] | None, dict[str, Any]]] = {}
_CONFIG_LAYER_CACHE_LOCK = threading.Lock()


def _file_stamp(path: Path) -> tuple[int, int] | None:
    """``(mtime_ns, size)`` for ``path``, or ``None`` when it does not exist."""
    try:
        stat = path.stat()
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


def invalidate_config_layer_cache() -> None:
    """Drop every cached cascade layer."""
    with _CONFIG_LAYER_CACHE_LOCK:
        _CONFIG_LAYER_CACHE.clear()


#: Seconds a run of the migration chain waits for the migration lock
#: (:attr:`ProjectPaths.migration_lock_path`) where another process holds it:
#: above the longest chain measured (about a minute at 32,000 nodes). The
#: daemon's start-up migration and a project's initialization both read it at
#: each call.
MIGRATION_LOCK_WAIT_S = 300.0


@dataclass(slots=True)
class ProjectPaths:
    """Filesystem layout for a OpenPhysics project.

    In authoring mode (install repo with ``.openphysics-marker/marker.json``)
    the ephemeral test-fixture ``config.json`` and rendered ``generated/``
    output land under ``<root>/.tmp/`` instead of the project-mode
    ``.openphysics/`` tree. The committed marker dir holds the daemon
    lockfile. Everything else (db, logs) keeps the project-mode location.
    """

    root: Path

    @property
    def authoring_mode(self) -> bool:
        from .authoring_mode import detect_authoring_mode
        return detect_authoring_mode(self.root)

    @property
    def openphysics_dir(self) -> Path:
        return self.root / ".openphysics"

    @property
    def tmp_dir(self) -> Path:
        from .authoring_mode import tmp_dir
        return tmp_dir(self.root)

    @property
    def db_path(self) -> Path:
        return self.openphysics_dir / "graph.db"

    @property
    def initialization_pending_path(self) -> Path:
        return self.openphysics_dir / "initialization-pending"

    def read_initialization_phase(
        self, *, on_unreadable: Callable[[OSError], None] | None = None
    ) -> Literal["stages", "compose"] | None:
        from .oscompat.regular_files import open_regular_file

        marker = self.initialization_pending_path
        try:
            handle, _ = open_regular_file(marker)
            with handle:
                raw = handle.read(17)
        except OSError as exc:
            missing = isinstance(exc, (FileNotFoundError, NotADirectoryError))
            if on_unreadable is not None and (not missing or os.path.lexists(marker)):
                on_unreadable(exc)
            return None
        if len(raw) > 16:
            return None
        phase = raw.strip()
        if not raw or phase == b"stages":
            return "stages"
        if phase == b"compose":
            return "compose"
        return None

    def write_initialization_phase(self, phase: Literal["stages", "compose"]) -> None:
        marker = self.initialization_pending_path
        marker.parent.mkdir(parents=True, exist_ok=True)
        temporary = marker.with_name(f"{marker.name}.{uuid4().hex}.tmp")
        try:
            temporary.write_text(f"{phase}\n", encoding="ascii")
            os.replace(temporary, marker)
        finally:
            temporary.unlink(missing_ok=True)

    @property
    def config_path(self) -> Path:
        if self.authoring_mode:
            from .authoring_mode import tmp_config_path
            return tmp_config_path(self.root)
        return self.openphysics_dir / "config.json"

    @property
    def config_lock_path(self) -> Path:
        if self.authoring_mode:
            return self.tmp_dir / "config.lock"
        return self.openphysics_dir / "config.lock"

    @property
    def migration_lock_path(self) -> Path:
        """The lock the start-up migration holds while it runs the chain,
        beside the database: ``.openphysics/migration.lock``."""
        return self.openphysics_dir / "migration.lock"

    @property
    def daemon_path(self) -> Path:
        """Daemon lockfile path.

        In authoring mode the lockfile lands next to the committed marker so
        the ``openphysics daemon stop`` companion can find it without
        consulting the project-mode ``.openphysics/`` tree.
        """
        from .authoring_mode import (
            authoring_daemon_lock_path,
            detect_authoring_mode,
        )
        if detect_authoring_mode(self.root):
            return authoring_daemon_lock_path(self.root)
        return self.openphysics_dir / "daemon.json"

    @property
    def transcript_cursors_path(self) -> Path:
        return self.openphysics_dir / "transcript_cursors.json"

    @property
    def wolfram_runtime_dir(self) -> Path:
        """Wolfram launch programs and per-kernel temporary directories."""
        return self.openphysics_dir / ".wolfram-runtime"

    @property
    def maple_runtime_dir(self) -> Path:
        return self.openphysics_dir / ".maple-runtime"

    @property
    def latex_compile_dir(self) -> Path:
        runtime = self.tmp_dir if self.authoring_mode else self.openphysics_dir
        return runtime / "latex-compile"

    @property
    def templates_dir(self) -> Path:
        """Optional project-local override for scaffold templates.

        Not created at init. If a user drops a ``paper-skeleton/`` here,
        ``new_latex_document`` copies from it instead of the bundled master —
        the escape hatch for a per-project house style.
        """
        return self.openphysics_dir / "templates"

    @property
    def literature_dir(self) -> Path:
        return self.root / "literature"

    @property
    def calculations_dir(self) -> Path:
        """Project-root home for Calculator per-target working directories.

        User-visible (not under ``.openphysics/``): the mutable, latest-only
        shared working directory for a target's Calculator work, revised in
        place across rounds. One subdirectory per target
        (``calculations/<hexid>_<slug>/``), shared by every Calculator /
        Calculator-Critic on that target. The cited audit trail is the
        immutable per-round :attr:`record_calculations_dir`, not this.
        """
        return self.root / "calculations"

    @property
    def code_dir(self) -> Path:
        """Project-root home for Coder per-target working directories.

        The Coder counterpart of :attr:`calculations_dir`. Holds the runnable
        code that is the Coder's product (not an audit trail). One subdirectory
        per target (``code/<hexid>_<slug>/``).
        """
        return self.root / "code"

    @property
    def write_up_dir(self) -> Path:
        """Project-root home for the Writer/Editor write-up.

        One **constant** project-wide directory, not a per-target or per-brief
        resolution: the Writer drafts sections here, the Editor assembles them,
        and the Writer-Critic reads a draft here for review. Unlike
        :attr:`calculations_dir` / :attr:`code_dir` it carries no
        ``<label-slug>.<rev>`` subdirectory and no identity stamp, and unlike
        :attr:`record_calculations_dir` it has no per-round audit counterpart —
        the Writer-Critic reviews the draft in place. Backend-filled onto a
        Writer/Writer-Critic/Editor brief as ``write_up_directory``.
        """
        return self.root / "write-up"

    @property
    def user_notes_dir(self) -> Path:
        """Project-root home for the user's own notes.

        User-visible and user-owned: agents read it on request and never write
        to it — the rule ships in the canon root guidance (``canon.root``),
        not as a filesystem ACL.
        """
        return self.root / "user-notes"

    @property
    def record_calculations_dir(self) -> Path:
        """Immutable per-round record dirs for Calculator/Calculator-Critic work.

        Under ``.openphysics/record/calculations/``: a Calculator records its
        round's derivation in ``<hexid>_R<n>/`` and its Critic re-derives in the
        sibling ``..._R<n>-critic/``. Each round's directory is the immutable audit
        trail its report cites; later rounds get their own directory and never
        overwrite a prior one. (Distinct from the mutable, latest-only
        :attr:`calculations_dir` at the project root.)
        """
        return self.openphysics_dir / "record" / "calculations"

    @property
    def record_code_dir(self) -> Path:
        """Immutable per-round record dirs for Coder/Coder-Critic work.

        The Coder counterpart of :attr:`record_calculations_dir`.
        """
        return self.openphysics_dir / "record" / "code"

    @property
    def main_agent_dir(self) -> Path:
        """Durable shared workspace for the main agents: ``.openphysics/main_agent/``.

        The composed main bundles assign it to the Assistant/Orchestrator for
        durable cross-session artifacts — e.g. the strategic-planning roadmap,
        replaced on each rewrite. Shared between mains, not per-brief; created
        at init by :meth:`ensure_dirs`.
        """
        return self.openphysics_dir / "main_agent"

    @property
    def logs_dir(self) -> Path:
        if self.authoring_mode:
            from .authoring_mode import tmp_logs_dir
            return tmp_logs_dir(self.root)
        return self.openphysics_dir / "logs"

    @property
    def log_path(self) -> Path:
        return self.logs_dir / "openphysics.jsonl"

    @property
    def log_lock_path(self) -> Path:
        return self.logs_dir / "openphysics.lock"

    @property
    def papercut_log_path(self) -> Path:
        """Agent-recorded friction rows, beside the daemon log. Append-only,
        unrotated: ``workflow.record_papercut`` is its only writer."""
        return self.logs_dir / "papercuts.jsonl"

    @property
    def generated_dir(self) -> Path:
        if self.authoring_mode:
            from .authoring_mode import tmp_generated_dir
            return tmp_generated_dir(self.root)
        return self.openphysics_dir / "generated"

    @property
    def agents_dir(self) -> Path:
        """Canonical adapter output base for staff subagent bundles.

        Adapters write per-harness subagent files as
        ``agents_dir / <harness> / <name>.md``; in authoring mode this
        lands under ``.tmp/agents/`` so the install repo never accrues
        committed-looking artifacts.
        """
        if self.authoring_mode:
            from .authoring_mode import tmp_agents_dir
            return tmp_agents_dir(self.root)
        return self.openphysics_dir / "agents"

    @property
    def provider_native_root(self) -> Path:
        """Base directory under which provider-native paths (``.claude/``,
        etc.) resolve.

        In project mode this is the workspace root, so e.g. Claude Code's
        ``.claude/agents/`` ends up at ``<root>/.claude/agents/``. In
        authoring mode the install repo is not a research project, so we
        funnel native paths into ``.tmp/native/`` to keep the install
        tree clean.
        """
        if self.authoring_mode:
            from .authoring_mode import tmp_native_root
            return tmp_native_root(self.root)
        return self.root

    @property
    def project_guidance_path(self) -> Path:
        return self.generated_dir / "project_guidance.md"


    def exists(self) -> bool:
        # Authoring mode treats marker presence as "initialized" — there is no
        # graph.db or project config to require; the daemon is serving the
        # install repo, not a research project.
        if self.authoring_mode:
            from .authoring_mode import marker_path
            return os.path.exists(marker_path(self.root))
        return (
            os.path.exists(self.openphysics_dir)
            and os.path.exists(self.db_path)
            and os.path.exists(self.config_path)
        )

    def ensure_dirs(self) -> None:
        if self.authoring_mode:
            # Authoring mode owns nothing under ``.openphysics/``; everything
            # lives in ``.tmp/`` and is wiped between daemon runs.
            from .authoring_mode import prepare_tmp
            prepare_tmp(self.root)
            self.logs_dir.mkdir(parents=True, exist_ok=True)
            self.agents_dir.mkdir(parents=True, exist_ok=True)
            return
        self.openphysics_dir.mkdir(parents=True, exist_ok=True)
        self.generated_dir.mkdir(parents=True, exist_ok=True)
        self.main_agent_dir.mkdir(parents=True, exist_ok=True)
        self.wolfram_runtime_dir.mkdir(parents=True, exist_ok=True)
        self.maple_runtime_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.user_notes_dir.mkdir(parents=True, exist_ok=True)

    def load_config(self) -> dict[str, Any]:
        return self._load_config_unlocked()

    def save_config(self, config: dict[str, Any]) -> None:
        if self.db_path.exists() and not self.authoring_mode:
            from .store import OpenPhysicsStore

            OpenPhysicsStore(self).save_config(config)
            return
        self._save_config_file(config)

    def _save_config_file(self, config: dict[str, Any]) -> None:
        with FileLock(self.config_lock_path, timeout_seconds=5.0).acquire():
            self._write_config_unlocked(config)

    def update_config(self, update: Callable[[dict[str, Any]], dict[str, Any] | None]) -> dict[str, Any]:
        if self.db_path.exists() and not self.authoring_mode:
            from .store import OpenPhysicsStore

            return OpenPhysicsStore(self).update_config(update)
        return self._update_config_file(update)

    def _update_config_file(self, update: Callable[[dict[str, Any]], dict[str, Any] | None]) -> dict[str, Any]:
        with FileLock(self.config_lock_path, timeout_seconds=5.0).acquire():
            config = self._load_config_unlocked()
            updated = update(config)
            if updated is None:
                updated = config
            self._write_config_unlocked(updated)
            return self._load_config_unlocked()

    def load_transcript_cursors(self) -> dict[str, Any]:
        """Read daemon-internal transcript-watcher cursor state.

        Cursor state lives in its own file (not config.json) because it
        churns at the transcript-sync cadence and would otherwise
        perpetually bump config_path mtime, which the daemon's SSE
        poller interprets as a project-state change.

        On first call after upgrade, transparently migrates any legacy
        ``transcript_watcher.offsets`` block out of ``config.json`` into
        the new file and strips it from config.
        """
        path = self.transcript_cursors_path
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except (OSError, json.JSONDecodeError):
                return {}
        legacy: dict[str, Any] = {}
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            stored = raw.get("transcript_watcher", {}).get("offsets")
            if isinstance(stored, dict):
                legacy = dict(stored)
        except (OSError, json.JSONDecodeError):
            pass
        if legacy:
            self.save_transcript_cursors(legacy)
            def _strip(config: dict[str, Any]) -> dict[str, Any]:
                config.pop("transcript_watcher", None)
                return config
            try:
                self.update_config(_strip)
            except (OSError, InstallInProgressError):
                pass
        return legacy

    def save_transcript_cursors(self, cursors: dict[str, Any]) -> None:
        self.openphysics_dir.mkdir(parents=True, exist_ok=True)
        path = self.transcript_cursors_path
        payload = json.dumps(cursors, indent=2, sort_keys=True) + "\n"
        try:
            existing = path.read_bytes()
            if existing.decode("utf-8") == payload:
                return
        except OSError:
            pass
        tmp_path = path.with_name(f"{path.name}.{os.getpid()}.{uuid4().hex}.tmp")
        try:
            tmp_path.write_text(payload, encoding="utf-8")
            os.replace(tmp_path, path)
        finally:
            tmp_path.unlink(missing_ok=True)

    def _read_project_overrides(self, path: Path | None = None) -> dict[str, Any]:
        """The project scope's sparse overrides (the raw ``config.json``), or
        ``{}`` when absent/unreadable. The full schema is recovered on read by
        the cascade, so the file holds only this project's deviations.

        Renamed ``workflow.*`` leaves are aliased here, on the **raw** layer,
        before the cascade merges it (see
        :func:`config_cascade.alias_legacy_workflow_keys`)."""
        target = path if path is not None else self.config_path
        if not target.exists():
            return {}
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(raw, dict):
            return {}
        return alias_legacy_workflow_keys(raw, str(target))

    def _cached_project_overrides(self) -> dict[str, Any]:
        """The project override layer, re-read only when ``config.json`` moves."""
        project_path = self.config_path
        key = str(project_path)
        stamp = _file_stamp(project_path)
        with _CONFIG_LAYER_CACHE_LOCK:
            entry = _CONFIG_LAYER_CACHE.get(key)
            if entry is not None and entry[0] == stamp:
                return entry[1]
        layer = self._read_project_overrides(project_path)
        with _CONFIG_LAYER_CACHE_LOCK:
            _CONFIG_LAYER_CACHE[key] = (stamp, layer)
        return layer

    @staticmethod
    def _user_config_layer() -> dict[str, Any]:
        layer = dict(global_config.load_global_config())
        layer.pop("capability_host_screened", None)
        return layer

    def _load_config_unlocked(self) -> dict[str, Any]:
        # The merge clones every value out of the layers, so the caller owns the
        # structure it gets back and the cached layer stays pristine.
        return deep_merge_layers(
            DEFAULT_CONFIG,
            self._user_config_layer(),
            self._cached_project_overrides(),
        )

    def settings_layers(self) -> dict[str, dict[str, Any]]:
        """The two sparse cascade layers above the install default, ``user``
        (the user-global overrides) and ``project`` (this project's
        ``config.json``), as read, neither merged nor walked."""
        return {
            "user": self._user_config_layer(),
            "project": self._read_project_overrides(),
        }

    def settings_with_provenance(self) -> dict[str, Any]:
        """Return the Settings-webview read: the effective config, the three
        raw cascade layers, and per-leaf provenance (install-default ->
        user-global -> project)."""
        return resolve_with_provenance(
            DEFAULT_CONFIG,
            self._user_config_layer(),
            self._read_project_overrides(),
        )

    def _write_config_unlocked(self, config: dict[str, Any]) -> None:
        # Persist only the project scope's deviations from the layer below it
        # (install-default + user-global), so an untouched key inherits through
        # the cascade instead of pinning a stale copy of the default. The full
        # effective config is reconstructed on read by `_load_config_unlocked`.
        below = deep_merge_layers(DEFAULT_CONFIG, self._user_config_layer())
        project_overrides = strip_legacy_workflow_keys(deep_diff(config, below))
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(project_overrides, indent=2, sort_keys=True) + "\n"
        # Skip the atomic-replace when the on-disk bytes are already identical,
        # so a no-op write does not bump config_path mtime (which the daemon's
        # SSE poller would treat as a state change, triggering a full refresh).
        try:
            existing = self.config_path.read_bytes()
        except OSError:
            existing = None
        if existing is not None and existing.decode("utf-8") == payload:
            # A replay can find the accepted bytes after an earlier parent
            # fsync failed. Identical bytes do not retire that obligation.
            with self.config_path.open("rb+") as handle:
                os.fsync(handle.fileno())
            self._fsync_config_parent()
            invalidate_config_layer_cache()
            return
        tmp_path = self.config_path.with_name(f"{self.config_path.name}.{os.getpid()}.{uuid4().hex}.tmp")
        try:
            with tmp_path.open("w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self.config_path)
            # Replacement changes authoritative bytes even if durability fails.
            invalidate_config_layer_cache()
            self._fsync_config_parent()
        finally:
            tmp_path.unlink(missing_ok=True)

    def _fsync_config_parent(self) -> None:
        from .sharing.origin import fsync_directories

        fsync_directories((self.config_path.parent,))

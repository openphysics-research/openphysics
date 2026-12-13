"""Local daemon HTTP API for OpenPhysics."""

from __future__ import annotations

import asyncio
import atexit
import enum
import json
import os
import re
import secrets
import signal
import sys
import threading
import time
from contextlib import ExitStack, asynccontextmanager, closing
from dataclasses import dataclass, field
from email.message import Message
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote_to_bytes

from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from starlette.responses import JSONResponse, StreamingResponse

from .common import INVALID_UNICODE_TEXT, contains_lone_surrogate
from .daemon_runtime import DaemonRuntime, bound_address_from_uvicorn_server
from .errors import (
    ConflictError,
    InstallInProgressError,
    InvalidReasonError,
    OpenPhysicsError,
    ProjectNotInitializedError,
    REASON_MUST_BE_TEXT,
    ValidationError,
)
from .navigation import find_dependency_cycles
from .oscompat import FileLock, FileLockTimeout
from .service import (
    BackendService,
    rewrite_main_staff,
    roster_for_assistant_orchestrator,
)
from .sharing.canonical import is_text
from .sharing.types import UnitRef
from .store import normalize_ordered_text_list
from .store._internal import settings_moves_on_this_thread
from .version import backend_version, frontend_version, installed_backend_version
from .workflow.transitions._apply import missing_deliverables_message


_StateSignature = dict[str, tuple[int, int] | None]


def _state_signature(backend: Any) -> _StateSignature:
    """Sample modification time and size for the fallback event and idle loops.

    Opening and closing readers on a settled WAL database leaves the sample
    unchanged: an empty WAL counts as absent. A checkpoint of committed frames
    can move the signature again, and the separate stats can see one closing
    checkpoint as two moves. A rollback that spilled frames or the first
    conversion from rollback journal to WAL can also move it. A commit can
    escape a sample when sizes repeat within the filesystem clock's resolution.
    Each of these cases needs a write.

    Skill-source edits, CAS license verdicts and provider config files are
    sampled by the full read at the backed-off cadence.
    """
    db = backend.paths.db_path
    wal = db.with_name(f"{db.name}-wal")
    signature: _StateSignature = {}
    for path in (db, wal, backend.paths.config_path):
        try:
            stat = path.stat()
            signature[str(path)] = (
                None if path == wal and stat.st_size == 0 else (stat.st_mtime_ns, stat.st_size)
            )
        except OSError:
            signature[str(path)] = None
    return signature


def skill_source_signature() -> tuple[int, float]:
    """Cheap fingerprint of the skill source tree.

    Returns ``(file_count, max_mtime)``. The SSE generator emits
    ``skill_library_reloaded`` when this changes between iterations. Polled
    at the SSE heartbeat cadence (2 s); we deliberately avoid a watchdog
    dependency in favor of a stat-only walk.
    """
    try:
        from . import skills as _skills_pkg
        from .skills.roots import skill_source_root
    except ImportError:
        return (0, 0.0)
    package_root = Path(_skills_pkg.__file__).parent
    source_root = skill_source_root()
    state_module = package_root / "state_subscriptions.py"
    max_mtime = 0.0
    count = 0
    if source_root.exists():
        for entry in source_root.rglob("*.md"):
            try:
                stat = entry.stat()
            except OSError:
                continue
            count += 1
            if stat.st_mtime > max_mtime:
                max_mtime = stat.st_mtime
    if state_module.exists():
        try:
            stat = state_module.stat()
            count += 1
            if stat.st_mtime > max_mtime:
                max_mtime = stat.st_mtime
        except OSError:
            pass
    return (count, max_mtime)


def run_selfcheck() -> int:
    """Installed-backend self-check: imports, resource roots, library load.

    Exercises the wheel-serving path end to end (``skills.roots`` → builtin
    library load) without binding a port or writing a lockfile. The extension
    bootstrap runs this against a staged venv and gates the live swap on a
    zero exit; the JSON report goes to stdout either way. It also carries the
    two architecture readings the bootstrap journals, since this process is the
    only one that can measure the interpreter it is.
    """
    from .oscompat.arch import hardware_architecture, process_architecture
    from .skills.library import load_builtin_source_library
    from .skills.roots import builtin_root
    from .version import backend_version

    try:
        skill_root, provenance = builtin_root("skill-source")
        library = load_builtin_source_library()
        payload: dict[str, Any] = {
            "ok": len(library.blocks) > 0,
            "version": backend_version(),
            "python": "{}.{}.{}".format(*sys.version_info[:3]),
            # The interpreter's own architecture and the machine's. They agree
            # on a native install; a disagreement is a build running through
            # the OS's translation layer, which nothing else can see — the
            # process reading is the translation.
            "machine": process_architecture(),
            "hardware": hardware_architecture(),
            "skill_source_root": str(skill_root),
            "skill_source_provenance": provenance,
            "skill_blocks": len(library.blocks),
        }
        if not payload["ok"]:
            payload["error"] = "skill-source root serves zero blocks"
    except Exception as exc:  # surfaced verbatim by the bootstrap UI
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
        return 1
    print(json.dumps(payload))
    return 0 if payload["ok"] else 1


#: Wheel-RECORD prefix of the authored package data the authoring check covers.
#: ``schemas/`` is nested inside ``skill-source/``, so one prefix spans both.
_AUTHORED_RECORD_PREFIX = "openphysics/skill-source/"


def _detect_authoring_edits() -> dict[str, Any]:
    """Diff the installed wheel's ``skill-source/`` package data (which carries
    ``schemas/``) against the per-file sha256 the wheel recorded (the installed
    distribution's file hashes). Returns a status dict; ``applicable`` is False
    for a source checkout or editable install (no RECORD hashes to compare
    against), and any failure fails open (``applicable: False``) so a broken
    check never blocks an update.
    """
    import base64
    import hashlib
    from importlib import metadata

    from .skills.roots import builtin_root

    try:
        skill_root, provenance = builtin_root("skill-source")
        if provenance != "package":
            # A checkout/editable install has no wheel RECORD hashes to
            # compare against; authoring there is git-managed, not update-swapped.
            return {"applicable": False, "reason": f"provenance={provenance}"}
        # <site-packages>/openphysics/skill-source -> <site-packages>; RECORD
        # names are relative to that directory.
        site_packages = skill_root.parents[1]

        dist = metadata.distribution("openphysics")
        recorded: dict[str, str] = {}
        for entry in dist.files or []:
            name = str(entry)
            if not name.startswith(_AUTHORED_RECORD_PREFIX):
                continue
            file_hash = getattr(entry, "hash", None)
            if file_hash is None or getattr(file_hash, "mode", None) != "sha256":
                continue
            recorded[name] = file_hash.value

        def _rel(name: str) -> str:
            return name.removeprefix("openphysics/")

        modified: list[str] = []
        removed: list[str] = []
        for name, expected in recorded.items():
            try:
                data = (site_packages / name).read_bytes()
            except OSError:
                removed.append(_rel(name))
                continue
            digest = (
                base64.urlsafe_b64encode(hashlib.sha256(data).digest())
                .rstrip(b"=")
                .decode()
            )
            if digest != expected:
                modified.append(_rel(name))

        added: list[str] = []
        if skill_root.is_dir():
            for path_obj in skill_root.rglob("*"):
                if path_obj.is_file():
                    name = path_obj.relative_to(site_packages).as_posix()
                    if name not in recorded:
                        added.append(_rel(name))

        return {
            "applicable": True,
            "clean": not (modified or added or removed),
            "modified": sorted(modified),
            "added": sorted(added),
            "removed": sorted(removed),
        }
    except Exception as exc:  # fail-open: a broken check must not block updates
        return {"applicable": False, "error": f"{type(exc).__name__}: {exc}"}


def run_authoring_check() -> int:
    """Report user edits to the installed backend's bundled authoring source
    (JSON to stdout). Portless, no project root, no lockfile — the extension
    runs this against the installed backend before offering a backend update
    and postpones the update when edits are found.
    """
    print(json.dumps(_detect_authoring_edits()))
    return 0


def run_authoring_backup(dest_dir: str) -> int:
    """Copy the user-edited package-data files (modified + added) into
    ``dest_dir``, preserving their package-relative layout, before an override
    update replaces the venv. JSON to stdout; nothing is copied when not
    applicable.
    """
    import shutil
    from pathlib import Path

    from .skills.roots import builtin_root

    status = _detect_authoring_edits()
    if not status.get("applicable"):
        print(json.dumps({"backed_up": [], "reason": status.get("reason") or status.get("error")}))
        return 0
    # <site-packages>/openphysics — the paths in ``status`` are relative to it.
    package_root = builtin_root("skill-source")[0].parent
    dest = Path(dest_dir)
    backed_up: list[str] = []
    for rel in [*status.get("modified", []), *status.get("added", [])]:
        src = package_root / rel
        if src.is_file():
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
            backed_up.append(rel)
    print(json.dumps({"backed_up": sorted(backed_up), "dir": str(dest)}))
    return 0


#: Package-relative prefix a restored file must live under — the same authored
#: subtree ``_AUTHORED_RECORD_PREFIX`` covers, minus the distribution name. A
#: backup directory is user-writable between the backup and the restore, so the
#: restore copies only into the tree the backup was taken from.
_AUTHORED_PACKAGE_PREFIX = "skill-source/"


def run_authoring_restore(source_dir: str) -> int:
    """Copy a backup directory's package-data files back into the installed
    package, the reverse of :func:`run_authoring_backup`'s package-relative copy.

    Walks ``source_dir`` for files, maps each back to its package-relative
    destination, and copies it into the package root. Restoring after an update
    re-applies the user's authoring edits onto the new install, which is the
    point: the newly installed file is the one being replaced.

    JSON to stdout: ``restored`` (package-relative paths written), ``skipped``
    (paths refused, each with a reason), and the resolved ``package_root``.
    Refuses rather than guesses: a missing source directory, or a file that does
    not land inside the authored subtree, is reported and nothing is written for
    it.

    Applicable only to a package install, matching the backup half: a checkout
    or editable install has no update-swapped package data to restore into, and
    its authoring is git-managed, so writing into the source tree there would
    clobber tracked files with no record of what changed.
    """
    import shutil
    from pathlib import Path

    from .skills.roots import builtin_root

    skill_root, provenance = builtin_root("skill-source")
    if provenance != "package":
        print(
            json.dumps(
                {
                    "applicable": False,
                    "restored": [],
                    "skipped": [],
                    "reason": f"provenance={provenance}",
                }
            )
        )
        return 0

    source = Path(source_dir)
    if not source.is_dir():
        print(
            json.dumps(
                {
                    "restored": [],
                    "skipped": [],
                    "error": f"backup directory not found: {source}",
                }
            )
        )
        return 1

    package_root = skill_root.parent
    restored: list[str] = []
    skipped: list[dict[str, str]] = []
    for path_obj in sorted(source.rglob("*")):
        if not path_obj.is_file():
            continue
        rel = path_obj.relative_to(source).as_posix()
        # Only the authored subtree the backup covers; anything else in the
        # directory is not ours to write into the package.
        if not rel.startswith(_AUTHORED_PACKAGE_PREFIX):
            skipped.append({"path": rel, "reason": "outside skill-source/"})
            continue
        target = package_root / rel
        # Defence in depth against a crafted relative path (``..`` segments)
        # escaping the package root once resolved.
        try:
            target.resolve().relative_to(package_root.resolve())
        except ValueError:
            skipped.append({"path": rel, "reason": "escapes the package root"})
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path_obj, target)
        restored.append(rel)
    print(
        json.dumps(
            {
                "restored": sorted(restored),
                "skipped": skipped,
                "package_root": str(package_root),
            }
        )
    )
    return 0


def _request_compose(backend: Any, *, trigger: str) -> Any:
    """Thin shim that delegates to :meth:`BackendService.request_compose`.

    The seam lives on ``BackendService`` so other call sites can demand a
    recompose with the same coalescing and logging contract without taking a
    daemon import. This shim is kept for the lifespan and route callers that
    already pass a bare ``backend`` handle.
    """
    return backend.request_compose(
        trigger=trigger,
        # Matching inputs do not prove that adapter-owned outputs still match
        # the manifest. Startup is the repair boundary for external edits;
        # the upgrade shim suppresses this call when it must inspect drift.
        _repair_external_drift=trigger == "startup",
    )


_DERIVATION_RECONCILE_INTERVAL_SECONDS = 2.0

# The SSE stream's wake cadence. Every wake yields a frame, and any frame proves
# liveness to the webview, whose own daemon-down threshold is 8 s
# (``DAEMON_DOWN_MS`` in ``dashboardPanel.ts``). So this is the frame cadence and
# the idle backoff below never stretches it; what backs off is the signature read
# behind the frame.
_SSE_TICK_INTERVAL_SECONDS = 2.0

# Idle backoff. A daemon with an editor attached spends nearly all of its life on
# ticks where nothing moved, and at the base cadence those unchanged reads
# integrate to a continuous fraction of a core per open window. After a grace
# window of consecutive quiet rounds each loop starts skipping base intervals,
# doubling the gap up to the cap; a poke, a changed file signature, or an
# event still draining puts it straight back on the base cadence.
_IDLE_BACKOFF_GRACE_TICKS = 5
_IDLE_BACKOFF_GROWTH = 2
# 2.0 s base x 15 = a 30 s ceiling on how long a fully idle loop goes between
# full reads, reached after ~40 s of quiet.
_IDLE_BACKOFF_MAX_MULTIPLE = 15


def _idle_backoff_multiple(quiet_ticks: int) -> int:
    """How many base intervals a loop may skip after ``quiet_ticks`` consecutive
    rounds that observed nothing."""
    steps = quiet_ticks - _IDLE_BACKOFF_GRACE_TICKS
    if steps <= 0:
        return 1
    return min(_IDLE_BACKOFF_GROWTH ** min(steps, 16), _IDLE_BACKOFF_MAX_MULTIPLE)


async def _read_input_gate(backend: Any) -> _StateSignature | None:
    """Sample the idle loop's file signature off the event loop thread.

    ``None`` means "could not be read", which sends the caller down the full-read
    path: a backend with no project paths (a test double, a daemon serving the
    wizard before a project exists) keeps the unbacked-off cadence.
    """
    try:
        return await asyncio.to_thread(_state_signature, backend)
    except Exception:
        return None


# Floor between two consecutive reads on the poke path (``POST /mcp/poke``). A
# poke skips ahead to this floor and no further, so a burst of agent writes
# costs a bounded number of reads rather than one per write — an unchanged tick
# is a skill-tree stat walk plus a SQLite snapshot read, cheap individually and
# not free in aggregate. A poke landing more than one floor after the previous
# read pays nothing, which is the common case: an isolated write against an idle
# daemon. The reconciler's floor is the looser of the two — its changed path
# recomposes, and no UI latency hangs on it.
_SSE_POKE_FLOOR_SECONDS = 0.25
_RECONCILE_POKE_FLOOR_SECONDS = 1.0


async def _wait_for_tick(
    waiter: Any, *, ceiling: float, floor: float, last_check: float
) -> bool:
    """Sleep until the next poll tick: ``ceiling`` seconds, or sooner on a poke.
    Returns whether a poke ended the wait.

    A poke arriving within ``floor`` of ``last_check`` defers to the end of that
    window and coalesces with every other poke in it — ``Event.set`` is
    idempotent, so N pokes collapse into one wake with no dedupe bookkeeping.

    The clear lands before the caller's next read, so a poke racing that read
    survives into the following tick: the bias is one spare read, never a missed
    change. ``waiter`` is ``None`` for a ``create_app`` caller that supplied no
    runtime, which leaves the timed cadence untouched.

    The return value is what clears a caller's idle backoff: a poke says "look
    now", which a loop that has stretched its reads must honour on the very next
    tick rather than at the end of the stretch.
    """
    if waiter is None:
        await asyncio.sleep(ceiling)
        return False
    poked = False
    try:
        await asyncio.wait_for(waiter.wait(), timeout=ceiling)
    except TimeoutError:
        pass
    else:
        poked = True
        gap = time.monotonic() - last_check
        if gap < floor:
            await asyncio.sleep(floor - gap)
    finally:
        waiter.clear()
    return poked

# Daemon endpoints whose config write feeds the composed skill bundle. After one
# of these, ``_wrap`` recomposes synchronously (A) so the manifest is fresh
# before the response returns; the background reconciler (B) is the safety net
# for out-of-band edits.
_RECOMPOSE_AFTER_METHODS = frozenset(
    {
        "commit_wizard_step2",
        "update_provider_setting",
        "set_assistant_orchestrator",
        "save_staff_members",
        "update_agent_flag_clearing",
        "update_labels_locked",
        "update_workflow_settings",
        "update_workflow_feature_settings",
    }
)

# Every daemon route which persists a settings revision.  A normal in-process
# setter has already applied its own precise cache invalidation.  We therefore
# acknowledge a local revision proven to be the call's own (the one move, or
# none, its thread made) to the cross-process observer so the next
# reconcile/SSE sample does not invalidate the same report epoch again.
# Methods which can write multiple revisions are intentionally included: their
# acknowledgement will reject the several-step delta and use the safe fallback.
_SETTINGS_REVISION_WRITE_METHODS = _RECOMPOSE_AFTER_METHODS | frozenset(
    {
        "update_flag_repair_mode",
        "patch_config_setting",
        "reset_config_setting",
        "set_config",
        "resolve_pending_config_edit",
        "run_provider_setup_action",
        # A sharing install applies the settings leaves it brings — the
        # research context and, under `preferences`, the roster — in its
        # finishing phase.
        "sharing_pull",
        "sharing_move_base",
        "sharing_restore_workspace",
    }
)

# What an HTTP body may carry into each backend method named below.
# Stated here rather than read off the method's signature: a signature answers
# "what can this method take", and the question at the boundary is "what may a
# client supply". A backend parameter the caller must not reach — the ``actor``
# the daemon fills itself, a handle the backend derives from the active brief
# (the target and revision of the brief in hand) — is invisible here whatever
# the signature grows. Adding a parameter to a store method therefore does not
# publish it; a route that wants it says so.
#
# ``store_node``'s ``override_review`` is the worked case of a route saying so:
# it is a decision only the user can make, and ``POST /node`` — which
# ``daemon_call`` runs as the human — declares it so the curation refusal's
# instruction can be followed. ``POST /nodes/batch`` does not.
#
# Route-supplied ``fixed`` kwargs (path parameters, and the action a route
# encodes) are never client-suppliable and are not listed.
#
# The security suite checks that the table names exactly the methods checked by
# ``_splat`` or ``_target_payload_refusal``. The six human-exclusive target routes
# use the latter to refuse unknown keys before interpreting their fields and
# return the refusal in the target write envelope.
_HTTP_PAYLOAD_KEYS: dict[str, frozenset[str]] = {
    "accept_blocked": frozenset({"reason"}),
    "annotate_node": frozenset({"content"}),
    "complete_target": frozenset({"reason"}),
    "delete_node": frozenset({"repair", "dry_run"}),
    "edit_node_tags": frozenset({"add", "remove"}),
    "flag_node": frozenset({"reason"}),
    "install_capability_package": frozenset({"capability_id"}),
    "judge_node": frozenset({"verdict", "feedback", "suggested_diff"}),
    "mark_draft_resolved": frozenset({"resolution_state", "note"}),
    "update_prenode_text": frozenset({"field", "value", "expected_value"}),
    "patch_config_setting": frozenset({"path", "value", "scope"}),
    "reset_config_setting": frozenset({"path", "scope"}),
    # The user's call on a staged edit names the edit it resolves; a key
    # spelt otherwise would leave a reject naming none, which discards
    # whatever is staged.
    "resolve_pending_config_edit": frozenset({"accept", "edit_token", "paths"}),
    "resolve_target_pending_edit": frozenset({"accept", "edit_token"}),
    "resume_target": frozenset({"reason"}),
    "run_provider_setup_action": frozenset({"action_id"}),
    "save_staff_members": frozenset({"staff", "remove"}),
    "set_target_active": frozenset({"active"}),
    "store_node": frozenset(
        {
            "label",
            "description",
            "content",
            "status",
            "dependencies",
            "tags",
            "variables_introduced",
            "variables_used",
            "assumptions",
            "notes",
            "paper_references",
            "draft_handle",
            # Every node belongs to a target. A curation write inherits the
            # Stage's through ``draft_handle``; a write with no Stage names one
            # here, as an id or a label.
            "target",
            "may_update",
            # The user's recorded decision to promote a prenode over a Critic's
            # objection, which the curation refusal names as the way forward.
            # Declared for ``POST /node`` only: the store refuses it for
            # ``actor='agent'``, and ``daemon_call`` fills ``actor="human"``, so
            # this route is where the decision can actually be the user's.
            "override_review",
        }
    ),
    "store_prenode": frozenset(
        {
            "label_stem",
            "description",
            "content",
            "dependencies",
            "paper_references",
            # Every prenode belongs to a target. The agent surface reads it off
            # the brief in hand; the human route has no brief, so it says which
            # target the emission is for.
            "target",
        }
    ),
    "target_create": frozenset(
        {
            "label",
            "type",
            "deliverables",
            "suggested_stages",
            "suggested_nodes",
            "suggested_artifacts",
            "one_off_instructions",
            "make_plan_if_none_present",
            "state",
            "active",
            "dependencies",
        }
    ),
    "target_delete": frozenset({"dry_run"}),
    "bless_dispatch": frozenset({"refusal_id"}),
    "target_propose": frozenset(
        {
            "label",
            "type",
            "deliverables",
            "suggested_stages",
            "suggested_nodes",
            "suggested_artifacts",
            "one_off_instructions",
            "make_plan_if_none_present",
            "dependencies",
        }
    ),
    # `**kwargs` methods that validate their own key set. Listed anyway, so the
    # table is the one place the HTTP surface is stated and a method cannot enter
    # it unexamined. `target_update` is why the listing is not merely tidiness:
    # it pops `actor` out of its kwargs before the store checks the rest, so the
    # store's own field validation would not have caught a client-declared actor.
    "target_update": frozenset(
        {
            "label",
            "type",
            "deliverables",
            "suggested_stages",
            "suggested_nodes",
            "suggested_artifacts",
            "one_off_instructions",
            "make_plan_if_none_present",
            "dependencies",
        }
    ),
    "update_agent_flag_clearing": frozenset({"enabled"}),
    "update_annotation": frozenset({"content"}),
    "update_project_guidance": frozenset({"entries", "delete", "order"}),
    "update_labels_locked": frozenset({"enabled"}),
    "update_provider_setting": frozenset({"provider"}),
    "update_flag_repair_mode": frozenset({"enabled"}),
    "update_workflow_feature_settings": frozenset(
        {
            "digester.notes_enabled",
            "digester.emit_prenodes",
            "cartography.enabled",
            "cartography.suggest_when_unclustered_count_exceeds",
        }
    ),
    "update_workflow_settings": frozenset(
        {
            "max_rounds",
            "verdict_threshold",
            "review_threshold",
            "make_plan_if_none_present",
            "knowledge_source_strictness",
        }
    ),
    "validate_executable": frozenset({"path"}),
}

# The per-node dicts of a ``POST /nodes/batch`` body are splatted into the same
# store writer one ``POST /node`` reaches, so they carry the same allowlist —
# less ``override_review``. That key records one decision the user made about
# one prenode at the moment the gate refused it; a batch is a bulk write with
# no such moment, so the override is made one node at a time or not at all.
_HTTP_BATCH_NODE_KEYS = _HTTP_PAYLOAD_KEYS["store_node"] - {"override_review"}
_HTTP_UNFLAG_NODE_KEYS = frozenset({"reason", "flag_token"})
_HTTP_ACCEPT_PROPOSAL_KEYS = frozenset({"clear_flag", "flag_token", "reason"})


@dataclass(frozen=True)
class _HostReportTask:
    """The app-local asyncio owner for one daemon report epoch.

    The service owns synchronous single-flight/probe state.  This smaller
    record prevents abandoned HTTP awaiters from each occupying an AnyIO worker
    while waiting for that service owner.  It deliberately belongs to a single
    FastAPI app instance rather than module-global state: an embedded daemon and
    a test daemon must never join each other's event-loop tasks.
    """

    epoch: int
    task: asyncio.Task[Any]


# Kept as a named seam so the daemon's event-loop adapter can be exercised with
# a deterministic deferred worker in unit tests.  Production always uses the
# standard asyncio worker; it is deliberately separate from service ownership.
_HOST_REPORT_TO_THREAD = asyncio.to_thread
# Host-report task metadata and per-request completion logs can take the
# logger's inter-process file lock and flush to disk.  Keep their worker seam
# separate from report assembly so focused tests can defer either independently.
_HOST_REPORT_LOG_TO_THREAD = asyncio.to_thread


@dataclass
class _HostReportRevisionFlight:
    """One revision invalidation which concurrent observers can join."""

    backend_id: int
    settings: int
    skills: tuple[int, float]
    settings_invalidation: bool
    done: threading.Event = field(default_factory=threading.Event)
    succeeded: bool = False


@dataclass(frozen=True)
class _LocalSettingsWriteTicket:
    """Private proof of the observer baseline sampled before a local write."""

    observer_token: object
    backend_id: int
    settings: int
    skills: tuple[int, float]


class _HostReportRevisionObserver:
    """Dedupe host-report invalidations observed by reconcile and SSE.

    Both loops see the same ambient settings revision and global skill-source
    signature.  The first read is a baseline.  Later settings changes affect
    only the daemon's ambient project; a source-library change affects every
    already-created authoring scope because those scopes share the source tree.

    Settings revisions are monotonic, so a delayed lower sample can never move
    the completed baseline backwards.  Skill signatures have no natural order:
    they remain an independent last-successfully-completed value.  Thus a stale
    settings sample carrying a different skill signature still serializes the
    skill invalidation and commits that exact signature; the returned pair
    combines it with the greatest completed settings revision.  With no skill
    ordering metadata, a delayed old skill signature is indistinguishable from
    a new one; serialized last-completion wins and the next periodic snapshot
    corrects it if necessary.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._settings: int | None = None
        self._skills: tuple[int, float] | None = None
        self._flight: _HostReportRevisionFlight | None = None
        self._ticket_token = object()

    @staticmethod
    def _wait_for_flight(flight: _HostReportRevisionFlight) -> None:
        """Named join seam for deterministic concurrency tests."""
        flight.done.wait()

    def _latest_completed_pair(self) -> tuple[int, tuple[int, float]]:
        """Return the latest baseline after waiting out active successors.

        A successful flight can wake a joiner just before a newer observation
        installs its own flight.  Returning the older flight's captured pair
        would then let downstream reconciliation move its memo backwards.  Read
        the observer-wide completed baseline instead, waiting for any successor
        already active at the read point.  A failed successor does not alter the
        baseline; its owner retains the retry/error semantics while this earlier
        successful caller returns the last completed pair without re-evaluating
        its stale original observation.
        """
        while True:
            with self._lock:
                successor = self._flight
                if successor is None:
                    assert self._settings is not None
                    assert self._skills is not None
                    return self._settings, self._skills
            self._wait_for_flight(successor)

    def observe(
        self,
        backend: Any,
        *,
        settings: int,
        skills: tuple[int, float],
        force_settings_invalidation: bool = False,
    ) -> tuple[int, tuple[int, float]]:
        while True:
            owner = False
            settings_changed = False
            skills_changed = False
            with self._lock:
                flight = self._flight
                if flight is not None:
                    same_observation = (
                        flight.backend_id == id(backend)
                        and flight.settings == settings
                        and flight.skills == skills
                        and (
                            not force_settings_invalidation
                            or flight.settings_invalidation
                        )
                    )
                else:
                    same_observation = False
                    if force_settings_invalidation:
                        # A daemon-local write could not be acknowledged
                        # precisely (for example another process wrote between
                        # its before/after samples).  Force one conservative
                        # invalidation, but publish the sampled baseline only
                        # after that operation succeeds.
                        settings_changed = True
                    elif self._settings is not None and settings > self._settings:
                        settings_changed = True
                    if self._skills is not None and self._skills != skills:
                        skills_changed = True

                    if not (settings_changed or skills_changed):
                        # A wholly new observer or a newly available half of its
                        # baseline requires no invalidation.  Commit only in
                        # this no-operation case; whenever either input changed,
                        # the complete pair is published by the flight owner.
                        if self._settings is None:
                            self._settings = settings
                        if self._skills is None:
                            self._skills = skills
                        return self._settings, self._skills
                    flight = _HostReportRevisionFlight(
                        backend_id=id(backend),
                        settings=settings,
                        skills=skills,
                        settings_invalidation=settings_changed,
                    )
                    self._flight = flight
                    owner = True

            if not owner:
                # Never hold the observer mutex across a join.  An identical
                # caller joins this exact invalidation.  A later/different
                # revision uses the flight only as a serialization barrier and
                # then re-evaluates against its completed baseline.
                self._wait_for_flight(flight)
                if same_observation and flight.succeeded:
                    return self._latest_completed_pair()
                continue

            succeeded = False
            try:
                # Keep service calls outside the observer mutex.  A settings
                # revision can replace every lazily-created settings-dependent
                # runtime component; the service boundary clears those
                # components, Git identity, and the shared host/outer reports
                # in one operation.  A skill-source revision affects only
                # reports, and also reaches existing authoring scopes.
                settings_target = backend if settings_changed else None
                report_targets: dict[int, Any] = {}
                if settings_changed:
                    report_targets[id(backend)] = backend
                if skills_changed:
                    for target in _scoped_host_report_backends(backend):
                        report_targets[id(target)] = target

                if settings_target is not None:
                    invalidate_external = getattr(
                        settings_target,
                        "invalidate_external_settings_revision",
                        None,
                    )
                    if callable(invalidate_external):
                        invalidate_external()
                    else:
                        invalidator = getattr(
                            settings_target, "invalidate_reports", None
                        )
                        if callable(invalidator):
                            invalidator()
                    # Its report invalidation is part of the external-settings
                    # boundary.
                    report_targets.pop(id(settings_target), None)

                for target in report_targets.values():
                    invalidator = getattr(target, "invalidate_reports", None)
                    if callable(invalidator):
                        invalidator()
                succeeded = True
            finally:
                # Commit only a successfully invalidated revision.  Publishing
                # completion and clearing the flight under the same mutex makes
                # wake-up atomic from every joiner's perspective.  A failed
                # owner leaves the old baseline intact, so a joiner retries.
                with self._lock:
                    if succeeded:
                        self._settings = (
                            settings
                            if self._settings is None
                            else max(self._settings, settings)
                        )
                        self._skills = skills
                    flight.succeeded = succeeded
                    if self._flight is flight:
                        self._flight = None
                    flight.done.set()
            if succeeded:
                return self._latest_completed_pair()

    def begin_local_settings_write(self, backend: Any) -> object:
        """Establish the exact completed baseline before an async local write."""
        revisions = _composition_revisions(backend)
        settings = int(revisions["settings"])
        skills = revisions["skills"]
        effective_settings, effective_skills = self.observe(
            backend, settings=settings, skills=skills
        )
        return _LocalSettingsWriteTicket(
            observer_token=self._ticket_token,
            backend_id=id(backend),
            settings=effective_settings,
            skills=effective_skills,
        )

    def complete_local_settings_write(self, backend: Any, ticket: object) -> bool:
        """Acknowledge one terminal revision or invalidate conservatively.

        The return value reports whether the strict one-step acknowledgement
        succeeded.  Callers need not inspect it: both paths leave a safe,
        completed observer baseline before returning.
        """
        revisions = _composition_revisions(backend)
        after_settings = int(revisions["settings"])
        after_skills = revisions["skills"]
        acknowledged = (
            isinstance(ticket, _LocalSettingsWriteTicket)
            and ticket.observer_token is self._ticket_token
            and ticket.backend_id == id(backend)
            and self.acknowledge_local_settings_revision(
                before_settings=ticket.settings,
                after_settings=after_settings,
                before_skills=ticket.skills,
                after_skills=after_skills,
            )
        )
        if not acknowledged:
            self.observe(
                backend,
                settings=after_settings,
                skills=after_skills,
                force_settings_invalidation=True,
            )
        return acknowledged

    def acknowledge_local_settings_revision(
        self,
        *,
        before_settings: int,
        after_settings: int,
        before_skills: tuple[int, float],
        after_skills: tuple[int, float],
        moved: int = 1,
    ) -> bool:
        """Record a daemon-owned write without invalidating twice.

        ``moved`` is how many times the write itself moved the settings
        revision, 0 or 1: the revision is the write's own where it rose by
        exactly that, so a write that moved nothing claims no move another
        process made meanwhile. The acknowledgement is deliberately strict:
        it accepts that one step, with an unchanged skill-source identity, and
        only when the observer's baseline is exactly the sampled revision. A
        write that moved the revision more than once is not acknowledged,
        whatever moved it: such a write (a sharing install's finishing writes
        among them) leans on the conservative invalidation to rebuild what it
        changed. Anything else could have hidden a concurrent external
        mutation, so the caller must fall back to a conservative
        observation/invalidation.
        """
        if moved not in (0, 1):
            return False
        if after_settings != before_settings + moved or after_skills != before_skills:
            return False
        with self._lock:
            # A revision currently being invalidated is not yet a completed
            # baseline.  Claiming a local successor while that flight is active
            # could hide its external mutation or let its later commit move the
            # baseline backwards.
            if self._flight is not None:
                return False
            if self._settings != before_settings or self._skills != before_skills:
                return False
            self._settings = after_settings
        return True


def _scoped_host_report_backends(ambient: Any) -> tuple[Any, ...]:
    """Return the ambient service plus existing secondary authoring scopes.

    Secondary services are created only by explicitly scoped authoring calls.
    Reading the service-local cache here therefore cannot create a new project
    scope as a side effect of a daemon observation.
    """
    try:
        from .service import scoped_host_report_backends_snapshot

        targets = tuple(scoped_host_report_backends_snapshot(ambient))
        return targets or (ambient,)
    except Exception:
        # This is an observation backstop.  The ambient service remains valid
        # even if a lightweight test double or an incomplete import has no
        # secondary-scope registry.
        return (ambient,)


def _composition_revisions(backend: Any) -> dict[str, Any]:
    """Current revisions of the composed bundle's declared inputs."""
    from .service import settings_revision

    return {
        "skills": skill_source_signature(),
        "settings": settings_revision(backend),
    }


def _staffing_revision(backend: Any) -> int | None:
    """The persisted ``staffing`` revision, or ``None`` when it cannot be read.

    Deliberately not part of :func:`_composition_revisions`: that dict is the
    composed bundle's declared inputs, and this is not a third one. It is how
    the write boundary tells a roster write apart from any other settings
    write, whatever route made it.
    """
    try:
        if not backend.initialized():
            return None
        return int(backend.store.get_revision("staffing"))
    except Exception:
        # A lightweight or partial backend answers nothing here; the caller
        # falls back to the method-name set alone.
        return None


def _effective_observed_revisions(
    revisions: dict[str, Any], observed: Any
) -> dict[str, Any]:
    """Overlay an observer's completed pair, preserving legacy test doubles."""
    if observed is None:
        return revisions
    effective_settings, effective_skills = observed
    return {
        **revisions,
        "settings": int(effective_settings),
        "skills": effective_skills,
    }


def _reconcile_once(backend: Any) -> Any:
    """Read the composition-input revisions and reconcile — the whole batch off
    the event loop. ``_composition_revisions`` does a fresh SQLite
    ``get_revision`` read (up to ``BUSY_TIMEOUT_MS`` under WAL contention) plus a
    skill-tree ``rglob`` stat walk; passing it as an *argument* to
    ``asyncio.to_thread`` would evaluate it on the loop before the thread is
    entered, so it must run inside the thread target — matching the
    ``/events`` fix, where the read batch moved wholesale into the worker.

    Returns what ``reconcile_derivations`` reports it recomputed, which is the
    loop's quiet/active signal.
    """
    revisions = _composition_revisions(backend)
    observer = getattr(backend, "_daemon_host_report_revision_observer", None)
    if observer is not None:
        revisions = _effective_observed_revisions(
            revisions,
            observer.observe(
                backend,
                settings=int(revisions["settings"]),
                skills=revisions["skills"],
            ),
        )
    return backend.reconcile_derivations(revisions)


@dataclass
class _CycleSweepState:
    """What one daemon lifetime carries between dependency-cycle sweeps."""

    #: The ``graph`` revision as of the last completed sweep. ``None`` until the
    #: first one, which is what makes a fresh daemon open with a full sweep.
    graph_revision: int | None = None
    pending: bool = False
    #: Cycle paths already reported, so a standing cycle costs one log line
    #: rather than one per tick, and a full sweep that no longer finds one can
    #: retract that one.
    reported: set[str] = field(default_factory=set)


def _cycle_sweep_once(
    backend: Any, state: _CycleSweepState, *, state_moved: bool
) -> None:
    """Walk whatever dependency edges have been rewritten since the last sweep
    and log every cycle they closed — the whole batch off the event loop, one
    line per cycle, so a graph carrying two of them says so.

    A dependency write can only close a cycle through the node it wrote, so the
    marked labels bound the walk to their ancestor cone. Dirt reaches this
    process two ways. ``_replace_dependencies`` marks the label it rewrote,
    which covers every write this process makes. The ``graph`` revision covers
    the writes it does not see: the agent's ``graph.*`` tools run in the MCP
    server process, whose in-memory marker this process cannot read, so a
    revision that moved means some other writer moved it — and with no labels to
    bound that, the sweep starts everywhere. ``graph_revision is None`` is the
    same case at daemon start, where the dirt of everything written while this
    daemon was down is exactly the whole graph.

    Starting everywhere is affordable because the black set in
    :func:`find_dependency_cycles` persists across starts: k starts cost one
    O(V+E) pass, not k of them, over an edge read that carries no node bodies.

    ``state_moved`` is the change in the file signature sampled this tick. With a
    settled sweep, an unchanged sample and no marked label skip the database read.

    Nothing here reaches a request path or a tool reply: a cycle is a tripwire
    for the owner, and the graph stays writable while it stands.
    """
    dirty: set[str] | None = None
    try:
        store = backend.store
        dirty = store.drain_dependency_dirt()
        if not dirty and not state_moved and not state.pending and state.graph_revision is not None:
            return
        # Read the revision before the edges. A write landing between the two is
        # then re-swept on the next tick; the other order would record it as
        # swept without ever walking it.
        revision = int(store.get_revision("graph"))
        full = state.graph_revision is None or revision != state.graph_revision
        if not dirty and not full:
            state.pending = False
            return
        adjacency = store.load_dependency_edges()
        starts = [label for label in sorted(dirty) if label in adjacency]
        if full:
            starts.extend(label for label in adjacency if label not in dirty)
        standing = {
            " -> ".join(cycle): cycle
            for cycle in find_dependency_cycles(adjacency, starts)
        }
        for path in sorted(standing):
            _report_cycle(backend, state, standing[path])
        if full:
            _retract_cycle_reports(backend, state, standing=set(standing))
    except Exception:
        state.pending = True
        if dirty is not None:
            store.restore_dependency_dirt(dirty)
        raise
    state.graph_revision = revision
    state.pending = False


def _report_cycle(backend: Any, state: _CycleSweepState, cycle: list[str]) -> None:
    """Log one cycle to the operator, once, keyed on the path itself."""
    path = " -> ".join(cycle)
    backend.logger.degraded(
        "warning",
        "daemon",
        "dependency_cycle_detected",
        f"Dependency cycle in the research graph: {path}",
        context={"cycle": list(cycle), "length": len(cycle) - 1},
        dedupe_key={"cycle": path},
    )
    state.reported.add(path)


def _retract_cycle_reports(
    backend: Any, state: _CycleSweepState, *, standing: set[str]
) -> None:
    """Close out every reported cycle this sweep no longer found.

    Per cycle, because a repair is per cycle: fixing one of several leaves the
    others standing, and their lines have to stand with them. Only a full sweep
    proves an absence at all — a sweep bounded to the marked labels says nothing
    about the rest of the graph — so this runs on those alone.
    """
    retracted = state.reported - standing
    for path in sorted(retracted):
        _log_loop_recovered(
            backend,
            event="dependency_cycle_cleared",
            message=f"Dependency cycle no longer present: {path}",
            dedupe_key={"cycle": path},
        )
    state.reported -= retracted


def _log_loop_degraded(
    backend: Any, *, event: str, message: str, dedupe_key: dict[str, Any], exc: BaseException
) -> None:
    """Log a background-loop failure once per dedupe key, and never let the
    logging itself kill the loop it is guarding."""
    try:
        backend.logger.degraded(
            "error",
            "daemon",
            event,
            message,
            context={"exception_type": type(exc).__name__, "exception": str(exc)},
            dedupe_key=dedupe_key,
        )
    except Exception:
        pass


def _log_loop_recovered(
    backend: Any, *, event: str, message: str, dedupe_key: dict[str, Any]
) -> None:
    """Log a background-loop recovery (a no-op unless a matching failure is
    active), guarded so logging cannot kill the loop."""
    try:
        backend.logger.recovered("daemon", event, message, dedupe_key=dedupe_key)
    except Exception:
        pass


async def _reconcile_loop(backend: Any, runtime: Any = None) -> None:
    """Reconcile the composed bundle against its declared input revisions.

    An MCP poke wakes this loop alongside the SSE stream, so a write recomposes
    the bundle as promptly as it repaints the UI.

    Idle backoff. Consecutive ticks that recompose nothing stretch the gap
    between reconciles toward ``_IDLE_BACKOFF_MAX_MULTIPLE`` base intervals, but
    the *wake* stays on the base interval so the cheap ``_state_signature`` gate
    still runs every tick. A change to the time or size of ``config.json``
    triggers a full reconcile read. A ``skill-source/`` edit waits out the
    stretch because it is sampled by the full stat walk.

    The tick carries a second passenger: the dependency-cycle sweep
    (:func:`_cycle_sweep_once`), which rides the same gate and the same backoff.
    A failed sweep retries on the next tick, independently of the cadence of
    recomposition. A settled sweep with no marked labels and an unchanged
    signature skips the graph read.
    """
    waiter = runtime.register_waiter() if runtime is not None else None
    quiet_ticks = 0
    ticks_since_reconcile = _IDLE_BACKOFF_MAX_MULTIPLE
    gate: _StateSignature | None = None
    cycle_state = _CycleSweepState()
    try:
        while True:
            last_check = time.monotonic()
            fresh_gate = await _read_input_gate(backend)
            ticks_since_reconcile += 1
            # Read before ``gate`` is advanced below: compare with the last tick
            # that read the revision.
            state_moved = fresh_gate != gate
            backed_off = (
                fresh_gate is not None
                and not state_moved
                and ticks_since_reconcile < _idle_backoff_multiple(quiet_ticks)
            )
            if backed_off:
                quiet_ticks += 1
            else:
                gate = fresh_gate
                ticks_since_reconcile = 0
                try:
                    reconciled = await asyncio.to_thread(_reconcile_once, backend)
                except Exception as exc:
                    # Compose failures are already logged inside
                    # request_compose. This guard additionally surfaces a
                    # *persistent* failure of the revision read or the reconcile itself
                    # (a corrupt or locked DB) that would otherwise die silently at the
                    # 2s cadence — recompose-on-config-change gone with zero log output.
                    # Deduped like run_transcript_sync_loop.
                    _log_loop_degraded(
                        backend,
                        event="reconcile_loop_failed",
                        message="Background derivation reconcile loop failed.",
                        dedupe_key={"loop": "reconcile"},
                        exc=exc,
                    )
                    # A tick that could not read its inputs is not a quiet tick: back
                    # off a failing DB and the recovery line waits out the stretch.
                    quiet_ticks = 0
                else:
                    _log_loop_recovered(
                        backend,
                        event="reconcile_loop_recovered",
                        message="Background derivation reconcile loop recovered after a prior failure.",
                        dedupe_key={"loop": "reconcile"},
                    )
                    quiet_ticks = quiet_ticks + 1 if not reconciled else 0
            if fresh_gate is not None and (not backed_off or cycle_state.pending):
                # ``None`` is a backend with no project paths — a test double, or
                # a daemon serving the wizard before a project exists. Neither
                # has a graph to sweep.
                try:
                    await asyncio.to_thread(
                        _cycle_sweep_once, backend, cycle_state, state_moved=state_moved
                    )
                except Exception as exc:
                    _log_loop_degraded(
                        backend,
                        event="cycle_sweep_failed",
                        message="Background dependency-cycle sweep failed.",
                        dedupe_key={"loop": "cycle_sweep"},
                        exc=exc,
                    )
                else:
                    _log_loop_recovered(
                        backend,
                        event="cycle_sweep_recovered",
                        message="Background dependency-cycle sweep recovered after a prior failure.",
                        dedupe_key={"loop": "cycle_sweep"},
                    )
            poked = await _wait_for_tick(
                waiter,
                ceiling=_DERIVATION_RECONCILE_INTERVAL_SECONDS,
                floor=_RECONCILE_POKE_FLOOR_SECONDS,
                last_check=last_check,
            )
            if poked:
                quiet_ticks = 0
    finally:
        if waiter is not None:
            runtime.unregister_waiter(waiter)


_HOOK_FIRING_CHECK_INTERVAL_SECONDS = 3600.0
_INFLIGHT_RECONCILE_INTERVAL_SECONDS = 900.0
# The discovery watcher's cadence over the attached origins. A wrong digest
# settles into `invalid` at the first pass at or
# after the thirty-second window, so this bounds that lag as well.
_SHARING_DISCOVERY_INTERVAL_SECONDS = 10.0

# A webview error message is a JS ``Error.message``, which the log keeps as the
# short explanation the redaction rules allow rather than whatever the stack
# happened to interpolate into it.
_VIEWER_ERROR_DETAIL_CHARS = 400


def _reconcile_inflight_once(backend: Any) -> None:
    """Settle every ``inflight`` target the record already decides, off the loop.

    Gated on initialization: the daemon serves the wizard before a project has a
    database, and the sweep reads ``targets``."""
    if not backend.initialized():
        return
    backend._reconcile_inflight_targets()


async def _inflight_reconcile_loop(backend: Any) -> None:
    """Settle stranded ``inflight`` targets at startup and while the daemon runs.

    The completion reconciliation's floor. Its other seams all ride a delivered
    event — the orchestrator's ``get_status``, a turn-end receipt — and the
    failure this guards is precisely the one where *no* hook post reaches the
    daemon: a lost stop then heals with no agent, no dashboard, and no hook
    envelope in the path. Sweeps before its first sleep, so a daemon restart is
    itself a reconcile.

    Coarse on purpose: the sweep is a no-op read when no target is inflight,
    and the event-driven seams already carry the responsive case."""
    while True:
        try:
            await asyncio.to_thread(_reconcile_inflight_once, backend)
        except Exception as exc:
            _log_loop_degraded(
                backend,
                event="inflight_reconcile_failed",
                message="Background inflight-target reconciliation failed.",
                dedupe_key={"loop": "inflight_reconcile"},
                exc=exc,
            )
        else:
            _log_loop_recovered(
                backend,
                event="inflight_reconcile_recovered",
                message="Background inflight-target reconciliation recovered after a prior failure.",
                dedupe_key={"loop": "inflight_reconcile"},
            )
        await asyncio.sleep(_INFLIGHT_RECONCILE_INTERVAL_SECONDS)


def _sharing_discovery_once(backend: Any) -> Any:
    """One discovery pass over the attached origins, off the loop, answering
    the pass's report, or ``None`` where no pass ran.

    Gated on initialization: the daemon serves the wizard before a project has
    a database, and the pass reads `sharing_origins`. A committed install this
    daemon left unfinished is retried first; while it
    stays unfinished its marker holds every store connection, so the pass waits
    for the retry that finishes it."""
    if not backend.initialized():
        return None
    try:
        finished = backend.sharing_retry_install()
    except Exception as exc:
        _log_loop_degraded(
            backend,
            event="sharing_install_retry_failed",
            message="Retrying the placements of a committed sharing install failed; "
            "the workspace waits for it.",
            dedupe_key={"loop": "sharing_install_retry"},
            exc=exc,
        )
        return None
    if finished is not None:
        _log_install_retry(backend, finished)
    return backend.sharing_discovery_pass()


def _log_local_failures(backend: Any, report: Any, logged: set[str]) -> None:
    """Log each origin a pass's report names with a local failure, once while
    reports name it, and its end once a report no longer does.

    ``logged`` is the loop's own record of the origins it has logged, kept
    across passes. A failure of the logging is passed over."""
    named = dict(report.local_failures)
    for origin_id, detail in named.items():
        try:
            backend.logger.degraded(
                "warning",
                "daemon",
                "sharing_local_failure",
                # The log line of a local failure that keeps an origin's checkpoints from being read.
                "A local failure keeps checkpoints of a sharing origin from being read on this machine; they are listed as arriving until it clears.",
                context={"origin_id": origin_id, "detail": detail},
                dedupe_key={"loop": "sharing_local_failure", "origin": origin_id},
            )
        except Exception:
            pass
        logged.add(origin_id)
    for origin_id in sorted(logged - set(named)):
        try:
            backend.logger.recovered(
                "daemon",
                "sharing_local_failure_recovered",
                # The log line of a local failure no longer met.
                "The local failure that kept a sharing origin's checkpoints from being read is no longer met.",
                context={"origin_id": origin_id},
                dedupe_key={"loop": "sharing_local_failure", "origin": origin_id},
            )
        except Exception:
            pass
        logged.discard(origin_id)


def _log_install_retry(backend: Any, report: dict[str, Any]) -> None:
    """Log what a retry did: the install it finished, with any placement it
    refused or what failed after its finish, and the recovery of the Pushes a
    held start left, which is tried again at the next pass where it could not
    read the origins."""
    install = report["install"]
    if install is not None:
        _log_loop_recovered(
            backend,
            event="sharing_install_retry_recovered",
            message="A retry of a committed sharing install's placements succeeded.",
            dedupe_key={"loop": "sharing_install_retry"},
        )
        if report["refused"]:
            backend.logger.warning(
                "sharing",
                "sharing_install_incomplete",
                "A retry finished a committed sharing install, and could not complete "
                "all of its placements.",
                context={**install, "refusal": report["refused"]},
            )
        else:
            backend.logger.info(
                "sharing",
                "sharing_install_finished",
                "A retry finished placing the files of a committed sharing install.",
                context=install,
            )
        if report["cleanup"]:
            backend.logger.warning(
                "sharing",
                "sharing_install_cleanup_failed",
                "A retry finished a committed sharing install, and removing its "
                "staging then failed; the next start removes it.",
                context={**install, "exception": report["cleanup"]},
            )
    if report["push_failure"]:
        backend.logger.degraded(
            "error",
            "sharing",
            "sharing_push_recovery_failed",
            "Recovering the Pushes a held start left could not read the origins; "
            "sharing operations wait, and the next pass tries again.",
            context={"exception": report["push_failure"]},
            dedupe_key={"loop": "sharing_push_recovery"},
        )
        return
    if report["pushes_recovered"]:
        backend.logger.recovered(
            "sharing",
            "sharing_push_recovery_recovered",
            "The Pushes a held start left were recovered after a prior failure.",
            dedupe_key={"loop": "sharing_push_recovery"},
        )
    for origin_id, reason in sorted(report["unavailable"].items()):
        backend.logger.warning(
            "sharing",
            "sharing_push_recovery_deferred",
            "The Push attempts a held start left in a sharing origin could not be "
            "recovered; they wait for a retry.",
            context={"origin_id": origin_id, "reason": reason},
        )
    if report["push"]:
        backend.logger.info(
            "sharing",
            "sharing_push_recovered",
            "Recovered the interrupted Push attempts a held start left.",
            context={"attempts": report["push"]},
        )


def _recover_sharing(backend: Any) -> bool:
    """Finish or discard an interrupted install, then recover interrupted Pushes.

    Runs at the daemon's start before any other store access: every other
    connection waits on an install marker a stopped daemon left in `committing`
    or `finishing`. What it could not complete is
    logged and the start proceeds. Answers whether an install stays unfinished,
    a step a retry can finish having failed: its marker then holds every store
    connection until the discovery watcher's retry finishes it.
    """
    try:
        report = backend.sharing_recover()
    except Exception as exc:
        backend.logger.error(
            "sharing",
            "sharing_recovery_failed",
            "Recovering interrupted sharing operations at startup failed.",
            context={"exception_type": type(exc).__name__, "exception": str(exc)},
        )
        return False
    if report["unfinished"]:
        backend.logger.error(
            "sharing",
            "sharing_install_unfinished",
            "A sharing install committed before the last stop, and recovery could "
            "not finish placing its files; the workspace waits for it until a "
            "retry finishes it.",
            context=report["unfinished"],
        )
        return True
    _log_sharing_recovery(backend, report)
    return False


def _log_sharing_recovery(backend: Any, report: dict[str, Any]) -> None:
    """Log what a recovery left: a committed install's refused placements, the
    origins whose folders did not answer, and the Push attempts it recovered."""
    if report["install"]:
        backend.logger.warning(
            "sharing",
            "sharing_install_incomplete",
            "A sharing install committed before the last stop, and recovery could "
            "not complete all of its placements.",
            context={"refusal": report["install"]},
        )
    for origin_id, reason in sorted(report["unavailable"].items()):
        backend.logger.warning(
            "sharing",
            "sharing_push_recovery_deferred",
            "The Push attempts of a sharing origin could not be recovered at "
            "startup; they wait for a retry.",
            context={"origin_id": origin_id, "reason": reason},
        )
    if report["push"]:
        backend.logger.info(
            "sharing",
            "sharing_push_recovered",
            "Recovered interrupted Push attempts at startup.",
            context={"attempts": report["push"]},
        )


def _sharing_flush_seen(backend: Any) -> None:
    """Write the watcher's last read of each folder the row does not hold yet,
    so the next process reads a `last_seen_at` as recent as this one's."""
    flush = getattr(backend, "sharing_flush_seen", None)
    if callable(flush) and backend.initialized():
        flush()


async def _sharing_discovery_loop(backend: Any) -> None:
    """Watch the attached origins for new checkpoints and advancing arrivals.

    Observation only: a pass classifies, records what it classified, and bumps
    the revisions the sharing SSE events and the arrival notifications ride. It
    never Pushes, Pulls, or writes a draft. Passes before its first sleep, so the
    arrival notifications are back within one pass of a restart.

    A local failure that keeps an origin's checkpoints from being read is
    logged once while the passes' reports name the origin, and its end once
    (`_log_local_failures`); a pass that raises, or answers no report, changes
    nothing of it."""
    logged: set[str] = set()
    while True:
        try:
            report = await asyncio.to_thread(_sharing_discovery_once, backend)
        except Exception as exc:
            _log_loop_degraded(
                backend,
                event="sharing_discovery_failed",
                message="Background sharing discovery pass failed.",
                dedupe_key={"loop": "sharing_discovery"},
                exc=exc,
            )
        else:
            _log_loop_recovered(
                backend,
                event="sharing_discovery_recovered",
                message="Background sharing discovery recovered after a prior failure.",
                dedupe_key={"loop": "sharing_discovery"},
            )
            if report is not None:
                _log_local_failures(backend, report, logged)
        await asyncio.sleep(_SHARING_DISCOVERY_INTERVAL_SECONDS)


async def _hook_firing_check_loop(backend: Any) -> None:
    """Hourly proactive watch on the pre_call attribution hook — behavioral
    firing over the active window — so a silently-dead hook (e.g. a Codex
    upgrade that re-keyed its workspace trust, or a Claude Code hook process
    that stopped injecting) is caught even with no dashboard attached. The
    check self-gates to harnesses whose adapter declares a hook-firing surface,
    so the loop is a cheap hourly no-op elsewhere. Sleeps first: startup
    readiness already covers t=0."""
    while True:
        await asyncio.sleep(_HOOK_FIRING_CHECK_INTERVAL_SECONDS)
        try:
            await asyncio.to_thread(backend._hook_firing_cadence_check)
        except Exception as exc:
            # A transient read/parse error must not kill the background loop, but
            # a *persistent* one (the check silently dead) must not vanish either
            # — log it once per dedupe key with a recovery line.
            _log_loop_degraded(
                backend,
                event="hook_firing_check_failed",
                message="Hourly attribution-hook cadence check failed.",
                dedupe_key={"loop": "hook_firing_check"},
                exc=exc,
            )
        else:
            _log_loop_recovered(
                backend,
                event="hook_firing_check_recovered",
                message="Hourly attribution-hook cadence check recovered after a prior failure.",
                dedupe_key={"loop": "hook_firing_check"},
            )


def _resolve_harness_version(backend: Any) -> None:
    """Resolve the active provider's harness version, where it has one."""
    paths = getattr(backend, "paths", None)
    resolve = getattr(backend.provider, "resolve_harness_version", None)
    if callable(resolve):
        resolve(getattr(paths, "root", None))


async def _startup_derivations(app: Any, backend: Any, runtime: Any = None) -> None:
    """The startup work that used to gate the daemon's ready line.

    A daemon announces itself as soon as it is bound; this task runs behind
    that announcement, so a slow host no longer reads as a dead daemon to the
    extension's spawn deadline. Order matters: the installed harness version is
    resolved first, so every later step reads the installed major; the
    project's Python environment is created before the compose that names its
    interpreter, the compose stamps the bundles, the priming records the
    baseline that compose produced, and only then does the transcript sync
    loop — the tick that competes hardest for the GIL — start.

    Every blocking step goes through ``asyncio.to_thread``: the version
    resolution is one ``--version`` spawn; the others are each a fresh
    SQLite connect plus a skill-tree stat walk, for the venv step a ``uv``
    subprocess that may download a build for a pin this machine has not
    installed, and for the compose one subprocess probe per enabled capability
    — a blocking call on the loop would stall ``/health`` for the whole step.
    """
    import os

    # First: resolve the installed harness version (OpenCode's `--version`,
    # remembered per executable), so every compose, readiness pass and
    # capabilities read after it renders and reports the installed major. It
    # runs behind the ready line like everything else here; until it lands an
    # instance built cold is replaced at its next access.
    try:
        await asyncio.to_thread(_resolve_harness_version, backend)
    except Exception as exc:
        _log_loop_degraded(
            backend,
            event="reconcile_loop_failed",
            message="Startup harness version resolution failed.",
            dedupe_key={"loop": "reconcile", "step": "startup_harness_version"},
            exc=exc,
        )

    # Ahead of the compose: the Python capability advertises the venv's
    # interpreter, so the environment has to exist before the bundles naming it
    # are rendered. This is also what gives a project initialized before the
    # daemon built environments one, on its next engine start. Best-effort
    # inside, and guarded here for the same reason the steps below are: an
    # exception escaping would skip the loop creations at the end.
    ensure_venv = getattr(backend, "ensure_project_venv", None)
    if callable(ensure_venv):
        try:
            await asyncio.to_thread(ensure_venv, trigger="startup")
        except Exception as exc:
            _log_loop_degraded(
                backend,
                event="reconcile_loop_failed",
                message="Startup project-environment creation failed.",
                dedupe_key={"loop": "reconcile", "step": "startup_project_venv"},
                exc=exc,
            )

    # Startup recompose keeps bundles fresh for the wizard/readiness. The
    # ``openphysics upgrade`` shim suppresses it (env flag) so its own
    # drift-checked regeneration is authoritative: otherwise this
    # unconditional recompose would silently heal a user's generated-file
    # edit before the upgrade endpoint could report or stage it
    # (authored-source safety). ``request_compose`` reads the same flag, which
    # is what makes the suppression complete; this check states the intent at
    # the call site and skips the thread hop.
    if os.environ.get("OPENPHYSICS_SUPPRESS_AUTONOMOUS_COMPOSE") != "1":
        try:
            await asyncio.to_thread(_request_compose, backend, trigger="startup")
        except Exception as exc:
            # Same reasoning as the priming step below, and the same reason it
            # cannot be left to the seam's own guards: an exception escaping
            # here would skip the two task creations at the end of this
            # function, and a daemon with no reconcile loop and no transcript
            # sync loop is exactly the silent wedge this stage exists to end.
            _log_loop_degraded(
                backend,
                event="reconcile_loop_failed",
                message="Startup skill composition failed.",
                # Its own key: the priming guard below and the reconcile loop
                # share ``{"loop": "reconcile"}``, and a boot where both this
                # and the priming fail would otherwise record only the first.
                dedupe_key={"loop": "reconcile", "step": "startup_compose"},
                exc=exc,
            )
    # Prime the derivation manager against the just-composed baseline (the
    # first reconcile records revisions without recomposing), then run the
    # reconciler in the background so a later config change recomposes even
    # with no UI attached. In-band writes also recompose synchronously in
    # ``_wrap``; both paths go through the same seam, so a change composes
    # exactly once.
    try:
        await asyncio.to_thread(_reconcile_once, backend)
        # Opportunistic only: this method schedules the service's normal
        # single-flight owner and returns immediately.  It follows startup
        # composition + initial reconciliation so its result is applicable to
        # the initialized daemon state.
        prewarm = getattr(backend, "prewarm_readiness", None)
        if callable(prewarm):
            prewarm()
    except Exception as exc:
        # This work runs behind the ready line now, so a failure here can no
        # longer refuse the boot — and must not take the loops down with it,
        # or a daemon that could not prime would never reconcile again. The
        # loop's own recovery line clears this on its first good tick.
        _log_loop_degraded(
            backend,
            event="reconcile_loop_failed",
            message="Startup derivation priming failed.",
            dedupe_key={"loop": "reconcile"},
            exc=exc,
        )
    app.state.reconcile_task = asyncio.create_task(_reconcile_loop(backend, runtime))
    # Transcript sync writes to ``.openphysics/graph.db`` and
    # ``.openphysics/transcript_cursors.json``; in authoring mode there is
    # no research project to sync against, and the loop would error every
    # tick on the missing database. Gate it.
    if (
        hasattr(backend, "run_transcript_sync_loop")
        and not backend.paths.authoring_mode
    ):
        app.state.transcript_task = asyncio.create_task(
            backend.run_transcript_sync_loop()
        )


#: How often the watchdog wakes to measure its own lateness.
_LIVENESS_TICK_SECONDS = 1.0
#: How often the heartbeat row is written. Coarse on purpose: it exists so a
#: wedge leaves a measurable gap, not to trace the daemon's work.
_LIVENESS_HEARTBEAT_SECONDS = 300.0
#: A wake this much later than asked for is a stalled loop, not jitter.
_LIVENESS_STALL_OVERRUN_SECONDS = 5.0
#: One stall line per bucket: a loop stalled for minutes costs a line a minute.
_LIVENESS_STALL_BUCKET_SECONDS = 60.0


async def _liveness_watchdog(backend: Any, runtime: Any = None) -> None:
    """Heartbeat rows and an event-loop stall watchdog.

    The wedge in ``daemon-wedge-stale-projections`` left no trace at all: the
    log's ``daemon_started``/``daemon_stopped`` rows bracketed the window
    with nothing inside it. A coarse periodic row turns that into a measurable
    gap, and a wake that lands late says the event loop — not the log writer —
    is what stopped.
    """
    started = time.monotonic()
    next_wake = started
    last_heartbeat = started
    last_stall_bucket: int | None = None
    while True:
        next_wake += _LIVENESS_TICK_SECONDS
        delay = next_wake - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        now = time.monotonic()
        overrun = now - next_wake
        # Never chase a missed schedule: after a long stall the next wake is
        # one tick from now, not a burst of catch-up wakes.
        next_wake = now
        if overrun >= _LIVENESS_STALL_OVERRUN_SECONDS:
            bucket = int(now // _LIVENESS_STALL_BUCKET_SECONDS)
            if bucket != last_stall_bucket:
                last_stall_bucket = bucket
                context = _daemon_log_context(backend, runtime)
                context["overrun_ms"] = int(overrun * 1000)
                _liveness_log(
                    backend,
                    "warning",
                    "event_loop_stalled",
                    "The daemon's event loop was blocked past its scheduled wake.",
                    context,
                )
        if now - last_heartbeat >= _LIVENESS_HEARTBEAT_SECONDS:
            last_heartbeat = now
            context = _daemon_log_context(backend, runtime)
            context["uptime_seconds"] = int(
                runtime.uptime_seconds if runtime is not None else now - started
            )
            context["open_sse_streams"] = (
                runtime.open_streams if runtime is not None else 0
            )
            _liveness_log(
                backend,
                "info",
                "daemon_heartbeat",
                "OpenPhysics daemon is alive.",
                context,
            )


def _liveness_log(
    backend: Any, level: str, event: str, message: str, context: dict[str, Any]
) -> None:
    """Write one watchdog row. Instrumentation never breaks the daemon."""
    logger = getattr(backend, "logger", None)
    log_method = getattr(logger, level, None)
    if not callable(log_method):
        return
    try:
        log_method("daemon", event, message, context=context)
    except Exception:  # noqa: BLE001 — logging is subordinate to primary work
        pass


#: Ceiling on the whole shutdown wait for work already in flight, shared by its
#: two legs. The compose mutex's own ceiling
#: (``service._COMPOSE_LOCK_TIMEOUT_SECONDS``) is the precedent: a pass that
#: outlives it is already wedged by that lock, so waiting longer buys nothing
#: and holds a shutdown the user asked for.
_SHUTDOWN_WAIT_BOUND_SECONDS = 120.0
#: How often a wait that is still running says so, on the stall watchdog's
#: cadence.
_SHUTDOWN_WAIT_PROGRESS_SECONDS = 5.0
#: How often a leg with no completion event to park on looks again: the rebuild,
#: which reports through a job record, and the moment between a compose flight
#: clearing and the rerun it retained registering its own.
_SHUTDOWN_WAIT_POLL_SECONDS = 0.05

#: How long a setup action asked through ``POST /provider/setup-action``, and
#: the setup of a switch asked through ``POST /settings/provider``, waits in
#: all for the compose mutex, counted from the action's start: below the 30 s
#: the command line's client waits and the 60 s the extension's does, so an
#: action never starts after its caller has given up.
_SETUP_ACTION_LOCK_WAIT_SECONDS = 25.0


async def _await_work_in_flight(backend: Any, runtime: Any = None) -> None:
    """Hold shutdown until the writers already inside the project tree settle.

    Two waits sharing one bound — a compose pass, then a write into the
    project's Python environment — repeated until both readers agree there is
    nothing left. Both write files the user is told are no longer being written
    once the engine reports stopped, and neither runs on a task the event loop
    can cancel — the compose pass on a detached thread, the environment work on
    a thread the startup task's cancellation does not reach.

    **The legs repeat because finishing one can arm the other**, and the repeat
    is deliberately shallow: it re-reads both readers once, immediately, and
    goes round only if that reading is not clear. So it catches an arming that
    is *simultaneous* with the legs settling, and nothing later — it is not a
    general answer to "work this process starts on its own", and must not be
    relied on as one.

    What actually keeps the environment workers safe is that each of them
    composes **inline**, on the thread still inside its
    ``_project_venv_write()`` block, so the pass finishes inside the window the
    environment leg is already holding for. Both terminal paths do this
    (``_finish_install_job``, ``_finish_project_venv_rebuild``), and both are
    the same two places that bump the ``settings`` revision — which matters,
    because a bump left for the reconcile loop to notice would be acted on a
    tick (2 s) later, after the counter dropped and after this wait returned.
    A third such writer must compose inline too; the loop below will not cover
    it, and ``test_every_settings_bump_composes_inline`` is what says so.

    The repetition cannot extend the bound. ``deadline`` is computed once here
    and passed by value into every leg on every iteration; no leg and no
    iteration recomputes it. A leg returns false only when it gave up on that
    deadline, and that ends the whole wait rather than sending it round again.
    Each iteration that does go round costs at least one poll interval, so the
    loop makes progress toward the bound rather than spinning against it.

    Nothing new can arrive behind either wait through *this daemon's own HTTP
    surface*, which is why these waits need no writer registry:
    ``uvicorn.Server.shutdown()`` closes the listening sockets, winds down the
    connections it already has and awaits their handler tasks, all before it
    calls ``lifespan.shutdown()`` — which is what runs the ``finally`` these
    waits live in. That argument is about *arrival*, not about coverage: each
    leg's own reader is what covers the work already running, whichever path
    started it, so nothing here rests on uvicorn to hide a writer neither
    reader can see. It says nothing about work this process starts on its own,
    which is what the loop below is for.

    That drain provably terminates, which is what makes the ordering a
    guarantee rather than a hazard. The ``/events`` stream ends on the server's
    exit flag, checked on the same 2 s tick it checks for disconnection, so an
    editor window's open stream costs about one tick instead of parking the
    drain for as long as the window lives; and ``run_daemon`` caps the drain at
    ``timeout_graceful_shutdown=5`` for anything else holding a connection.
    Five seconds ahead of these waits keeps the pair inside the extension's own
    ``ENGINE_STOP_CONFIRM_MS``.

    The claim is scoped to this daemon's HTTP surface deliberately. A config
    write through the MCP tool surface runs the same environment work inside the
    MCP server's own process, against that process's own lock, which this daemon
    cannot observe by any means.
    """
    progress = _ShutdownWaitProgress(started=time.monotonic())
    deadline = progress.started + _SHUTDOWN_WAIT_BOUND_SECONDS
    while True:
        # Both legs run even when the first gives up. A leg handed an expired
        # deadline takes one reading and returns without sleeping, so the cost
        # is nothing and the record gains what the daemon walked out over: a
        # compose that blew the bound while the environment was *also* being
        # written used to report only the compose.
        composed = await _await_compose_in_flight(backend, runtime, deadline, progress)
        environment = await _await_project_venv_write(
            backend, runtime, deadline, progress
        )
        if not (composed and environment):
            return
        if not _work_still_in_flight(backend):
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        # One leg's completion armed the other. Go round, but never faster than
        # the poll interval: that is what makes each iteration progress toward
        # the bound rather than spin against it.
        await asyncio.sleep(min(remaining, _SHUTDOWN_WAIT_POLL_SECONDS))


@dataclass
class _ShutdownWaitProgress:
    """The wait's own clock, shared by both legs and across re-entries.

    ``started`` is when the whole wait began, so a progress row reports how
    long the user has actually been waiting rather than restarting at each
    pass of the legs. ``last_logged`` is shared for the same reason: the
    cadence belongs to the wait, not to whichever leg happens to be parked.
    """

    started: float
    last_logged: float = field(default=-1.0)

    def due(self, now: float) -> bool:
        if self.last_logged < 0:
            self.last_logged = self.started
        if now - self.last_logged < _SHUTDOWN_WAIT_PROGRESS_SECONDS:
            return False
        self.last_logged = now
        return True

    def waited(self, now: float) -> float:
        return round(now - self.started, 1)


def _work_still_in_flight(backend: Any) -> bool:
    """Whether either reader reports work, asked between two passes of the legs.

    Defensive on both: a backend that cannot answer holds nothing, which is the
    same reading each leg takes when its own reader raises or is missing.
    """
    coordinator = getattr(backend, "_compose_coordinator", None)
    if coordinator is not None:
        try:
            if coordinator.in_flight().state != "idle":
                return True
        except Exception:  # noqa: BLE001 — a seam that cannot answer holds nothing
            pass
    in_flight = getattr(backend, "project_venv_write_in_flight", None)
    if callable(in_flight):
        try:
            return bool(in_flight())
        except Exception:  # noqa: BLE001 — likewise
            return False
    return False


async def _await_compose_in_flight(
    backend: Any, runtime: Any, deadline: float, progress: "_ShutdownWaitProgress"
) -> bool:
    """Wait out a compose pass, looping against the coordinator's own status.

    One wait on one flight's event is not enough: ``_settle`` clears the flight
    and sets that event *before* it starts the rerun a retained demand asked
    for, so a single wait returns exactly as the next writer begins. The loop
    re-reads the coordinator until it reads ``idle``.

    Returns whether the pass settled. ``False`` means the leg gave up on
    ``deadline``, which ends the whole wait rather than re-running the legs.
    ``progress`` carries the whole wait's clock and log cadence.
    """
    # Never build the seam to ask: a daemon that composed nothing has nothing
    # in flight, and constructing one would pay the skills import for the
    # answer.
    coordinator = getattr(backend, "_compose_coordinator", None)
    if coordinator is None:
        return True
    started = progress.started
    while True:
        try:
            snapshot = coordinator.in_flight()
        except Exception:  # noqa: BLE001 — a seam that cannot answer holds nothing
            return True
        if snapshot.state == "idle":
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            age = time.monotonic() - (snapshot.started_at or started)
            _shutdown_wait_expired(
                backend,
                runtime,
                leg="compose",
                message="Gave up waiting for a compose pass and shut down anyway.",
                context={"trigger": snapshot.trigger or "", "age_seconds": round(age, 1)},
            )
            return False
        if snapshot.done is None:
            # Non-idle with no flight: the pass settled between the two reads,
            # or the rerun it retained has not registered its own yet. Look
            # again rather than read it as idle.
            await asyncio.sleep(min(remaining, _SHUTDOWN_WAIT_POLL_SECONDS))
        else:
            # A ``threading.Event``, so this parks a worker rather than polling.
            # The progress cadence is what bounds each wait, not the work.
            await asyncio.to_thread(
                snapshot.done.wait, min(remaining, _SHUTDOWN_WAIT_PROGRESS_SECONDS)
            )
        now = time.monotonic()
        if progress.due(now):
            _shutdown_wait_progress(
                backend,
                runtime,
                leg="compose",
                message="Shutdown is still finishing a compose pass.",
                context={
                    "trigger": snapshot.trigger or "",
                    "waited_seconds": progress.waited(now),
                },
            )


async def _await_project_venv_write(
    backend: Any, runtime: Any, deadline: float, progress: "_ShutdownWaitProgress"
) -> bool:
    """Wait out a write into ``<project>/.venv``, on what is left of the bound.

    One question, asked of one reader, whichever path started the write — the
    daemon's own startup derivations, a capability-enable transition, the
    Install action, or a rebuild. A rebuild is ``uv venv`` then a network-bound
    reinstall, minutes of writing into the project tree, and a creation on a
    machine that has to download the base build is not much shorter; both leave
    a half-built environment behind if the engine walks out on them, and item
    34's own answer to that is recovery rather than prevention.

    Asking one reader is deliberate. The three entry points were covered by
    three different mechanisms — the rebuild by its job record, an enable by
    uvicorn draining the request handler it runs inside, the startup build by
    neither — and it was that asymmetry that hid the startup case.
    :meth:`BackendService.project_venv_write_in_flight` now answers for all of
    them, so this leg does not have to know which one is running.
    """
    in_flight = getattr(backend, "project_venv_write_in_flight", None)
    if not callable(in_flight):
        return True
    started = progress.started
    while True:
        try:
            running = bool(in_flight())
        except Exception:  # noqa: BLE001 — a service that cannot answer holds nothing
            return True
        if not running:
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _shutdown_wait_expired(
                backend,
                runtime,
                leg="project_venv",
                message=(
                    "Gave up waiting for a write to the project's Python "
                    "environment and shut down anyway."
                ),
                context={"age_seconds": round(time.monotonic() - started, 1)},
            )
            return False
        # The writers report through a counter and a job record, not an event,
        # so this leg looks rather than parks.
        await asyncio.sleep(min(remaining, _SHUTDOWN_WAIT_POLL_SECONDS))
        now = time.monotonic()
        if progress.due(now):
            _shutdown_wait_progress(
                backend,
                runtime,
                leg="project_venv",
                message=(
                    "Shutdown is still finishing a write to the project's "
                    "package environments."
                ),
                context={"waited_seconds": progress.waited(now)},
            )


def _shutdown_wait_progress(
    backend: Any, runtime: Any, *, leg: str, message: str, context: dict[str, Any]
) -> None:
    payload = _daemon_log_context(backend, runtime)
    payload["wait"] = leg
    payload.update(context)
    _liveness_log(backend, "info", "daemon_shutdown_waiting", message, payload)


def _shutdown_wait_expired(
    backend: Any, runtime: Any, *, leg: str, message: str, context: dict[str, Any]
) -> None:
    """A wait that ran out is never silent: shutdown proceeds over a live writer."""
    payload = _daemon_log_context(backend, runtime)
    payload["wait"] = leg
    payload["bound_seconds"] = _SHUTDOWN_WAIT_BOUND_SECONDS
    payload.update(context)
    _liveness_log(backend, "error", "daemon_shutdown_wait_expired", message, payload)


def _server_is_exiting(app: Any) -> bool:
    """Whether the uvicorn server serving ``app`` has been told to stop.

    ``run_daemon`` registers the server on ``app.state``, and
    ``POST /admin/shutdown`` reads it the same way. An app built through
    :func:`create_app` alone carries no reference and is never exiting.
    """
    server = getattr(getattr(app, "state", None), "server", None)
    return bool(getattr(server, "should_exit", False))


class _UnicodeJSONRequest(Request):
    """Validate the decoded body at FastAPI's JSON read."""

    async def json(self) -> Any:
        decoded = await super().json()
        if contains_lone_surrogate(decoded):
            raise HTTPException(status_code=400, detail=INVALID_UNICODE_TEXT)
        return decoded


class _UnicodeJSONRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()
        bodyless_write = self.body_field is None and bool(
            self.methods - {"GET", "HEAD", "OPTIONS"}
        )

        async def route(request: Request):
            checked = _UnicodeJSONRequest(request.scope, request.receive)
            if bodyless_write:
                content_type = Message()
                content_type["content-type"] = checked.headers.get("content-type", "application/json")
                subtype = content_type.get_content_subtype()
                if (
                    content_type.get_content_maintype() == "application"
                    and (subtype == "json" or subtype.endswith("+json"))
                    and await checked.body()
                ):
                    try:
                        await checked.json()
                    except json.JSONDecodeError as exc:
                        # Match FastAPI's JSON syntax detail.
                        raise RequestValidationError([{
                            "type": "json_invalid", "loc": ("body", exc.pos),
                            "msg": "JSON decode error", "input": {}, "ctx": {"error": exc.msg},
                        }]) from exc
                    except UnicodeDecodeError as exc:
                        raise HTTPException(status_code=400, detail=INVALID_UNICODE_TEXT) from exc
            return await handle(checked)

        return route


_BAD_PERCENT_ESCAPE = re.compile(rb"%(?![0-9a-fA-F]{2})")


def _valid_encoded_url_part(raw: bytes) -> bool:
    if _BAD_PERCENT_ESCAPE.search(raw):
        return False
    try:
        unquote_to_bytes(raw).decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _target_reason(payload: dict[str, Any] | None) -> str | None:
    reason = (payload or {}).get("reason")
    if reason is not None and not isinstance(reason, str):
        raise HTTPException(status_code=400, detail=REASON_MUST_BE_TEXT)
    return reason


def create_app(
    project_root: str | Path | None = None,
    *,
    service: BackendService | None = None,
    runtime: DaemonRuntime | None = None,
    auth_token: str | None = None,
) -> Any:
    from fastapi import Body, FastAPI, Query
    from .project import ProjectPaths

    backend = service or BackendService(project_root, process="daemon")
    from .layout.daemon import LayoutService, install_routes as install_layout_routes

    layout_service = LayoutService(backend, runtime)
    # One observer is shared by the reconcile worker and every SSE stream this
    # app creates.  Storing it on the backend lets the existing one-argument
    # reconcile seam retain its public/test shape while still participating in
    # the same first-observation baseline and dedupe state.
    revision_observer = _HostReportRevisionObserver()
    setattr(backend, "_daemon_host_report_revision_observer", revision_observer)
    manages_project_schema = isinstance(getattr(backend, "paths", None), ProjectPaths)

    def schema_refusal(
        target: BackendService, *, bootstrap: bool = False, pending_wizard: bool = False,
    ) -> str | None:
        from .store import migration

        paths = getattr(target, "paths", None)
        if not isinstance(paths, ProjectPaths) or paths.authoring_mode or migration.database_is_missing(paths.db_path):
            return None
        stamped = migration.stamped_schema_version(paths.db_path)
        if stamped == migration.SCHEMA_VERSION:
            return None
        if stamped == 0 and (
            bootstrap or (pending_wizard and target.first_initialization_phase() == "stages")
        ) and migration.is_empty_setup_database(paths.db_path):
            return None
        return "The project database is unavailable to this engine. Check OpenPhysics readiness for the schema status."

    @asynccontextmanager
    async def _lifespan(app: FastAPI):
        layout_service.loop = asyncio.get_running_loop()
        logged_start = runtime is None or backend.initialized()
        if logged_start:
            backend.logger.info(
                "daemon",
                "daemon_started",
                "OpenPhysics daemon started.",
                context=_daemon_log_context(backend, runtime),
            )
        # The daemon is the only process that knows both versions — the
        # frontend one reaches the backend as spawn environment — and the
        # project lock admits one of it at a time, so this is the seam where
        # the pair is whole and the comparison runs once per transition.
        # Authoring mode reports initialized off a marker and has no graph.db.
        if backend.initialized() and not backend.paths.authoring_mode:
            _migrate_persisted_schema(backend)
        schema_ready = schema_refusal(backend) is None
        if schema_ready and backend.initialized() and not backend.paths.authoring_mode:
            # A sharing install a stopped daemon left behind holds every other
            # store connection off, so it is finished or discarded first, then
            # interrupted Pushes are recovered — before the discovery watcher's
            # first pass and before any route answers.
            held = await asyncio.to_thread(_recover_sharing, backend)
            # An install recovery could not finish holds every store
            # connection on its marker until the discovery watcher's retry
            # finishes it; the rest of this start's store work waits for the
            # next start.
            if not held:
                _record_version_transition(backend, runtime)
                # A project that predates staffing presets meets them here: an
                # untouched roster takes the provider's default, once. Best
                # effort — a failure is a warning row, never a refused boot.
                try:
                    backend.seed_default_staffing(trigger="startup")
                except Exception as exc:
                    backend.logger.warning(
                        "provider",
                        "staff_default_seed_failed",
                        "Could not seed the default staffing preset at startup.",
                        context={"exception_type": type(exc).__name__, "exception": str(exc)},
                    )
                # Audit the workflow state machine on every daemon boot.
                # Mitigates the failure mode: "target stuck in an
                # unreachable state". A divergence raises InvalidTransition
                # and the daemon refuses to start (FastAPI propagates the
                # lifespan exception to uvicorn, which aborts) — so it stays
                # ahead of the ready line, where a refusal still means the
                # daemon never announced itself.
                from .workflow import audit_startup

                # ``closing`` closes the connection: ``sqlite3``'s own ``with`` only
                # manages a transaction, so the FD (a file handle on graph.db on
                # Windows) would otherwise live in this suspended lifespan frame for
                # the daemon's whole life. ``audit_startup`` only reads.
                with closing(backend.store._connect()) as conn:
                    audit_startup(conn)
            # Reconcile the git committer identity. Setup writes it once, at
            # project creation — so a project that predates the identity
            # mechanism, or one whose host identity disappeared since, would
            # otherwise carry no resolvable identity and fail every commit with
            # nothing repairing it. Idempotent and best-effort: a no-op when the
            # identity already matches, and it never raises.
            backend.reconcile_git_identity()
        graph_workers_started = False
        app.state.graph_workers_started = False

        def start_graph_workers() -> None:
            nonlocal graph_workers_started
            if graph_workers_started or app.state.resume_graph_workers is None:
                return
            graph_workers_started = True
            app.state.graph_workers_started = True
            if not backend.paths.authoring_mode:
                app.state.hook_firing_task = asyncio.create_task(_hook_firing_check_loop(backend))
                app.state.inflight_reconcile_task = asyncio.create_task(_inflight_reconcile_loop(backend))
                app.state.sharing_discovery_task = asyncio.create_task(_sharing_discovery_loop(backend))
            # Expensive startup work runs behind the ready line.
            app.state.startup_task = asyncio.create_task(_startup_derivations(app, backend, runtime))

        loop = asyncio.get_running_loop()
        app.state.resume_graph_workers = lambda: loop.call_soon_threadsafe(start_graph_workers)
        if schema_ready:
            start_graph_workers()
        # The heartbeat remains available while the wizard repairs the project.
        app.state.liveness_task = asyncio.create_task(_liveness_watchdog(backend, runtime))
        try:
            yield
        finally:
            app.state.resume_graph_workers = None
            # Stop scheduling before shutdown. A running native solve survives
            # with its execution guard and can be adopted by the next daemon.
            await asyncio.to_thread(layout_service.close)
            # First, before the stop flag and before any cancellation: hold
            # shutdown until the work already writing into the project tree has
            # settled. A compose pass runs on a detached thread the loop cannot
            # cancel, so setting the flag first would race a pass mid-write, and
            # the user who stopped the engine to move or hand-edit the project
            # would be racing a writer they were told was gone.
            await _await_work_in_flight(backend, runtime)
            # Tell the synchronous workers to stop before anything is cancelled:
            # a transcript sync pass runs on a thread the event loop cannot
            # interrupt, so the flag is what ends it in bounded time.
            stop_requested = getattr(backend, "_stop_requested", None)
            if stop_requested is not None:
                stop_requested.set()
            startup_task = getattr(app.state, "startup_task", None)
            task = getattr(app.state, "transcript_task", None)
            reconcile_task = getattr(app.state, "reconcile_task", None)
            hook_firing_task = getattr(app.state, "hook_firing_task", None)
            liveness_task = getattr(app.state, "liveness_task", None)
            inflight_reconcile_task = getattr(
                app.state, "inflight_reconcile_task", None
            )
            sharing_discovery_task = getattr(
                app.state, "sharing_discovery_task", None
            )
            for background in (
                startup_task,
                task,
                reconcile_task,
                hook_firing_task,
                liveness_task,
                inflight_reconcile_task,
                sharing_discovery_task,
            ):
                if background is not None:
                    background.cancel()
                    try:
                        await background
                    except asyncio.CancelledError:
                        pass
            # The discovery watcher keeps each folder's last read in memory
            # between its row writes; a clean stop writes them. It waits out a
            # pass the cancelled loop left running on its thread.
            try:
                await asyncio.to_thread(_sharing_flush_seen, backend)
            except Exception as exc:
                _log_loop_degraded(
                    backend,
                    event="sharing_seen_flush_failed",
                    message="Writing the sharing discovery reads at shutdown failed.",
                    dedupe_key={"loop": "sharing_discovery", "step": "flush"},
                    exc=exc,
                )
            # Caller cancellation never cancels these tasks.  Lifespan shutdown
            # is the one terminal boundary where their event-loop wrappers are
            # retired; the service's synchronous owner remains independently
            # single-flight if a worker has already entered it.
            report_tasks = getattr(app.state, "host_report_tasks", {})
            for record in tuple(report_tasks.values()):
                record.task.cancel()
            for record in tuple(report_tasks.values()):
                try:
                    await record.task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    # The request which owned this task has already received (or
                    # abandoned) its error.  Shutdown must not re-raise it.
                    pass
            report_tasks.clear()
            # Startup readiness is intentionally opportunistic, but its
            # service-owned thread must not outlive this app instance. Join it
            # off the event loop after route tasks have retired; the underlying
            # host probes are bounded, so shutdown remains finite.
            wait_for_readiness = getattr(
                backend, "wait_for_readiness_refresh", None
            )
            if callable(wait_for_readiness):
                await asyncio.to_thread(wait_for_readiness)
            if logged_start or backend.initialized():
                backend.logger.info(
                    "daemon",
                    "daemon_stopped",
                    "OpenPhysics daemon stopped.",
                    context=_daemon_log_context(backend, runtime),
                )

    app = FastAPI(title="openphysics-daemon", version="0.1.0", lifespan=_lifespan)
    app.router.route_class = _UnicodeJSONRoute
    app.state.host_report_tasks = {}
    app.state.layout_service = layout_service
    install_layout_routes(app, layout_service)

    def _run_host_report(kind: str) -> tuple[Any, bool]:
        """Run one UI report in a worker, preserving pre-init route policy.

        Returns the report and whether the service answered it from its own
        fresh envelope, which is what the completion record is logged against.
        """
        # `/readiness` has always been a research-project-only endpoint (409
        # before initialization).  `/capabilities`, conversely, deliberately
        # feeds Wizard pre-init capability choices and must remain available.
        if kind == "readiness" and not backend.initialized():
            raise ProjectNotInitializedError("OpenPhysics project not initialized")
        return backend.host_report_for_ui(kind)

    def _start_host_report_task(kind: str, epoch: int) -> _HostReportTask:
        """Install exactly one event-loop task for ``kind``/``epoch``.

        This helper is invoked only on the app's event loop.  A completion
        callback clears only its own record, so an old task cannot erase a newer
        epoch installed after it settled.
        """
        task = asyncio.create_task(_HOST_REPORT_TO_THREAD(_run_host_report, kind))
        record = _HostReportTask(epoch=epoch, task=task)
        app.state.host_report_tasks[kind] = record

        def _cleanup(_done: asyncio.Task[Any]) -> None:
            _clear_host_report_task(kind, record)

        task.add_done_callback(_cleanup)
        return record

    def _clear_host_report_task(kind: str, record: _HostReportTask) -> None:
        """Clear a completed record only if it is still this exact task."""
        records = app.state.host_report_tasks
        if records.get(kind) is record:
            records.pop(kind, None)

    def _debug_host_report_task(
        kind: str, disposition: str, epoch: int
    ) -> None:
        """Emit task ownership metadata without retaining report contents."""
        logger = getattr(backend, "logger", None)
        debug = getattr(logger, "debug", None)
        if not callable(debug):
            return
        try:
            debug(
                "daemon",
                "host_report_task",
                "Host report route task disposition.",
                context={
                    "report": kind,
                    "epoch": epoch,
                    "disposition": disposition,
                },
                profile="verbose",
            )
        except Exception:
            # Debug observability must not affect route delivery.
            pass

    async def _await_current_host_report(kind: str) -> tuple[Any, bool]:
        """Fresh-join the latest report epoch without exposing a stale result.

        Carries :func:`_run_host_report`'s ``(report, served_from_cache)`` pair
        through unchanged; joiners share the owner's answer to both.

        A task for an older epoch is deliberately awaited under ``shield`` only
        as an ownership barrier.  Its value/error is discarded, then the loop
        captures the newest service epoch and creates or joins exactly one task
        for it.  ``shield`` is essential: disconnecting one HTTP client must not
        cancel an owner shared by the remaining clients.
        """
        epoch_method = (
            backend.readiness_epoch
            if kind == "readiness"
            else backend.capabilities_epoch
        )
        while True:
            desired_epoch = epoch_method()
            record = app.state.host_report_tasks.get(kind)
            discard_result = record is not None and record.epoch != desired_epoch
            if record is None:
                record = _start_host_report_task(kind, desired_epoch)
                disposition = "owner"
            elif discard_result:
                disposition = "old_epoch_barrier"
            elif record.task.done():
                # This narrow callback scheduling window is a task-result cache;
                # it is intentionally distinguished from an in-flight join.
                disposition = "cache"
            else:
                disposition = "join"
            # The app task table is event-loop-owned; logging happens after the
            # selection and never while either service cache lock is held.  A
            # real daemon logger can block on its inter-process file lock, so
            # metadata emission must not run on the ASGI loop.
            await _HOST_REPORT_LOG_TO_THREAD(
                _debug_host_report_task,
                kind,
                disposition,
                desired_epoch,
            )

            try:
                result = await asyncio.shield(record.task)
            except asyncio.CancelledError:
                # Do not touch the task record: this caller is gone, not its
                # shared owner.
                raise
            except BaseException:
                if record.task.done():
                    _clear_host_report_task(kind, record)
                # An old task is a barrier, never this request's result/error.
                # A current task still propagates its own service error exactly
                # as the former synchronous route did.
                if discard_result or epoch_method() != desired_epoch:
                    continue
                raise

            # `await shield(done_task)` is allowed to resume before this task's
            # `add_done_callback` callback runs.  Clear the exact completed
            # record inline as well; otherwise a newer-epoch barrier could
            # repeatedly re-await the same done task without yielding to its
            # cleanup callback.  The identity check cannot erase a replacement.
            if record.task.done():
                _clear_host_report_task(kind, record)

            # Service invalidation can happen while the worker runs.  Re-read
            # after *every* await; a completed old result is never publishable
            # merely because this endpoint captured it first.
            if not discard_result and epoch_method() == desired_epoch:
                return result

    def _log_host_report_request(
        method_name: str, started: float, ok: bool, from_cache: bool
    ) -> None:
        """Keep the daemon's endpoint-completion audit record per HTTP caller.

        A serve the cache alone answered is recorded at debug: the extension
        polls these two routes on its own cadence, and an audit log in which
        every poll looks like a probe hides the probes.
        """
        log_tool_call = getattr(backend, "log_tool_call", None)
        if callable(log_tool_call):
            log_tool_call(
                "daemon",
                method_name,
                int((time.perf_counter() - started) * 1000),
                ok,
                level="debug" if from_cache else "info",
            )

    def _request_has_no_cache(request: Request) -> bool:
        return any(
            directive.strip().lower() == "no-cache"
            for directive in request.headers.get("cache-control", "").split(",")
        )

    async def _host_report_response(kind: str, request: Request) -> Any:
        """HTTP error/status wrapper around a cancellation-isolated report task."""
        started = time.perf_counter()
        exposed_method = "readiness" if kind == "readiness" else "capabilities_report"
        ok = True
        from_cache = False
        try:
            if (
                kind == "readiness" and manages_project_schema
                and await asyncio.to_thread(schema_refusal, backend) is not None
            ):
                return await asyncio.to_thread(backend.schema_readiness_for_ui)
            # An explicit rescan advances both outer epochs + the shared host
            # snapshot once, before this route captures ``readiness_epoch``.
            # The following ordinary capabilities request then reuses that
            # freshly completed snapshot rather than probing twice. It first
            # asks for every Wolfram kernel the process identified to be
            # identified again, so that the readiness computation it starts
            # does; where that identification reads no version, the one held
            # stands.
            if kind == "readiness" and _request_has_no_cache(request):
                from .capabilities.mathematica import identify_kernel_routes_again

                identify_kernel_routes_again()
                backend.invalidate_host_topology()
            report, from_cache = await _await_current_host_report(kind)
            return report
        except ProjectNotInitializedError as exc:
            ok = False
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except OpenPhysicsError as exc:
            ok = False
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except BaseException:
            ok = False
            raise
        finally:
            # Preserve one completion/cancellation record per HTTP caller while
            # keeping logger lock acquisition, write, and flush off the loop.
            await _HOST_REPORT_LOG_TO_THREAD(
                _log_host_report_request, exposed_method, started, ok, from_cache
            )

    if runtime is not None:
        @app.middleware("http")
        async def _mark_daemon_request(request: Any, call_next: Any) -> Any:
            runtime.mark_request()
            return await call_next(request)

    @app.middleware("http")
    async def _require_project_schema(request: Request, call_next: Any) -> Any:
        path = request.url.path
        # Initialization checks the actual target under its own setup lock.
        submits_initialization = request.method == "POST" and path == "/project/initialize"
        observation_paths = {"/health", "/readiness", "/admin/shutdown", "/project/initialize/progress"}
        validates_wizard = request.method == "POST" and path == "/project/wizard"
        if manages_project_schema and not (submits_initialization or validates_wizard) and path not in observation_paths:
            refusal = await asyncio.to_thread(
                schema_refusal, backend, pending_wizard=path.startswith("/project/wizard"),
            )
            if refusal is not None:
                return JSONResponse(status_code=409, content={"detail": refusal})
            # A database brought current after the start-up check held the
            # graph workers back: they start with the first request it passes.
            # A wizard route passes on an empty setup database as well, which
            # initialization answers.
            resume = getattr(app.state, "resume_graph_workers", None)
            if (
                resume is not None
                and not getattr(app.state, "graph_workers_started", True)
                and not path.startswith("/project/wizard")
            ):
                resume()
        return await call_next(request)

    @app.middleware("http")
    async def _validate_encoded_url(request: Request, call_next: Any) -> Any:
        raw_path = request.scope.get("raw_path")
        query = request.scope["query_string"]
        if (
            (raw_path is not None and not _valid_encoded_url_part(raw_path))
            or not _valid_encoded_url_part(query)
        ):
            return JSONResponse(
                status_code=400,
                content={"detail": "The request URL must use valid UTF-8 percent encoding."},
            )
        return await call_next(request)

    # Bearer-token enforcement is active exactly when a token is provided (the
    # daemon process entrypoint always supplies one; embedded/test callers of
    # ``create_app`` without a token stay open). Registered after the
    # request-marking middleware so it runs first — an unauthenticated caller is
    # rejected before it can reset the idle clock. Covers every route, including
    # the SSE ``/events`` stream, without per-route dependencies.
    if auth_token == "":
        # compare_digest(b"", b"") is True: an empty token would activate
        # enforcement that accepts every request. Fail at construction.
        raise ValueError(
            "create_app: auth_token must be a non-empty secret, or None to "
            "leave the app open."
        )
    if auth_token is not None:
        expected_token = auth_token

        @app.middleware("http")
        async def _require_bearer_token(request: Any, call_next: Any) -> Any:
            # ``/health`` stays open: clients probe it to resolve and
            # identity-check a daemon before they hold the token.
            if request.url.path == "/health":
                return await call_next(request)
            header = request.headers.get("authorization", "")
            # RFC 7235: the auth scheme is case-insensitive; the token is not.
            scheme, _, credentials = header.partition(" ")
            provided = credentials if scheme.lower() == "bearer" else ""
            if not secrets.compare_digest(
                provided.encode("utf-8"), expected_token.encode("utf-8")
            ):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Missing or invalid daemon bearer token."},
                )
            return await call_next(request)

    def _wrap(method_name: str, *args: Any, **kwargs: Any) -> Any:
        # Capture the revision at the daemon write boundary.  The observer has
        # a baseline from startup/reconcile; when this is exactly its next
        # monotonic revision we can advance that baseline without re-running
        # the broader cross-process invalidation on the next SSE/reconcile
        # sample.  Reads and non-settings writes pay no extra SQLite/stat work.
        before_settings: int | None = None
        before_skills: tuple[int, float] | None = None
        before_staffing: int | None = None
        roster_written = False
        before_moves = 0
        if method_name in _SETTINGS_REVISION_WRITE_METHODS:
            before_moves = settings_moves_on_this_thread()
            before_staffing = _staffing_revision(backend)
            try:
                before_revisions = _composition_revisions(backend)
                before_settings = int(before_revisions["settings"])
                before_skills = before_revisions["skills"]
            except Exception:
                # An uninitialized/partial lightweight backend cannot make a
                # reliable acknowledgement; post-write observation will take
                # the conservative path instead.
                before_settings = None
                before_skills = None
        try:
            result = backend.daemon_call(method_name, *args, **kwargs)
        except ProjectNotInitializedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except OpenPhysicsError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        reconcile_revisions: dict[str, Any] | None = None
        if method_name in _SETTINGS_REVISION_WRITE_METHODS:
            after_staffing = _staffing_revision(backend)
            roster_written = (
                before_staffing is not None
                and after_staffing is not None
                and after_staffing > before_staffing
            )
            try:
                sampled_revisions = _composition_revisions(backend)
                after_settings = int(sampled_revisions["settings"])
                after_skills = sampled_revisions["skills"]
                acknowledged = (
                    before_settings is not None
                    and before_skills is not None
                    and revision_observer.acknowledge_local_settings_revision(
                        before_settings=before_settings,
                        after_settings=after_settings,
                        before_skills=before_skills,
                        after_skills=after_skills,
                        # What the call itself moved, counted on its thread.
                        moved=settings_moves_on_this_thread() - before_moves,
                    )
                )
                if acknowledged:
                    observed = (after_settings, after_skills)
                else:
                    # A changed/unknown settings delta cannot be claimed as
                    # solely local.  Complete the conservative external
                    # boundary before any derivation memo can record this
                    # revision.  An unchanged settings sample still enters the
                    # ordinary observer so an independent skill revision is
                    # handled without an unnecessary broad invalidation.
                    force_settings = (
                        before_settings is None
                        or after_settings != before_settings
                    )
                    observed = revision_observer.observe(
                        backend,
                        settings=after_settings,
                        skills=after_skills,
                        force_settings_invalidation=force_settings,
                    )
                reconcile_revisions = _effective_observed_revisions(
                    sampled_revisions, observed
                )
            except Exception:
                # Revision observation is a cache-freshness boundary.  The
                # successful route write still returns, but a potentially stale
                # component graph must not be memoized as handling this
                # derivation revision.  The periodic reconciler retries both.
                reconcile_revisions = None
        # (A) A config write the daemon owns recomposes synchronously, so the
        # manifest is fresh before the response returns — no stale-readiness
        # window. Routed through ``reconcile_derivations`` (not a direct compose)
        # so the background reconciler (B) sees the bumped revision already
        # handled and does not recompose it again: the DerivationManager's
        # revision memo is the no-double guard.  Observation above must complete
        # first: external settings invalidation replaces the lazy components
        # consumed by composition.
        #
        # A call that advanced the ``staffing`` revision earns the same
        # treatment whatever its method name: the roster is rendered into the
        # harness's agent definitions (a subagent's ``model:`` and ``effort:``
        # live there), so it must be rendered before the response returns.
        # Keyed on what changed rather than on the name, the human member patch
        # through ``patch_config_setting`` and the staged accept through
        # ``resolve_pending_config_edit`` are covered alike, while an ordinary
        # leaf patch on that same route stays on (B).
        if method_name in _RECOMPOSE_AFTER_METHODS or roster_written:
            if reconcile_revisions is not None:
                backend.reconcile_derivations(reconcile_revisions)
        return result

    def _check_http_payload_keys(
        method_name: str, payload: dict[str, Any], fixed: tuple[str, ...] = (),
    ) -> None:
        """Check the body's keys against the endpoint's declaration."""

        allowed = _HTTP_PAYLOAD_KEYS.get(method_name)
        if allowed is None:
            # A route reaching a method with no declared payload keys is a wiring
            # bug, and guessing the set is what this table exists to stop.
            raise HTTPException(
                status_code=500,
                detail=f"No HTTP payload contract declared for {method_name!r}.",
            )
        _check_allowed_http_keys(payload, allowed - set(fixed))

    def _check_allowed_http_keys(payload: dict[str, Any], allowed: frozenset[str]) -> None:
        unknown = sorted(set(payload) - allowed)
        if unknown:
            # Quoted by `repr`, so a key that is not text leaves the detail text.
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Unknown key(s) for this endpoint: "
                    f"{', '.join(repr(key) for key in unknown)}. "
                    f"Accepted: {', '.join(sorted(allowed))}."
                ),
            )

    def _splat(method_name: str, payload: Any, **fixed: Any) -> Any:
        """Forward a JSON body as keyword arguments after checking its keys."""
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="payload must be an object.")
        _check_http_payload_keys(method_name, payload, tuple(fixed))
        return _wrap(method_name, **fixed, **payload)

    def _target_payload_refusal(
        method_name: str, payload: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        try:
            _check_http_payload_keys(method_name, payload or {})
        except HTTPException as exc:
            if exc.status_code == 400:
                return {"ok": False, "errors": [{"message": exc.detail}]}
            raise
        return None

    def _wrap_scoped(
        project_root: str | None, method_name: str, *args: Any, **kwargs: Any
    ) -> Any:
        from .service import get_scoped_backend

        try:
            # Inside the try: an out-of-scope ``project_root`` raises
            # ``ValidationError`` from containment, surfaced as a 400.
            target = get_scoped_backend(backend, project_root)
            if target is not backend:
                refusal = schema_refusal(target)
                if refusal is not None:
                    raise HTTPException(status_code=409, detail=refusal)
            return target.daemon_call(method_name, *args, **kwargs)
        except ProjectNotInitializedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except OpenPhysicsError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/health")
    def health() -> dict[str, Any]:
        payload = backend.health()
        if runtime is not None:
            payload["pid"] = runtime.pid
            payload["port"] = runtime.port
        return payload

    @app.get("/events")
    async def events(request: Request) -> StreamingResponse:
        async def _stream() -> Any:
            from .service import attention_revision, sse_revision_snapshot

            last_state: _StateSignature | None = None
            last_skills: tuple[int, float] | None = None
            last_targets: int | None = None
            last_guidance: int | None = None
            last_nodes: int | None = None
            last_layout: int | None = None
            last_briefs: int | None = None
            last_cluster_graph: int | None = None
            last_settings: int | None = None
            last_changes: int | None = None
            last_attention: int | None = None
            last_liveness: int | None = None
            last_sharing_origins: int | None = None
            last_sharing_checkpoints: int | None = None
            last_sharing_draft: int | None = None
            # An open SSE stream is a connected UI; register it so the daemon
            # does not idle-reap itself while an editor is attached. The
            # `finally` deregisters on disconnect (the `is_disconnected`
            # return below, client hang-up, or generator close), restarting
            # the idle clock from the moment the last client drops.
            if runtime is not None:
                runtime.stream_opened()
            # Own wake channel for this stream, so a poke reaches every open
            # editor window rather than only whichever one clears it first.
            waiter = runtime.register_waiter() if runtime is not None else None
            last_check = time.monotonic()
            def _read_signatures(
                gate: _StateSignature | None,
            ) -> dict[str, Any] | None:
                # Every entry is a synchronous SQLite / filesystem read. Gathered in
                # one helper so the whole batch runs off the event loop under
                # ``asyncio.to_thread`` — a WAL-contended read blocking up to
                # busy_timeout must not stall loop request-dispatch (starving new
                # connections, incl. ``/health`` and reconnecting SSE clients).
                # The ten row-backed channel signatures ride one snapshot read
                # (one SQLite connection per tick); the fs-stat
                # signatures and the derived attention signature stay separate.
                #
                # On a backed-off tick the caller passes the previous read's
                # ``state`` signature as ``gate``, and the sampled times and sizes
                # decide — inside this same thread hop — whether the batch is
                # worth taking. A matching sample returns ``None``, so the caller
                # keeps the values from its last full read.
                state = _state_signature(backend)
                if gate is not None and state == gate:
                    return None
                return {
                    "state": state,
                    "skills": skill_source_signature(),
                    "attention": attention_revision(backend),
                    **sse_revision_snapshot(backend),
                }

            # Idle backoff. ``quiet_ticks`` counts consecutive ticks that
            # published nothing at all; past the grace window the full read
            # happens on only every ``_idle_backoff_multiple`` th tick, while the
            # wake itself — and so the heartbeat frame the webview reads as
            # liveness — stays on ``_SSE_TICK_INTERVAL_SECONDS``. ``gate`` is
            # ``None`` until the first read completes, which is what makes the
            # first tick a full read and ``sigs`` non-None from then on.
            quiet_ticks = 0
            ticks_since_sample = 0
            gate: _StateSignature | None = None
            sigs: dict[str, Any] = {}
            try:
                while True:
                    # Two ways out, checked on the same tick. The exit flag is
                    # the one a stop needs: `uvicorn.Server.shutdown()` winds
                    # down its open connections and awaits their handler tasks
                    # *before* it calls `lifespan.shutdown()`, which is where
                    # the wait for the work in flight lives. A stream that
                    # ended only on disconnect therefore parked the drain for
                    # as long as its editor window stayed open, and the wait
                    # never started.
                    if await request.is_disconnected() or _server_is_exiting(app):
                        return
                    ticks_since_sample += 1
                    sample_due = ticks_since_sample >= _idle_backoff_multiple(
                        quiet_ticks
                    )
                    fresh = await asyncio.to_thread(
                        _read_signatures, None if sample_due else gate
                    )
                    last_check = time.monotonic()
                    if fresh is not None:
                        gate = fresh["state"]
                        ticks_since_sample = 0
                        sigs = fresh
                    state_sig = sigs["state"]
                    layout_sig = layout_service.revision()
                    skills_sig = sigs["skills"]
                    targets_sig = sigs["targets"]
                    guidance_sig = sigs["guidance"]
                    nodes_sig = sigs["nodes"]
                    briefs_sig = sigs["briefs"]
                    cluster_graph_sig = sigs["cluster_graph"]
                    settings_sig = sigs["settings"]
                    changes_sig = sigs["changes"]
                    attention_sig = sigs["attention"]
                    liveness_sig = sigs["liveness"]
                    sharing_origins_sig = sigs["sharing_origins"]
                    sharing_checkpoints_sig = sigs["sharing_checkpoints"]
                    sharing_draft_sig = sigs["sharing_draft"]
                    # This shared observer has its own first-observation
                    # baseline, so merely opening an SSE stream does not dirty
                    # reports.  On a later semantic input change it invalidates
                    # synchronously before either event below is yielded.  Graph
                    # and state signatures intentionally never enter it.  A
                    # gate-skipped tick read no fresh revisions, so there is
                    # nothing to observe and the already-observed values from the
                    # last read carry forward.
                    if fresh is not None:
                        observed_revisions = await asyncio.to_thread(
                            revision_observer.observe,
                            backend,
                            settings=settings_sig,
                            skills=skills_sig,
                        )
                        settings_sig, skills_sig = observed_revisions
                        sigs = {
                            **sigs,
                            "settings": settings_sig,
                            "skills": skills_sig,
                        }
                    # Recompose is driven by the synchronous write path (A,
                    # ``_wrap``) and the background reconciler (B, ``_reconcile_loop``),
                    # not here — the SSE loop only emits change events.
                    # Each event channel advances its own ``last_*`` only when
                    # we actually emit it, so a higher-priority event in one
                    # tick does not starve lower-priority events that fired in
                    # the same window. The SSE poll cadence (2 s) drains them
                    # in priority order on subsequent ticks — which a
                    # gate-skipped tick still does, because it carries the last
                    # read's values into the same chain.  Only the tick that
                    # reaches the heartbeat published nothing, and only those
                    # ticks feed the backoff.
                    quiet = False
                    if last_state is None:
                        yield _sse("hello", {"initialized": backend.initialized()})
                        last_state = state_sig
                        last_skills = skills_sig
                        last_targets = targets_sig
                        last_guidance = guidance_sig
                        last_nodes = nodes_sig
                        last_layout = layout_sig
                        last_briefs = briefs_sig
                        last_cluster_graph = cluster_graph_sig
                        last_settings = settings_sig
                        last_changes = changes_sig
                        last_attention = attention_sig
                        last_liveness = liveness_sig
                        last_sharing_origins = sharing_origins_sig
                        last_sharing_checkpoints = sharing_checkpoints_sig
                        last_sharing_draft = sharing_draft_sig
                    elif skills_sig != last_skills:
                        from .service import bump_registry_revision

                        # Recompose is handled reactively by
                        # ``reconcile_derivations`` above; this branch only
                        # publishes the revision and the UI event.
                        revision = bump_registry_revision()
                        yield _sse("skill_library_reloaded", {"registry_revision": revision})
                        last_skills = skills_sig
                    elif targets_sig != last_targets:
                        yield _sse("targets_changed", {"revision": targets_sig})
                        last_targets = targets_sig
                    elif guidance_sig != last_guidance:
                        yield _sse("guidance_changed", {"revision": guidance_sig})
                        last_guidance = guidance_sig
                    elif nodes_sig != last_nodes:
                        yield _sse("nodes_changed", {"revision": nodes_sig})
                        last_nodes = nodes_sig
                    elif layout_sig != last_layout:
                        yield _sse("layout_changed", {"revision": layout_sig})
                        last_layout = layout_sig
                    elif briefs_sig != last_briefs:
                        yield _sse("briefs_changed", {"revision": briefs_sig})
                        last_briefs = briefs_sig
                    elif cluster_graph_sig != last_cluster_graph:
                        yield _sse(
                            "cluster_graph_changed",
                            {"revision": cluster_graph_sig},
                        )
                        last_cluster_graph = cluster_graph_sig
                    elif settings_sig != last_settings:
                        yield _sse("settings_changed", {"revision": settings_sig})
                        last_settings = settings_sig
                    elif changes_sig != last_changes:
                        yield _sse("changes_changed", {"revision": changes_sig})
                        last_changes = changes_sig
                    elif attention_sig != last_attention:
                        yield _sse("attention_changed", {"revision": attention_sig})
                        last_attention = attention_sig
                    elif liveness_sig != last_liveness:
                        yield _sse("liveness_changed", {"revision": liveness_sig})
                        last_liveness = liveness_sig
                    elif sharing_origins_sig != last_sharing_origins:
                        yield _sse(
                            "sharing_origins_changed",
                            {"revision": sharing_origins_sig},
                        )
                        last_sharing_origins = sharing_origins_sig
                    elif sharing_checkpoints_sig != last_sharing_checkpoints:
                        yield _sse(
                            "sharing_checkpoints_changed",
                            {"revision": sharing_checkpoints_sig},
                        )
                        last_sharing_checkpoints = sharing_checkpoints_sig
                    elif sharing_draft_sig != last_sharing_draft:
                        yield _sse(
                            "sharing_draft_changed",
                            {"revision": sharing_draft_sig},
                        )
                        last_sharing_draft = sharing_draft_sig
                    elif state_sig != last_state:
                        yield _sse("state_changed", {"initialized": backend.initialized()})
                        last_state = state_sig
                    else:
                        quiet = True
                        yield _sse("heartbeat", {"initialized": backend.initialized()})
                    quiet_ticks = quiet_ticks + 1 if quiet else 0
                    poked = await _wait_for_tick(
                        waiter,
                        ceiling=_SSE_TICK_INTERVAL_SECONDS,
                        floor=_SSE_POKE_FLOOR_SECONDS,
                        last_check=last_check,
                    )
                    if poked:
                        # "Look now" outranks the stretch: the next tick reads in
                        # full rather than at the end of the backed-off window.
                        quiet_ticks = 0
            finally:
                if runtime is not None:
                    if waiter is not None:
                        runtime.unregister_waiter(waiter)
                    runtime.stream_closed()

        return StreamingResponse(_stream(), media_type="text/event-stream")

    @app.get("/readiness")
    async def readiness(request: Request) -> Any:
        return await _host_report_response("readiness", request)

    @app.post("/project/initialize")
    def initialize_project(payload: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = payload if isinstance(payload, dict) else {}
        project_root = payload.get("project_root")
        consent = payload.get("consent")
        # Progress metadata, not draft content: echoed back by
        # ``GET /project/initialize/progress`` so the submitting client can tell
        # its own run from another window's.
        raw_request_id = payload.get("client_request_id")
        client_request_id = (
            raw_request_id
            if isinstance(raw_request_id, str) and raw_request_id.strip()
            else None
        )
        # Containment: a request-supplied project_root must be the ambient
        # root or a path under it. Reject before any filesystem probe or scaffold.
        if project_root is not None:
            from .service import ensure_contained_root

            try:
                ensure_contained_root(backend.paths.root, str(project_root))
            except OpenPhysicsError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        draft = {
            k: v
            for k, v in payload.items()
            if k
            not in {
                "project_root",
                "consent",
                "client_request_id",
            }
        }
        # The wizard's Step-1-submit lands here with the Step 1 fields
        # (provider / assistant_orchestrator); the CLI single-shot path lands here
        # with the full payload. ``validate_for_init`` always requires the two Step 1
        # bedrock fields and additionally requires ``research_question`` when
        # any Step 2 field is present.
        from .wizard import validate_for_init

        validation = validate_for_init(draft)
        if not validation.ok:
            return {
                "ok": False,
                "errors": [
                    {"field": e.field, "message": e.message}
                    for e in validation.errors
                ],
            }
        normalized = validation.normalized

        def _do_init(target_backend: Any) -> dict[str, Any]:
            # Apply the wizard payload to config BEFORE calling
            # initialize_project so the provider lookup inside
            # initialize_project (which runs provider setup actions on
            # the first-init transition) sees the user's chosen provider.
            # The cache invalidation ensures any prior provider-property
            # access does not return a stale adapter.
            already_init = target_backend.initialized()
            target_backend.begin_first_initialization()
            pending_stages = target_backend.first_initialization_phase() == "stages"
            try:
                switching_provider = _apply_wizard_payload_to_config(
                    target_backend, normalized, already_init=already_init
                )
            except ValidationError as exc:
                return {"ok": False, "errors": [{"field": "provider", "message": str(exc)}]}
            # Setup must see the consent, and a refused payload must leave it alone.
            if isinstance(consent, dict):
                target_backend.record_integration_consent(
                    transcript_reading=bool(consent.get("transcript_reading", True)),
                    auto_whitelist_tools=bool(consent.get("auto_whitelist_tools", True)),
                    dont_ask_again=bool(consent.get("dont_ask_again", False)),
                )
            try:
                # The lock publish rides the store-create step rather than the
                # end of this route: from that moment the project exists on
                # disk, and a client activating during the slower work that
                # follows discovers this daemon instead of spawning a second
                # one. A scoped init leaves the ambient lock alone.
                response = target_backend.initialize_project(
                    on_created=(
                        runtime.publish_lock_if_initialized
                        if runtime is not None and target_backend is backend
                        else None
                    ),
                )
                # Pending first-run stages already wire the selected harness.
                # On a later provider switch the new harness still needs its
                # setup actions, with the same ``_provider_setup`` envelope.
                if switching_provider and not pending_stages:
                    # The stage the fresh-init branch publishes for its own
                    # setup pass; this is the same work, reached the other way.
                    target_backend._init_progress_stage("provider_setup")
                    target_backend.run_initial_provider_setup()
            except Exception as exc:
                # The setup phase stays pending when a first-run stage fails.
                return {
                    "ok": False,
                    "errors": [
                        {
                            "field": "_provider_setup",
                            "message": str(exc),
                        }
                    ],
                }
            # Compose skills for the now-initialized project so the
            # chosen provider's role bundles materialize on disk before
            # the wizard opens Step 2. The lifespan startup compose ran
            # against an uninitialized backend and skipped; this is the
            # first compose against a real project, and it must succeed:
            # a project with no composed bundles has no configured agents,
            # which is the thing initialization exists to produce.
            target_backend._init_progress_stage("composing")
            if failure := target_backend.compose_for_initialization():
                return failure
            target_backend._init_progress_stage("finalize")
            return response

        # Resolve the scope first. ``get_scoped_backend`` returns the *ambient*
        # backend both for ``project_root is None`` and for an explicit
        # ``project_root`` that resolves to the daemon's own root; only a
        # genuinely different root yields a secondary scope. The ambient
        # ``daemon.json`` is published whenever the initialized target IS the
        # ambient backend, however it was addressed — a client that always sends
        # the workspace path must not skip the lock publish and leave discovery
        # unable to find this daemon (spawning a duplicate) with
        # ``_lock_written`` stuck False (never yielding to takeover). A
        # genuinely non-ambient scope initializes without touching the ambient
        # lock file.
        from .service import get_scoped_backend

        target = get_scoped_backend(
            backend, str(project_root) if project_root is not None else None
        )
        # One initialization at a time on this target: a second request waits
        # rather than interleaving its scaffold and copies with the first. The
        # progress snapshot spans the same section, so a poller sees a run from
        # the moment it is committed to until its outcome is retained.
        with target._init_lock:
            refusal = schema_refusal(target, bootstrap=True)
            if refusal is not None:
                raise HTTPException(status_code=409, detail=refusal)
            target._init_progress_begin(client_request_id)
            try:
                response = _do_init(target)
            except InstallInProgressError as exc:
                # A sharing install holds the marker: the configuration write
                # is refused in the install's words, as every route answers it.
                target._init_progress_finish(None)
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            except BaseException:
                target._init_progress_finish(None)
                raise
            finally:
                resume = getattr(app.state, "resume_graph_workers", None)
                if target is backend and resume is not None and schema_refusal(target) is None:
                    resume()
            target._init_progress_finish(response)
            return response

    @app.get("/project/initialize/progress")
    def initialize_progress() -> dict[str, Any]:
        # ~1s poll while an initialization runs, and the terminal outcome after
        # it. Read directly rather than through the logged dispatch: the poll
        # must not flood the tool-call log, and the answer is due before the
        # project exists. Reads the ambient service's holder — a scoped init
        # tracks progress on its own instance, and the wizard always targets the
        # ambient root.
        return backend.initialize_progress()

    @app.post("/project/upgrade")
    def upgrade_project(payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Re-run adapter regeneration under the authored-source-safety
        contract (``openphysics upgrade`` drives this).

        ``backup=false`` (default) blocks on drift — any existing file the
        regeneration would overwrite with different bytes is reported and the
        project snapshot is restored (``ok=false``, ``blocked=true``). ``backup=true``
        first copies the files of the regeneration's surface to
        ``.openphysics/upgrade-backup/<ts>/`` and then applies the
        regeneration, keeping the copy of what drifted and what the
        regeneration removed. The response names a copy left after pruning or
        discard could not finish. A blocked or failed upgrade names a write
        to the shared Codex configuration that remains. The response carries
        what regenerated, what drifted, the backup location, and the backend
        version. A ``backup``
        that is no boolean, and ``harnesses`` that is no list of harness ids,
        are refused before anything is read or written. Routed through
        ``_wrap`` so an uninitialized project surfaces the standard 409, and a
        copy that could not be written, a regeneration that ended in an error
        its restore put back, or a restore that could not put everything back
        answers 400 with its sentence.
        """
        from .providers.registry import provider_names

        payload = payload if isinstance(payload, dict) else {}
        backup = _optional_bool(payload, "backup")
        harnesses = payload.get("harnesses")
        if harnesses is not None and (
            not isinstance(harnesses, list)
            or not all(isinstance(each, str) and each in provider_names() for each in harnesses)
        ):
            raise HTTPException(
                status_code=400, detail="harnesses must be a list of harness ids."
            )
        return _wrap("upgrade_project", backup=backup, harnesses=harnesses)

    @app.get("/project/wizard-state")
    def get_wizard_state() -> dict[str, Any]:
        """Bootstrap state: `wizard_active` plus the imported material.

        Step-2 field values are not here — they are written live to config and
        read with the settings."""
        return _wrap("get_wizard_state")

    @app.post("/project/wizard-step2/commit")
    def post_wizard_step2_commit(payload: dict[str, Any]) -> dict[str, Any]:
        """Finish any pending initialization before ending the wizard.

        Step-2 fields are already live (written as the user typed and as the
        Assistant proposed), so an empty payload is normal. A payload is still
        accepted and applied first, for the CLI single-shot path."""
        if not isinstance(payload, dict):
            raise HTTPException(
                status_code=400, detail="payload must be an object."
            )
        raw_request_id = payload.get("client_request_id")
        client_request_id = (
            raw_request_id
            if isinstance(raw_request_id, str) and raw_request_id.strip()
            else None
        )
        fields = {key: value for key, value in payload.items() if key != "client_request_id"}
        if not fields:
            return _wrap("commit_wizard_step2", client_request_id=client_request_id)
        from .wizard import validate_step

        validation = validate_step(2, fields)
        if not validation.ok:
            return {
                "ok": False,
                "errors": [
                    {"field": e.field, "message": e.message}
                    for e in validation.errors
                ],
            }
        return _wrap("commit_wizard_step2", validation.normalized, client_request_id=client_request_id)


    @app.post("/wizard/share-link/prefetch")
    def post_share_link_prefetch(
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Fetch-on-add for a Literature panel chat share-link row.

        Single-flight per canonical URL with TTL eviction, so an import
        arriving mid-fetch joins the same fetch. Returns the row verdict
        ``{url, canonical_url, source, status, title?, error?}`` with
        ``status`` one of ``ok | unsupported | error``.
        """
        payload = payload if isinstance(payload, dict) else {}
        url = str(payload.get("url") or "").strip()
        if not url:
            raise HTTPException(status_code=422, detail="url is required.")
        return _wrap("prefetch_share_link", url)

    @app.post("/project/wizard")
    def post_project_wizard(payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Validate a wizard draft without committing project state.

        Returns ``{ok, normalized, errors, suggestions}``. ``suggestions``
        are fill-helper hints the Assistant role uses to draft paste-block
        suggestions in the user's harness; no LLM call originates here.
        """
        payload = payload if isinstance(payload, dict) else {}
        step = payload.get("step")
        if step is not None:
            try:
                step = int(step)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="step must be 1, 2, or omitted.")
            if step not in (1, 2):
                raise HTTPException(status_code=400, detail="step must be 1, 2, or omitted.")
        draft = payload.get("draft") if isinstance(payload.get("draft"), dict) else {
            k: v for k, v in payload.items() if k not in {"step", "project_root"}
        }
        return backend.validate_wizard_draft(draft, step=step)


    @app.post("/subagent/stop")
    def post_subagent_stop(payload: dict[str, Any]) -> dict[str, Any]:
        """Advisory SubagentStop notification.

        Harness hook posts here when a subagent thread ends. Daemon
        decides whether to transition the brief's target from
        ``inflight → complete`` based on committed DB state (report row
        present, no other open briefs). Hook does not assert
        transitions; the daemon owns validation.
        """
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="payload must be an object.")
        return _wrap(
            "on_subagent_stop",
            subagent_session_id=payload.get("subagent_session_id"),
            target_id=payload.get("target_id"),
            brief_id=payload.get("brief_id"),
            role_set=payload.get("role_set"),
            round=payload.get("round"),
        )

    @app.post("/session/identity")
    def post_session_identity(payload: dict[str, Any]) -> dict[str, Any]:
        """Main-thread identity observation (band 3). A PreToolUse hook on
        ``workflow.get_status`` posts ``{session_id, role_set, cwd}`` so the
        daemon born-certain-binds the thread's role. Advisory; best-effort."""
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="payload must be an object.")
        return _wrap(
            "on_main_identity",
            session_id=payload.get("session_id"),
            role_set=payload.get("role_set"),
            cwd=payload.get("cwd"),
            occurred_at=payload.get("occurred_at"),
        )

    @app.post("/mcp/handshake")
    def post_mcp_handshake(payload: dict[str, Any]) -> dict[str, Any]:
        """Accept the MCP server's one-shot startup handshake. The subprocess
        posts ``{started_at, tools}`` right after registering its tools; the
        daemon stores it so readiness/compose can detect a config toggle that
        left the running tool list stale. Authenticated like every write route."""
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="payload must be an object.")
        return _wrap(
            "record_mcp_handshake",
            started_at=payload.get("started_at"),
            tools=payload.get("tools"),
        )

    @app.post("/mcp/poke")
    async def post_mcp_poke() -> dict[str, Any]:
        """Advisory "look now" hint from a writer process (the MCP server).

        Takes no payload and asserts no change. The polling loops re-read their
        own signatures exactly as they do on a timed tick, so the poke only
        collapses the wait: drop every one of them and the daemon behaves as it
        does on the timed cadence alone. Repeated pokes inside the loops' floor
        coalesce into a single re-read.

        ``async def`` is load-bearing. A sync handler runs in a worker thread,
        where ``Event.set`` does not wake a parked event loop, and the wake would
        not land until the next timed tick.
        """
        if runtime is not None:
            runtime.poke()
        return {"ok": True}

    @app.post("/session/turn-start")
    def post_session_turn_start(payload: dict[str, Any]) -> dict[str, Any]:
        """Main-thread turn-start (liveness ON; band 3). A UserPromptSubmit hook
        posts ``{session_id}`` so the agent-presence indicator lights up."""
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="payload must be an object.")
        return _wrap(
            "on_turn_start",
            session_id=payload.get("session_id"),
            occurred_at=payload.get("occurred_at"),
        )

    @app.post("/session/turn-end")
    def post_session_turn_end(payload: dict[str, Any]) -> dict[str, Any]:
        """Main-thread turn-end (liveness OFF; band 3). A Stop hook posts
        ``{session_id}``."""
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="payload must be an object.")
        return _wrap(
            "on_turn_end",
            session_id=payload.get("session_id"),
        )

    @app.get("/graph")
    def get_graph() -> Any:
        return _wrap("get_full_graph")

    @app.get("/nodes")
    def get_nodes(
        status: str | None = None,
        flagged: bool | None = None,
        tag: str | None = None,
        limit: int | None = None,
        sort_by: str = "label",
        target: str | None = None,
        from_draft: str | None = None,
    ) -> Any:
        """Filtered browse over the stable graph.

        Every filter is optional and they compose: ``status`` and ``flagged``
        for status/flag browsing, ``tag`` for one tag, ``target`` (label or id)
        for the nodes produced for one workflow target, ``from_draft`` for the
        stable nodes one draft handle resolved into, and
        ``sort_by=updated_at`` (or ``created_at``) with a ``limit`` for the
        recent-nodes view. Rows carry label, status, flag state and reason,
        description, tags, and both timestamps. Prenodes are excluded — they
        are discovered through ``GET /prenode-queue``.
        """
        return _wrap(
            "browse_nodes",
            status=status,
            flagged=flagged,
            tag=tag,
            limit=limit,
            sort_by=sort_by,
            target=target,
            from_draft=from_draft,
        )

    @app.get("/nodes/flagged")
    def get_flagged_nodes() -> Any:
        return _wrap("list_flagged_node_labels")

    @app.get("/graph/statistics")
    def get_graph_statistics() -> Any:
        return _wrap("get_graph_statistics")

    @app.get("/node/{label}")
    def get_node(label: str) -> Any:
        return _wrap("get_node_full", label)

    @app.get("/node/{label}/context")
    def get_node_context(label: str) -> Any:
        return _wrap("get_context", label)

    def _field_list(fields: str | None) -> list[str] | None:
        """Parse the comma-separated ``fields`` query param.

        An absent param takes the surface's default set. A present-but-empty
        one is passed through as an empty list so the navigation/search layer
        rejects it by name, rather than reading as "use the defaults" — the
        caller wrote something and deserves to hear that it was not a field.
        """
        if fields is None:
            return None
        return [item for item in fields.split(",") if item]

    @app.get("/subgraph/{label}")
    def get_subgraph(label: str, direction: str, depth: int | None = None) -> Any:
        """The upstream or downstream cone from ``label`` as indented tree rows.

        ``depth`` bounds the walk; omitted, the whole cone is walked.
        ``cycle_warnings`` lists the back-edges met, matching ``GET /chain``
        and ``GET /grep-upstream``.
        """
        lines, cycle_warnings = _wrap(
            "get_subgraph", label, direction=direction, depth=depth
        )
        return {"lines": lines, "cycle_warnings": cycle_warnings}

    @app.get("/node/{label}/neighborhood")
    def get_node_neighborhood(label: str) -> Any:
        """The node plus its direct dependencies and direct dependents.

        Each entry carries status, flag state, description, and tags.
        """
        return _wrap("get_neighborhood", label)

    @app.get("/chain")
    def get_chain(from_label: str, to_label: str) -> Any:
        """The shortest dependency path from ``from_label`` down to ``to_label``.

        ``cycle_warnings`` lists back-edges met while searching. When no path
        exists the response is a 400 naming both labels.
        """
        entries, cycle_warnings = _wrap("get_chain", from_label, to_label)
        return {"chain": entries, "cycle_warnings": cycle_warnings}

    @app.get("/grep-upstream")
    def grep_upstream(label: str, q: str, fields: str | None = None) -> Any:
        """Exact substring search over the upstream stable subgraph of ``label``.

        ``fields`` is a comma-separated field list, defaulting to
        ``variables_introduced``, ``variables_used``, ``assumptions``, and
        ``content``; an unrecognized name is a 400 naming the valid fields.
        Matches are ordered by graph distance from ``label``, which is itself
        searched at distance 0. Each match carries a bounded snippet of the
        matched value, not the whole field.
        """
        field_list = _field_list(fields)
        matches, cycle_warnings = _wrap(
            "grep", q, base=label, direction="upstream", fields=field_list
        )
        return {"matches": matches, "cycle_warnings": cycle_warnings}

    @app.get("/frontier/{kind}")
    def get_frontier(kind: str) -> Any:
        return _wrap("get_frontier", kind=kind)

    @app.get("/prenode-queue")
    def get_prenode_queue(include_resolved: bool = False) -> Any:
        return _wrap("get_prenode_queue", include_resolved=include_resolved)

    @app.get("/search")
    def search(q: str, scope: str = "all", fields: str | None = None, scope_direction: str = "upstream", limit: int = 20) -> Any:
        """Ranked search over stable nodes.

        ``fields`` is a comma-separated field list, defaulting to ``label``,
        ``tags``, and ``description``; an unrecognized name is a 400 naming the
        valid fields. Each result carries the scope it was drawn from.
        """
        field_list = _field_list(fields)
        return _wrap("search_graph", q, scope=scope, fields=field_list, scope_direction=scope_direction, limit=limit)

    @app.get("/settings")
    def get_settings() -> Any:
        return _wrap("get_settings")

    @app.get("/settings/resolved")
    def get_settings_resolved() -> Any:
        return _wrap("get_settings_resolved")

    @app.get("/clusters")
    def list_clusters() -> Any:
        return _wrap("list_cluster_graphs")

    @app.get("/provider/capabilities")
    def get_provider_capabilities() -> Any:
        return _wrap("provider_capabilities")

    @app.get("/capabilities")
    async def get_capabilities(request: Request) -> Any:
        return await _host_report_response("capabilities", request)

    @app.get("/skills/manifests")
    def get_skill_manifests(limit: int = 20, project_root: str | None = None) -> Any:
        return _wrap_scoped(project_root, "list_skill_manifests", limit=limit)

    @app.get("/skills/source-blocks")
    def get_skill_source_blocks(project_root: str | None = None) -> Any:
        return _wrap_scoped(project_root, "list_skill_source_blocks")

    @app.get("/skills/source-block/{block_id}")
    def get_skill_source_block(block_id: str, project_root: str | None = None) -> Any:
        return _wrap_scoped(project_root, "get_skill_source_block", block_id)

    @app.get("/skills/state-subscriptions")
    def get_skill_state_subscriptions(project_root: str | None = None) -> Any:
        return _wrap_scoped(project_root, "list_skill_state_subscriptions")

    @app.get("/skills/substitutions")
    def get_skill_substitutions() -> Any:
        return _wrap("list_skill_substitutions")

    @app.get("/skills/authoring/catalog")
    def get_skill_authoring_catalog(project_root: str | None = None) -> Any:
        return _wrap_scoped(project_root, "get_skill_authoring_catalog")

    @app.get("/skills/references/{fragment_id}")
    def get_skill_block_references(fragment_id: str, project_root: str | None = None) -> Any:
        return _wrap_scoped(project_root, "list_skill_block_references", fragment_id)

    @app.get("/skills/diagnostics")
    def get_skill_diagnostics(
        project_root: str | None = None, include_fixture_matrix: bool = False
    ) -> Any:
        return _wrap_scoped(
            project_root,
            "get_skill_diagnostics",
            include_fixture_matrix=include_fixture_matrix,
        )

    @app.get("/skills/artifact-preview")
    def get_skill_artifact_preview(
        manifest_id: str | None = None,
        target_id: str | None = None,
        project_root: str | None = None,
    ) -> Any:
        return _wrap_scoped(
            project_root,
            "get_skill_artifact_preview",
            manifest_id=manifest_id,
            target_id=target_id,
        )

    @app.get("/skills/artifact-diff")
    def get_skill_artifact_diff(
        target_id: str | None = None, project_root: str | None = None
    ) -> Any:
        return _wrap_scoped(project_root, "get_skill_artifact_diff", target_id=target_id)

    @app.get("/project-guidance")
    def get_project_guidance() -> Any:
        # ``named_saves`` tells a client this engine's save takes a body that
        # names what it changes, so the client saves against no other list.
        return {**_wrap("get_project_guidance"), "named_saves": True}

    @app.get("/sessions/{session_id}/diff")
    def get_session_diff(session_id: str) -> Any:
        return _wrap("get_session_diff", session_id=session_id)

    @app.get("/sessions")
    def get_sessions(limit: int = 20) -> Any:
        return _wrap("list_sessions", limit=limit)

    @app.get("/sessions/{session_id}/delegations")
    def get_session_delegations(session_id: str) -> Any:
        return _wrap("list_session_delegations", session_id)

    @app.get("/sessions/{session_id}/turns")
    def get_session_turns(session_id: str) -> Any:
        return _wrap("list_session_turns", session_id)

    @app.get("/turns/{turn_id}/diff")
    def get_turn_diff(turn_id: str) -> Any:
        return _wrap("get_turn_diff", turn_id)

    @app.get("/diff")
    def get_diff(since_time: str) -> Any:
        return _wrap("get_diff_since", since_time)

    @app.get("/blame/{label}")
    def get_blame(label: str) -> Any:
        return _wrap("get_blame", label)

    @app.get("/changes")
    def get_changes(
        limit: int | None = 100,
        operations: str | None = None,
        target_kinds: str | None = None,
        actors: str | None = None,
        since: str | None = None,
        until: str | None = None,
        group_by: str | None = None,
        collapse_cascades: bool = False,
    ) -> Any:
        """Return a filtered change-log read for the activity pulse and audit view.

        List query params (`operations` / `target_kinds` / `actors`) are
        comma-separated: omitted = no filter; empty = match nothing. `since` /
        `until` bound `created_at`; `group_by` is `target` / `session` / `time`.
        `collapse_cascades` (the pulse path) answers entries, `limit` of them at
        most, through four folds in order: a dispatch's judgments into one
        `judgment_run` entry and any other judgment into one of its own, each
        with the rows its transaction wrote; each propagation cascade into one
        entry anchored on its trigger; a draft's nodes into one `produce`
        entry; one edit's fields into one `update` entry
        (`BackendService.get_changes`).
        """

        def _split(value: str | None) -> list[str] | None:
            if value is None:
                return None
            return [item for item in value.split(",") if item]

        return _wrap(
            "get_changes",
            limit=limit,
            operations=_split(operations),
            target_kinds=_split(target_kinds),
            actors=_split(actors),
            since=since,
            until=until,
            group_by=group_by,
            collapse_cascades=collapse_cascades,
        )

    @app.get("/attention")
    def get_attention() -> Any:
        """Return the daemon-computed attention inbox: the full current list with
        stable derivation-based ids, reconstructable from on-disk state + the
        ack-set. The frontend refetches this on the `attention_changed` SSE bump
        and injects the one daemon-absence item itself on heartbeat loss."""
        return _wrap("get_attention")

    @app.post("/attention/ack")
    def post_attention_ack(payload: dict[str, Any]) -> Any:
        """Dismiss (`item_id`) or restore (`item_id`, `unack: true`) a
        dismissible FYI item. The ack-set is the inbox's only durable state."""
        item_id = str(payload.get("item_id") or "")
        method = "unack_attention_item" if payload.get("unack") else "ack_attention_item"
        return _wrap(method, item_id)

    @app.get("/sessions/bindings")
    def list_open_bindings() -> Any:
        """Open active-brief bindings for the extension's attribution-resolution
        surface. Read-only sibling of `/sessions/reap-binding`; returns
        `{open_bindings}` (each: `session_id`, `brief_id`, `started_at`, `idless`,
        `reported`). Human-only — no agent surface."""
        return _wrap("list_open_bindings")

    @app.post("/sessions/reap-binding")
    def post_reap_binding(payload: dict[str, Any]) -> Any:
        """Close one specific open active-brief binding on user evidence.

        The human's one-off "this subagent crashed" cleanup: closing the named
        binding clears the id-less slot so the next `comm.get_brief` proceeds.
        Returns `{ok, reaped, open_bindings}` with the refreshed open-binding list.
        Human-only — no agent surface."""
        session_id = str(payload.get("session_id") or "")
        return _wrap("reap_active_brief", session_id=session_id)

    @app.get("/reports/shadowing")
    def get_shadowing_report() -> Any:
        return _wrap("get_shadowing_report")

    @app.get("/reports/assumptions")
    def get_assumption_report() -> Any:
        return _wrap("get_assumption_report")

    @app.post("/prenode-node")
    def post_prenode(payload: dict[str, Any]) -> Any:
        return _splat("store_prenode", payload)

    @app.post("/node")
    def post_node(payload: dict[str, Any]) -> Any:
        return _splat("store_node", payload)

    @app.post("/nodes/batch")
    def post_nodes_batch(payload: dict[str, Any]) -> Any:
        nodes = payload.get("nodes", payload)
        # Each entry is splatted into the same store writer ``POST /node``
        # reaches, so each entry is checked against the same allowlist — the
        # batch route is not a way around the single-node one.
        if isinstance(nodes, list):
            for index, node in enumerate(nodes):
                if not isinstance(node, dict):
                    raise HTTPException(
                        status_code=400,
                        detail=f"nodes[{index}] must be an object.",
                    )
                unknown = sorted(set(node) - _HTTP_BATCH_NODE_KEYS)
                if unknown:
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            f"Unknown key(s) for nodes[{index}]: "
                            f"{', '.join(repr(key) for key in unknown)}. "
                            f"Accepted: {', '.join(sorted(_HTTP_BATCH_NODE_KEYS))}."
                        ),
                    )
        return _wrap("store_nodes_batch", nodes)

    @app.post("/draft/{draft_handle}/resolution")
    def resolve_draft(draft_handle: str, payload: dict[str, Any]) -> Any:
        return _splat("mark_draft_resolved", payload, draft_handle=draft_handle)

    @app.post("/draft/{draft_handle}/text")
    def update_draft_text(draft_handle: str, payload: dict[str, Any]) -> Any:
        """A human's in-place amendment, distinct from author re-emission."""
        try:
            return _splat("update_prenode_text", payload, draft_handle=draft_handle)
        except HTTPException as exc:
            # Existing graph routes map domain refusals to 400. This editor
            # needs to distinguish an optimistic-save race from invalid text.
            if isinstance(exc.__cause__, ConflictError):
                raise HTTPException(status_code=409, detail=exc.detail) from exc
            raise

    @app.post("/node/{label}/delete")
    def delete_node(label: str, payload: dict[str, Any] | None = None) -> Any:
        return _splat("delete_node", payload, label=label)

    @app.post("/node/{label}/flag")
    def flag_node(label: str, payload: dict[str, Any]) -> Any:
        return _splat("flag_node", payload, label=label, action="flag")

    @app.post("/node/{label}/unflag")
    def unflag_node(label: str, payload: dict[str, Any] | None = None) -> Any:
        body = payload or {}
        _check_allowed_http_keys(body, _HTTP_UNFLAG_NODE_KEYS)
        return _wrap("flag_node", label=label, action="unflag", **body)

    @app.post("/node/{label}/judge")
    def judge_node(label: str, payload: dict[str, Any]) -> Any:
        return _splat("judge_node", payload, label=label)

    @app.post("/node/{label}/rename")
    def rename_node(label: str, payload: dict[str, Any]) -> Any:
        return _wrap("rename_node", label=label, new_label=payload.get("new_label"))

    @app.post("/node/{label}/lock")
    def lock_node(label: str) -> Any:
        return _wrap("lock_node", label=label)

    @app.post("/node/{label}/unlock")
    def unlock_node(label: str) -> Any:
        return _wrap("unlock_node", label=label)

    @app.post("/node/{label}/annotate")
    def annotate_node(label: str, payload: dict[str, Any]) -> Any:
        return _splat("annotate_node", payload, label=label)

    @app.post("/node/{label}/annotation/{annotation_id}/update")
    def update_annotation(label: str, annotation_id: int, payload: dict[str, Any]) -> Any:
        return _splat(
            "update_annotation",
            payload,
            label=label,
            annotation_id=annotation_id,
        )

    @app.post("/node/{label}/annotation/{annotation_id}/delete")
    def delete_annotation(label: str, annotation_id: int) -> Any:
        return _wrap(
            "delete_annotation",
            label=label,
            annotation_id=annotation_id,
        )

    @app.post("/node/{label}/tags")
    def edit_node_tags(label: str, payload: dict[str, Any]) -> Any:
        """The user's edit of a stable node's tags, a locked node's too."""
        return _splat("edit_node_tags", payload, label=label)

    @app.get("/proposals")
    def get_proposals() -> Any:
        """Pending node-edit proposals, each with the live values it would replace."""
        return _wrap("list_node_edit_proposals")

    @app.post("/proposal/{proposal_id}/accept")
    def post_proposal_accept(proposal_id: int, payload: dict[str, Any] | None = None) -> Any:
        """Human-exclusive acceptance of an agent's proposed node edit.

        The accept *is* the write: the store applies the proposed fields through
        the human edit path, so the substantive-edit cascade fires as it would
        for a hand edit. The optional clear names the concern on the card.
        """
        try:
            _check_allowed_http_keys(payload or {}, _HTTP_ACCEPT_PROPOSAL_KEYS)
            if payload and "clear_flag" in payload and not isinstance(payload["clear_flag"], bool):
                raise HTTPException(status_code=400, detail="clear_flag must be a boolean.")
            if payload and payload.get("clear_flag") is True:
                return {"ok": True, **_wrap(
                    "accept_and_clear_node_edit_proposal", proposal_id=proposal_id,
                    flag_token=payload.get("flag_token"), reason=payload.get("reason"),
                )}
            return {
                "ok": True,
                "node": _wrap("accept_node_edit_proposal", proposal_id=proposal_id),
            }
        except HTTPException as exc:
            if exc.status_code == 400:
                return {"ok": False, "errors": [{"message": exc.detail}]}
            raise

    @app.post("/proposal/{proposal_id}/reject")
    def post_proposal_reject(proposal_id: int, payload: dict[str, Any] | None = None) -> Any:
        """Human-exclusive rejection of an agent's proposed node edit.

        The row is discarded; `reason` is recorded on the audit row.
        """
        reason = payload.get("reason") if isinstance(payload, dict) else None
        try:
            return {
                "ok": True,
                **_wrap("reject_node_edit_proposal", proposal_id=proposal_id, reason=reason),
            }
        except HTTPException as exc:
            if exc.status_code == 400 and not isinstance(exc.__cause__, InvalidReasonError):
                return {"ok": False, "errors": [{"message": exc.detail}]}
            raise

    @app.post("/layout")
    def save_layout(payload: dict[str, Any]) -> Any:
        positions = payload.get("positions", payload) if isinstance(payload, dict) else payload
        return _wrap("save_node_layouts", positions)

    @app.get("/layout/fold-state")
    def get_fold_state() -> Any:
        return _wrap("get_graph_fold_state")

    @app.post("/layout/fold-state")
    def save_fold_state(payload: dict[str, Any]) -> Any:
        fold_state = payload.get("fold_state") if isinstance(payload, dict) else payload
        return _wrap("save_graph_fold_state", fold_state)

    @app.post("/log/viewer-error")
    def post_log_viewer_error(payload: dict[str, Any]) -> dict[str, Any]:
        """Record a graph-webview failure in the project's operational log.

        The webview reports its own errors to the extension host, which owns an
        Output channel and nothing else; without this route a dead or
        reorganized graph view leaves no diagnostic in the log. The client
        supplies the message it already shows the user. Level, component, and
        event code are the daemon's, so the webview never mints log vocabulary.
        """
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="payload must be an object.")
        detail = str(payload.get("message") or "").strip()
        if not detail:
            raise HTTPException(status_code=400, detail="message must be a non-empty string.")
        backend.logger.warning(
            "extension",
            "graph_viewer_error",
            "The graph webview reported an error.",
            context={"detail": detail[:_VIEWER_ERROR_DETAIL_CHARS]},
        )
        return {"ok": True}

    # ---- Sharing ---------------------------------------------------------
    # Reads return their payload directly.
    # The origin bookkeeping writes and the operations answer in the `{ok}`
    # family: a domain refusal, the publication fence among them, is
    # `{ok: false, errors}`, and a malformed body a 400.

    def _sharing_body(
        payload: Any, *, required: tuple[str, ...], optional: tuple[str, ...] = ()
    ) -> dict[str, Any]:
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="payload must be an object.")
        allowed = set(required) | set(optional)
        unknown = sorted(set(payload) - allowed)
        if unknown:
            # Quoted by `repr`, so a key that is not text leaves the detail text.
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Unknown key(s) for this endpoint: "
                    f"{', '.join(repr(key) for key in unknown)}. "
                    f"Accepted: {', '.join(sorted(allowed)) or 'none'}."
                ),
            )
        missing = [key for key in required if key not in payload]
        if missing:
            raise HTTPException(
                status_code=400,
                detail=f"payload must include {', '.join(repr(key) for key in missing)}.",
            )
        return payload

    def _require_string(body: dict[str, Any], key: str) -> str:
        value = body[key]
        if not isinstance(value, str):
            raise HTTPException(status_code=400, detail=f"'{key}' must be a string.")
        return value

    def _optional_bool(body: dict[str, Any], key: str) -> bool:
        value = body.get(key, False)
        if not isinstance(value, bool):
            raise HTTPException(status_code=400, detail=f"'{key}' must be a boolean.")
        return value

    def _string_list(body: dict[str, Any], key: str) -> list[str]:
        value = body[key]
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise HTTPException(
                status_code=400, detail=f"'{key}' must be a list of strings."
            )
        return value

    def _request_id(body: dict[str, Any]) -> dict[str, Any]:
        """An operation body's optional `client_request_id`, which the progress
        snapshot echoes, so it is text the snapshot's encoder can write; a blank
        one names nothing."""
        if "client_request_id" not in body:
            return {}
        value = _require_string(body, "client_request_id")
        if not is_text(value):
            raise HTTPException(
                status_code=400,
                detail="'client_request_id' must be a string that encodes as UTF-8.",
            )
        return {"client_request_id": value} if value.strip() else {}

    def _trust(body: dict[str, Any]) -> dict[str, Any]:
        """A preview body's optional trust policy and preferred side."""
        trust: dict[str, Any] = {}
        if "policy" in body:
            trust["policy"] = _require_string(body, "policy")
        if "prefer_source" in body:
            trust["prefer_source"] = _require_string(body, "prefer_source")
        return trust

    def _note_fields(body: dict[str, Any]) -> dict[str, str]:
        """The note fields a body gives, each a string; an empty one clears
        its field, and one not given is left as it stands."""
        return {
            key: _require_string(body, key) for key in ("label", "message") if key in body
        }

    def _choices(body: dict[str, Any]) -> dict[str, str]:
        """An apply's answers by choice id, each id and answer text: a label
        answer is any text, and reaches the plan and the store."""
        value = body["choices"]
        if not isinstance(value, dict) or not all(
            is_text(key) and is_text(answer) for key, answer in value.items()
        ):
            raise HTTPException(
                status_code=400,
                detail=(
                    "'choices' must be an object mapping choice ids to answers, "
                    "each a string that encodes as UTF-8."
                ),
            )
        return value

    def _sharing_write(method_name: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            return {"ok": True, **_wrap(method_name, *args, **kwargs)}
        except HTTPException as exc:
            if exc.status_code == 400:
                return {"ok": False, "errors": [{"message": exc.detail}]}
            raise

    @app.get("/sharing/origins")
    def get_sharing_origins() -> Any:
        return _wrap("sharing_origins")

    @app.get("/sharing/origins/{origin_id}/checkpoints")
    def get_sharing_checkpoints(origin_id: str) -> Any:
        return _wrap("sharing_checkpoints", origin_id)

    @app.get("/sharing/origins/{origin_id}/checkpoints/{checkpoint_id}")
    def get_sharing_checkpoint(origin_id: str, checkpoint_id: str) -> Any:
        return _wrap("sharing_checkpoint", origin_id, checkpoint_id)

    @app.get("/sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/contents")
    def get_sharing_contents(origin_id: str, checkpoint_id: str) -> Any:
        return _wrap("sharing_contents", origin_id, checkpoint_id)

    @app.get("/sharing/workspace/unit")
    def get_sharing_workspace_unit(
        family: str | None = None,
        unit_id: str | None = Query(default=None, alias="id"),
        member: str | None = None,
    ) -> Any:
        if not family or not unit_id:
            raise HTTPException(
                status_code=400, detail="query must include 'family' and 'id'."
            )
        return _wrap("sharing_workspace_unit", family=family, unit_id=unit_id, member=member)

    @app.get("/sharing/origins/{origin_id}/push-attempts")
    def get_sharing_push_attempts(origin_id: str) -> Any:
        return _wrap("sharing_push_attempts", origin_id)

    @app.get("/sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/unit")
    def get_sharing_unit(
        origin_id: str,
        checkpoint_id: str,
        family: str | None = None,
        unit_id: str | None = Query(default=None, alias="id"),
        member: str | None = None,
    ) -> Any:
        if not family or not unit_id:
            raise HTTPException(
                status_code=400, detail="query must include 'family' and 'id'."
            )
        return _wrap(
            "sharing_unit", origin_id, checkpoint_id, family=family, unit_id=unit_id,
            **({"member": member} if member is not None else {}),
        )

    @app.get("/sharing/origins/{origin_id}/draft")
    def get_sharing_draft(origin_id: str) -> Any:
        return _wrap("sharing_draft", origin_id)

    @app.get("/sharing/origins/{origin_id}/progress")
    def get_sharing_progress(origin_id: str) -> dict[str, Any]:
        # ~1s poll while an operation of the origin runs. Read directly rather
        # than through the logged dispatch so
        # the poll does not flood the tool-call log; the read is a lock-free
        # snapshot, and between operations it answers ``{"active": false}``.
        return backend.sharing_progress(origin_id)

    @app.post("/sharing/origins/create")
    def post_sharing_create(payload: Any = Body(default=None)) -> Any:
        body = _sharing_body(payload, required=("folder", "label", "audience"))
        return _sharing_write(
            "sharing_create_origin",
            folder=_require_string(body, "folder"),
            label=_require_string(body, "label"),
            audience=_require_string(body, "audience"),
        )

    @app.post("/sharing/origins/attach")
    def post_sharing_attach(payload: Any = Body(default=None)) -> Any:
        body = _sharing_body(payload, required=("folder",))
        return _sharing_write(
            "sharing_attach_origin", folder=_require_string(body, "folder")
        )

    @app.post("/sharing/origins/{origin_id}/rebind")
    def post_sharing_rebind(origin_id: str, payload: Any = Body(default=None)) -> Any:
        body = _sharing_body(payload, required=("folder",))
        return _sharing_write("sharing_rebind_origin", origin_id, folder=_require_string(body, "folder"))

    @app.post("/sharing/origins/{origin_id}/detach")
    def post_sharing_detach(origin_id: str, payload: Any = Body(default=None)) -> Any:
        _sharing_body(payload, required=())
        return _sharing_write("sharing_detach_origin", origin_id)

    @app.post("/sharing/origins/{origin_id}/scope")
    def post_sharing_scope(origin_id: str, payload: Any = Body(default=None)) -> Any:
        body = _sharing_body(payload, required=("scope",))
        scope = body["scope"]
        if not isinstance(scope, list) or not all(isinstance(key, str) for key in scope):
            raise HTTPException(
                status_code=400, detail="'scope' must be a list of scope keys."
            )
        return _sharing_write("sharing_select_scope", origin_id, scope=scope)

    @app.post("/sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/note")
    def post_sharing_note(
        origin_id: str, checkpoint_id: str, payload: Any = Body(default=None)
    ) -> Any:
        body = _sharing_body(
            payload, required=("collaborator_name",), optional=("label", "message")
        )
        return _sharing_write(
            "sharing_set_note",
            origin_id,
            checkpoint_id,
            collaborator_name=_require_string(body, "collaborator_name"),
            **_note_fields(body),
        )

    @app.get("/sharing/diff")
    def get_sharing_diff(
        left: str | None = None,
        right: str | None = None,
        client_request_id: str | None = None,
    ) -> Any:
        if not left or not right:
            raise HTTPException(
                status_code=400, detail="query must include 'left' and 'right'."
            )
        request_id = (
            {"client_request_id": client_request_id}
            if client_request_id and client_request_id.strip()
            else {}
        )
        return _wrap("sharing_diff", left, right, **request_id)

    @app.post("/sharing/origins/{origin_id}/pull/preview")
    def post_sharing_pull_preview(
        origin_id: str, payload: Any = Body(default=None)
    ) -> Any:
        body = _sharing_body(
            payload,
            required=("checkpoint",),
            optional=("revisit", "policy", "prefer_source", "client_request_id"),
        )
        return _sharing_write(
            "sharing_pull_preview",
            origin_id,
            checkpoint=_require_string(body, "checkpoint"),
            revisit=_optional_bool(body, "revisit"),
            **_trust(body),
            **_request_id(body),
        )

    def _sharing_preview_inspection(
        origin_id: str, operation: str, request: Request,
    ) -> Any:
        selectors: dict[str, str] = {}
        query = request.scope["query_string"].decode("utf-8")
        pairs = parse_qsl(query, keep_blank_values=True, errors="strict")
        for key, value in pairs:
            if key not in {"preview_id", "choice_id", "family", "id", "published"}:
                continue
            if key in selectors:
                raise HTTPException(status_code=400, detail=f"The preview inspection query repeats '{key}'.")
            if value and (value != value.strip() or "\0" in value):
                raise HTTPException(status_code=400, detail=f"The preview inspection query has an invalid '{key}' value.")
            selectors[key] = value
        preview_id, choice_id = selectors.get("preview_id"), selectors.get("choice_id")
        family, unit_id, published = selectors.get("family"), selectors.get("id"), selectors.get("published")
        if family is not None or unit_id is not None or published is not None:
            if not preview_id or not family or not unit_id or choice_id is not None:
                raise HTTPException(
                    status_code=400, detail="A preview unit read requires 'preview_id', 'family' and 'id'. Give 'choice_id' only for a choice read."
                )
            if published is not None and published not in {"true", "false"}:
                raise HTTPException(status_code=400, detail="The 'published' selector must be 'true' or 'false'.")
            return _wrap(
                "sharing_preview_choice", origin_id, operation, preview_id=preview_id,
                unit=UnitRef(family, unit_id), published=published == "true",
            )
        if not preview_id or not choice_id:
            raise HTTPException(
                status_code=400, detail="query must include 'preview_id' and 'choice_id'."
            )
        return _wrap("sharing_preview_choice", origin_id, operation, preview_id=preview_id, choice_id=choice_id)

    @app.get("/sharing/origins/{origin_id}/pull/choice")
    def get_sharing_pull_choice(origin_id: str, request: Request) -> Any:
        return _sharing_preview_inspection(origin_id, "pull", request)

    @app.get("/sharing/origins/{origin_id}/move-base/choice")
    def get_sharing_move_base_choice(origin_id: str, request: Request) -> Any:
        return _sharing_preview_inspection(origin_id, "move_base", request)

    @app.post("/sharing/origins/{origin_id}/pull/resolve")
    def post_sharing_pull_resolve(origin_id: str, payload: Any = Body(default=None)) -> Any:
        body = _sharing_body(
            payload, required=("preview_id", "choices"), optional=("client_request_id",)
        )
        return _sharing_write(
            "sharing_resolve_preview", origin_id, operation="pull",
            preview_id=_require_string(body, "preview_id"), choices=_choices(body),
            **_request_id(body),
        )

    @app.post("/sharing/origins/{origin_id}/move-base/resolve")
    def post_sharing_move_base_resolve(origin_id: str, payload: Any = Body(default=None)) -> Any:
        body = _sharing_body(
            payload, required=("preview_id", "choices"), optional=("client_request_id",)
        )
        return _sharing_write(
            "sharing_resolve_preview", origin_id, operation="move_base",
            preview_id=_require_string(body, "preview_id"), choices=_choices(body),
            **_request_id(body),
        )

    @app.post("/sharing/origins/{origin_id}/pull/discard")
    def post_sharing_pull_discard(origin_id: str, payload: Any = Body(default=None)) -> Any:
        body = _sharing_body(payload, required=("preview_id",))
        return _sharing_write(
            "sharing_discard_preview", origin_id, operation="pull",
            preview_id=_require_string(body, "preview_id"),
        )

    @app.post("/sharing/origins/{origin_id}/move-base/discard")
    def post_sharing_move_base_discard(origin_id: str, payload: Any = Body(default=None)) -> Any:
        body = _sharing_body(payload, required=("preview_id",))
        return _sharing_write(
            "sharing_discard_preview", origin_id, operation="move_base",
            preview_id=_require_string(body, "preview_id"),
        )

    @app.post("/sharing/origins/{origin_id}/pull")
    def post_sharing_pull(origin_id: str, payload: Any = Body(default=None)) -> Any:
        body = _sharing_body(
            payload,
            required=("preview_id", "choices"),
            optional=("load_modified", "client_request_id"),
        )
        return _sharing_write(
            "sharing_pull",
            origin_id,
            preview_id=_require_string(body, "preview_id"),
            choices=_choices(body),
            load_modified=_optional_bool(body, "load_modified"),
            **_request_id(body),
        )

    @app.post("/sharing/origins/{origin_id}/move-base/preview")
    def post_sharing_move_base_preview(
        origin_id: str, payload: Any = Body(default=None)
    ) -> Any:
        body = _sharing_body(
            payload,
            required=("checkpoint",),
            optional=("policy", "prefer_source", "client_request_id"),
        )
        return _sharing_write(
            "sharing_move_base_preview",
            origin_id,
            checkpoint=_require_string(body, "checkpoint"),
            **_trust(body),
            **_request_id(body),
        )

    @app.post("/sharing/origins/{origin_id}/move-base")
    def post_sharing_move_base(origin_id: str, payload: Any = Body(default=None)) -> Any:
        body = _sharing_body(
            payload,
            required=("preview_id", "choices"),
            optional=("load_modified", "client_request_id"),
        )
        return _sharing_write(
            "sharing_move_base",
            origin_id,
            preview_id=_require_string(body, "preview_id"),
            choices=_choices(body),
            load_modified=_optional_bool(body, "load_modified"),
            **_request_id(body),
        )

    @app.post("/sharing/origins/{origin_id}/push/preview")
    def post_sharing_push_preview(
        origin_id: str, payload: Any = Body(default=None)
    ) -> Any:
        body = _sharing_body(
            payload,
            required=("collaborator_name",),
            optional=("scope", "label", "message", "client_request_id"),
        )
        return _sharing_write(
            "sharing_push_preview",
            origin_id,
            collaborator_name=_require_string(body, "collaborator_name"),
            scope=_string_list(body, "scope") if "scope" in body else None,
            **_note_fields(body),
            **_request_id(body),
        )

    @app.post("/sharing/origins/{origin_id}/push")
    def post_sharing_push(origin_id: str, payload: Any = Body(default=None)) -> Any:
        body = _sharing_body(
            payload, required=("attempt_id",), optional=("client_request_id",)
        )
        return _sharing_write(
            "sharing_push",
            origin_id,
            attempt_id=_require_string(body, "attempt_id"),
            **_request_id(body),
        )

    @app.post("/sharing/restore-workspace")
    def post_sharing_restore_workspace(payload: Any = Body(default=None)) -> Any:
        body = _sharing_body(
            payload,
            required=("folder", "checkpoint"),
            optional=("load_modified", "client_request_id"),
        )
        return _sharing_write(
            "sharing_restore_workspace",
            folder=_require_string(body, "folder"),
            checkpoint=_require_string(body, "checkpoint"),
            load_modified=_optional_bool(body, "load_modified"),
            **_request_id(body),
        )

    @app.post("/project-guidance")
    def update_project_guidance(payload: Any = Body(default=None)) -> Any:
        return {
            **_splat("update_project_guidance", payload, actor="human"),
            "named_saves": True,
        }

    # ---- Targets ---------------------------------------------------------

    @app.post("/target/create")
    def post_target_create(payload: dict[str, Any]) -> Any:
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="payload must be an object.")
        # A payload asking for `ready` outright skips the `draft → ready` edge,
        # so this route applies that edge's deliverables rule itself — the same
        # message and the same emptiness test the insert will apply, each from
        # one definition.
        if payload.get("state") == "ready" and not normalize_ordered_text_list(
            payload.get("deliverables")
        ):
            return {
                "ok": False,
                "errors": [
                    {
                        "message": missing_deliverables_message(
                            str(payload.get("label") or "")
                        )
                    }
                ],
            }
        try:
            return {"ok": True, "target": _splat("target_create", payload)}
        except HTTPException as exc:
            if exc.status_code == 400:
                return {"ok": False, "errors": [{"message": exc.detail}]}
            raise

    @app.post("/target/propose")
    def post_target_propose(payload: dict[str, Any]) -> Any:
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="payload must be an object.")
        try:
            return {"ok": True, "target": _splat("target_propose", payload)}
        except HTTPException as exc:
            if exc.status_code == 400:
                return {"ok": False, "errors": [{"message": exc.detail}]}
            raise

    @app.post("/target/{target_id}/update")
    def post_target_update(target_id: str, payload: dict[str, Any]) -> Any:
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="payload must be an object.")
        payload = dict(payload)
        # ``active`` is dashboard-only.
        payload.pop("active", None)
        # Lifecycle ``state`` changes must go through the per-transition
        # modules; they are not accepted on the content-patch
        # surface.
        if "state" in payload:
            return {
                "ok": False,
                "errors": [
                    {
                        "message": (
                            "state changes are not accepted on target.update_target; "
                            "use POST /target/{id}/transition (target.transition)."
                        )
                    }
                ],
            }
        try:
            return {
                "ok": True,
                "target": _splat("target_update", payload, target_id=target_id),
            }
        except HTTPException as exc:
            if exc.status_code == 400:
                return {"ok": False, "errors": [{"message": exc.detail}]}
            raise

    @app.post("/target/{target_id}/pending-edit")
    def post_target_pending_edit(target_id: str, payload: dict[str, Any]) -> Any:
        # The user gate on a staged agent edit: accept applies the patch
        # as the resolving human
        # edit (bump + warning included), reject discards it. The call names
        # the staged edit it resolves by its `edit_token` (null is none), and
        # an accept must carry one; the store judges both in its transaction.
        if not isinstance(payload, dict) or not isinstance(payload.get("accept"), bool):
            raise HTTPException(
                status_code=400,
                detail="payload must include an 'accept' boolean.",
            )
        try:
            return {
                "ok": True,
                "accepted": payload["accept"],
                "target": _splat(
                    "resolve_target_pending_edit",
                    payload,
                    target_id=target_id,
                    require_token=True,
                ),
            }
        except HTTPException as exc:
            if exc.status_code == 400:
                return {"ok": False, "errors": [{"message": exc.detail}]}
            raise

    @app.post("/target/{target_id}/transition")
    def post_target_transition(target_id: str, payload: dict[str, Any]) -> Any:
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="payload must be an object.")
        to_state = payload.get("to_state")
        if not isinstance(to_state, str) or not to_state:
            raise HTTPException(
                status_code=400,
                detail="payload must include a 'to_state' string.",
            )
        reason = _target_reason(payload)
        try:
            return {
                "ok": True,
                "target": _wrap(
                    "target_transition",
                    target_id,
                    to_state=to_state,
                    reason=reason,
                ),
            }
        except HTTPException as exc:
            if exc.status_code == 400:
                return {"ok": False, "errors": [{"message": exc.detail}]}
            raise

    @app.get("/target/{target_id}")
    def get_target(target_id: str) -> Any:
        return _wrap("target_get", target_id)

    @app.post("/target/{target_id}/active")
    def post_target_active(target_id: str, payload: dict[str, Any]) -> Any:
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="payload must be an object.")
        if refusal := _target_payload_refusal("set_target_active", payload):
            return refusal
        if "active" not in payload or not isinstance(payload["active"], bool):
            raise HTTPException(
                status_code=400,
                detail="payload must include an 'active' boolean.",
            )
        try:
            return {
                "ok": True,
                "target": _wrap("set_target_active", target_id, active=payload["active"]),
            }
        except HTTPException as exc:
            if exc.status_code == 400:
                return {"ok": False, "errors": [{"message": exc.detail}]}
            raise

    @app.post("/target/{target_id}/delete")
    def post_target_delete(target_id: str, payload: dict[str, Any] | None = None) -> Any:
        """Hard-delete a target — the dashboard's human-exclusive delete.

        ``active`` aside, this is the one target write with no agent-facing
        counterpart: agents propose / update content, the human disposes.

        ``{dry_run: true}`` answers with the husks and Stages the delete would
        remove, and the refusals a held-back target would give, without writing:
        the dashboard confirms the delete against that inventory.
        """
        if payload is not None and not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="payload must be an object.")
        if refusal := _target_payload_refusal("target_delete", payload):
            return refusal
        dry_run = (payload or {}).get("dry_run", False)
        if not isinstance(dry_run, bool):
            raise HTTPException(
                status_code=400,
                detail="payload's 'dry_run' must be a boolean.",
            )
        try:
            return {"ok": True, **_wrap("target_delete", target_id, dry_run=dry_run)}
        except HTTPException as exc:
            if exc.status_code == 400:
                return {"ok": False, "errors": [{"message": exc.detail}]}
            raise

    @app.post("/target/{target_id}/accept-blocked")
    def post_target_accept_blocked(target_id: str, payload: dict[str, Any]) -> Any:
        """Human-exclusive acceptance of a *blocked* target's result as complete.

        The dashboard's confirm action (explicit user yes/no) — the escape from a
        blocked target that does not bump the revision (unlike a plan-changing
        content edit, which supersedes the loop on a fresh revision). The route
        is human-exclusive: agents surface the option, and commit it only
        through ``target.accept_blocked`` under the effective
        ``workflow.auto_target`` setting. ``reason`` is recorded
        ``actor='human'``.
        """
        if refusal := _target_payload_refusal("accept_blocked", payload):
            return refusal
        reason = _target_reason(payload) or ""
        try:
            return {
                "ok": True,
                "target": _wrap(
                    "accept_blocked",
                    target_id,
                    reason=reason,
                    actor="human",
                ),
            }
        except HTTPException as exc:
            if exc.status_code == 400:
                return {"ok": False, "errors": [{"message": exc.detail}]}
            raise

    @app.post("/target/{target_id}/bless-dispatch")
    def post_bless_dispatch(target_id: str, payload: dict[str, Any]) -> Any:
        if refusal := _target_payload_refusal("bless_dispatch", payload):
            return refusal
        try:
            return _splat("bless_dispatch", payload, target_id=target_id)
        except HTTPException as exc:
            if exc.status_code == 400:
                return {"ok": False, "errors": [{"message": exc.detail}]}
            raise

    @app.post("/target/{target_id}/resume")
    def post_target_resume(target_id: str, payload: dict[str, Any]) -> Any:
        """Human-exclusive resume of a *blocked* or *completed* target.

        The continuation on the revision the target already ran
        (``blocked | completed → ready``, ``actor='human'``, no revision bump),
        so its briefs, reports, and judgments stay linked: a blocker that was an
        answer rather than a plan defect, or a completed target continued on the
        same plan. A plan change goes through a substantive content edit, which
        bumps and re-readies. The route is human-exclusive: the agent path is
        ``target.resume``, under the effective ``workflow.auto_target`` setting.
        ``reason`` — what the resume answers — is required.
        """
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="payload must be an object.")
        if refusal := _target_payload_refusal("resume_target", payload):
            return refusal
        reason = payload.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise HTTPException(
                status_code=400,
                detail="payload must include a non-empty 'reason' string.",
            )
        try:
            return {
                "ok": True,
                "target": _wrap(
                    "resume_target",
                    target_id,
                    reason=reason,
                    actor="human",
                ),
            }
        except HTTPException as exc:
            if exc.status_code == 400:
                return {"ok": False, "errors": [{"message": exc.detail}]}
            raise

    @app.post("/target/{target_id}/complete")
    def post_target_complete(target_id: str, payload: dict[str, Any] | None = None) -> Any:
        """Human-exclusive hand-completion of a target from any state.

        The dashboard's "Mark completed" confirm action, with no completion
        gate: the user's confirm is the sign-off. Its agent-facing counterpart,
        ``target.complete``, has this reach only under the effective
        ``workflow.auto_target`` and leaves the confirm-done item to the user.
        """
        if refusal := _target_payload_refusal("complete_target", payload):
            return refusal
        reason = _target_reason(payload)
        try:
            return {
                "ok": True,
                "target": _wrap(
                    "complete_target",
                    target_id,
                    reason=reason,
                    actor="human",
                ),
            }
        except HTTPException as exc:
            if exc.status_code == 400:
                return {"ok": False, "errors": [{"message": exc.detail}]}
            raise

    @app.get("/targets")
    def get_targets(state: str | None = None, active: bool | None = None) -> Any:
        return _wrap("list_targets", state=state, active=active)

    @app.get("/communications")
    def get_communications(
        target_id: str | None = None,
        role_set: str | None = None,
        kind: str | None = None,
        since: str | None = None,
        until: str | None = None,
        substring: str | None = None,
        limit: int = 50,
    ) -> Any:
        return _wrap(
            "search_communications",
            target_id=target_id,
            role_set=role_set,
            kind=kind,
            since=since,
            until=until,
            substring=substring,
            limit=limit,
        )

    @app.get("/communications/{comm_id}")
    def get_communication(comm_id: str) -> Any:
        return _wrap("get_communication", comm_id)

    @app.get("/judgments")
    def get_node_review_judgments(label: str | None = None, limit: int = 100) -> Any:
        return _wrap("list_node_review_judgments", label=label, limit=limit)

    @app.get("/product-judgments")
    def get_product_judgments(
        product_ref: str | None = None,
        report_id: str | None = None,
        critic_role_set: str | None = None,
        limit: int = 100,
    ) -> Any:
        return _wrap(
            "list_product_judgments",
            product_ref=product_ref,
            report_id=report_id,
            critic_role_set=critic_role_set,
            limit=limit,
        )

    @app.post("/settings/provider")
    def update_provider(payload: dict[str, Any]) -> Any:
        return _splat(
            "update_provider_setting",
            payload,
            setup_lock_wait=_SETUP_ACTION_LOCK_WAIT_SECONDS,
        )

    @app.post("/settings/staff")
    def save_staff_members(payload: Any = Body(default=None)) -> Any:
        return _splat("save_staff_members", payload)

    @app.post("/settings/staff/preview-induction")
    def preview_staff_induction(payload: dict[str, Any]) -> Any:
        return _wrap("preview_critic_induction", staff=payload.get("staff", payload))

    @app.post("/settings/staff/preset")
    def apply_staff_preset(payload: dict[str, Any]) -> Any:
        return _wrap("apply_staffing_preset", preset_id=str(payload.get("preset") or ""))

    @app.post("/settings/assistant-orchestrator")
    def set_assistant_orchestrator(payload: dict[str, Any]) -> Any:
        # split-AO / joint-AO is the staffing: the daemon rewrites the main slot
        # from the choice (subagents preserved); the UI never sends a staff array.
        return _wrap("set_assistant_orchestrator", value=payload.get("value"))

    @app.post("/settings/flag-repair-mode")
    def update_flag_repair_mode(payload: dict[str, Any]) -> Any:
        return _splat("update_flag_repair_mode", payload)

    @app.post("/settings/agent-flag-clearing")
    def update_agent_flag_clearing(payload: dict[str, Any]) -> Any:
        return _splat("update_agent_flag_clearing", payload)

    @app.post("/settings/labels-locked")
    def update_labels_locked(payload: dict[str, Any]) -> Any:
        return _splat("update_labels_locked", payload)

    @app.post("/settings/workflow")
    def update_workflow_settings(payload: dict[str, Any]) -> Any:
        return _splat("update_workflow_settings", payload)

    @app.post("/settings/workflow-features")
    def update_workflow_feature_settings(payload: dict[str, Any]) -> Any:
        return _splat("update_workflow_feature_settings", payload)

    @app.post("/settings/patch")
    def patch_setting(payload: dict[str, Any]) -> Any:
        return _splat("patch_config_setting", payload)

    @app.post("/settings/reset")
    def reset_setting(payload: dict[str, Any]) -> Any:
        return _splat("reset_config_setting", payload)

    @app.get("/settings/pending-edit")
    def get_pending_config_edit() -> Any:
        """The staged agent config patch awaiting the user, or null."""
        return {"pending_edit": _wrap("get_pending_config_edit")}

    @app.post("/settings/pending-edit")
    def post_pending_config_edit(payload: dict[str, Any]) -> Any:
        # The user gate on a staged agent config write: accept applies each
        # path the call settles and clears them, reject discards them. `paths`
        # names the settings the call settles; omitted or null, it settles
        # every staged one. Mirrors `POST /target/{id}/pending-edit`: the call
        # names the staged edit by its `edit_token` (null is none), the whole
        # edit's whichever paths it names, and an accept must carry one.
        if not isinstance(payload, dict) or not isinstance(payload.get("accept"), bool):
            raise HTTPException(
                status_code=400,
                detail="payload must include an 'accept' boolean.",
            )
        return _splat("resolve_pending_config_edit", payload, require_token=True)

    @app.post("/capabilities/validate-executable")
    def validate_executable(payload: dict[str, Any]) -> Any:
        return _splat("validate_executable", payload)

    @app.post("/capabilities/install")
    def install_capability_package(payload: dict[str, Any]) -> Any:
        # Human-triggered Install action (Install button). Fire-and-notify:
        # pre-flight errors return synchronously; a validated install starts a
        # worker (uv into .venv / Pkg.add into the project env) and returns
        # {ok, started, message} immediately. Completion recomposes
        # and bumps the settings revision → settings_changed SSE; the refreshed
        # children report carries install_state / install_message.
        return _splat("install_capability_package", payload)

    @app.post("/capabilities/rebuild-environment")
    def rebuild_project_venv() -> Any:
        # Human-triggered Rebuild environment action. Rebuilds <project>/.venv
        # on its intended base build and reinstalls the packages it held.
        # Deliberately not a branch of Install: Install's early return for an
        # environment that resolves is what protects that environment's
        # packages. Fire-and-notify in Install's shape — pre-flight errors
        # return synchronously, a validated rebuild starts a worker and returns
        # {ok, started, message}, and completion bumps the settings revision →
        # settings_changed SSE; the refreshed capabilities report carries
        # rebuild_state / rebuild_message.
        return _wrap("rebuild_project_venv")

    @app.get("/literature/state")
    def get_literature_state() -> dict[str, Any]:
        """Everything the Literature panel renders, in one read.

        ``{enabled, papers, count, files, transcripts}`` — the compact catalog
        projection plus the onboarded-files / imported-transcripts manifests.
        Each paper row carries ``local_pdf``: the absolute path of
        ``literature/<folder>/paper.pdf`` when it is already on disk, else
        ``None`` — the panel's "open" affordance shows only for rows that have
        one. A disabled capability reports ``enabled: false`` with an empty
        catalog rather than an error, so the panel renders its disabled state;
        the manifests are returned either way (document/chat intake is not
        literature-gated).
        """
        from .capabilities.literature.capability import LiteratureConfig

        files = _wrap("get_onboarded_files")
        transcripts = _wrap("get_onboarded_transcripts")
        if not LiteratureConfig.from_project(backend.paths).enabled:
            return {
                "enabled": False,
                "papers": [],
                "count": 0,
                "files": files,
                "transcripts": transcripts,
            }
        result = _wrap("list_papers", limit=None)
        papers = result.get("papers") if isinstance(result, dict) else []
        for row in papers or []:
            folder = str(row.get("folder") or "")
            pdf = (
                backend.paths.literature_dir / folder / "paper.pdf"
                if folder
                else None
            )
            row["local_pdf"] = str(pdf) if pdf is not None and pdf.is_file() else None
        return {
            "enabled": True,
            "papers": papers or [],
            "count": len(papers or []),
            "files": files,
            "transcripts": transcripts,
        }

    @app.post("/literature/build-policy")
    def post_literature_build_policy(payload: dict[str, Any] | None = None) -> Any:
        """Flip one catalog paper's build policy (panel toggle; user gesture)."""
        payload = payload if isinstance(payload, dict) else {}
        identifier = str(payload.get("identifier") or "").strip()
        policy = payload.get("build_policy")
        if not identifier:
            raise HTTPException(status_code=422, detail="identifier is required.")
        if policy not in ("buildable", "do_not_build"):
            raise HTTPException(
                status_code=422,
                detail="build_policy must be 'buildable' or 'do_not_build'.",
            )
        return _wrap("update_paper", identifier, set_build_policy=policy)

    @app.post("/literature/material-policy")
    def post_literature_material_policy(
        payload: dict[str, Any] | None = None,
    ) -> Any:
        """Flip one imported document's / transcript's build-upon stance
        (panel toggle; user gesture). Documents are keyed by their manifest
        ``path``, transcripts by canonical ``share_url``.
        """
        payload = payload if isinstance(payload, dict) else {}
        kind = payload.get("kind")
        key = str(payload.get("key") or "").strip()
        policy = payload.get("build_policy")
        if kind not in ("document", "transcript"):
            raise HTTPException(
                status_code=422, detail="kind must be 'document' or 'transcript'."
            )
        if not key:
            raise HTTPException(status_code=422, detail="key is required.")
        if policy not in ("buildable", "do_not_build"):
            raise HTTPException(
                status_code=422,
                detail="build_policy must be 'buildable' or 'do_not_build'.",
            )
        return _wrap("set_onboarded_build_policy", kind, key, policy)

    @app.post("/literature/register")
    def post_literature_register(payload: dict[str, Any] | None = None) -> Any:
        """Register papers by identifier (panel intake).

        ``{papers: [{identifiers: [...], relevance: str, tier?: 1|2,
        tags?: list[str]}]}`` — the existing ``register_papers`` contract;
        ``tags`` are unioned onto the catalog entry at registration, and the
        settings-level ``default_build_policy`` stamps each new row.
        """
        payload = payload if isinstance(payload, dict) else {}
        papers = payload.get("papers")
        if not isinstance(papers, list) or not papers:
            raise HTTPException(
                status_code=422, detail="papers must be a non-empty list."
            )
        return _wrap("register_papers", papers)

    @app.post("/literature/import")
    def post_literature_import(payload: dict[str, Any] | None = None) -> Any:
        """Intake of documents and chat share links (the wizard's page-2 list
        and the Literature panel).

        Copies each path into the import folder, imports each share link as a
        transcript, and seeds one draft target per item. An optional
        ``client_request_id`` rides ``GET /literature/import/progress`` so the
        submitting panel can match the running copy to its own row. Returns
        ``{files, skipped, transcripts}`` with per-item outcomes.
        """
        payload = payload if isinstance(payload, dict) else {}
        paths = payload.get("paths") or []
        share_links = payload.get("share_links") or []
        if not isinstance(paths, list) or not isinstance(share_links, list):
            raise HTTPException(
                status_code=422, detail="paths and share_links must be lists."
            )
        if not paths and not share_links:
            raise HTTPException(
                status_code=422, detail="Provide paths and/or share_links."
            )
        raw_request_id = payload.get("client_request_id")
        client_request_id = (
            raw_request_id
            if isinstance(raw_request_id, str) and raw_request_id.strip()
            else None
        )
        return _wrap("import_material", paths, share_links, client_request_id)

    @app.get("/literature/import/progress")
    def get_literature_import_progress() -> dict[str, Any]:
        # ~1s poll while an import runs. Read directly rather than through the
        # logged dispatch so the poll does not flood the tool-call log; between
        # imports it answers ``{"active": false}``.
        return backend.import_progress()

    @app.post("/literature/material-remove")
    def post_literature_material_remove(
        payload: dict[str, Any] | None = None,
    ) -> Any:
        """Remove one imported document or transcript (panel gesture; the
        user has confirmed it by name). Deletes the row's copy under the
        import folder and drops its manifest row; its seed target goes with
        it only while still the untouched seed, otherwise the target stays
        with the artifact reference cleared. Documents are keyed by manifest
        ``path``, transcripts by canonical ``share_url``.
        """
        payload = payload if isinstance(payload, dict) else {}
        kind = payload.get("kind")
        key = str(payload.get("key") or "").strip()
        if kind not in ("document", "transcript"):
            raise HTTPException(
                status_code=422, detail="kind must be 'document' or 'transcript'."
            )
        if not key:
            raise HTTPException(status_code=422, detail="key is required.")
        return _wrap("remove_material", kind, key)

    @app.post("/provider/setup-action")
    def run_provider_setup_action(payload: dict[str, Any]) -> Any:
        return _splat(
            "run_provider_setup_action",
            payload,
            lock_wait=_SETUP_ACTION_LOCK_WAIT_SECONDS,
        )

    @app.post("/skills/compose")
    def compose_skills(payload: dict[str, Any] | None = None) -> Any:
        project_root = (payload or {}).get("project_root") if isinstance(payload, dict) else None
        return _wrap_scoped(project_root, "compose_skills")

    @app.get("/startup-brief")
    def get_startup_brief(role_set: str, brief_id: str | None = None, targets: str | None = None) -> Any:
        return _wrap("get_startup_brief", role_set, brief_id=brief_id, targets=targets)

    @app.get("/workflow-status")
    def get_workflow_status(
        scope: str | None = None,
        baseline_token: str | None = None,
        session_id: str | None = None,
        full: bool = False,
    ) -> Any:
        return _wrap(
            "get_workflow_status",
            scope=scope,
            baseline_token=baseline_token,
            session_id=session_id,
            full=full,
        )

    # ------------------- Authoring-mode endpoints ------------------------
    # Read-side endpoints expose registry-derived metadata for the VSCode
    # extension's authoring panels. Write-side endpoints wrap on-disk
    # scaffold and schema-regeneration helpers.

    @app.get("/skills/authoring/predicates")
    def get_skill_authoring_predicates() -> Any:
        from openphysics.skills.composer.state_namespaces import (
            KNOWN_BRIEF_KEYS,
            KNOWN_STATE_KEYS,
            KNOWN_STAFFING_ATTRS,
        )
        return {
            "state": sorted(KNOWN_STATE_KEYS),
            "staffing_attributes": sorted(KNOWN_STAFFING_ATTRS),
            "brief": sorted(KNOWN_BRIEF_KEYS),
            "startup_brief_has": True,
        }

    @app.get("/skills/authoring/sections")
    def get_skill_authoring_sections() -> Any:
        from openphysics.skills.sections import get_builtin_section_registry

        registry = get_builtin_section_registry()
        return [
            {
                "id": s.id,
                "display": s.display,
                "z_order": s.z_order,
                "accepts_kinds": list(s.accepts_kinds),
                "render": s.render,
            }
            for s in registry.in_z_order()
        ]

    @app.get("/skills/authoring/render-modes")
    def get_skill_authoring_render_modes() -> Any:
        from openphysics.skills.sections import RENDER_MODES

        return list(RENDER_MODES)

    @app.get("/skills/authoring/fragments")
    def get_skill_authoring_fragments(kind: str | None = None) -> Any:
        from openphysics.skills.fragments import load_builtin_fragment_registry

        registry, _ = load_builtin_fragment_registry()
        if kind is None:
            return [{"fragment_id": fid} for fid in sorted(registry.all_ids())]
        return [
            {"fragment_id": fid}
            for fid in sorted(registry.all_ids())
            if fid.startswith(f"{kind}.")
        ]

    @app.get("/skills/authoring/roles")
    def get_skill_authoring_roles() -> Any:
        from openphysics.skills import load_builtin_source_library

        library = load_builtin_source_library()
        return [
            {
                "role_id": role.role_id,
                "display_name": role.display_name,
                "display_order": role.display_order,
                "must_be_main": role.must_be_main,
                "can_orchestrate": role.can_orchestrate,
                "reviews": role.reviews,
            }
            for role in library.list_role_metadata()
        ]

    @app.get("/skills/authoring/capabilities")
    def get_skill_authoring_capabilities() -> Any:
        from openphysics.skills import load_builtin_source_library

        library = load_builtin_source_library()
        return [
            {
                "capability_id": cap.capability_id,
                "display_name": cap.display_name,
                "render_as_separate_skill_file": cap.render_as_separate_skill_file,
                "render_when_unattached": cap.render_when_unattached,
            }
            for cap in library.list_capability_metadata()
        ]

    @app.get("/skills/authoring/status")
    def get_skill_authoring_status() -> Any:
        from openphysics.authoring_mode import (
            detect_authoring_mode,
            marker_path,
        )

        root = backend.paths.root
        return {
            "authoring_mode": detect_authoring_mode(root),
            "marker_path": str(marker_path(root)),
            "marker_exists": marker_path(root).exists(),
            "library_revision": None,
        }

    @app.post("/skills/authoring/validate")
    def post_skill_authoring_validate() -> Any:
        from openphysics.skills import (
            load_builtin_fragment_registry,
            load_builtin_source_library,
            validate_source_library,
        )
        from openphysics.skills.fragments import validate_fragments

        registry, frag_load_diagnostics = load_builtin_fragment_registry()
        library = load_builtin_source_library()
        diagnostics = list(
            validate_source_library(library, fragment_registry=registry)
        )
        diagnostics.extend(validate_fragments(registry))
        diagnostics.extend(frag_load_diagnostics)
        return {
            "diagnostics": [
                {
                    "severity": d.severity,
                    "code": d.code,
                    "message": d.message,
                    "path": d.path,
                    "block_id": d.block_id,
                    "role_id": d.role_id,
                }
                for d in diagnostics
            ],
        }

    @app.post("/skills/authoring/preview")
    def post_skill_authoring_preview(payload: dict[str, Any]) -> Any:
        from openphysics.skills import (
            compose_instruction_bundles,
            load_builtin_source_library,
        )
        from openphysics.skills.composer import ComposeState

        role = str((payload or {}).get("role") or "").strip()
        if not role:
            raise HTTPException(status_code=400, detail="`role` is required.")
        state_overrides = (payload or {}).get("state_overrides") or {}
        staff_overrides = (payload or {}).get("staff_overrides") or {}
        capabilities = (payload or {}).get("capabilities") or {}
        compose_state = ComposeState(
            state=dict(state_overrides) if isinstance(state_overrides, dict) else {},
            staffing=dict(staff_overrides) if isinstance(staff_overrides, dict) else {},
        )
        library = load_builtin_source_library()
        target_role = library.get_role_metadata(role)
        if target_role is None:
            raise HTTPException(status_code=404, detail=f"Unknown role: {role}")
        staff_entry = {
            "uid": f"preview-{role}",
            "slot": "main" if target_role.must_be_main else "subagent",
            "enabled": True,
            "roles": [role],
        }
        # Preview always exercises the requested role; for non-main roles
        # synthesize a placeholder main staff entry so composition succeeds.
        staff: list[dict[str, Any]] = []
        if target_role.must_be_main:
            staff.append(staff_entry)
        else:
            staff.append({
                "uid": "preview-main",
                "slot": "main",
                "enabled": True,
                "roles": ["orchestrator"],
            })
            staff.append(staff_entry)
        result = compose_instruction_bundles(
            library, staff, capabilities, compose_state=compose_state,
        )
        bundles = [
            {
                "bundle_id": b.bundle_id,
                "bundle_kind": b.bundle_kind,
                "role_id": b.role_id,
                "title": b.title,
                "body": b.body,
            }
            for b in result.bundles
        ]
        return {
            "ok": result.ok,
            "bundles": bundles,
            "diagnostics": [
                {
                    "severity": d.severity,
                    "code": d.code,
                    "message": d.message,
                    "path": d.path,
                    "block_id": d.block_id,
                    "role_id": d.role_id,
                }
                for d in result.diagnostics
            ],
        }

    @app.post("/skills/authoring/scaffold/role")
    def post_skill_authoring_scaffold_role(payload: dict[str, Any]) -> Any:
        from openphysics.skills.scaffolding import ScaffoldError, scaffold_role

        role_id = str((payload or {}).get("id") or "").strip()
        if not role_id:
            raise HTTPException(status_code=400, detail="`id` is required.")
        try:
            written = scaffold_role(role_id)
        except ScaffoldError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"path": str(written), "id": role_id}

    @app.post("/skills/authoring/scaffold/capability")
    def post_skill_authoring_scaffold_capability(payload: dict[str, Any]) -> Any:
        from openphysics.skills.scaffolding import ScaffoldError, scaffold_capability

        cap_id = str((payload or {}).get("id") or "").strip()
        if not cap_id:
            raise HTTPException(status_code=400, detail="`id` is required.")
        try:
            written = scaffold_capability(cap_id)
        except ScaffoldError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"path": str(written), "id": cap_id}

    @app.post("/skills/authoring/regenerate-schemas")
    def post_skill_authoring_regenerate_schemas() -> Any:
        from openphysics.skills.regenerate_schemas import (
            apply_schema_updates,
            build_schema_updates,
            _default_schemas_dir,
        )
        from openphysics.skills import load_builtin_fragment_registry, load_builtin_source_library

        registry, _ = load_builtin_fragment_registry()
        library = load_builtin_source_library()
        updates = build_schema_updates(
            fragment_registry=registry,
            library=library,
            schemas_dir=_default_schemas_dir(),
        )
        written = apply_schema_updates(updates)
        return {
            "changed_files": [str(p) for p in written],
            "total_files": len(updates),
        }

    @app.post("/admin/shutdown")
    def post_admin_shutdown() -> Any:
        """Request graceful daemon shutdown.

        Sets the uvicorn server's exit flag. At exit the daemon clears its
        authoring scratch and removes its own record.
        """
        server = getattr(app.state, "server", None)
        if server is None:
            raise HTTPException(
                status_code=503, detail="No uvicorn server reference is registered."
            )
        server.should_exit = True
        return {"ok": True}

    def _sse(event: str, payload: dict[str, Any]) -> str:
        return f"event: {event}\ndata: {json.dumps(payload, sort_keys=True)}\n\n"

    return app


def _apply_wizard_payload_to_config(
    backend: BackendService, normalized: dict[str, Any], *, already_init: bool
) -> bool:
    """Persist the wizard's normalized payload into ``config.json`` in one write.

    Mirrors ``BackendService._apply_project_fields_to_config`` so the
    headless CLI shim and the extension wizard write byte-identical
    config (headless/extension parity). ``research_question`` and ``conventions`` land at
    config-root so the Assistant role reads them off the same surface as
    the dashboard.

    An initialized research project uses the provider setter so the wizard fields join
    any staffing switch. The store moves the ``settings`` and ``staffing``
    revisions where the write changes them. Before the database exists,
    ``ProjectPaths.update_config`` writes the config file alone.
    """

    # ``assistant_orchestrator`` is a Step-1 preference that shapes the *staffing*
    # (split = two main members, joint = one merged), not a config-root field — the
    # daemon translates it into a staff rewrite applied to the config dict in place.
    # On a project that is already initialized, a choice the roster already has
    # leaves it as it stands (``roster_for_assistant_orchestrator``).
    ao_choice = normalized.get("assistant_orchestrator")
    field_patch = {k: v for k, v in normalized.items() if k != "assistant_orchestrator"}
    known: dict[str, Any] = {}
    if ao_choice is not None:
        from .skills import load_builtin_source_library

        known = {
            r.role_id: r for r in load_builtin_source_library().list_role_metadata()
        }
    must_be_main = {rid for rid, meta in known.items() if meta.must_be_main}

    def _patch(config: dict[str, Any]) -> None:
        BackendService._apply_project_fields_to_config(config, field_patch)
        if ao_choice is not None:
            roster = config.get("staff") or []
            config["staff"] = (
                roster_for_assistant_orchestrator(roster, ao_choice, known)
                if already_init
                else rewrite_main_staff(roster, ao_choice, must_be_main)
            )
        # A payload carrying Step-2 content is the CLI single-shot path: it
        # supplies up front what the two-step wizard collects on page 2, so
        # bootstrap is finished here. Without this the headless path would
        # leave `wizard_active` true and diverge from the extension path's
        # config.
        if "research_question" in normalized:
            config["wizard_active"] = False

    provider = field_patch.get("provider")
    if already_init and provider is not None and not backend.paths.authoring_mode:
        # The provider setter resolves the incoming staffing on the same roster
        # that the wizard's Assistant and Orchestrator choice produces.
        _, switching = backend._write_provider_setting(provider, update_fields=_patch)
        return switching

    previous = backend.paths.load_config().get("provider") if already_init else None
    backend.paths.update_config(_patch)
    if provider is not None:
        backend.invalidate_runtime_state("provider", "transcripts")
    return already_init and provider is not None and provider != previous


def _daemon_log_context(backend: BackendService, runtime: DaemonRuntime | None) -> dict[str, Any]:
    """The context of the daemon's lifecycle rows: its process context, the
    version it is running, the installed version where that has since become
    another, and the spawning extension's version where one was told."""
    if runtime is None:
        context: dict[str, Any] = {"project_root": str(backend.paths.root)}
    else:
        context = runtime.log_context(initialized=backend.initialized())
    running = backend_version()
    context["backend_version"] = running
    installed = installed_backend_version()
    if installed != running:
        context["installed_backend_version"] = installed
    frontend = frontend_version()
    if frontend is not None:
        context["frontend_version"] = frontend
    return context


class MigrationOutcome(enum.Enum):
    """What :func:`_migrate_persisted_schema` found and did."""

    #: There is no database file.
    NO_DATABASE = "no database"
    #: The file is there and its stamp cannot be read.
    UNREADABLE = "unreadable"
    #: The stamp is 0, or no schema version at all.
    UNSTAMPED = "unstamped"
    #: The stamp is this build's schema version.
    CURRENT = "current"
    #: The stamp is above this build's schema version.
    NEWER = "newer"
    #: The chain ran and the database is at this build's schema version.
    MIGRATED = "migrated"
    #: The chain, or what the function does around it, raised.
    FAILED = "failed"
    #: Another process held the migration lock past the wait.
    TIMED_OUT = "timed out"


#: The row's message and the line on standard error where the migration lock
#: is held by another process.
_MIGRATION_WAITING = "Waiting for another process to finish migrating the project's database."


def _write_migration_waiting_line() -> None:
    """Say on standard error what the process waits for. A write that fails
    changes nothing: the line is information, and the wait goes on."""
    try:
        sys.stderr.write(_MIGRATION_WAITING + "\n")
        sys.stderr.flush()
    except Exception:
        pass


def _stamp_outcome(
    backend: BackendService, db_path: Path, stamped: int | None, expected: int
) -> MigrationOutcome | None:
    """The outcome a stamp answers by itself, or ``None`` for a stamp below
    ``expected`` that needs the migration chain. A database at stamp zero
    takes that path only during pending first setup. A stamp that cannot
    be read logs one warning row."""
    if stamped is None:
        if db_path.exists():
            backend.logger.warning(
                "daemon",
                "schema_version_unreadable",
                "Could not read the database's schema version; no migration was run.",
                context={"path": str(db_path), "operation": "migrate"},
            )
            return MigrationOutcome.UNREADABLE
        return MigrationOutcome.NO_DATABASE
    if stamped == 0 and backend.first_initialization_phase() == "stages":
        return None
    if stamped <= 0:
        return MigrationOutcome.UNSTAMPED
    if stamped == expected:
        return MigrationOutcome.CURRENT
    if stamped > expected:
        return MigrationOutcome.NEWER
    return None


def _migration_row_context(
    db_path: Path | None, pid: int | None, stamped: int | None, expected: int
) -> dict[str, Any]:
    context: dict[str, Any] = {"operation": "migrate"}
    if db_path is not None:
        context["path"] = str(db_path)
    if pid is not None:
        context["pid"] = pid
    context["from_version"] = stamped
    context["to_version"] = expected
    return context


def _log_migration_failed(
    logger: Any,
    db_path: Path | None,
    pid: int | None,
    stamped: int | None,
    expected: int,
    exc: BaseException,
) -> None:
    # Keep the migration log's existing exception type for a contended lock.
    exception_type = TimeoutError if isinstance(exc, FileLockTimeout) else type(exc)
    logger.error(
        "daemon",
        "schema_migration_failed",
        f"graph.db migration from schema v{stamped} to v{expected} failed.",
        context={
            **_migration_row_context(db_path, pid, stamped, expected),
            "exception_type": exception_type.__name__,
            "exception": str(exc),
        },
    )


def _migrate_persisted_schema(backend: BackendService) -> MigrationOutcome:
    """Bring a database stamped by an older release up to the running schema,
    and say what was found and done.

    ``ensure_project`` owns the migration chain. An engine runs this at its
    start, before it binds; ``--migrate`` runs it in a process of its own,
    which is what the MCP server starts where no engine is running. Only a
    stamp below this build's schema version runs the chain, and only under the
    migration lock (``ProjectPaths.migration_lock_path``): the lock is tried
    without waiting, and where another process holds it the waiting row is
    logged, its sentence written on standard error once, and the lock waited
    for up to :data:`.project.MIGRATION_LOCK_WAIT_S`. Under the lock the stamp
    is read again and classified as the first read was, so a process that
    waited for another's migration finds the database current and runs
    nothing. Startup also takes the migration lock to create the schema when
    the stamp is zero and first-run setup is pending. A first submit can
    create an unstamped schema without taking that lock.

    The function lets nothing out. A wait that runs out, a chain that raises
    and anything else that raises (a lock file that cannot be opened among
    them) log ``schema_migration_failed`` and answer
    :attr:`~MigrationOutcome.TIMED_OUT` or :attr:`~MigrationOutcome.FAILED`; a
    lock that cannot be opened runs no chain. A database whose stamp cannot be
    read logs a warning row and is not migrated. A missing, current or newer
    database logs nothing and takes no lock. The same holds for an unstamped
    database outside pending first setup. The stamp is read through
    ``store.migration``'s attribute at each read, and the lock's path and the
    process id are read only for a stamp below this build's.
    """
    from . import project
    from .store import migration

    expected = migration.SCHEMA_VERSION
    db_path: Path | None = None
    pid: int | None = None
    stamped: int | None = None
    try:
        db_path = backend.paths.db_path
        stamped = migration.stamped_schema_version(db_path)
        outcome = _stamp_outcome(backend, db_path, stamped, expected)
        if outcome is not None:
            return outcome
        lock_path = backend.paths.migration_lock_path
        pid = os.getpid()
        # OS-TEST(windows): the lock is ``msvcrt.locking`` on the file's first
        # byte; that an engine starting meanwhile waits on it and then finds the
        # database current is reasoned from the code
        # (os-compat/windows-checklist.md, "MCP server's migration process").
        # OS-TEST(macos): the lock is an ``flock``; a second process waiting and
        # finding the database current is pinned on Linux only
        # (os-compat/macos-checklist.md, "MCP server's migration process").
        with ExitStack() as held:
            try:
                held.enter_context(FileLock(lock_path, timeout_seconds=0).acquire())
            except FileLockTimeout:
                wait_s = project.MIGRATION_LOCK_WAIT_S
                backend.logger.info(
                    "daemon",
                    "schema_migration_waiting",
                    _MIGRATION_WAITING,
                    context={
                        "path": str(db_path),
                        "operation": "migrate",
                        "timeout_s": wait_s,
                        "schema_version": stamped,
                        "expected_schema_version": expected,
                    },
                )
                _write_migration_waiting_line()
                try:
                    held.enter_context(
                        FileLock(lock_path, timeout_seconds=wait_s).acquire()
                    )
                except FileLockTimeout as exc:
                    _log_migration_failed(backend.logger, db_path, pid, stamped, expected, exc)
                    return MigrationOutcome.TIMED_OUT
            stamped = migration.stamped_schema_version(db_path)
            outcome = _stamp_outcome(backend, db_path, stamped, expected)
            if outcome is not None:
                return outcome
            try:
                with migration.schema_migration_lock_held(lock_path):
                    backend.store.ensure_project()
            except Exception as exc:
                _log_migration_failed(backend.logger, db_path, pid, stamped, expected, exc)
                return MigrationOutcome.FAILED
            backend.logger.info(
                "daemon",
                "schema_migrated",
                f"graph.db migrated from schema v{stamped} to v{expected}.",
                context=_migration_row_context(db_path, pid, stamped, expected),
            )
            return MigrationOutcome.MIGRATED
    except Exception as exc:
        try:
            _log_migration_failed(backend.logger, db_path, pid, stamped, expected, exc)
        except Exception:
            pass
        return MigrationOutcome.FAILED


def _seconds_label(seconds: float) -> str:
    """``300`` for 300.0, ``0.5`` for 0.5: a bound without a trailing ``.0``."""
    value = float(seconds)
    return str(int(value)) if value.is_integer() else str(value)


def run_migrate_only(project_root: str | Path) -> int:
    """``--migrate``: the start-up migration alone, in a process of its own.

    The engine's guard applies first: a folder that is not an initialized
    project, or a root in authoring mode, is left untouched. Otherwise
    :func:`_migrate_persisted_schema` runs as an engine's start runs it; what
    escapes on its way (a backend that cannot be built) is logged as
    ``schema_migration_failed``, best effort, and is a failed migration. The
    status is ``0`` exactly where a last read of the stamp finds this build's
    schema version; otherwise it is ``1`` and one line on standard error says
    why. Nothing is written on standard output, and no port is bound and no
    ``daemon.json`` written. No engine is looked for."""
    from . import project
    from .logging import ProjectLogger
    from .project import ProjectPaths
    from .store import migration

    expected = migration.SCHEMA_VERSION
    root = Path(project_root).resolve()
    paths = ProjectPaths(root)
    outcome: MigrationOutcome
    try:
        if not paths.exists() or paths.authoring_mode:
            _write_not_migrated(f"there is no initialized OpenPhysics project at {root}.")
            return 1
        outcome = _migrate_persisted_schema(BackendService(root, process="daemon"))
    except Exception as exc:
        outcome = MigrationOutcome.FAILED
        try:
            _log_migration_failed(
                ProjectLogger(paths, process="daemon"),
                paths.db_path,
                os.getpid(),
                migration.stamped_schema_version(paths.db_path),
                expected,
                exc,
            )
        except Exception:
            pass
    stamped = migration.stamped_schema_version(paths.db_path)
    if stamped == expected:
        return 0
    if outcome is MigrationOutcome.TIMED_OUT:
        reason = (
            "another process was migrating the database and had not finished "
            f"after {_seconds_label(project.MIGRATION_LOCK_WAIT_S)} s."
        )
    elif outcome is MigrationOutcome.UNREADABLE or stamped is None:
        reason = f"the database at {paths.db_path} could not be read."
    elif outcome is MigrationOutcome.UNSTAMPED:
        reason = "the database carries no schema version."
    elif outcome is MigrationOutcome.NEWER:
        reason = (
            f"the database is at schema version {stamped}, newer than this "
            f"build's ({expected})."
        )
    else:
        reason = (
            f"the migration from schema version {stamped} failed; the project "
            "log says why."
        )
    _write_not_migrated(reason)
    return 1


def _write_not_migrated(reason: str) -> None:
    try:
        sys.stderr.write(f"Not migrated: {reason}\n")
        sys.stderr.flush()
    except Exception:
        pass


def _record_version_transition(
    backend: BackendService, runtime: DaemonRuntime | None
) -> None:
    """Record and log the version pair when it has moved since the last start.

    The lineage is startup telemetry, so the write is best-effort: a store
    failure lands a warning row rather than refusing the boot.
    ``version_transition`` is a lifecycle row, so it carries the daemon's
    process context alongside the transition it reports.
    """
    context = _daemon_log_context(backend, runtime)
    try:
        transition = backend.store.record_version_transition(
            backend_version=backend_version(),
            frontend_version=frontend_version(),
        )
    except Exception as exc:
        backend.logger.warning(
            "daemon",
            "version_transition_record_failed",
            "Could not record the version transition at startup.",
            context={
                **context,
                "exception_type": type(exc).__name__,
                "exception": str(exc),
            },
        )
        return
    if transition is None:
        return
    changed = transition["changed"]
    message = (
        "First OpenPhysics version pair recorded for this project."
        if changed == "initial"
        else f"OpenPhysics version change recorded ({changed})."
    )
    backend.logger.info(
        "daemon", "version_transition", message, context={**context, **transition}
    )


async def run_daemon(
    *,
    project_root: str | Path,
    host: str = "127.0.0.1",
    port: int = 0,
    idle_timeout_seconds: float = 900.0,
    lock_check_interval_seconds: float = 2.0,
    log_level: str = "warning",
    cleanup_at_exit: bool = False,
) -> None:
    import uvicorn

    runtime = DaemonRuntime(
        project_root,
        host=host,
        port=port,
        idle_timeout_seconds=idle_timeout_seconds,
        lock_check_interval_seconds=lock_check_interval_seconds,
    )
    if cleanup_at_exit:
        # Register before backend setup. Runtime exit handlers, thread joins and
        # asyncio.run's finalizers all finish while the record is still present.
        atexit.register(runtime.cleanup_lock)
    # Authoring-mode .tmp/ recovery: any previous daemon's scratch is
    # wiped on startup (handles abnormal shutdown) and the test-fixture
    # config.json is regenerated lazily on first request.
    if runtime.paths.authoring_mode:
        from .authoring_mode import prepare_tmp, wipe_tmp, write_default_test_config

        wipe_tmp(runtime.paths.root)
        prepare_tmp(runtime.paths.root)
        write_default_test_config(runtime.paths.root)
    backend = BackendService(project_root, process="daemon")
    app = create_app(
        project_root, service=backend, runtime=runtime, auth_token=runtime.auth_token
    )
    # `timeout_graceful_shutdown` defaults to None — unbounded — and the drain
    # it bounds runs *before* `lifespan.shutdown()`, so an unbounded one holds
    # the wait for the work in flight rather than delaying it. `/events` now
    # ends on the exit flag, which is what makes the drain finish in about one
    # SSE tick; this is the backstop for any other long-lived connection, and
    # it keeps the drain plus the 120 s wait inside the extension's own
    # `ENGINE_STOP_CONFIRM_MS`.
    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level=log_level,
        lifespan="on",
        timeout_graceful_shutdown=5,
    )
    server = uvicorn.Server(config)
    app.state.server = server
    serve_task = asyncio.create_task(server.serve())
    monitor_task: asyncio.Task[None] | None = None
    try:
        while not server.started:
            if serve_task.done():
                await serve_task
                return
            await asyncio.sleep(0.05)
        runtime.set_bound_address(*bound_address_from_uvicorn_server(server, host, port))
        # A process told to stop never takes the lock. uvicorn's SIGTERM
        # handler only sets ``should_exit``; ``startup()`` does not check it, so
        # a child the extension gave up on and signalled during our lifespan
        # still reaches ``started``. Publishing here would evict the daemon the
        # user is working against — through the lock-change self-reap — moments
        # before this process shuts itself down. uvicorn skips ``main_loop``
        # when the flag is set and still runs ``shutdown()``, which runs the
        # lifespan's ``finally``, so falling through to ``serve_task`` retires
        # the loops in order rather than under ``asyncio.run``'s blanket
        # cancellation. ``cleanup_lock`` below is then a no-op: no lock was
        # written.
        if not getattr(server, "should_exit", False):
            runtime.publish_lock_if_initialized()
            if backend.initialized():
                backend.logger.info(
                    "daemon",
                    "daemon_ready",
                    "OpenPhysics daemon is bound and ready.",
                    context=_daemon_log_context(backend, runtime),
                )
            print(runtime.ready_line(initialized=runtime.paths.exists()), flush=True)
            monitor_task = asyncio.create_task(runtime.monitor_server(server))
        await serve_task
    finally:
        if monitor_task is not None:
            monitor_task.cancel()
            try:
                await monitor_task
            except asyncio.CancelledError:
                pass
        if not cleanup_at_exit:
            runtime.cleanup_lock()


def main(argv: list[str] | None = None) -> int:
    from ._daemon_arguments import module_parser

    parser = module_parser()
    args = parser.parse_args(argv)

    if args.selfcheck:
        return run_selfcheck()
    if args.authoring_check:
        return run_authoring_check()
    if args.authoring_backup:
        return run_authoring_backup(args.authoring_backup)
    if args.authoring_restore:
        return run_authoring_restore(args.authoring_restore)
    if not args.project_root:
        parser.error("--project-root is required")
    if args.migrate:
        return run_migrate_only(args.project_root)

    # Let uvicorn re-raise SIGTERM as an orderly Python exit so the final
    # record cleanup also runs when a service manager stops the process.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    try:
        asyncio.run(
            run_daemon(
                cleanup_at_exit=True,
                project_root=args.project_root,
                host=args.host,
                port=args.port,
                idle_timeout_seconds=args.idle_timeout_seconds,
                lock_check_interval_seconds=args.lock_check_interval_seconds,
                log_level=args.log_level,
            )
        )
    except SystemExit:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

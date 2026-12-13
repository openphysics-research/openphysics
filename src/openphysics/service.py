"""FastMCP server wiring for OpenPhysics tools."""

from __future__ import annotations

import asyncio
import copy
import errno
import hashlib
import inspect
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from .common import (
    INVALID_UNICODE_TEXT,
    MAIN_AUDIENCE,
    Actor,
    ReadyCheck,
    cartography_config,
    cartography_enabled,
    contains_lone_surrogate,
    effective_staff,
    effective_workflow_flag,
    read_tag_audiences,
    relative_path,
    review_is_off,
    stable_hash,
    staff_member_roles,
    utc_now,
)
from .derivation import Derivation, DerivationManager
from .errors import (
    ComposeLockTimeout,
    InstallInProgressError,
    InvalidReasonError,
    NotFoundError,
    OpenPhysicsError,
    ProjectNotInitializedError,
    REASON_MUST_BE_TEXT,
    UnresolvedRoleSetKey,
    ValidationError,
)
from .formatting.subscriptions import REPORT_ROW_BLOCKS, degrade_report_rows
from .formatting.workflow import readiness_age_clause
from .graph_hierarchy import derive_graph_hierarchy
from .workflow.review_loop import BriefWrite, Dispatch, Member, ReviewLoop, blessing
from .store import product_hash
from .store._internal import new_uid
from .store.changelog import (
    FLAG_CASCADE_OPERATIONS,
    JUDGMENT_OPERATIONS,
    flag_cascade_members,
    flag_cascade_payload,
    judgment_transaction,
)
from .store.node_deletion import deleted_dependency_label
from .store.product_judgments import TARGET_COMPLETION_REF
from .store.project_state import GRAPH_FOLD_STATE_KEY
from .logging import ProjectLogger
from .oscompat import expand_user, project_executable_path, resolve_uv
from .oscompat.apphome import containment_env
from .oscompat.arch import python_request
from .oscompat.regular_files import path_kind
from .project import ProjectPaths, find_project_root, project_fingerprint, resolve_project_root_path
from .providers import _harness_files
from .providers._attribution import CHANGE_ATTRIBUTION_WINDOW_SECONDS
# The compute calls passive provenance reads back off a transcript, which are
# also the calls whose output a held transcript session keeps.
from .providers._transcript_content import (
    WOLFRAM_EVALUATE_IDS,
    WOLFRAM_RUN_SCRIPT_IDS,
    matches_tool_ids,
)
from .providers.base import ProviderAdapter
from .version import backend_version
from .vocab import NODE_STATUS, READINESS_STATUS

if TYPE_CHECKING:
    from .oscompat import FileLock
    from .sharing.types import UnitRef
    from .skills import ComposeInputs
    from .skills.compose_coordinator import ComposeCoordinator, ComposeOutcome
    from .transcripts import TranscriptWatcher


# Seconds since the calling main thread last heard from the user before a
# serve raises ``state.stale_user_context``. One threshold, two anchors: the
# current turn's own age (churn inside one long turn) and the gap between this
# turn's start and the previous user interaction (resumption after time away).
STALE_USER_CONTEXT_SECONDS = 3 * 3600

# ``workflow.get_status`` budgets its own render. The MCP layer's generic
# reply cap is a catch-all for tools whose remedy is "narrow the query", which
# get_status has no knob for, and it fires after the serve cursor has already
# advanced; the serve stays under it by shedding whole tiers, then degrading
# report rows. This bound sits below that cap (pinned by test), so a render
# brought under it is under the cap as well. Both are held open — far above any
# serve a project produces — so the machinery is a knob, not a lever in use;
# the tests turn it down to pin the behaviour.
STATUS_RENDER_BUDGET_BYTES = 8 * 1024 * 1024
# Shed order: least load-bearing tier first. ``act_now`` is absent — the
# signals the serve exists to deliver are never the ones that go.
_RENDER_SHED_ORDER: tuple[str, ...] = ("reference", "context", "workload")
# Report-row blocks, ``subscription_id -> the key its rows sit under``. Their
# rows carry stable communication ids, so the serve can tell a row this session
# already saw from a new one. Defined beside the renderers that read those
# keys, and shared with the brief's own size guard.
_REPORT_ROW_BLOCKS = REPORT_ROW_BLOCKS
# Cursor diff bases a shed block would otherwise carry away with it: the
# revision domains come from the subscription catalog, these do not.
_DROPPED_CURSOR_BASES: dict[str, tuple[str, ...]] = {
    "settings_delta": ("settings",),
    "prenode_state": ("counters",),
    "readiness": ("readiness",),
    "readiness_summary": ("readiness",),
}


def _import_fastmcp() -> type:
    from mcp.server.fastmcp import FastMCP  # type: ignore

    return FastMCP


def _run_coro_blocking(coro: Any) -> Any:
    """Run an awaitable to completion from sync code, even when an event loop
    is already running on the current thread (as is the case when sync MCP
    handlers are invoked from inside FastMCP's async dispatch). Falls back to
    `asyncio.run` when no loop is running."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    result: dict[str, Any] = {}

    def runner() -> None:
        loop = asyncio.new_event_loop()
        try:
            result["value"] = loop.run_until_complete(coro)
        except BaseException as exc:  # propagate to caller
            result["error"] = exc
        finally:
            loop.close()

    thread = threading.Thread(target=runner, name="openphysics-async-runner", daemon=True)
    thread.start()
    thread.join()
    if "error" in result:
        raise result["error"]
    return result["value"]


def resolve_project_root(project_root: str | Path | None = None) -> Path:
    if project_root is not None:
        return resolve_project_root_path(project_root)
    if os.environ.get("OPENPHYSICS_PROJECT_ROOT"):
        return resolve_project_root_path(os.environ["OPENPHYSICS_PROJECT_ROOT"])
    return find_project_root()


def _pending_config_display(value: Any) -> Any:
    """Escape text an old settings edit could store but JSON cannot serve."""
    if isinstance(value, str):
        return value.encode("utf-8", "backslashreplace").decode("utf-8")
    if isinstance(value, Mapping):
        # Quote all keys of an affected mapping to distinguish a surrogate key
        # from a caller-authored key containing its literal escape.
        if any(contains_lone_surrogate(key) for key in value):
            return {json.dumps(key): _pending_config_display(item) for key, item in value.items()}
        return {key: _pending_config_display(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_pending_config_display(item) for item in value]
    return value


def _staged_keys_named(
    fields: Mapping[str, Any], names: Sequence[str]
) -> tuple[dict[str, str], list[str]]:
    """The staged keys ``names`` name, each with the first name given for it,
    and the names that name no staged key, each once, in the order given.

    A staged key is named by itself. Where a key of ``fields`` holds a lone
    surrogate, the edit is served with every key quoted
    (:func:`_pending_config_display`), so a key is also named by its served
    form, which is matched first.
    """
    stored = list(fields)
    served: dict[str, str] = {}
    if any(contains_lone_surrogate(key) for key in stored):
        served = dict(zip(_pending_config_display(dict(fields)), stored))
    staged = set(stored)
    named: dict[str, str] = {}
    missing: list[str] = []
    for name in names:
        key = served.get(name)
        if key is None and name in staged:
            key = name
        if key is None:
            if name not in missing:
                missing.append(name)
        elif key not in named:
            named[key] = name
    return named, missing


def _json_safe(value: Any) -> Any:
    if is_dataclass(value):
        return _json_safe(asdict(value))
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    return value


# The two main-agent roles. v0.1 staffs exactly these on the main slot: split-AO
# is one each on separate members, joint-AO is both on one member. The gating reads
# off this pair specifically (not "any >1 must_be_main role"), so a future third
# must_be_main role does not silently redefine what "joint" means.
ORCHESTRATOR_ROLE_ID = "orchestrator"
ASSISTANT_ROLE_ID = "assistant"

# Canonical main-member ordering when (re)building the main slot. The Orchestrator
# leads (display_order 1) so the merged role-set key is `orchestrator--assistant`.
_MAIN_ROLE_ORDER: tuple[str, ...] = (ORCHESTRATOR_ROLE_ID, ASSISTANT_ROLE_ID)

# The pulse reads this many rows for each entry it answers (`get_changes`).
_PULSE_ROWS_PER_ENTRY = 5

# Relevance note stored on papers the daemon auto-registers from project text.
_AUTO_REGISTERED_PAPER_RELEVANCE = "Referenced in the project research question or conventions."

# project_state key holding the running MCP server's one-shot startup handshake:
# {"started_at": <iso>, "tools": [<tool_id>, ...]}.
_MCP_HANDSHAKE_STATE_KEY = "mcp_server_handshake"

# How long a stored readiness envelope counts as fresh for the agent-facing
# surface. The extension's readiness poll is what refreshes it on a
# daemon-attached project, so the window has to outlive that poll's *observed*
# cadence, not its nominal one: the heartbeat is configured at 30 s
# (`openphysics.daemon.heartbeatIntervalMs`) but the gap between arriving polls
# measured p50 44.5 s over a 12-day log, so a 30 s window had already expired
# when the median poll arrived and that poll re-probed all ten capabilities.
# 90 s covers the measured spread of the gap. An explicit rescan is unaffected:
# `Cache-Control: no-cache` on `GET /readiness` advances the host and report
# epochs, and a stored envelope whose epoch has moved is stale at any age.
_READINESS_CACHE_TTL_SECONDS = 90.0

# The git-identity block on `capabilities_report`. Short, because it exists only
# to absorb bursts: `GET /capabilities` is uncached and the Settings panel
# refetches it on `settings_changed`, which fires on *every* config write
# anywhere in the app — so editing an unrelated knob with the panel open costs
# five git subprocesses. The identity itself changes rarely, and our own
# write-through invalidates the cache precisely, so staleness is bounded by an
# out-of-band `git config` the user ran themselves.
_GIT_IDENTITY_CACHE_TTL_SECONDS = 5.0

# How long the readiness compose's memoized signals stand before they are
# recomputed regardless of the input digest. Capability `provides_substitutions`
# callables render environment values into the bundles. The Wolfram kernel's
# version is a digest input (`held_kernel_version`); Maple's version and an
# installed library list are not, so a Maple upgrade moves the composed bundles
# while the digest sits still. The bound keeps that blindness to one window
# instead of lasting until some other input happens to move, without
# re-probing the environment on every poll.
_COMPOSE_SIGNALS_MAX_AGE_SECONDS = 15 * 60.0

# Ceiling on either half of the compose mutex. A compose takes seconds and an
# upgrade's host probes up to about a minute, so this is patience for the work
# in front of it — not the onboarding lock's willingness to wait out a large
# copy. Expiring is the recovery: a wedged holder surfaces as a typed error
# instead of hanging the daemon until it is restarted.
_COMPOSE_LOCK_TIMEOUT_SECONDS = 120.0


#: The codes of the conditions of a target's completion
#: (:meth:`BackendService._completion_conditions`), in the order the verdict
#: reads them.
NO_CLOSING_REPORT = "no_closing_report"
BRIEF_OPEN = "brief_open"
RESUME_ANSWERED = "resume_answered"
REPORT_BLOCKED = "report_blocked"
REPORT_INCOMPLETE = "report_incomplete"
ROLE_SET_UNRESOLVED = "role_set_unresolved"
AUTHOR_CLOSING = "author_closing"
UNAPPROVED_PRODUCTS = "unapproved_products"


@dataclass(frozen=True, slots=True)
class UnmetCondition:
    """One unmet condition of a target's completion: its code and its clause."""

    code: str
    clause: str


@dataclass(frozen=True, slots=True)
class CompletionConditions:
    """What :meth:`BackendService._completion_conditions` finds of a target.

    ``unmet`` lists every unmet condition in the verdict's order; ``has_critic``
    is whether the loop is held to a Critic's review: false while Critic review
    is off, whoever closed it, and true where the closing report's role set does
    not resolve; ``closed_by_critic`` whether the closing report is a Critic's;
    ``closing`` the closing report, or ``None``.
    """

    unmet: tuple[UnmetCondition, ...]
    has_critic: bool
    closed_by_critic: bool
    closing: dict[str, Any] | None

    @property
    def codes(self) -> frozenset[str]:
        return frozenset(condition.code for condition in self.unmet)


@dataclass
class _RevisionDispatch:
    loop: ReviewLoop
    ordinary: Dispatch
    action: Dispatch
    stale: set[str]
    requests: dict
    changed_allowances: set[str]
    conditions: CompletionConditions
    unapproved: list[str] | None


@dataclass(slots=True)
class _RoleSetReadings:
    """What is read of the role sets for one keying spine and one role library.

    ``spine`` and ``library`` are the objects the readings were taken from, held
    so that a new composition epoch (a new spine) or a reloaded skill source (a
    new library) is a different object and starts the readings afresh.
    ``members`` holds the role classification for each key;
    ``analyst_keys`` is filled on first use.
    """

    spine: Mapping[str, Any]
    library: Any
    analyst_keys: frozenset[str] | None = None
    members: dict[str, Member | None] = field(default_factory=dict)

    def is_analyst(self, key: str) -> bool:
        member = self.member(key)
        return bool(member and member.analyst)

    def has_review_floor(self, key: str, judged: bool) -> bool:
        member = self.member(key)
        if member is not None:
            return member.reviewed
        return judged or any(
            part.reviewed for role in key.split("--") if (part := self.member(role))
        )

    def member(self, key: str) -> Member | None:
        if key not in self.members:
            entry = self.spine.get(key)
            roles = frozenset(staff_member_roles(entry) if entry else key.split("--"))
            metadata = [self.library.get_role_metadata(role) for role in roles]
            member = None
            if roles and all(metadata):
                induced = frozenset(m.role_id for m in self.library.list_role_metadata()
                                    if m.reviews in roles)
                critic = any(m.reviews for m in metadata)
                member = Member(roles, induced, critic, "analyst" in roles and not
                                (critic or induced), any(m.must_be_main for m in metadata))
            self.members[key] = member
        return self.members[key]


@dataclass(frozen=True, slots=True)
class _CompletedHostReport:
    """One successfully completed, copy-isolated report-cache entry."""

    epoch: int
    completed_at: float
    value: Any
    host_epoch: int | None = None


@dataclass(slots=True)
class _HostReportFlight:
    """Completion primitive shared by an owner and all same-epoch waiters."""

    epoch: int
    done: threading.Event
    value: Any = None
    error: BaseException | None = None
    host_epoch: int | None = None


@dataclass(slots=True)
class _HostReportCache:
    """Short-lock bookkeeping for one host/report work kind."""

    epoch: int = 0
    completed: _CompletedHostReport | None = None
    flight: _HostReportFlight | None = None

# The store-side inputs of a transcript sync, named by the revision counter each
# one's writers bump. `changes` is the attribution queue (`change_log`);
# `sessions` and `liveness` together cover every external write to
# `agent_sessions` / `turns` / `delegation_events`, which the role- and
# kind-backfills walk; `briefs` covers the
# `report` rows the attribution-assumption watcher checks. Read alongside the
# transcript-source stat fingerprint, an unchanged tuple means no input of the
# pipeline has moved since the last completed sync.
#: How far the young window reaches past the attribution window itself, to
#: absorb clock skew between the machine that wrote a transcript's timestamps
#: and the one reading them.
_ATTRIBUTION_CLOCK_SLACK_SECONDS = 120

#: Sentinel bounds for a window with no limit on one side. ``created_at`` is
#: written by ``utc_now()``, so both sort correctly against every real value.
_ATTRIBUTION_TIME_MIN = "0000-01-01T00:00:00Z"
_ATTRIBUTION_TIME_MAX = "9999-12-31T23:59:59Z"


def _attribution_bound(moment: datetime) -> str:
    """A window bound in ``created_at``'s own text format (``utc_now``)."""
    return (
        moment.astimezone(UTC)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


_TRANSCRIPT_SYNC_REVISION_KEYS: tuple[str, ...] = (
    "changes",
    "sessions",
    "liveness",
    "briefs",
)

#: The turn readers' answer while ``integration.transcript_reading`` is off.
_TRANSCRIPT_READING_OFF_MESSAGE = (
    "Transcript reading is switched off for this project (\"Read provider "
    "transcripts\" in Settings), so there are no turns to show."
)


@dataclass(frozen=True, slots=True)
class _AttributionDriftBatch:
    reports: list[dict[str, Any]]
    stored_watermark: Any
    stored_retries: Any
    through: int | None
    attempts: dict[str, int]
    capped: bool


# Per-command timeout for the Install worker's subprocesses. Generous:
# `Pkg.add` on a large SciML package precompiles its whole dependency tree, which
# routinely runs many minutes on modest hardware — a "successful install killed by
# the clock" must be rare.
INSTALL_COMMAND_TIMEOUT_S = 1800.0

# A requirement line's package name ends at the first specifier/extras/marker
# character; PEP-503 name comparison folds runs of `-_.` and case.
_REQUIREMENT_NAME_SPLIT = re.compile(r"[=<>!~\[; ]")


def _normalize_requirement_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def merge_requirement_line(existing_text: str, pin: str) -> str:
    """Merge one pinned requirement into ``requirements.txt`` content.

    A line for the same package (any specifier, PEP-503 name folding) is replaced
    with ``pin``; comments and unrelated lines are preserved verbatim; a package
    with no existing line is appended. The result always ends with one newline.
    """
    name = _normalize_requirement_name(_REQUIREMENT_NAME_SPLIT.split(pin, 1)[0])
    lines = existing_text.splitlines()
    out: list[str] = []
    replaced = False
    for line in lines:
        stripped = line.strip()
        lead = _REQUIREMENT_NAME_SPLIT.split(stripped, 1)[0]
        if (
            stripped
            and not stripped.startswith("#")
            and _normalize_requirement_name(lead) == name
        ):
            out.append(pin)
            replaced = True
        else:
            out.append(line)
    if not replaced:
        out.append(pin)
    return "\n".join(out).rstrip("\n") + "\n"


def rewrite_main_staff(
    staff: list[Any], value: str, must_be_main_roles: set[str]
) -> list[dict[str, Any]]:
    """Return ``staff`` with the main slot rebuilt as split-AO or joint-AO.

    ``value`` is ``"split"`` (the Assistant and Orchestrator as two separate main
    members) or ``"joint"`` (both roles on one member). Subagent members are
    preserved verbatim; the main slot is rebuilt from the ``must_be_main`` roles
    present across the existing main members (canonical order). Per the merge/split
    decision, model/effort on the rebuilt main members are cleared — a merge cannot
    pick between two members' values, and a split has none to inherit.

    A *non*-``must_be_main`` role staffed on a main member (a "custom" main — e.g.
    ``[orchestrator, calculator]``) is not destroyed: it is **demoted to its own
    subagent** so flipping the threading model never silently unstaffs a role. A
    demoted role that is already staffed as a subagent is left as-is (no duplicate).
    """
    if value not in {"split", "joint"}:
        raise ValueError(f"assistant_orchestrator must be 'split' or 'joint', got {value!r}")
    subagents: list[dict[str, Any]] = []
    existing_subagent_roles: set[str] = set()
    demoted_roles: list[str] = []
    for entry in staff:
        if not isinstance(entry, Mapping):
            continue
        if entry.get("slot") == "main":
            for role in staff_member_roles(entry):
                if role not in must_be_main_roles and role not in demoted_roles:
                    demoted_roles.append(role)
        else:
            subagents.append(dict(entry))
            for role in staff_member_roles(entry):
                existing_subagent_roles.add(role)
    # A canonical shape staffs the FULL set of must_be_main roles (that is what
    # split/joint mean), regardless of which were present before. Canonical order
    # first, then any other must_be_main role deterministically.
    ordered = [r for r in _MAIN_ROLE_ORDER if r in must_be_main_roles]
    ordered += [r for r in sorted(must_be_main_roles) if r not in _MAIN_ROLE_ORDER]
    if value == "joint":
        main_members = [
            {"uid": "main", "slot": "main", "enabled": True, "roles": ordered,
             "model": None, "effort": None}
        ]
    else:
        main_members = [
            {"uid": f"main-{role}", "slot": "main", "enabled": True,
             "roles": [role], "model": None, "effort": None}
            for role in ordered
        ]
    # Demote any non-main role that was riding a main member into its own subagent
    # (skip if it is already staffed as a subagent — no duplicate role set).
    demoted_members = [
        {"uid": f"sub-{role}", "slot": "subagent", "enabled": True,
         "roles": [role], "model": None, "effort": None}
        for role in demoted_roles
        if role not in existing_subagent_roles
    ]
    return main_members + subagents + demoted_members


def _staff_uid(member: Mapping[str, Any]) -> str | None:
    """A roster member's ``uid`` as the composer reads it, stripped; ``None``
    for a member that has none."""
    return str(member.get("uid") or "").strip() or None


def _name_unnamed_staff_members(roster: Sequence[Any]) -> list[Any]:
    """``roster`` with a ``uid`` given to each member that has none.

    The name is made from the member's place, ``member-<index>``, or the first
    of ``member-<index>-2``, ``member-<index>-3``, … that no member carries, so
    the same roster names the same member alike at every attempt.
    """
    carried = {
        uid
        for member in roster
        if isinstance(member, Mapping) and (uid := _staff_uid(member)) is not None
    }
    named: list[Any] = []
    for index, member in enumerate(roster):
        if not isinstance(member, Mapping) or _staff_uid(member) is not None:
            named.append(member)
            continue
        uid = f"member-{index}"
        suffix = 2
        while uid in carried:
            uid = f"member-{index}-{suffix}"
            suffix += 1
        carried.add(uid)
        named.append({**member, "uid": uid})
    return named


def assistant_orchestrator_shape(
    staff: list[Any], must_be_main_roles: set[str]
) -> str:
    """Classify the current main staffing as ``"split"``, ``"joint"``, or ``"custom"``.

    - ``"split"``: the ``must_be_main`` roles are staffed as one single-role main
      member each, with no other roles on any main member.
    - ``"joint"``: a single main member carries exactly the ``must_be_main`` roles
      and nothing else.
    - ``"custom"``: anything else — an extra (non-``must_be_main``) role on a main,
      only some of the AO roles staffed, or an unusual distribution. The dashboard
      surfaces an override warning before applying a canonical shape over a custom
      one (the override demotes the extra roles to subagents — see
      :func:`rewrite_main_staff`).

    Mirrored client-side from ``settings.staff``; keep the two rules in lockstep.
    """
    main_members = [
        entry
        for entry in staff
        if isinstance(entry, Mapping) and entry.get("slot") == "main"
    ]
    main_role_lists = [staff_member_roles(entry) for entry in main_members]
    flat = [role for roles in main_role_lists for role in roles]
    # Any non-AO role on a main, or a duplicated AO role, is custom.
    if any(role not in must_be_main_roles for role in flat):
        return "custom"
    if sorted(flat) != sorted(must_be_main_roles):
        return "custom"
    if len(main_members) == 1:
        return "joint"
    if all(len(roles) == 1 for roles in main_role_lists):
        return "split"
    return "custom"


def roster_for_assistant_orchestrator(
    staff: list[Any], value: str, known_roles: Mapping[str, Any]
) -> list[Any]:
    """The roster for the Assistant and Orchestrator choice ``value``.

    ``staff`` as it stands where it already has that shape
    (:func:`assistant_orchestrator_shape`) and its main members can be composed
    as they stand: each is enabled as the composer reads it, the composer's
    staff plan of the main members and of every entry that is no member has no
    error, and no other member carries a main member's ``uid``. Otherwise the
    main members are rebuilt as :func:`rewrite_main_staff` builds them, which
    is also what a ``custom`` roster gets, since no choice names its shape.

    ``known_roles`` is the role catalogue by role id, as the composer reads it.
    """
    from .skills import build_staff_plan

    must_be_main = {rid for rid, meta in known_roles.items() if meta.must_be_main}
    if assistant_orchestrator_shape(staff, must_be_main) == value:
        mains = [
            entry for entry in staff
            if isinstance(entry, Mapping) and entry.get("slot") == "main"
        ]
        viewed = [
            entry for entry in staff
            if not isinstance(entry, Mapping) or entry.get("slot") == "main"
        ]
        main_uids = {_staff_uid(entry) for entry in mains}
        others = {
            _staff_uid(entry)
            for entry in staff
            if isinstance(entry, Mapping) and entry.get("slot") != "main"
        }
        _plan, diagnostics = build_staff_plan(viewed, dict(known_roles))
        if (
            all(bool(entry.get("enabled", True)) for entry in mains)
            and not any(d.severity == "error" for d in diagnostics)
            and not (main_uids & others)
        ):
            return list(staff)
    return rewrite_main_staff(staff, value, must_be_main)


_READINESS_STATUS_RANK = {
    member: READINESS_STATUS.rank(member) for member in READINESS_STATUS.members
}

# Active window for the behavioral hook-firing signal (Codex pre_call attribution).
# Subagent briefs over this window are split id-ful vs. id-less; a registered hook
# that produced only id-less bindings here is registered-but-not-firing (silently
# skipped because unapproved or untrusted). Long enough to span a
# working session, short enough that a long-stale id-ful binding cannot mask a
# freshly-revoked trust.
_HOOK_FIRING_WINDOW_SECONDS = 6 * 3600


# Wizard/CLI flat field name -> its dotted config path. The workflow knobs nest
# under `workflow.`; the project-content fields and `provider` sit at config root.
# `capabilities` is expanded per capability id so each knob lands as its own leaf
# write.
_WORKFLOW_FIELD_NAMES = frozenset(
    {
        "make_plan_if_none_present",
        "knowledge_source_strictness",
        "max_rounds",
        "verdict_threshold",
        "review_threshold",
    }
)


def _project_fields_to_config_paths(fields: Mapping[str, Any]) -> dict[str, Any]:
    """Flatten a wizard/CLI field payload into ``{dotted_path: value}``."""
    out: dict[str, Any] = {}
    for name, value in fields.items():
        if name in _WORKFLOW_FIELD_NAMES:
            out[f"workflow.{name}"] = value
        elif name == "capabilities" and isinstance(value, Mapping):
            for cap_id, payload in value.items():
                if isinstance(payload, Mapping):
                    for knob, knob_value in payload.items():
                        out[f"capabilities.{cap_id}.{knob}"] = knob_value
                else:
                    out[f"capabilities.{cap_id}.enabled"] = bool(payload)
        else:
            out[name] = value
    return out


def _overall_readiness_status(checks: list[dict[str, Any]]) -> str:
    """Worst status across `checks` (`ready`/`warning`/`blocking`/`unknown`)."""
    worst = "ready"
    worst_rank = _READINESS_STATUS_RANK[worst]
    for check in checks:
        status = str(check.get("status") or "unknown")
        if status not in _READINESS_STATUS_RANK:
            status = "unknown"
        rank = _READINESS_STATUS_RANK[status]
        if rank > worst_rank:
            worst = status
            worst_rank = rank
    return worst


def _capability_probe_error_check(
    capability_id: str, label: str, error: Mapping[str, Any]
) -> ReadyCheck:
    """The row standing in for a capability whose host probe raised.

    A crashed probe reports nothing about the machine, which is a gap in what
    this one capability knows — not a verdict on the capabilities beside it, and
    not evidence the software is absent. It degrades to a warning on its own
    row, matching the availability screen, which fails open for the same reason.
    """
    exception = str(error.get("exception") or "").strip()
    exception_type = str(error.get("exception_type") or "Exception")
    detail = f"{exception_type}: {exception}" if exception else exception_type
    return ReadyCheck(
        id=f"capability_{capability_id}_probe_error",
        label=f"{label} check",
        status="warning",
        message=(
            f"Checking {label} raised {detail}; its status is unknown until the "
            "next check."
        ),
    )


def _schema_shape_gaps(conn: "sqlite3.Connection", schema_sql: str) -> list[str]:
    """Tables/columns `schema_sql` defines that `conn` lacks.

    Applies `schema_sql` to a throwaway in-memory connection and diffs its
    table list and per-table `PRAGMA table_info` against `conn` — schema
    introspection only, no row data touched, so the pass is cheap regardless
    of how much the project database holds. A gap reads as ``table`` (table
    missing entirely) or ``table.column`` (table present, column missing).
    Extra tables/columns `conn` carries that `schema_sql` doesn't are not
    gaps — this only reports code-required shape that isn't there.
    """
    import sqlite3

    def _tables(c: "sqlite3.Connection") -> set[str]:
        return {
            row[0]
            for row in c.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }

    def _columns(c: "sqlite3.Connection", table: str) -> set[str]:
        return {row[1] for row in c.execute(f"PRAGMA table_info({table})").fetchall()}

    reference = sqlite3.connect(":memory:")
    try:
        reference.executescript(schema_sql)
        reference_tables = _tables(reference)
        actual_tables = _tables(conn)
        gaps = list(reference_tables - actual_tables)
        for table in reference_tables & actual_tables:
            gaps.extend(
                f"{table}.{column}"
                for column in _columns(reference, table) - _columns(conn, table)
            )
    finally:
        reference.close()
    return sorted(gaps)


_REGISTRY_REVISION: int = 0
_LAST_SEEN_SKILL_SIGNATURE: tuple[int, float] | None = None
_SCOPED_BACKENDS: dict[Path, "BackendService"] = {}
_SCOPED_BACKENDS_LOCK = threading.Lock()


def targets_revision(backend: "BackendService") -> int:
    """Persisted revision driving the ``targets_changed`` SSE event.

    Stored in ``project_state_revisions.targets`` and bumped in the same
    SQL transaction as every ``target_create``/``propose``/``update``
    write. Reading from SQLite is the cross-process boundary: MCP-server
    writes in a separate process bump the same row the daemon polls
    (MCP server independence).
    """
    if not backend.initialized():
        return 0
    return int(backend.store.get_revision("targets"))


def guidance_revision(backend: "BackendService") -> int:
    """Persisted revision driving the ``guidance_changed`` SSE event.

    Stored in ``project_state_revisions.guidance`` and bumped in the same SQL
    transaction as every project-guidance write that adds, changes, moves or
    removes an entry — owner edits via ``update_project_guidance`` (add / edit /
    enable / disable / reorder / delete) and agent proposals via
    ``propose_guidance_entries``. Same cross-process rationale as
    :func:`targets_revision`.
    """
    if not backend.initialized():
        return 0
    return int(backend.store.get_revision("guidance"))



def nodes_revision(backend: "BackendService") -> int:
    """Persisted revision driving the ``nodes_changed`` SSE event.

    Bumped in the same SQL transaction as every store write that
    mutates the ``nodes`` / ``node_*`` aggregate (prenode + node
    creation, promotion, lifecycle, deletion, layout, annotations).
    Cross-process semantics match :func:`targets_revision`.
    """
    if not backend.initialized():
        return 0
    return int(backend.store.get_revision("graph"))


def briefs_revision(backend: "BackendService") -> int:
    """Persisted revision driving the ``briefs_changed`` SSE event.

    Bumped on every ``communications`` write (brief or report kind) and
    every ``product_judgments`` write, so subscribers refetch when a
    brief, report, or critic judgment lands.
    """
    if not backend.initialized():
        return 0
    return int(backend.store.get_revision("briefs"))


def liveness_revision(backend: "BackendService") -> int:
    """Persisted revision driving the ``liveness_changed`` SSE event (band 3).

    Bumped on every main-thread turn-start / turn-end / same-role main-bind
    supersede, so the dashboard's agent-presence indicator refetches when a main
    thread enters or leaves a turn.
    """
    if not backend.initialized():
        return 0
    return int(backend.store.get_revision("liveness"))


def cluster_graph_revision(backend: "BackendService") -> int:
    """Persisted revision driving the ``cluster_graph_changed`` SSE event.

    The cluster-graph panel subscribes to invalidations on this channel;
    the cartography pipeline owns the bumps from real cluster recomputes. As a lazy-on-read
    invalidation backstop, every base-DAG mutation also bumps this
    revision in the same transaction.
    """
    if not backend.initialized():
        return 0
    return int(backend.store.get_revision("cluster_graph"))


def settings_revision(backend: "BackendService") -> int:
    """Persisted revision driving the ``settings_changed`` SSE event.

    Moved by every settings write that changes what it stored — provider,
    staffing, capabilities, flag-repair-mode, agent-flag-clearing,
    labels-locked, the workflow / workflow-feature surfaces, a patch or a
    reset at either scope — by a staged edit's staging and resolution, and
    by a sharing install's settings and a package Install's or an
    environment rebuild's completion; a write
    that saves a setting again at its value moves nothing. Mirrors
    :func:`targets_revision` for cross-process visibility.
    """
    if not backend.initialized():
        return 0
    return int(backend.store.get_revision("settings"))


def changes_revision(backend: "BackendService") -> int:
    """Return the persisted revision driving the ``changes_changed`` SSE event.

    The single change-log channel the activity pulse subscribes to: bumped once
    per ``change_log`` row write *and* once per attribution-pass refinement
    (``apply_change_attributions``). The pulse refetches the filtered window and
    patches rows in place keyed by ``change_id`` — a new event slides in, a
    post-hoc attribution sharpens its row, neither re-flashes. Cross-process
    semantics match :func:`targets_revision`.
    """
    if not backend.initialized():
        return 0
    return int(backend.store.get_revision("changes"))


def sharing_origins_revision(backend: "BackendService") -> int:
    """Persisted revision driving the ``sharing_origins_changed`` SSE event.

    Bumped by every origin attach, detach and folder binding in the sharing
    table owner, and by the discovery watcher when an origin's bound folder
    starts or stops holding it.
    """
    if not backend.initialized():
        return 0
    return int(backend.store.get_revision("sharing_origins"))


def sharing_checkpoints_revision(backend: "BackendService") -> int:
    """Persisted revision driving the ``sharing_checkpoints_changed`` SSE event.

    Bumped by the discovery watcher, once per attached origin whose pass
    classified its checkpoints differently from the previous one or found a
    checkpoint's note file changed since it.
    """
    if not backend.initialized():
        return 0
    return int(backend.store.get_revision("sharing_checkpoints"))


def sharing_draft_revision(backend: "BackendService") -> int:
    """Persisted revision driving the ``sharing_draft_changed`` SSE event.

    Bumped in the transaction of every write to an origin's draft, its pending
    sources, their boundary rows or their identity events, whichever operation
    made it.
    """
    if not backend.initialized():
        return 0
    return int(backend.store.get_revision("sharing_draft"))


# SSE channel name → `project_state_revisions.revision_key` for every
# row-backed channel signature. `attention` is a derived content signature
# (not a stored row) and stays outside; `state`/`skills` are fs-stat
# signatures. Keys mirror the per-channel helpers above — the drift test
# (`tests/unit/service/test_sse_revision_snapshot.py`) holds the snapshot and
# the helpers equal.
_SSE_REVISION_CHANNELS: dict[str, str] = {
    "targets": "targets",
    "guidance": "guidance",
    "nodes": "graph",
    "briefs": "briefs",
    "cluster_graph": "cluster_graph",
    "settings": "settings",
    "changes": "changes",
    "liveness": "liveness",
    "sharing_origins": "sharing_origins",
    "sharing_checkpoints": "sharing_checkpoints",
    "sharing_draft": "sharing_draft",
}


def sse_revision_snapshot(backend: "BackendService") -> dict[str, int]:
    """The row-backed SSE channel signatures in one SQLite read.

    Batched equivalent of calling each per-channel helper
    (:func:`targets_revision` … :func:`liveness_revision`) on the same tick:
    one connection for all `project_state_revisions` rows instead of one per
    key, so the SSE poll's per-tick DB cost stays flat as channels accrete
    The per-channel helpers remain the canonical
    single-channel read and document each channel's bump semantics.
    """
    if not backend.initialized():
        return {channel: 0 for channel in _SSE_REVISION_CHANNELS}
    stored = backend.store.get_revision_snapshot()
    return {
        channel: int(stored.get(key, 0))
        for channel, key in _SSE_REVISION_CHANNELS.items()
    }


def attention_revision(backend: "BackendService") -> int:
    """Return the signature driving the ``attention_changed`` SSE event.

    Unlike the other channels this is a *content* signature, not a raw counter.
    The attention RAM cache invalidates whenever a contributing channel (graph /
    targets / guidance / ack-set) bumps, but this signature changes — and the SSE
    fires — only when the derived item list actually changes. So a productive
    session minting unflagged nodes (which bumps ``graph``) never churns the inbox
    with empty refetches.

    Guarded on the research ``graph.db`` (not ``initialized()``, which is
    marker-True in authoring mode): the derivation reads targets/guidance/graph
    directly, so with no DB there are no attention items and the signature is 0.
    """
    if not backend.paths.db_path.exists():
        return 0
    return int(backend._attention_state()["signature"])

# Methods that read only built-in skill source (loaded from package
# resources) and don't need project state, plus the lifecycle methods
# (health, initialize_project) needed before any project exists. These
# are reachable on an uninitialized BackendService so authoring-mode
# language features (completion / hover / definition / diagnostics)
# work on a fresh OpenPhysics-repo clone before the user has run
# initialize_project.
_METHODS_WITHOUT_PROJECT: frozenset[str] = frozenset({
    "health",
    "initialize_project",
    # Pure cascade read (install-default -> user-global -> project), no DB. The
    # wizard's page-1 consent zone reads it BEFORE init to prefill the user-global
    # integration toggles and honor a prior "don't ask again".
    "get_settings_resolved",
    # Host-screened capability catalog (enabled from the config cascade's
    # DEFAULT_CONFIG base + a host probe), no DB. The wizard's page-1 capability
    # section reads it BEFORE init to render the checkboxes with live grey-out.
    "capabilities_report",
    "get_skill_authoring_catalog",
    "list_skill_source_blocks",
    "get_skill_source_block",
    "list_skill_state_subscriptions",
    "list_skill_block_references",
    "list_skill_substitutions",
})


def _card_ref(ref: str) -> str:
    """A product ref as a human reads it on the attention card."""
    if ref == TARGET_COMPLETION_REF:
        return "the target as a whole, against its deliverables"
    return ref


#: The sentence ahead of the paths an upgrade's restore could not put back.
_NOT_PUT_BACK_LEAD = "The upgrade could not put these files back as they were:"
#: A recorded link the regeneration removed: the restore makes no link.
_LINK_REMOVED_REASON = "a link to {target}, which the upgrade removed; OpenPhysics makes no links"
_LINK_MISSING_REASON = "the link to {target} disappeared during the upgrade"
#: A path that is not what the snapshot recorded, which the restore leaves.
_CHANGED_DURING_UPGRADE_REASON = "changed during the upgrade, so it was left"
#: Where a backup was staged and kept, after the paths.
_BACKUP_KEPT = "The copy made before the upgrade is in {backup_dir}."
_BACKUP_DISCARD_FAILED = "The upgrade could not discard the copy at {backup_dir}."
_BACKUP_PRUNE_STOPPED = "The upgrade could not finish pruning the copy at {backup_dir}."
_CODEX_CONFIG_KEPT = "The upgrade changed the shared Codex configuration at {path}. Those changes remain."
#: Where the earlier bytes of the files the restore could not put back were
#: saved, after the paths, where no --backup copy holds them.
_NOT_PUT_BACK_COPIED = "A copy of these files as they were before the upgrade is in {backup_dir}."
#: After the paths, where no --backup copy holds them and their earlier bytes
#: could not be copied.
_NOT_PUT_BACK_NOT_COPIED = "No copy of these files as they were before the upgrade could be written."
#: What the answer a restore's error replaces would have said, ahead of it.
_RESTORED_AFTER_DRIFT = (
    "The upgrade was blocked: the regeneration would overwrite {count} file(s) that "
    "differ from the current backend (v{version}):"
)
_RESTORED_AFTER_COMPOSITION = "The composition failed:"
_RESTORED_AFTER_RENDER = "A harness failed to render:"
#: Why the restore ran where the regeneration ended in an exception, ahead of
#: one line naming the exception.
_RESTORED_AFTER_ERROR = "The regeneration ended in an error:"
#: After the exception's line, where the restore put everything back.
_PUT_BACK_AFTER_ERROR = "The files it had written or removed were put back as they were."
_PROJECT_FILES_PUT_BACK = "The project files were put back as they were."
#: A --backup copy that could not be written; the upgrade changed nothing.
_BACKUP_NOT_WRITTEN = (
    "The copy for --backup could not be written at {path}: {reason}. Nothing was changed."
)


def _signature(info: os.stat_result) -> tuple[int, ...]:
    """What tells a path that changed from one that did not: its kind, its
    identity, its size and its modification and change times."""
    return (
        info.st_mode & 0o170000,
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _stat_signature(path: Path, *, follow: bool) -> tuple[int, ...] | None:
    try:
        return _signature(os.stat(path) if follow else os.lstat(path))
    except (OSError, ValueError):
        return None


def _seen(path: Path, *, follow: bool) -> tuple[Any, ...]:
    """What can be read of ``path``: its :func:`_signature`, or, where it
    cannot be stat-ed, the ``errno`` that kept it, so that a path compared
    with what was seen of it earlier changed where either did."""
    try:
        return _signature(os.stat(path) if follow else os.lstat(path))
    except OSError as exc:
        return ("error", exc.errno)
    except ValueError:
        return ("error", None)


def _link_text(path: Path) -> str | None:
    """What the link at ``path`` holds; ``None`` where ``path`` is no link or
    cannot be read as one."""
    if not _harness_files.is_link(path):
        return None
    try:
        return os.readlink(path)
    except (OSError, ValueError):
        return None


def _lstat_or_none(path: Path) -> os.stat_result | None | OSError:
    """``path``'s own stat; ``None`` where nothing is there, and the error
    where it cannot be inspected."""
    try:
        return os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        return exc
    except ValueError as exc:
        return OSError(22, str(exc))


def _realpath(path: Path) -> str:
    """Where ``path`` resolves, following every link on the way."""
    # OS-TEST(windows): a junction on the way is followed as a link is
    # (windows-checklist.md, "A link at a harness location").
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return os.fspath(path)


def _reason(error: BaseException) -> str:
    if isinstance(error, OSError):
        return error.strerror or str(error)
    return str(error)


def _upgrade_backup_root(paths: "ProjectPaths") -> Path:
    """A directory under ``.openphysics/upgrade-backup/`` named for the time,
    which nothing holds yet."""
    base = Path(paths.openphysics_dir) / "upgrade-backup"
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    candidate, count = base / stamp, 1
    while os.path.lexists(candidate):
        candidate, count = base / f"{stamp}-{count}", count + 1
    return candidate


def _shown(root: Path, path: Path) -> str:
    """``path`` as the upgrade's sentences name it: from the project root."""
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


class _AdapterSnapshot(dict[Path, bytes]):
    """The upgrade's snapshot of the paths a regeneration of ``harnesses``
    can write or remove
    (:func:`.providers._regeneration_surface.regeneration_surface`): a mapping
    from the path of each regular file, under every name it was found by, to
    its bytes, and what every other path of the surface was.

    ``links`` maps each path that was a link to what it held; a link that led
    to a regular file is also in the mapping with that file's bytes, unless
    the regeneration only ever removes it, and one that led nowhere is in
    ``dangling``. ``modes`` holds the mode of each file in the mapping.
    ``others`` holds the paths that were neither a regular file nor a link.
    ``left_out`` maps each path that could not be read or stat-ed, and
    ``unlisted`` each directory of the surface that could not be listed, to
    the reason and to what could be seen of it (:func:`_seen`).
    ``resolved`` maps each directory the surface looked into, the parent of
    each path and their ancestors up to the project root to where it
    resolved, and ``directories`` holds those that were directories;
    ``directory_modes`` maps where each of those resolved to its mode.
    ``resolved_files`` holds the resolved place of each file whose bytes were
    captured. ``removed_only`` records links the regeneration can sweep.
    """

    def __init__(self, harnesses: Sequence[str]) -> None:
        super().__init__()
        self.harnesses: tuple[str, ...] = tuple(harnesses)
        self.links: dict[Path, str] = {}
        self.dangling: set[Path] = set()
        self.modes: dict[Path, int] = {}
        self.others: dict[Path, tuple[int, ...]] = {}
        self.left_out: dict[Path, tuple[str, tuple[Any, ...]]] = {}
        self.unlisted: dict[Path, tuple[str, tuple[Any, ...]]] = {}
        self.resolved: dict[Path, str] = {}
        self.resolved_files: dict[Path, str] = {}
        self.directories: set[Path] = set()
        self.directory_modes: dict[str, int] = {}
        self.removed_only: set[Path] = set()

    def recorded(self, path: Path) -> bool:
        return (
            path in self
            or path in self.links
            or path in self.others
            or path in self.left_out
        )


def _snapshot_adapter_outputs(
    paths: "ProjectPaths", *, harnesses: Sequence[str]
) -> _AdapterSnapshot:
    """Snapshot the paths a regeneration of ``harnesses`` can write or
    remove, for ``openphysics upgrade``'s drift measure and restore.

    Every path of the surface is recorded as what it is: a regular file with
    its bytes and its mode, read through the harness-file module, so nothing
    but a regular file is opened and none is held past 16 MiB; a link with
    what it holds, and the bytes of the file it leads to where the
    regeneration can write through it; or something else. A path it cannot
    read or stat, and a directory it cannot list, is left out with its reason
    and what could be seen of it. Where each directory resolves is recorded
    with it. Nothing outside the surface is read.
    """
    from .providers._regeneration_surface import regeneration_surface

    snapshot = _AdapterSnapshot(harnesses)
    surface = regeneration_surface(paths, harnesses=snapshot.harnesses)
    snapshot.removed_only = surface.removed_only
    for directory, error in surface.unlisted.items():
        snapshot.unlisted[directory] = (_reason(error), _seen(directory, follow=True))
    for path in surface.paths:
        info = _lstat_or_none(path)
        if info is None:
            continue
        if isinstance(info, OSError):
            snapshot.left_out[path] = (_reason(info), _seen(path, follow=False))
            continue
        if _harness_files.is_link(path):
            # OS-TEST(windows): a junction is a link here, and what it holds
            # is what os.readlink answers (windows-checklist.md, "A link at a
            # harness location").
            try:
                text = os.readlink(path)
            except OSError as exc:
                snapshot.left_out[path] = (_reason(exc), _seen(path, follow=False))
                continue
            snapshot.links[path] = text
            if path not in surface.removed_only:
                # A link a regeneration only ever removes is recorded as a
                # link alone: what it leads to is never read.
                _snapshot_bytes(snapshot, path, link=True)
        elif stat.S_ISREG(info.st_mode):
            _snapshot_bytes(snapshot, path, link=False)
        else:
            snapshot.others[path] = _signature(info)
    _snapshot_directories(snapshot, Path(paths.root), surface)
    return snapshot


def _snapshot_bytes(snapshot: _AdapterSnapshot, path: Path, *, link: bool) -> None:
    """Record the bytes and the mode of the regular file at ``path``, through
    a link; where it cannot be read, why. A link that leads nowhere is
    ``dangling``; one that leads to a directory or to something else holds no
    bytes."""
    data = _harness_files.read_bytes(path)
    if not isinstance(data, _harness_files.Cannot):
        snapshot[path] = data
        snapshot.resolved_files[path] = _realpath(path)
        try:
            snapshot.modes[path] = stat.S_IMODE(os.stat(path).st_mode)
        except (OSError, ValueError):
            pass
        return
    if data.kind == _harness_files.ABSENT:
        if link:
            snapshot.dangling.add(path)
        return
    if data.kind == _harness_files.NOT_REGULAR and link:
        return
    snapshot.left_out[path] = (data.reason, _seen(path, follow=link))


def _snapshot_directories(snapshot: _AdapterSnapshot, root: Path, surface: Any) -> None:
    """Record where each directory the surface looked into, the parent of
    each of its paths and each of their ancestors up to ``root`` resolves,
    which of them were directories, and the mode of each of those."""
    for start in (*surface.directories, *(path.parent for path in surface.paths)):
        directory = start
        while directory not in snapshot.resolved:
            snapshot.resolved[directory] = _realpath(directory)
            try:
                info = os.stat(directory)
            except (OSError, ValueError):
                info = None
            if info is not None and stat.S_ISDIR(info.st_mode):
                snapshot.directories.add(directory)
                snapshot.directory_modes[snapshot.resolved[directory]] = stat.S_IMODE(
                    info.st_mode
                )
            if directory == root or root not in directory.parents:
                break
            directory = directory.parent


class UpgradeRestoreError(OpenPhysicsError):
    """An upgrade whose restore could not put every path of the regeneration's
    surface back as it was: the paths, each with its reason, after what the
    answer it replaces would have said."""


class UpgradeRegenerationError(OpenPhysicsError):
    """An upgrade whose regeneration ended in an exception, every path of the
    surface put back as it was: the exception's line between
    :data:`_RESTORED_AFTER_ERROR` and :data:`_PUT_BACK_AFTER_ERROR`. The
    exception is its cause."""


class UpgradeBackupError(OpenPhysicsError):
    """An upgrade whose ``--backup`` copy could not be written, which changed
    nothing: the path of the copy that failed, with the system's reason."""


def _restore_adapter_outputs(
    paths: "ProjectPaths",
    snapshot: _AdapterSnapshot,
    *,
    why: Sequence[str] = (),
    backup_dir: str | None = None,
) -> None:
    """Put the regeneration's surface back as the snapshot recorded it.

    It goes through every step whatever fails, and makes no link:

    - a recorded link the regeneration removed stays removed, and is named
      with what it held. Changed or missing files behind it are named and
      their earlier bytes are kept. A recorded link's path that holds anything else
      is left and named; nothing is written at either or reached through it;
    - a directory that now resolves elsewhere than it did at the snapshot, a
      directory swapped for a link among them, is left and named, and
      nothing under it is touched;
    - a recorded link that led nowhere, still holding what it held, that now
      leads to a regular file: that file is removed and the link kept;
    - a regular file of the surface the snapshot does not record is removed,
      tested again just before (a file under two names goes once); a link or
      anything else is left; a directory the regeneration made, which the
      removals empty, is removed;
    - a path recorded as something else whose kind changed, and a path or a
      directory the snapshot left out whose stat changed, are named;
    - a recorded file that is now something else is left and named; one whose
      bytes differ is rewritten through the safe write while it holds the
      bytes just read (once more where it changed), and one the regeneration
      removed is written again with its mode, each directory made again for
      it with the mode it had; one that holds its bytes is left.

    Where anything could not be put back it raises one
    :class:`UpgradeRestoreError` naming each such path with its reason, after
    ``why`` (what the upgrade would otherwise have answered). After the paths
    it names the kept ``backup_dir``; without one, it writes the earlier
    bytes of the files it could not put back under
    ``.openphysics/upgrade-backup/``, each copy with its file's mode, and
    names that directory, or says that no copy could be written.
    """
    from .providers._regeneration_surface import regeneration_surface

    root = Path(paths.root)
    problems: dict[Path, str] = {}

    def name(path: Path, reason: str) -> None:
        problems.setdefault(path, reason)

    now_resolved: dict[Path, str] = {}

    def resolved_now(directory: Path) -> str:
        if directory not in now_resolved:
            now_resolved[directory] = _realpath(directory)
        return now_resolved[directory]

    def moved(path: Path) -> Path | None:
        """The highest directory above ``path`` that resolves elsewhere than
        it did at the snapshot, or than its recorded ancestor makes it."""
        # OS-TEST(windows): where a directory resolves is os.path.realpath's
        # answer, through a junction as through a link (windows-checklist.md,
        # "A link at a harness location").
        chain = []
        directory = path.parent
        while True:
            chain.append(directory)
            if directory == root or root not in directory.parents:
                break
            directory = directory.parent
        anchor: tuple[Path, str] | None = None
        for directory in reversed(chain):
            if directory in snapshot.resolved:
                anchor = (directory, snapshot.resolved[directory])
                expected = anchor[1]
            elif anchor is None:
                continue
            else:
                expected = os.path.join(anchor[1], *directory.relative_to(anchor[0]).parts)
            if resolved_now(directory) != expected:
                return directory
        return None

    untouchable: set[Path] = set()
    removed_links: set[Path] = set()

    def reached_through(path: Path, held: set[Path]) -> bool:
        return path in held or any(parent in held for parent in path.parents)

    def left_if_moved(path: Path) -> bool:
        directory = moved(path)
        if directory is None:
            return False
        name(directory, _CHANGED_DURING_UPGRADE_REASON)
        untouchable.add(directory)
        return True

    for path, text in sorted(snapshot.links.items(), key=lambda item: len(item[0].parts)):
        if reached_through(path, untouchable) or left_if_moved(path):
            continue
        # OS-TEST(windows): a junction's text is what os.readlink answers
        # (windows-checklist.md, "A link at a harness location").
        found = _lstat_or_none(path)
        if found is None:
            reason = _LINK_REMOVED_REASON if path in snapshot.removed_only else _LINK_MISSING_REASON
            name(path, reason.format(target=text))
            untouchable.add(path)
            removed_links.add(path)
        elif isinstance(found, OSError) or _link_text(path) != text:
            name(path, _CHANGED_DURING_UPGRADE_REASON)
            untouchable.add(path)
    for path in (*snapshot, *snapshot.others, *snapshot.left_out, *snapshot.dangling):
        if not reached_through(path, untouchable):
            left_if_moved(path)

    unlisted = set(snapshot.unlisted)

    def under_unlisted(path: Path) -> bool:
        return any(parent in unlisted for parent in path.parents)

    for path in sorted(snapshot.dangling, key=str):
        if reached_through(path, untouchable):
            continue
        if _harness_files.kind(path).is_file:
            try:
                os.unlink(os.path.realpath(path))
            except FileNotFoundError:
                pass
            except OSError as exc:
                name(path, _reason(exc))

    surface = regeneration_surface(paths, harnesses=snapshot.harnesses)
    for directory, error in surface.unlisted.items():
        if directory not in snapshot.unlisted:
            name(directory, _reason(error))
    removed: list[Path] = []
    for path in surface.paths:
        if snapshot.recorded(path) or reached_through(path, untouchable) or under_unlisted(path):
            continue
        if left_if_moved(path):
            continue
        found = _lstat_or_none(path)
        if found is None or isinstance(found, OSError) or not stat.S_ISREG(found.st_mode):
            continue
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            name(path, _reason(exc))
            continue
        removed.append(path)

    for path, signature in snapshot.others.items():
        if reached_through(path, untouchable):
            continue
        now = _stat_signature(path, follow=False)
        if now is None or now[0] != signature[0]:
            name(path, _CHANGED_DURING_UPGRADE_REASON)
    for path, (reason, seen) in snapshot.left_out.items():
        if reached_through(path, untouchable):
            continue
        if _seen(path, follow=path in snapshot.links) != seen:
            name(path, reason)
    for directory, (reason, seen) in snapshot.unlisted.items():
        if reached_through(directory, untouchable):
            continue
        if _seen(directory, follow=True) != seen:
            name(directory, reason)

    not_put_back: list[Path] = []
    remade_directories: dict[Path, int] = {}
    for path, data in snapshot.items():
        if reached_through(path, untouchable):
            if reached_through(path, removed_links):
                # The link may be gone while its old target still holds the
                # snapshot's bytes. Compare there without writing to it.
                if _harness_files.read_bytes(snapshot.resolved_files[path]) == data:
                    continue
                name(path, _CHANGED_DURING_UPGRADE_REASON)
            not_put_back.append(path)
            continue
        reason = _put_file_back(
            path,
            data,
            link=path in snapshot.links,
            mode=snapshot.modes.get(path),
            directory_modes=snapshot.directory_modes,
            remade_directories=remade_directories,
        )
        if reason is not None:
            name(path, reason)
            not_put_back.append(path)

    for path in removed:
        _remove_made_directories(path.parent, root, snapshot, name)

    # Each parent was made before its children. Apply the saved modes in
    # reverse order so even a mode that denies traversal can be restored.
    for directory, mode in reversed(remade_directories.items()):
        try:
            os.chmod(directory, mode)
        except OSError as exc:
            name(directory, _reason(exc))

    if not problems:
        return
    lines = [*why, _NOT_PUT_BACK_LEAD]
    lines.extend(f"{_shown(root, path)}: {reason}" for path, reason in problems.items())
    if backup_dir is not None:
        lines.append(_BACKUP_KEPT.format(backup_dir=backup_dir))
    else:
        copied, failed = _copy_earlier_bytes(paths, snapshot, not_put_back)
        if failed:
            lines.append(_NOT_PUT_BACK_NOT_COPIED)
            if copied is not None:
                lines.append(_BACKUP_DISCARD_FAILED.format(backup_dir=_shown(root, copied)))
        elif copied is not None:
            lines.append(_NOT_PUT_BACK_COPIED.format(backup_dir=_shown(root, copied)))
    raise UpgradeRestoreError("\n".join(lines))


def _remove_made_directories(
    directory: Path,
    root: Path,
    snapshot: _AdapterSnapshot,
    name: Callable[[Path, str], None],
) -> None:
    """Remove ``directory`` and each directory above it that was not there at
    the snapshot and is empty, up to the first that was there; one that
    cannot be removed for another reason than holding something is named."""
    while directory != root and root in directory.parents and directory not in snapshot.directories:
        if _harness_files.is_link(directory):
            return
        try:
            os.rmdir(directory)
        except FileNotFoundError:
            pass
        except OSError as exc:
            if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                name(directory, _reason(exc))
            return
        directory = directory.parent


def _write_copy(copy: Path, data: bytes, mode: int | None) -> str | None:
    """Write ``data`` as a new file at ``copy``, its directories made, with
    ``mode`` where one is named: the file is created through a temporary file
    no one else may read and then given the mode, so the bytes are never
    readable beyond it. ``None`` once it is written, or why it is not."""
    try:
        copy.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return _reason(exc)
    cannot = _harness_files.replace_bytes(copy, data, expected=None, mode=mode)
    return None if cannot is None else cannot.reason


def _remove_copy(target: Path, *, remove_base: bool = False) -> bool:
    """Try to discard a copy and report whether its directory is gone."""
    shutil.rmtree(target, ignore_errors=True)
    if _lstat_or_none(target) is not None:
        return False
    if remove_base:
        try:
            os.rmdir(target.parent)
        except OSError:
            pass
    return True


def _copy_earlier_bytes(
    paths: "ProjectPaths", snapshot: _AdapterSnapshot, files: Sequence[Path]
) -> tuple[Path | None, bool]:
    """Write the snapshot's bytes of ``files`` of the project under a new
    directory of ``.openphysics/upgrade-backup/``, each at its path from the
    project root and with the mode the snapshot recorded. The directory and
    ``False``; ``None`` and ``False`` where there is nothing to write; and
    the directory or ``None`` with ``True`` where writing failed, depending
    on whether the partial copy could be removed."""
    root = Path(paths.root)
    copies = [(path, path.relative_to(root)) for path in files if root in path.parents]
    if not copies:
        return None, False
    target = _upgrade_backup_root(paths)
    base_existed = os.path.lexists(target.parent)
    for path, relative in copies:
        if _write_copy(target / relative, snapshot[path], snapshot.modes.get(path)) is not None:
            discarded = _remove_copy(target, remove_base=not base_existed)
            return (None if discarded else target), True
    return target, False


def _stage_backup(root: Path, backup_root: Path, snapshot: _AdapterSnapshot) -> None:
    """Write every file of ``snapshot`` under ``backup_root``, at its path
    from ``root`` and with the mode the snapshot recorded: the ``--backup``
    copy. A copy that cannot be written raises :class:`UpgradeBackupError`
    naming it with the system's reason, the partial copy removed, and
    ``upgrade-backup`` with it where it was made for this copy."""
    base_existed = os.path.lexists(backup_root.parent)
    for path, data in snapshot.items():
        try:
            relative = path.relative_to(root)
        except ValueError:
            continue
        staged = backup_root / relative
        reason = _write_copy(staged, data, snapshot.modes.get(path))
        if reason is None:
            continue
        lines = [_BACKUP_NOT_WRITTEN.format(path=_shown(root, staged), reason=reason)]
        if not _remove_copy(backup_root, remove_base=not base_existed):
            lines.append(_BACKUP_DISCARD_FAILED.format(backup_dir=_shown(root, backup_root)))
        raise UpgradeBackupError("\n".join(lines))


def _removed_files(root: Path, snapshot: _AdapterSnapshot) -> list[str]:
    """The regular files of the project the snapshot recorded with their bytes,
    a link not among them, that are gone after the regeneration, each from
    ``root``."""
    return [
        str(path.relative_to(root))
        for path in snapshot
        if path not in snapshot.links and root in path.parents and not os.path.lexists(path)
    ]


def _prune_backup(backup_root: Path, kept: set[str]) -> bool:
    """Remove from the ``--backup`` copy every file whose path from
    ``backup_root`` is not in ``kept``, and each directory that leaves empty;
    whether it could. One that cannot be pruned stops it, what it removed by
    then staying removed."""

    def stop(error: OSError) -> None:
        raise error

    try:
        for directory, _subdirectories, files in os.walk(
            backup_root, topdown=False, onerror=stop
        ):
            for name in files:
                staged = Path(directory) / name
                if str(staged.relative_to(backup_root)) not in kept:
                    # OS-TEST(windows): a copy with the read-only attribute
                    # may stop pruning (windows-checklist.md, "Upgrade copies").
                    os.unlink(staged)
            if Path(directory) != backup_root:
                try:
                    os.rmdir(directory)
                except OSError as exc:
                    if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                        raise
    except OSError:
        return False
    return True


def _held_files(directory: Path) -> list[str]:
    """The files under ``directory`` that can be listed, each from it, in
    order."""
    held = []
    for current, _subdirectories, files in os.walk(directory):
        held.extend(str((Path(current) / name).relative_to(directory)) for name in files)
    return sorted(held)


def _put_file_back(
    path: Path,
    data: bytes,
    *,
    link: bool,
    mode: int | None = None,
    directory_modes: Mapping[str, int],
    remade_directories: dict[Path, int],
) -> str | None:
    """Put ``data`` back at the recorded file ``path`` (through it, where it
    is a recorded link that still holds what it held), a file written again
    with ``mode``. Record the saved modes of any directories made for it so
    the caller can apply them once all files are in place. Return ``None``
    once the file holds its bytes, or the reason it could not be restored."""
    found = _lstat_or_none(path)
    if isinstance(found, OSError):
        return _reason(found)
    if found is not None and not link and not stat.S_ISREG(found.st_mode):
        return _CHANGED_DURING_UPGRADE_REASON
    for attempt in range(2):
        current = _harness_files.read_bytes(path)
        if isinstance(current, _harness_files.Cannot):
            if current.kind != _harness_files.ABSENT:
                return current.reason
            current = None
        if current == data:
            return None
        if current is None:
            try:
                _make_directories(
                    Path(os.path.realpath(path)).parent, directory_modes, remade_directories
                )
            except OSError as exc:
                return _reason(exc)
        cannot = _harness_files.replace_bytes(path, data, expected=current, mode=mode)
        if cannot is None:
            return None
        if cannot.kind != _harness_files.CHANGED or attempt:
            return cannot.reason
    return None


def _make_directories(
    directory: Path, modes: Mapping[str, int], remade: dict[Path, int]
) -> None:
    """Make missing parents and record their saved modes by resolved path.

    A directory with a saved mode starts private and writable so its files
    can be restored before that mode is applied.
    """
    missing: list[Path] = []
    while not os.path.lexists(directory) and directory.parent != directory:
        missing.append(directory)
        directory = directory.parent
    for made in reversed(missing):
        mode = modes.get(os.fspath(made))
        try:
            os.mkdir(made, 0o777 if mode is None else 0o700)
        except FileExistsError:
            continue
        if mode is not None:
            remade[made] = mode


class _SubstitutionDriftMask:
    """Decide whether a regenerated file's byte difference is probe variance.

    ``provides_substitutions`` values are environment-derived (a CAS kernel
    version, a discovered library list), so two composes on the same machine can
    legitimately differ at exactly the spans those tokens produce. Those spans
    are located by composing the same source once more with every declared token
    replaced by a unique sentinel, rendering that bundle through the adapter's
    own standalone formatter, and matching both the pre-upgrade and the
    regenerated bytes against the resulting template
    (:mod:`openphysics.adapters.drift`).

    Everything is fail-closed: a harness whose sentinel compose does not
    succeed, a destination whose bundle is missing or is not a standalone skill
    file, an adapter with no standalone formatter, or bytes either side does not
    instantiate — all report "not masked", leaving the status-quo block. The
    per-harness sentinel compose is lazy and cached: it runs only once candidate
    drift exists, and it runs no probes at all.
    """

    def __init__(
        self,
        *,
        staff: Any,
        capabilities: dict[str, Any],
        compose_state: Any,
    ) -> None:
        self._staff = staff
        self._capabilities = capabilities
        self._compose_state = compose_state
        self._per_harness: dict[str, tuple[dict[str, Any], list[bytes], Any] | None] = {}

    def _harness_templates(
        self, harness: str
    ) -> tuple[dict[str, Any], list[bytes], Any] | None:
        """``(bundles by id, sentinel byte-strings, adapter)`` for ``harness``."""
        if harness in self._per_harness:
            return self._per_harness[harness]
        prepared: tuple[dict[str, Any], list[bytes], Any] | None = None
        try:
            from .adapters import compose_with_substitution_sentinels
            from .providers.registry import provider_adapter_classes

            adapter_class = provider_adapter_classes().get(harness)
            if adapter_class is not None:
                composition, sentinels = compose_with_substitution_sentinels(
                    staff=self._staff,
                    capabilities=self._capabilities,
                    harness=harness,
                    compose_state=self._compose_state,
                )
                if composition.ok:
                    prepared = (
                        {bundle.bundle_id: bundle for bundle in composition.bundles},
                        [value.encode("utf-8") for value in sentinels.values()],
                        adapter_class(),
                    )
        except Exception:
            prepared = None
        self._per_harness[harness] = prepared
        return prepared

    def differs_only_in_substitutions(
        self, *, harness: str, bundle_id: str | None, before: bytes, after: bytes
    ) -> bool:
        from .adapters.drift import differs_only_in_substitutions

        if not bundle_id:
            return False
        prepared = self._harness_templates(harness)
        if prepared is None:
            return False
        bundles, sentinels, adapter = prepared
        bundle = bundles.get(bundle_id)
        if bundle is None:
            return False
        try:
            template = adapter.format_standalone_skill_content(bundle)
        except Exception:
            return False
        if template is None:
            return False
        return differs_only_in_substitutions(
            template_source=template.encode("utf-8"),
            sentinels=sentinels,
            before=before,
            after=after,
        )


def ensure_contained_root(ambient_root: Path, project_root: str | Path) -> Path:
    """Resolve ``project_root`` and require it to be the ambient root or a path
    under it, returning the resolved path.

    The daemon accepts a client-supplied ``project_root`` on the scoped skills
    endpoints, ``/skills/compose``, and ``/project/initialize``. Without
    containment an authenticated-but-confused caller could scaffold ``.openphysics/``,
    run provider setup, and git-init at any path the daemon user can write.
    Raises ``ValidationError`` (surfaced as HTTP 400) for an out-of-scope path.
    """
    resolved = resolve_project_root(project_root)
    if not resolved.is_relative_to(ambient_root):
        raise ValidationError(
            f"project_root {resolved} is outside the daemon's project scope {ambient_root}."
        )
    return resolved


def get_scoped_backend(
    ambient: "BackendService", project_root: str | None
) -> "BackendService":
    """Return the ``BackendService`` for the requested project scope.

    In authoring mode the Workshop may target a per-repo fixture project
    rather than the daemon's ambient scope. ``project_root=None`` returns the ambient
    service (today's behavior). An explicit ``project_root`` returns a
    cached secondary instance scoped to that absolute path, which must be
    contained within the ambient root (``ensure_contained_root``).

    Cache is process-local; only a small handful of secondary scopes
    exist in practice (typically one: ``authoring-target/``).
    Lifetime matches the daemon process's lifetime, so secondary SQLite
    connections live until shutdown.
    """
    if project_root is None:
        return ambient
    resolved = ensure_contained_root(ambient.paths.root, project_root)
    if resolved == ambient.paths.root:
        return ambient
    with _SCOPED_BACKENDS_LOCK:
        cached = _SCOPED_BACKENDS.get(resolved)
        if cached is None:
            cached = BackendService(resolved, process=ambient.process)
            _SCOPED_BACKENDS[resolved] = cached
        return cached


def scoped_host_report_backends_snapshot(
    ambient: "BackendService",
) -> tuple["BackendService", ...]:
    """Return an identity-deduplicated snapshot of host-report backends.

    The daemon iterates this process-local registry while authoring routes may
    concurrently add a secondary project scope.  Copy under the same lock as
    :func:`get_scoped_backend` so iteration never observes a resizing dict;
    deduplicate by identity because the ambient service may also have been
    registered as a scoped value by an embedding or test harness.
    """
    with _SCOPED_BACKENDS_LOCK:
        seen = {id(ambient)}
        snapshot = [ambient]
        for backend in _SCOPED_BACKENDS.values():
            identity = id(backend)
            if identity not in seen:
                seen.add(identity)
                snapshot.append(backend)
        return tuple(snapshot)


def _registry_revision() -> int:
    return _REGISTRY_REVISION


def _maybe_bump_revision_from_signature() -> None:
    """Bump ``_REGISTRY_REVISION`` if the skill source signature changed
    since the last time we observed it.

    The SSE generator already calls ``bump_registry_revision()`` when it
    detects a change, but the catalog endpoint can be hit without an
    active SSE listener (tests, CLI exploration, MCP-process variants).
    Calling this from the catalog read keeps the published revision
    accurate in those paths too.
    """
    global _LAST_SEEN_SKILL_SIGNATURE
    from .daemon import skill_source_signature

    current = skill_source_signature()
    if _LAST_SEEN_SKILL_SIGNATURE is None:
        _LAST_SEEN_SKILL_SIGNATURE = current
        return
    if current != _LAST_SEEN_SKILL_SIGNATURE:
        _LAST_SEEN_SKILL_SIGNATURE = current
        bump_registry_revision()


def bump_registry_revision() -> int:
    """Increment the process-local registry revision and return the new value.

    Called by the daemon SSE generator when it detects a skill source-tree
    mtime change so the catalog endpoint and the SSE event payload agree on
    the revision number.
    """
    global _REGISTRY_REVISION, _LAST_SEEN_SKILL_SIGNATURE
    _REGISTRY_REVISION += 1
    # Update the last-seen signature so a subsequent catalog read does not
    # double-bump for the same change the SSE generator already observed.
    try:
        from .daemon import skill_source_signature

        _LAST_SEEN_SKILL_SIGNATURE = skill_source_signature()
    except Exception:
        pass
    return _REGISTRY_REVISION


def _first_paragraph(text: str) -> str:
    """Return the first non-empty paragraph (cap ~240 chars) from a body."""
    for chunk in (text or "").split("\n\n"):
        stripped = chunk.strip()
        if stripped:
            return stripped if len(stripped) <= 240 else stripped[:237] + "..."
    return ""


_SKILL_SOURCE_WORKSPACE_PREFIX = "src/openphysics/skill-source/"
_FRAGMENTS_WORKSPACE_PREFIX = "src/openphysics/skill-source/fragments/"


def _block_relative_path(library: Any, block_id: str) -> str | None:
    block = library.get_block(block_id)
    if block is None:
        return None
    return _SKILL_SOURCE_WORKSPACE_PREFIX + block.relative_path


def _authoring_source_roots(workspace_root: Path) -> dict[str, str]:
    """The built-in authored roots, keyed, for an editor client.

    Values are ``workspace_root``-relative where the root sits inside the
    workspace (a source checkout, which is the authoring case) and absolute
    otherwise — the same convention the catalog's ``source_path`` entries
    follow, so a client joins a relative value onto its workspace root and
    uses an absolute one as given.
    """
    from .skills.roots import schemas_root, skill_source_root

    roots: dict[str, str] = {}
    for key, resolved in (
        ("skill_source", skill_source_root()),
        ("schemas", schemas_root()),
    ):
        try:
            roots[key] = resolved.relative_to(workspace_root).as_posix()
        except ValueError:
            roots[key] = str(resolved)
    return roots


def _provider_adapter_version(provider: Any) -> str:
    return f"{getattr(provider, 'provider_name', provider.__class__.__name__)}:0.1"


def _derive_role_attribution_from_staffing(
    staffing_snapshot: Any,
) -> tuple[str | None, str]:
    """Derive a session's role attribution from a staffing snapshot.

    Tolerates both the v2 staff-keyed shape (``list[dict]``) and the legacy
    role-keyed shape (``dict[role_id, {assignment, ...}]``). Historical
    snapshots written before staffing v2 remain on disk in the old shape; the
    blame UI and replay paths must keep working without back-migrating them.
    """
    main_roles: list[str] = []
    if isinstance(staffing_snapshot, list):
        for entry in staffing_snapshot:
            if not isinstance(entry, dict):
                continue
            if entry.get("slot") != "main":
                continue
            if not entry.get("enabled", True):
                continue
            main_roles.extend(staff_member_roles(entry))
    elif isinstance(staffing_snapshot, dict):
        for role, config in staffing_snapshot.items():
            if isinstance(config, dict) and config.get("assignment") == "main":
                main_roles.append(str(role))
    main_roles = sorted(set(main_roles))
    if not main_roles:
        return None, "unattributed"
    if len(main_roles) == 1:
        return main_roles[0], "certain"
    return ", ".join(main_roles), "probable"


class StoreNavigationView:
    """Compatibility view that adapts the store to the navigation/search protocol."""

    def __init__(self, store: Any) -> None:
        self.store = store

    def list_nodes(self):
        return self.store.list_nodes()

    def get_node(self, label: str):
        if str(label).startswith("draft:"):
            return None
        result = self.store.get_node(label)
        return getattr(result, "node", result)

    def list_drafts(self, include_resolved: bool = False):
        return self.store.list_drafts(include_resolved=include_resolved)

    def get_provenance_count(self, label: str) -> int:
        return self.store.get_provenance_count(label)

    def transitive_cluster_members(self, cluster_id: str) -> list[str]:
        """Pass-through so ``cluster:<slug>`` search filters can resolve."""
        return self.store.transitive_cluster_members(cluster_id)


class BackendService:
    """Lazy component loader used by both the MCP server and the daemon."""

    def __init__(
        self,
        project_root: str | Path | None = None,
        *,
        process: str = "daemon",
    ) -> None:
        self.paths = ProjectPaths(resolve_project_root(project_root))
        self.process = process
        self._logger = ProjectLogger(self.paths, process="mcp" if process == "mcp" else "daemon")
        self._store: Any | None = None
        self._navigation: Any | None = None
        self._search: Any | None = None
        self._formatting: Any | None = None
        self._capabilities: Any | None = None
        self._provider: Any | None = None
        self._transcripts: Any | None = None
        # The watcher the last drop of ``_transcripts`` took out of its slot,
        # held until the next build of the component takes it back or
        # discards it (``_rebuilt_transcripts``).
        self._retired_transcripts: Any | None = None
        self._sharing: Any | None = None
        self._sharing_lock = threading.Lock()
        # Settings-derived lazy components are built without synchronization —
        # imports and constructors may read files, open SQLite, or inspect the
        # host — then published only if their captured settings generation is
        # still current.  The same short-held lock protects the Git identity
        # cache's independent generation, preventing a probe that straddles a
        # write-through/external invalidation from restoring stale identity.
        self._runtime_components_lock = threading.Lock()
        self._runtime_components_generation = 0
        self._git_identity_generation = 0
        self._sync_lock = threading.Lock()
        # One resolve of the staged settings edit at a time: an Accept and a
        # Reject from two panels each read the edit before their clear, so
        # without it both could answer ``ok`` over one edit. Taken by
        # ``resolve_pending_config_edit`` alone, held across its apply.
        self._pending_config_edit_lock = threading.Lock()
        # ``openphysics upgrade`` runs its daemon with this set: the CLI's own
        # drift-checked regeneration is the authority for that process's
        # lifetime, and a compose the daemon starts on its own initiative would
        # either heal the user's edit before the endpoint can report it or land
        # on top of a blocked run's restored tree. Read once here rather than
        # per call — the flag describes the process, not the moment.
        self._suppress_autonomous_compose = (
            os.environ.get("OPENPHYSICS_SUPPRESS_AUTONOMOUS_COMPOSE") == "1"
        )
        # Onboarding is a read-modify-write over the manifests plus name
        # allocation in the import folder; concurrent panel imports (FastAPI
        # threadpool) must serialize or rows and files are lost.
        self._onboarding_lock = threading.Lock()
        # Composition and upgrade's drift-checked regeneration write the same
        # adapter-owned files. One at a time, per project: this serializes this
        # daemon's own callers and ``_compose_file_lock`` covers a second daemon
        # (or the CLI's transient one) on the same project.
        # Set once, at lifespan shutdown. The synchronous workers the event
        # loop cannot interrupt — the transcript sync pass above all — read it
        # between phases and between rows, so a daemon told to stop ends in
        # bounded time instead of running its pass to completion first.
        self._stop_requested = threading.Event()
        self._compose_lock = threading.Lock()
        # The single-flight compose seam, built on first demand: a service that
        # never asks for a compose pass does not pay the skills import for it.
        self._compose_coordinator: Any = None
        self._compose_coordinator_lock = threading.Lock()
        # One initialization at a time per service instance: the daemon's init
        # route holds this for the whole run, so a second request queues behind
        # the first instead of interleaving with its filesystem work. A scoped
        # init runs on its own instance and never blocks the ambient one.
        self._init_lock = threading.Lock()
        # Snapshot of the initialization currently running, for the progress
        # poll. Swapped wholesale, never mutated in place, so a reader either
        # sees the previous snapshot or the next one. ``None`` until the first
        # initialization starts.
        self._init_progress: dict[str, Any] | None = None
        # Snapshot of the import currently running (``import_material``), for
        # the panels' per-row progress poll. Same discipline: swapped, never
        # mutated. ``None`` between imports.
        self._import_progress: dict[str, Any] | None = None
        # Every input the last completed sync read, as a comparable value:
        # the transcript-source stat fingerprint plus the revision counters
        # behind its store-side inputs (see _TRANSCRIPT_SYNC_REVISION_KEYS).
        # A tick that finds it unchanged has nothing new to read and returns
        # without opening the pipeline. ``None`` until the first sync
        # completes, so a fresh daemon always runs one full pass.
        self._transcript_sync_fingerprint: tuple[Any, ...] | None = None
        self._transcript_drift_pending = False
        # In-memory Install job state (fire-and-notify):
        # capability_id → {"state": "running" | "failed", "message": str}. Success
        # clears the row (the availability probes then answer "installed"); failure
        # parks the message for the children report to surface. Daemon-lifetime
        # only — a daemon death mid-install orphans the subprocess (accepted: the
        # install usually still lands; the next compose / probe-TTL picks it up).
        self._install_jobs: dict[str, dict[str, str]] = {}
        self._install_jobs_lock = threading.Lock()
        # Serializes :meth:`ensure_project_venv`'s check-then-act. Its callers
        # run on different threads — the daemon's startup task, an Install
        # worker, a settings write — and between one caller's "no environment
        # here" and its ``uv venv`` another's build can populate the directory,
        # which uv then refuses. Taken without blocking: a second caller has
        # nothing to wait for, since the first is already building the
        # environment it would have built.
        #
        # Reentrant because :meth:`rebuild_project_venv`'s worker holds it for
        # its whole sequence — freeze, remove, recreate, reinstall — and step
        # three *is* ``ensure_project_venv``. A plain lock would have that call
        # read its own rebuild as another caller's build in flight and skip the
        # recreation. Another thread is excluded exactly as before.
        self._project_venv_lock = threading.RLock()
        # One rebuild at a time, decided synchronously in the request so a
        # second request is refused rather than queued: the lock above cannot
        # serve as that guard, because a reentrant lock must be released by the
        # thread that took it and the worker is not the requesting thread.
        self._venv_rebuild_lock = threading.Lock()
        self._venv_rebuild_job: dict[str, str] = {}
        # How many threads currently hold ``_project_venv_lock``. Maintained at
        # every acquisition of it, which is what lets one counter answer for
        # every writer of ``<project>/.venv`` in this process rather than one
        # per entry point. Its own lock, because a reentrant lock cannot be
        # asked from another thread whether it is held.
        self._venv_writers = 0
        self._venv_writers_lock = threading.Lock()
        # The last provider switch whose staffing restore failed, when one did:
        # ``{provider, roles}`` for the ``provider_settings`` readiness row. In
        # memory because it describes a transition a restart ends.
        # Last ``cluster_graph`` revision this process rendered to disk, per
        # cluster-graph-id — gates the lazy-on-read re-render cache.
        self._cluster_render_revision: dict[str, int] = {}
        # Host topology is probed once underneath the two distinct outer reports.
        # One short-held lock protects all three epoch/cache/flight records so an
        # invalidation can advance their applicability atomically.  The only lock
        # order is this lock by itself: capability probes, report assembly, event
        # waits and thread creation all happen after it has been released.
        self._host_reports_lock = threading.Lock()
        self._host_snapshot_state = _HostReportCache()
        self._readiness_report_state = _HostReportCache()
        self._capabilities_report_state = _HostReportCache()
        # Last *current-epoch* full readiness envelope + its successful completion
        # time. This compatibility mirror is the stale-while-refresh value read by
        # agent tools; invalidation deliberately retains it while UI/CLI readers
        # join the new epoch through ``_readiness_report_state``.
        self._readiness_cache: dict[str, Any] | None = None
        self._readiness_cache_at: float = 0.0
        self._readiness_cache_epoch: int = -1
        self._readiness_cache_lock = threading.Lock()
        self._git_identity_cache: dict[str, Any] | None = None
        self._git_identity_cache_at = 0.0
        self._readiness_refreshing = False
        self._readiness_refresh_thread: threading.Thread | None = None
        # Memoized skill-compose stale-check signals as
        # ``(digest, current_hash, visibility_resolutions, computed_at)``, keyed by
        # a digest of the inputs the compose is handed and bounded by
        # ``_COMPOSE_SIGNALS_MAX_AGE_SECONDS``. Recomposing purely to re-derive the
        # current hash is the bulk of a readiness call and the inputs move rarely.
        self._compose_signals_memo: (
            tuple[str, str | None, list[Any], float] | None
        ) = None
        # RAM cache of the derived attention summary, keyed on the
        # contributing channels' revision tuple; recomputed only when one bumps.
        self._attention_cache: dict[str, Any] | None = None
        # Per completed/blocked target, its file and directory product refs,
        # keyed on the target's state and the `briefs` store revision: the
        # attention cache key stats those paths on every SSE tick, and reading
        # them out of the store each time would put a query per target on it.
        self._product_refs_cache: dict[str, tuple[tuple[Any, ...], list[tuple[str, str]]]] = {}
        # Per product, its hash at a stat signature: the lapsed-approval
        # derivation re-hashes the same completed targets' code directories
        # every time an unrelated channel invalidates the attention cache.
        # Entered only there (`product_hash.memoized_by_stat`); every other
        # reader hashes bytes. The derivation runs on several threads at once
        # (one per `/events` stream, and `/attention`), and the memo is read,
        # filled and pruned with no lock of its own, so each pass holds this one.
        self._product_hash_memo: dict[tuple[Any, ...], str] = {}
        self._product_hash_memo_lock = threading.Lock()
        # The keying spine (:meth:`_role_set_key_spine`) as
        # ``(composition epoch, key -> entry)``, keyed on the newest manifest id.
        self._role_set_spine_memo: (
            tuple[str | None, dict[str, dict[str, Any]]] | None
        ) = None
        # What is read of the role sets off that spine and the roles'
        # declarations (:meth:`_role_set_readings`): the Analyst's keys and,
        # per key, whether it counts as reviewed.
        self._role_set_readings_memo: _RoleSetReadings | None = None
        # Active-brief binding (subagent → brief) is durable shared state on
        # ``agent_sessions.brief_id``, established at the subagent's first
        # ``comm.get_brief`` and resolved via :meth:`resolve_active_brief`.
        # Holding it in the store (not per-process memory) lets the daemon's
        # completion path see what the MCP server bound.
        # The composed skill bundle is recomputed whenever any of its declared
        # inputs changes (skill-source tree, settings), driven reactively from
        # the daemon's per-tick revisions rather than recompose calls wired at
        # each mutation site.
        self._derivation_manager = DerivationManager(
            (
                Derivation(
                    name="composed_skill_bundle",
                    inputs=("skills", "settings"),
                    recompute=self._recompute_composed_bundle,
                ),
            )
        )

    def _recompute_composed_bundle(self, changed_inputs: tuple[str, ...]) -> None:
        # Waits: a daemon write's own recompose must have landed by the time the
        # write returns, and the reconcile loop's tick is already off the event
        # loop.
        self.request_compose(trigger="derivation:" + "+".join(changed_inputs))

    def reconcile_derivations(self, revisions: Mapping[str, Any]) -> list[str]:
        """Recompute derived artifacts whose declared inputs have changed.

        Called once per daemon SSE tick with the revisions it already computes;
        recompose fires reactively on the dependency graph.
        """
        return self._derivation_manager.reconcile(revisions)

    def get_wizard_state(self) -> dict[str, Any]:
        """Bootstrap state: the full wizard-relevant read, in one payload.

        There is no draft — Step-2 fields are written live to config, so the
        payload carries the live values themselves (``research_question``,
        ``conventions``) alongside the completion flag, the per-capability
        record (``enabled`` from config, ``available`` from the host screen,
        ``active`` = the compose gate), the import manifests
        (``onboarded_files`` as ``{path, build_policy}`` rows,
        ``onboarded_transcripts`` per submitted share link), and any targets or
        guidance already present. Served to agents as
        ``setting.get_wizard_state`` and to the GUI via
        ``GET /project/wizard-state``.
        """
        settings = self.get_settings()
        capabilities_config = settings.get("capabilities", {}) or {}
        host_snapshot = self._capability_host_snapshot_for_ui()
        availability = self._capability_availability(settings, host_snapshot)
        capabilities = {
            cap_id: {
                "enabled": self._capability_enabled(capabilities_config, cap_id),
                "available": bool(
                    record.get("available") or record.get("venv_available")
                ),
                "active": bool(record.get("active")),
            }
            for cap_id, record in sorted(availability.items())
        }
        guidance_entries = self.store.get_project_guidance().get("entries", [])
        state: dict[str, Any] = {
            "wizard_active": bool(settings.get("wizard_active", True)),
            "research_question": settings.get("research_question", ""),
            "conventions": settings.get("conventions", []),
            "capabilities": capabilities,
            "onboarded_files": self.store.get_onboarded_files(),
            "onboarded_transcripts": self.store.get_onboarded_transcripts(),
            "targets": [
                {"label": row["label"], "state": row["state"]}
                for row in self.store.list_targets()
            ],
            "guidance_entries": [
                {"title": entry.get("title"), "enabled": entry.get("enabled")}
                for entry in guidance_entries
            ],
        }
        hooks = self._codex_wizard_hooks(settings)
        if hooks is not None:
            state["codex_hooks"] = hooks
        return state

    def _codex_wizard_hooks(self, settings: Mapping[str, Any]) -> dict[str, Any] | None:
        """The Codex hook-approval block of the wizard payload, or ``None``.

        Codex silently skips a registered hook until the user approves it, so the
        wizard has to walk them through registration *and* approval — and to show
        progress it needs the per-handler tally, not just the verdict. The
        approval flow is the wizard's alternative to running sequentially, so
        ``sequential_active`` travels alongside: the two are one decision.

        ``None`` on any other provider — Claude Code's project hooks need no
        separate approval, so there is nothing for the flow to ask for.
        """
        if getattr(self.provider, "provider_name", None) != "codex":
            return None
        breakdown = self.provider.hooks_trust_breakdown()
        return {
            "registered": bool(breakdown["registered"]),
            "approved": int(breakdown["approved"]),
            "total": int(breakdown["total"]),
            "verdict": str(breakdown["verdict"]),
            "sequential_active": self._serial_dispatch_enabled(settings),
        }

    def _serial_dispatch_enabled(
        self, settings: Mapping[str, Any] | None = None
    ) -> bool:
        """The effective ``integration.serial_dispatch`` setting.

        Accepts an already-loaded settings mapping so a caller holding one does
        not re-read config.
        """
        if settings is None:
            settings = self.get_settings()
        integration = settings.get("integration") or {}
        if not isinstance(integration, Mapping):
            return False
        return bool(integration.get("serial_dispatch", False))

    def commit_wizard_step2(
        self, normalized: dict[str, Any] | None = None, *, client_request_id: str | None = None
    ) -> dict[str, Any]:
        """Complete pending initialization, then commit the wizard's final setup.

        This is no longer a field write — Step-2 fields are written live as the
        user types and as the Assistant proposes, so by the time Finish Setup is
        pressed they are already in ``config.json``. What remains is the
        bootstrap-complete bundle: end the wizard, create the git workspace under
        the user's final capability choice, and register any papers named in the
        project text.

        ``normalized`` is accepted for callers that still supply the field set
        (the CLI single-shot path); any fields it carries are applied first, so a
        headless caller need not make a separate write.
        """
        with self._init_lock:
            resuming = self.first_initialization_phase() is not None
            if resuming:
                self._init_progress_begin(client_request_id)
            outcome = None
            try:
                outcome = self._commit_wizard_step2(normalized)
                return outcome
            finally:
                if resuming:
                    self._init_progress_finish(outcome)

    def _commit_wizard_step2(self, normalized: dict[str, Any] | None) -> dict[str, Any]:
        for path, value in _project_fields_to_config_paths(normalized or {}).items():
            self.patch_config_setting(path=path, value=value, actor="human")
        if self.first_initialization_phase() == "stages":
            try:
                self.initialize_project()
            except InstallInProgressError:
                raise
            except Exception as exc:
                return {
                    "ok": False,
                    "errors": [{"field": "_provider_setup", "message": str(exc)}],
                }
        if self.first_initialization_phase() == "compose":
            self._init_progress_stage("composing")
            if failure := self.compose_for_initialization():
                return failure
        self._init_progress_stage("finalize")
        self.patch_config_setting(
            path="wizard_active",
            value=False,
            actor="human",
            daemon_owned_write=True,
        )
        # The Step-2 capability choices (capabilities.git.enabled) are now
        # persisted, so the git-workspace setup honors the user's actual choice.
        # Idempotent: the CLI single-shot path already set this up at init.
        self._ensure_git_workspace()
        # Deterministic paper registration: any arXiv/DOI/INSPIRE id in
        # the research question / conventions lands in the catalog before the
        # orchestrator's first turn, gated on literature.enabled. Read from config
        # (the live values), not from a payload — the fields landed as they were
        # typed, so a Finish Setup with no payload must still register them.
        config = self.get_settings()
        self._auto_register_papers_from_project_text(
            config.get("research_question"), config.get("conventions")
        )
        return {"ok": True}

    def _auto_register_papers_from_project_text(self, *fragments: Any) -> None:
        """Deterministically register papers referenced in project text.

        Extracts arXiv / DOI / INSPIRE identifiers from the given fragments (the
        research question and conventions) and registers them via the literature
        service, keeping deterministic identifier extraction out of an LLM
        round trip. Gated on
        ``capabilities.literature.enabled``. Best-effort: any failure (capability
        disabled/unavailable, extraction, or network resolution) is logged and
        swallowed so it can never fail the commit/import that triggered it.
        ``register_papers`` upserts, so re-running over an already-registered
        identifier neither errors nor duplicates.
        """
        from .capabilities.literature.models import extract_paper_identifiers

        try:
            settings = self.get_settings()
            literature = settings.get("capabilities", {}).get("literature", {})
            if not (isinstance(literature, Mapping) and literature.get("enabled")):
                return
            parts: list[str] = []
            for fragment in fragments:
                if isinstance(fragment, str):
                    parts.append(fragment)
                elif isinstance(fragment, (list, tuple)):
                    parts.extend(str(item) for item in fragment)
            identifiers = extract_paper_identifiers("\n".join(parts))
            if not identifiers:
                return
            # One entry per identifier: an entry's ``identifiers`` list means
            # aliases of a single paper, so passing the whole extraction as one
            # entry registers N distinct papers as one (the first alias that
            # resolves), silently dropping the rest.
            _run_coro_blocking(
                self._literature().register_papers(
                    [
                        {
                            "identifiers": [identifier],
                            "relevance": _AUTO_REGISTERED_PAPER_RELEVANCE,
                        }
                        for identifier in identifiers
                    ],
                    # A re-run re-extracts every id present in the project text;
                    # the generic note must never overwrite a curated one.
                    relevance_only_if_new=True,
                )
            )
        except Exception as exc:  # never fail the commit on a best-effort hook
            self.logger.warning(
                "daemon",
                "auto_paper_registration_failed",
                "Auto-registration of papers from the research question / conventions failed; continuing.",
                context={"error": str(exc)},
            )

    def _onboarding_file_lock(self) -> "FileLock":
        """Cross-process lock over the import folder's mutation section.

        The per-process ``_onboarding_lock`` serializes this daemon's own
        callers; this one covers the case that lock cannot see — a second
        process on the same project (the CLI's transient daemon, a daemon a
        takeover has not yet reaped) importing or removing at the same time.
        Destination names are allocated against what is on disk, and a
        removal deletes a tree another copy may be walking, so the two
        sections must not interleave. The timeout is sized for a large copy
        rather than for contention: an import runs at destination-disk speed
        and the waiter's whole purpose is to let it finish.

        Taken inside ``_onboarding_lock`` in every caller, so the two orders
        never cross.
        """
        from .oscompat import FileLock

        return FileLock(
            self.paths.openphysics_dir / "onboarding.lock",
            timeout_seconds=900.0,
        )

    def _compose_file_lock(
        self, timeout_seconds: float = _COMPOSE_LOCK_TIMEOUT_SECONDS
    ) -> "FileLock":
        """Cross-process lock over the compose/regenerate write section.

        The per-process ``_compose_lock`` serializes this daemon's own callers;
        this one covers what that cannot see — the CLI's transient upgrade
        daemon and an extension-held daemon both writing the project's adapter
        surface. Sized for the work rather than for patience: a compose takes
        seconds and an upgrade's host probes up to about a minute.
        """
        from .oscompat import FileLock

        return FileLock(
            self.paths.openphysics_dir / "compose.lock",
            timeout_seconds=timeout_seconds,
        )

    @contextmanager
    def _compose_mutex(
        self, *, deadline: float | None = None, bound: float | None = None
    ) -> Iterator[None]:
        """Hold both compose locks, in-process first, for the duration.

        A compose, an upgrade and a provider setup action hold it, so none of
        them writes the project's harness files while another does. Both waits
        are bounded: by :data:`_COMPOSE_LOCK_TIMEOUT_SECONDS` each, or, where
        ``deadline`` (a ``time.monotonic()`` reading) is given, both together
        by what is left until it, ``bound`` being the whole wait the message
        names. Both expiries surface as one typed error, though the two lock
        APIs report differently: ``threading.Lock.acquire`` returns ``False``,
        ``FileLock.acquire`` raises ``FileLockTimeout``.
        """
        from .oscompat import FileLockTimeout

        def left() -> float:
            if deadline is None:
                return _COMPOSE_LOCK_TIMEOUT_SECONDS
            return max(0.0, deadline - time.monotonic())

        seconds = _COMPOSE_LOCK_TIMEOUT_SECONDS if bound is None else bound
        if not self._compose_lock.acquire(timeout=left()):
            raise ComposeLockTimeout(
                "Timed out waiting for this process's compose lock "
                f"({seconds:.0f}s); another compose, upgrade or setup action is "
                "still running."
            )
        try:
            with ExitStack() as stack:
                try:
                    stack.enter_context(self._compose_file_lock(left()).acquire())
                except FileLockTimeout as exc:
                    raise ComposeLockTimeout(
                        "Timed out waiting for the project's compose lock "
                        f"({seconds:.0f}s); another OpenPhysics process is "
                        "writing this project's harness files."
                    ) from exc
                yield
        finally:
            self._compose_lock.release()

    @staticmethod
    def _count_onboard_files(source_items: Sequence[tuple[str, str]]) -> int:
        """Files an onboarding copy is about to write, for the progress total.

        Directories are walked following symlinks, matching what the copy
        itself descends into. The number drives a progress display, so a source
        that vanishes between the count and the copy simply counts short.
        """
        total = 0
        for raw, _policy in source_items:
            src = expand_user(raw)
            if os.path.isdir(src):
                for _dirpath, _dirnames, filenames in os.walk(src, followlinks=True):
                    total += len(filenames)
            elif os.path.exists(src):
                total += 1
        return total

    def _counting_copy2(self, src: Any, dst: Any) -> Any:
        """``shutil.copytree`` copy function that ticks the running import's
        counter once per file."""
        result = shutil.copy2(src, dst)
        self._import_progress_tick()
        return result

    def import_material(
        self,
        source_paths: Sequence[Any] = (),
        share_links: Sequence[Any] = (),
        client_request_id: str | None = None,
    ) -> dict[str, Any]:
        """Copy user-selected files and import chat share links into the project.

        The one intake path, behind the wizard's page-2 list and the
        Literature panel. Each entry in either sequence is a bare string
        (path / URL) or a ``{path|url, build_policy}`` mapping;
        ``build_policy`` defaults to ``do_not_build`` — imported material is
        unvetted until the user says otherwise. Always copies (never moves),
        so the user's originals stay untouched. Every copied root and every
        imported transcript lands one manifest row (surfaced by the wizard
        state-read and the Literature panel) and seeds one ``draft`` target —
        the per-item proposal the user accepts as-is or the Assistant
        refines. A share link whose conversation is already imported reports
        ``duplicate`` instead of importing it again; a link that failed
        earlier is retried, and its success replaces the failed row. Per-item
        failures are isolated: a bad path or a dead link is reported in its
        own row and fails nothing else.

        While the call runs, :meth:`import_progress` names the item being
        copied and counts its files, so a panel can draw the copy as it
        happens; ``client_request_id`` rides that snapshot so a poller can
        tell its own request from another's.

        Returns ``{"files": [...], "skipped": [...], "transcripts": [...]}`` —
        per-item outcomes: what copied, what could not (source path + reason),
        and the per-link transcript verdicts, duplicates included.
        """
        with self._onboarding_lock, self._onboarding_file_lock().acquire():
            self._import_progress_begin(client_request_id)
            try:
                copied, skipped = self._copy_onboard_paths(
                    self._normalize_onboard_items(source_paths, "path")
                )
                fresh_links, duplicates = self._split_known_share_links(
                    self._normalize_onboard_items(share_links, "url")
                )
                transcripts = self._import_share_transcripts(fresh_links)

                for file_entry in copied:
                    self._seed_file_target(file_entry)
                for entry in transcripts:
                    if entry.get("status") == "imported":
                        self._seed_transcript_target(entry)

                if copied:
                    self.store.set_onboarded_files(
                        self.store.get_onboarded_files() + copied
                    )
                if transcripts:
                    # A retried link supersedes its earlier failure row, so the
                    # manifest holds one row per conversation.
                    retried = {
                        str(entry.get("share_url")) for entry in transcripts
                    }
                    kept = [
                        row
                        for row in self.store.get_onboarded_transcripts()
                        if row.get("status") == "imported"
                        or str(row.get("share_url")) not in retried
                    ]
                    self.store.set_onboarded_transcripts(kept + transcripts)
            finally:
                self._import_progress_finish()
            return {
                "files": copied,
                "skipped": skipped,
                "transcripts": transcripts + duplicates,
            }

    def remove_material(self, kind: str, key: str) -> dict[str, Any]:
        """Remove one imported document or transcript from the project.

        The only path that deletes an import, and it is a user gesture on one
        named row: the row's copy under ``openphysics-imports/`` is deleted
        (the transcript directory for a share link; a failed link left
        nothing on disk) and its manifest row is dropped. Nothing else under
        the import folder is touched — the folder itself is never a target, so
        files a user placed there by hand are out of scope.

        The seed target follows the copy only while it is still the untouched
        seed: ``draft``, with no history past its creation and no brief. A
        target that has been edited, transitioned, or dispatched, or that
        holds graph nodes, stays, and only its link to the deleted artifact
        is cleared — a target the user has worked on is theirs, whatever the
        material it started from.

        ``kind`` selects the manifest as in :meth:`set_onboarded_build_policy`:
        ``document`` rows are keyed by ``path``, ``transcript`` rows by
        canonical ``share_url``. Returns ``{kind, key, target}`` with
        ``target`` one of ``deleted`` | ``unlinked`` | ``none``.
        """
        if kind not in ("document", "transcript"):
            raise ValidationError("kind must be 'document' or 'transcript'.")
        key = str(key or "").strip()
        if not key:
            raise ValidationError("key is required.")
        with self._onboarding_lock, self._onboarding_file_lock().acquire():
            if kind == "document":
                rows = self.store.get_onboarded_files()
                matches = [row for row in rows if row.get("path") == key]
            else:
                rows = self.store.get_onboarded_transcripts()
                matches = [row for row in rows if row.get("share_url") == key]
            if not matches:
                raise NotFoundError(f"No imported {kind} matches {key!r}.")
            outcome = "none"
            for row in matches:
                if kind == "document":
                    copy, artifact = row.get("path"), row.get("path")
                else:
                    copy, artifact = row.get("dir"), row.get("transcript")
                self._remove_import_artifact(copy)
                if artifact:
                    released = self._release_seed_target(str(artifact))
                    if released == "deleted" or outcome == "none":
                        outcome = released
            kept = [row for row in rows if row not in matches]
            if kind == "document":
                self.store.set_onboarded_files(kept)
            else:
                self.store.set_onboarded_transcripts(kept)
            self.logger.info(
                "daemon",
                "imported_material_removed",
                "Removed one imported item at the user's request.",
                context={"kind": kind, "key": key, "target": outcome},
            )
            return {"kind": kind, "key": key, "target": outcome}

    def _release_seed_target(self, artifact: str) -> str:
        """Let go of the target(s) seeded for a removed import.

        Every target whose artifact list names ``artifact`` is considered. An
        untouched seed (:meth:`Store.target_is_untouched_seed`) is deleted;
        any other target keeps everything but the reference. A delete the
        store refuses — the target holds graph nodes — falls back to the
        unlink. Returns ``deleted`` when a seed went, ``unlinked`` when only
        references were cleared, ``none`` when no target named the artifact.
        """
        outcome = "none"
        for target in self.store.list_targets():
            artifacts = [str(item) for item in target.get("suggested_artifacts") or []]
            if artifact not in artifacts:
                continue
            target_id = str(target["id"])
            if self.store.target_is_untouched_seed(target_id):
                try:
                    self.store.target_delete(target_id, actor="human")
                    outcome = "deleted"
                    continue
                except OpenPhysicsError:
                    pass  # node-bearing after all: keep it, drop the link
            try:
                self.store.target_update(
                    target_id,
                    actor="human",
                    suggested_artifacts=[a for a in artifacts if a != artifact],
                )
            except OpenPhysicsError as exc:
                self.logger.warning(
                    "daemon",
                    "seed_target_unlink_refused",
                    "A removed import's target kept its artifact reference.",
                    context={"target_id": target_id, "error": str(exc)},
                )
                continue
            if outcome != "deleted":
                outcome = "unlinked"
        return outcome

    def set_onboarded_build_policy(
        self, kind: str, key: str, build_policy: str
    ) -> dict[str, Any]:
        """Flip one onboarded manifest row's build-upon stance post-intake.

        ``kind`` selects the manifest: ``document`` rows are keyed by their
        project-relative ``path``, ``transcript`` rows by canonical
        ``share_url`` (imported rows only — a failed row carries no stance).
        The rewrite preserves every other row key. Agent surfaces that render
        the manifests (``setting.get_wizard_state``) read the store live, so
        the flip is visible on their next call. Returns the updated row.
        """
        if kind not in ("document", "transcript"):
            raise ValidationError("kind must be 'document' or 'transcript'.")
        if build_policy not in ("buildable", "do_not_build"):
            raise ValidationError(
                "build_policy must be 'buildable' or 'do_not_build'."
            )
        key = str(key or "").strip()
        if not key:
            raise ValidationError("key is required.")
        with self._onboarding_lock:
            if kind == "document":
                rows = self.store.get_onboarded_files()
            else:
                rows = self.store.get_onboarded_transcripts()
            updated: dict[str, Any] | None = None
            for row in rows:
                if kind == "document":
                    hit = row.get("path") == key
                else:
                    hit = (
                        row.get("share_url") == key
                        and row.get("status") == "imported"
                    )
                if hit:
                    row["build_policy"] = build_policy
                    updated = row
            if updated is None:
                raise NotFoundError(f"No onboarded {kind} matches {key!r}.")
            if kind == "document":
                self.store.set_onboarded_files(rows)
            else:
                self.store.set_onboarded_transcripts(rows)
            return dict(updated)

    def _split_known_share_links(
        self, share_items: Sequence[tuple[str, str]]
    ) -> tuple[list[tuple[str, str]], list[dict[str, Any]]]:
        """Partition share links into fresh ones and already-imported duplicates.

        Comparison is by canonical URL against the imported-transcripts
        manifest's successful entries. A link that fails canonicalization is
        passed through as fresh so the import path reports it as
        ``unsupported``/``failed`` with its real diagnostic.
        """
        from .chat_import import parse_share_link

        known: dict[str, Mapping[str, Any]] = {}
        for entry in self.store.get_onboarded_transcripts():
            if entry.get("status") == "imported" and entry.get("share_url"):
                known[str(entry["share_url"])] = entry
        fresh: list[tuple[str, str]] = []
        duplicates: list[dict[str, Any]] = []
        for url, policy in share_items:
            canonical: str | None = None
            try:
                canonical = parse_share_link(url).canonical_url
            except Exception:  # noqa: BLE001 - unsupported links go the fresh path
                pass
            prior = known.get(canonical) if canonical else None
            if prior is None:
                fresh.append((url, policy))
            else:
                # The row reports the conversation as it stands, so it carries
                # the stance the prior import holds, not the one this call sent.
                duplicates.append(
                    {
                        "share_url": canonical,
                        "input_url": url,
                        "build_policy": prior.get("build_policy") or "do_not_build",
                        "status": "duplicate",
                        "title": prior.get("title"),
                        "error": "This conversation is already imported.",
                    }
                )
        return fresh, duplicates

    @staticmethod
    def _normalize_onboard_items(items: Sequence[Any], key: str) -> list[tuple[str, str]]:
        """Coerce onboarding entries to ``(value, build_policy)`` pairs.

        Accepts bare strings and ``{key, build_policy}`` mappings; anything
        else is dropped. An absent or unrecognized policy falls back to
        ``do_not_build`` — the safe default for unvetted onboarded material.
        """
        pairs: list[tuple[str, str]] = []
        for item in items or []:
            if isinstance(item, Mapping):
                value = str(item.get(key) or "")
                policy = item.get("build_policy")
            else:
                value = str(item or "")
                policy = None
            if not value.strip():
                continue
            if policy not in ("buildable", "do_not_build"):
                policy = "do_not_build"
            pairs.append((value, policy))
        return pairs

    def prefetch_share_link(self, url: str) -> dict[str, Any]:
        """Fetch-on-add for a Literature panel share-link row.

        Delegates to the process-wide prefetch cache — single-flight per
        canonical URL (an import arriving mid-fetch joins it), TTL-evicted —
        and returns the row verdict payload.
        """
        from .chat_import.prefetch import shared_prefetch_cache

        return shared_prefetch_cache.prefetch(url).to_payload()

    def _copy_onboard_paths(
        self, source_items: Sequence[tuple[str, str]]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Copy files/dirs into the import folder.

        Returns ``(copied, skipped)``: ``{path, build_policy}`` rows for what
        landed (project-relative), and ``{path, error}`` rows (source path)
        for what did not, so a user-gesture caller can report per-item
        failures instead of a silently short list.
        """
        from .capabilities.base import inspection_reason

        cleaned = [(raw, policy) for raw, policy in (source_items or []) if raw.strip()]
        if not cleaned:
            return [], []
        import_root = self.paths.root / "openphysics-imports"
        try:
            import_root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            error = (
                f"The import destination {import_root.name!r} could not be accessed "
                f"({inspection_reason(exc)})."
            )
            return [], [{"path": raw, "error": error} for raw, _ in cleaned]
        relative: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        copied_sources: list[str] = []
        # ``transcripts/`` is the share-import root; a user folder of that
        # name must not claim it.
        used_names: set[str] = {"transcripts"}
        for raw, build_policy in cleaned:
            src = expand_user(raw)
            name = src.name
            self._import_progress_item(
                path=raw, total=self._count_onboard_files([(raw, build_policy)])
            )
            # Paths with no usable basename ("", ".", "..") would resolve the
            # destination to the import root itself and dump the source's
            # contents directly into it.
            if name in ("", ".", ".."):
                skipped.append({"path": raw, "error": "path has no usable basename"})
                continue
            found = path_kind(src)
            if found.error is not None:
                skipped.append({
                    "path": raw,
                    "error": f"The source path could not be accessed ({inspection_reason(found.error)}).",
                })
                continue
            if not found.exists:
                skipped.append({"path": raw, "error": "path does not exist"})
                continue
            # Disambiguate basename collisions so a second "notes.md" from a
            # different directory cannot clobber the first (or duplicate it in
            # the manifest) — checked against both this batch and whatever
            # earlier imports already placed in the folder. The on-disk check
            # must see broken symlinks too (``exists()`` follows links), else
            # the copy would write through the link's target.
            dest_name = name
            counter = 1
            dest = import_root / dest_name
            held = path_kind(dest, follow_symlinks=False)
            while held.error is None and (
                dest_name in used_names or held.exists
            ):
                stem, suffix = Path(name).stem, Path(name).suffix
                dest_name = f"{stem}-{counter}{suffix}"
                counter += 1
                dest = import_root / dest_name
                held = path_kind(dest, follow_symlinks=False)
            if held.error is not None:
                skipped.append({
                    "path": raw,
                    "error": (
                        f"The import destination {dest.relative_to(self.paths.root).as_posix()!r} "
                        f"could not be accessed ({inspection_reason(held.error)})."
                    ),
                })
                continue
            try:
                if found.is_dir:
                    shutil.copytree(
                        src,
                        dest,
                        dirs_exist_ok=True,
                        copy_function=self._counting_copy2,
                    )
                else:
                    shutil.copy2(src, dest)
                    self._import_progress_tick()
            except OSError as exc:
                # Roll back the partial copy so the name is not half-taken:
                # a stray tree would consume the basename forever and sit in
                # the agent-readable folder unlisted and unseeded.
                try:
                    if os.path.isdir(dest) and not os.path.islink(dest):
                        shutil.rmtree(dest, ignore_errors=True)
                    else:
                        dest.unlink(missing_ok=True)
                except OSError:
                    pass
                failed_path = Path(exc.filename) if exc.filename is not None else src
                if failed_path.is_relative_to(dest):
                    error = (
                        f"The import destination {failed_path.relative_to(self.paths.root).as_posix()!r} "
                        f"could not be accessed ({inspection_reason(exc)})."
                    )
                else:
                    error = f"The source path could not be accessed ({inspection_reason(exc)})."
                skipped.append({"path": raw, "error": error})
                continue
            used_names.add(dest_name)
            relative.append(
                {
                    # Born-with portable identity for the copied root: the
                    # `imported_material` unit family travels under it
                    # (`contracts/sharing.md`), and the path it was copied to is
                    # a local fact the receiving side may rename.
                    "import_id": new_uid("imp"),
                    "path": dest.relative_to(self.paths.root).as_posix(),
                    "build_policy": build_policy,
                }
            )
            copied_sources.append(str(src))
        if copied_sources:
            # Audit trail: an import stages arbitrary host files into the
            # agent-readable import folder. The destination manifest keeps only
            # basenames, so record the source paths here — a confused-caller copy
            # of sensitive files (credentials, keys) is then visible in the log.
            self.logger.info(
                "daemon",
                "onboard_paths_copied",
                "Copied onboarding source files into the import folder.",
                context={
                    "sources": copied_sources,
                    "project_root": str(self.paths.root),
                },
            )
        return relative, skipped

    def _import_share_transcripts(
        self, share_items: Sequence[tuple[str, str]]
    ) -> list[dict[str, Any]]:
        """Import each share link into ``openphysics-imports/transcripts/``.

        Payloads come from the prefetch cache when the caller fetched on add
        (joining an in-flight fetch when it committed mid-prefetch) and are
        fetched here otherwise. Each link lands one manifest entry — failures
        included, with ``status`` ``failed``/``unsupported`` — so the panels
        and the Assistant see what imported and what did not.
        """
        from .chat_import import (
            SOURCE_LABELS,
            ChatImportError,
            UnsupportedSourceError,
            normalize_conversation,
            parse_share_link,
            render_markdown,
            slug_for_title,
        )
        from .chat_import.prefetch import shared_prefetch_cache

        cleaned = [(url, policy) for url, policy in (share_items or []) if url.strip()]
        if not cleaned:
            return []
        transcripts_root = self.paths.root / "openphysics-imports" / "transcripts"
        entries: list[dict[str, Any]] = []
        used_slugs: set[str] = set()
        seen_canonical: set[str] = set()
        for url, build_policy in cleaned:
            # ``input_url`` survives canonicalization so a caller holding the
            # as-typed URL (the panel's staged rows) can match its outcome.
            entry: dict[str, Any] = {
                # Born-with portable identity for this manifest row, minted
                # before the fetch so a failed row carries one too; the
                # `imported_material` family publishes only the rows that
                # imported.
                "import_id": new_uid("imp"),
                "share_url": url,
                "input_url": url,
                "build_policy": build_policy,
            }
            self._import_progress_item(url=url)
            try:
                link = parse_share_link(url)
                if link.canonical_url in seen_canonical:
                    continue  # the same conversation pasted twice
                seen_canonical.add(link.canonical_url)
                entry["share_url"] = link.canonical_url
                entry["source"] = link.source

                fetched = shared_prefetch_cache.get_fetched(url)
                document = normalize_conversation(
                    source=link.source,
                    share_url=link.canonical_url,
                    title=fetched.title,
                    payload=fetched.payload,
                )
                markdown = render_markdown(document, fetched_at=fetched.fetched_at)

                slug = slug_for_title(fetched.title)
                # Slug collisions are checked against this batch and against
                # transcript dirs already on disk from earlier imports. Broken
                # symlinks count as taken (``exists()`` follows links).
                deduped = slug
                counter = 1
                while (
                    deduped in used_slugs
                    or (transcripts_root / deduped).is_symlink()
                    or (transcripts_root / deduped).exists()
                ):
                    deduped = f"{slug}-{counter}"
                    counter += 1
                used_slugs.add(deduped)
                target_dir = transcripts_root / deduped
                target_dir.mkdir(parents=True, exist_ok=True)

                raw_bytes = json.dumps(
                    fetched.payload, ensure_ascii=False, indent=2
                ).encode("utf-8")
                (target_dir / "raw.json").write_bytes(raw_bytes)
                (target_dir / "transcript.md").write_text(markdown, encoding="utf-8")
                import_meta = {
                    "schema_version": 1,
                    "share_url": link.canonical_url,
                    "source": link.source,
                    "source_label": SOURCE_LABELS.get(link.source, link.source),
                    "title": fetched.title,
                    "fetched_at": fetched.fetched_at,
                    "raw_sha256": hashlib.sha256(raw_bytes).hexdigest(),
                    "turn_count": len(document.turns),
                    "omitted_count": document.omitted_count,
                }
                (target_dir / "import.json").write_text(
                    json.dumps(import_meta, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                rel_dir = target_dir.relative_to(self.paths.root).as_posix()
                entry.update(
                    {
                        "status": "imported",
                        "title": fetched.title,
                        "dir": rel_dir,
                        "transcript": f"{rel_dir}/transcript.md",
                        "raw": f"{rel_dir}/raw.json",
                    }
                )
            except UnsupportedSourceError as exc:
                entry["status"] = "unsupported"
                entry["error"] = str(exc)
            except ChatImportError as exc:
                entry["status"] = "failed"
                entry["error"] = str(exc)
            except Exception as exc:  # noqa: BLE001 - per-link isolation
                entry["status"] = "failed"
                entry["error"] = f"import failed: {exc}"
            entries.append(entry)
        return entries

    def _remove_import_artifact(self, relative: Any) -> None:
        """Delete one manifest-listed copy under the import folder.

        Containment: manifest paths are backend-written, but only a path that
        still resolves strictly inside ``openphysics-imports/`` is touched —
        a row edited or replaced by anything else cannot steer a delete
        elsewhere, and the import root itself is never a valid target.
        """
        if not relative:
            return
        import_root = (self.paths.root / "openphysics-imports").resolve(strict=False)
        path = (self.paths.root / str(relative)).resolve(strict=False)
        if import_root not in path.parents:
            return
        try:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
        except OSError:
            pass

    def _seed_file_target(self, entry: Mapping[str, Any]) -> dict[str, Any]:
        """Seed one ``draft`` target to integrate one imported root.

        Per-item seeds: the label carries the basename so the page-2 board reads
        as a work list. The seed is a proposal — ``draft`` until the user
        accepts it — and carries a deliverable so acceptance needs no edit.
        The Assistant may refine or split a seed after reading the material,
        but the seed is written for the Author it may be dispatched to as-is:
        what to carry forward, and — under a ``do_not_build`` policy — that
        the material guides and never supports. Returns the created target.
        """
        relative_path = str(entry.get("path") or "")
        # A missing or unrecognized policy is do_not_build, matching
        # _normalize_onboard_items — the safe direction.
        if entry.get("build_policy") != "buildable":
            instruction = (
                "Integrate this onboarded source material (this target's "
                "artifact) into the research graph. It is marked "
                "`[do not build upon]`: treat it as a guide, never as a source "
                "— re-derive from the graph, registered literature, or first "
                "principles every result you carry into a prenode, and cite "
                "nothing in it as support."
            )
        else:
            instruction = (
                "Integrate this onboarded source material (this target's "
                "artifact) into the research graph: read it and carry its "
                "physics content forward as prenodes, each with its derivation."
            )
        return self.store.target_create(
            label=f"Integrate onboarded material: {Path(relative_path).name}",
            type="essential",
            deliverables=[
                "Prenodes for each result in this material worth carrying "
                "into the graph, each with its derivation."
            ],
            suggested_artifacts=[relative_path],
            one_off_instructions=[instruction],
            state="draft",
            actor="human",
        )

    def _seed_transcript_target(self, entry: Mapping[str, Any]) -> dict[str, Any]:
        """Seed one ``draft`` review target for one imported transcript."""
        title = str(entry.get("title") or "imported conversation")
        if len(title) > 64:
            title = title[:63].rstrip() + "…"
        # A missing or unrecognized policy is do_not_build, matching
        # _normalize_onboard_items — the safe direction.
        if entry.get("build_policy") != "buildable":
            instruction = (
                "Review this imported chat transcript (this target's "
                "artifact). It is marked `[do not build upon]`: treat it as a "
                "guide to what was attempted, never as a source — re-derive "
                "from the graph, registered literature, or first principles "
                "every result you carry into a prenode, and cite nothing in it "
                "as support. Name in your report the threads worth a follow-up "
                "target. The full provider payload sits in raw.json beside the "
                "transcript."
            )
        else:
            instruction = (
                "Review this imported chat transcript (this target's "
                "artifact): identify the physics it establishes and carry each "
                "result forward as a prenode with its derivation; name in your "
                "report the threads worth a follow-up target. The full provider "
                "payload sits in raw.json beside the transcript."
            )
        return self.store.target_create(
            label=f"Review transcript: {title}",
            type="essential",
            deliverables=[
                "Prenodes for the physics this conversation establishes, each "
                "with its derivation, and a report naming the threads worth a "
                "follow-up target."
            ],
            suggested_artifacts=[str(entry.get("transcript"))],
            one_off_instructions=[instruction],
            state="draft",
            actor="human",
        )

    def on_main_identity(
        self,
        *,
        session_id: str | None = None,
        role_set: str | None = None,
        cwd: str | None = None,
        occurred_at: str | None = None,
    ) -> dict[str, Any]:
        """Record a main thread's identity from its ``workflow.get_status``
        ``role_set`` argument (band-3 main-thread Layer-1). Born-certain
        ``session_id`` → ``role_set`` on ``agent_sessions``; latest wins.
        ``cwd`` is the workspace the hook resolved the daemon from (recovers the
        workspace Codex's global MCP server loses); not persisted here."""
        _ = cwd
        if not session_id or not role_set:
            return {"ok": True, "bound": False, "reason": "missing session_id or role_set"}
        self.store.bind_main_session_role(
            session_id=session_id, role_set=role_set, started_at=occurred_at
        )
        return {"ok": True, "bound": True, "session_id": session_id, "role_set": role_set}

    def on_turn_start(
        self, *, session_id: str | None = None, occurred_at: str | None = None
    ) -> dict[str, Any]:
        """Main-thread turn-start (liveness ON; best-effort). Marks the
        thread running so the agent-presence indicator lights up; identity may
        still be unattributed until the first ``workflow.get_status``."""
        if not session_id:
            return {"ok": True, "running": False, "reason": "missing session_id"}
        self.store.mark_turn_running(session_id=session_id, started_at=occurred_at)
        return {"ok": True, "running": True, "session_id": session_id}

    def on_turn_end(self, *, session_id: str | None = None) -> dict[str, Any]:
        """Main-thread turn-end (liveness OFF; best-effort).

        Also the daemon's turn-scale completion fallback: every ``inflight``
        target its record already settles is reconciled here
        (:meth:`_reconcile_inflight_targets`). A lost SubagentStop then costs at
        most one turn of latency instead of waiting for the next
        main-orchestrator ``get_status``, and this receipt carries no
        per-subagent attribution, so no envelope drift can break it. Cheap: a
        single ``inflight`` read when nothing is pending.
        """
        if not session_id:
            return {"ok": True, "running": False, "reason": "missing session_id"}
        self.store.mark_turn_idle(session_id=session_id)
        self._reconcile_inflight_targets()
        return {"ok": True, "running": False, "session_id": session_id}

    def on_subagent_stop(
        self,
        *,
        subagent_session_id: str | None = None,
        target_id: str | None = None,
        brief_id: str | None = None,
        role_set: str | None = None,
        round: int | None = None,
    ) -> dict[str, Any]:
        """Daemon-validated transition on harness-side SubagentStop.

        The harness-side hook is an advisory notification; the daemon
        decides whether a transition is warranted by reading committed DB
        state (brief rows, report rows, target state).

        Returns ``{ok, transitioned, target_id?, new_state?, reason?}``.

        The ``subagent_session_id``-only attribution path resolves the active
        brief from the durable binding on ``agent_sessions`` (established at the
        subagent's ``comm.get_brief``), so the daemon sees it even when it runs
        in a separate process from the MCP server, closing the cross-process
        gap. Explicit ``brief_id`` / ``target_id``
        in the envelope still take precedence; absent both, the call falls
        through with ``transitioned: false``.

        An id that names a *main* thread is the envelope's parent hint, not the
        stopping subagent (Claude Code fires SubagentStop on the parent, where
        ``session_id`` is the parent's). It is dropped as an attribution key and
        kept only as receipt scope. Every receipt is logged with its outcome
        (:meth:`_log_subagent_stop`) — the caller discards the response, so the
        log is the only record that a stop arrived at all.
        """
        from .workflow.transitions import inflight_to_blocked, inflight_to_completed

        receipt: dict[str, Any] = {
            "subagent_session_id": subagent_session_id,
            "target_id": target_id,
            "brief_id": brief_id,
            "role_set": role_set,
            "round": round,
        }
        if subagent_session_id is not None and self.store.is_main_session(
            subagent_session_id
        ):
            receipt["parent_session_id"] = receipt.pop("subagent_session_id")
            subagent_session_id = None
        resolved = self._resolve_target_for_stop(
            subagent_session_id=subagent_session_id,
            target_id=target_id,
            brief_id=brief_id,
            role_set=role_set,
            round=round,
        )
        # The subagent has stopped: close its binding window after resolution so
        # its bound interval bounds attribution. Scoped in the store to rows that
        # hold an open binding, so this reaches only a genuine subagent.
        if subagent_session_id is not None:
            receipt["binding_closed"] = self.store.clear_active_brief(
                session_id=subagent_session_id
            )
        if resolved is None:
            return self._log_subagent_stop(
                receipt,
                {
                    "ok": True,
                    "transitioned": False,
                    "reason": "no target attribution from envelope",
                },
            )
        resolved_target_id, resolved_brief = resolved
        try:
            target = self.store.target_get(resolved_target_id)
        except Exception:
            return self._log_subagent_stop(
                receipt,
                {
                    "ok": True,
                    "transitioned": False,
                    "target_id": resolved_target_id,
                    "reason": f"target {resolved_target_id!r} not found",
                },
            )
        if target["state"] != "inflight":
            return self._log_subagent_stop(
                receipt,
                {
                    "ok": True,
                    "transitioned": False,
                    "target_id": resolved_target_id,
                    "reason": f"target state {target['state']!r} not inflight",
                },
            )
        verdict, reason, reads_closed = self._terminal_verdict_for_target(
            resolved_target_id, resolved_brief
        )
        if verdict is None:
            self._log_completion_refusal(
                resolved_target_id,
                reason,
                reads_closed=reads_closed,
                source="subagent_stop",
            )
            return self._log_subagent_stop(
                receipt,
                {
                    "ok": True,
                    "transitioned": False,
                    "target_id": resolved_target_id,
                    "reason": reason,
                },
            )
        # Best-effort applies: the reconciliation on the orchestrator's
        # get_status computes the same verdict from the same record, so the
        # hook can lose the write race — an advisory envelope answers
        # `transitioned: false`, never an error.
        if verdict == "blocked":
            transitioned = self._best_effort_transition(
                inflight_to_blocked, resolved_target_id, actor="system", reason=reason
            )
            return self._log_subagent_stop(
                receipt,
                {
                    "ok": True,
                    "transitioned": transitioned,
                    "target_id": resolved_target_id,
                    **(
                        {"new_state": "blocked"}
                        if transitioned
                        else {"reason": "target moved on before the stop landed"}
                    ),
                },
            )
        transitioned = self._best_effort_transition(
            inflight_to_completed, resolved_target_id, actor="system"
        )
        if transitioned:
            # Tag the round commit made by the MCP process (its SHA is stamped
            # on the author report) with the target-completion milestone.
            self._tag_completed_target(resolved_target_id)
            return self._log_subagent_stop(
                receipt,
                {
                    "ok": True,
                    "transitioned": True,
                    "target_id": resolved_target_id,
                    "new_state": "completed",
                },
            )
        return self._log_subagent_stop(
            receipt,
            {
                "ok": True,
                "transitioned": False,
                "target_id": resolved_target_id,
                "reason": "target moved on before the stop landed",
            },
        )

    def _log_subagent_stop(
        self, receipt: dict[str, Any], result: dict[str, Any]
    ) -> dict[str, Any]:
        """Record one ``/subagent/stop`` receipt with its outcome; return ``result``.

        The hook ignores the response and exits 0, so this row is the only
        evidence that a stop arrived and what the daemon decided with it. The two
        refusals additionally warn: they are the shapes a silent delivery or
        envelope regression takes, and each carries its own event id as the
        operator's log-grep handle. Deduped per session so a harness that keeps
        posting the same unusable envelope reports once, not every turn.
        """
        parent_session_id = receipt.get("parent_session_id")
        context = {key: value for key, value in receipt.items() if value is not None}
        context.update({key: value for key, value in result.items() if key != "ok"})
        self.logger.info(
            "service.attribution",
            "subagent_stop_receipt",
            "SubagentStop notification received; outcome recorded in context.",
            context=context,
        )
        if parent_session_id is not None:
            self.logger.degraded(
                "warning",
                "service.attribution",
                "subagent_stop_parent_id",
                "SubagentStop envelope named a main thread as the stopping "
                "subagent; used as the parent hint only. The harness envelope "
                "carries the subagent under a key this hook does not read.",
                context=context,
                dedupe_key={"session": parent_session_id},
            )
        if not result.get("transitioned") and result.get("target_id") is None:
            self.logger.degraded(
                "warning",
                "service.attribution",
                "subagent_stop_unattributed",
                "SubagentStop notification resolved to no target; the stop "
                "changed nothing. Target completion falls back to the inflight "
                "reconciliation (turn-end, daemon startup, and the slow timer).",
                context=context,
                dedupe_key={
                    "session": receipt.get("subagent_session_id")
                    or parent_session_id,
                    "brief": receipt.get("brief_id"),
                    "target": receipt.get("target_id"),
                },
            )
        return result

    def _resolve_target_for_stop(
        self,
        *,
        subagent_session_id: str | None,
        target_id: str | None,
        brief_id: str | None,
        role_set: str | None = None,
        round: int | None = None,
    ) -> tuple[str, dict[str, Any] | None] | None:
        if brief_id:
            try:
                brief = self.store.get_communication(brief_id)
            except Exception:
                if target_id:
                    return target_id, None
                return None
            brief_target = brief.get("target_id")
            if brief_target:
                return brief_target, brief
            if target_id:
                return target_id, brief
            return None
        if target_id and role_set is not None and round is not None:
            # Scope to the target's current revision (via the brief surface): after
            # a revision bump reusing a round number, two briefs share (target_id,
            # role_set, round) and differ only by revision — resolving the prior
            # revision's brief would route the stop decision off a stale report on
            # the composite-envelope path. The current revision names
            # the in-flight loop.
            try:
                briefs = self.current_target_revision_briefs(target_id)
            except Exception:
                briefs = []
            for row in briefs:
                if row.get("role_set") == role_set and row.get("round") == round:
                    return target_id, row
            return target_id, None
        if subagent_session_id:
            active = self.get_active_brief(subagent_session_id)
            if active and active.get("target_id"):
                return active["target_id"], active
        if target_id:
            return target_id, None
        return None

    def current_target_revision_briefs(
        self, target_id: str
    ) -> list[dict[str, Any]]:
        """Briefs of the target's current target-revision only.

        Thin wrapper over the store choke point
        (:meth:`store.current_revision_communications`), which resolves the current
        revision and filters in one NULL-safe SQL statement. Use this — not
        ``list_communications(kind='brief', target_id=...)`` — for any dispatch or
        completion decision: a prior-revision brief left behind by a bumping edit
        (which bumps the target-revision while a brief may still be open and
        unreported) must not leak into the current revision's decisions. To correlate one known
        brief to its report, use :meth:`_report_for_brief` instead — that match is
        on the globally-unique ``brief_id`` FK and is target-revision-agnostic by
        construction. The read is the whole revision.
        """
        return self.store.current_revision_communications(
            target_id=target_id, kind="brief"
        )

    def current_target_revision_reports(
        self, target_id: str
    ) -> list[dict[str, Any]]:
        """Reports of the target's current target-revision only.

        The report-side companion to :meth:`current_target_revision_briefs`; same
        store choke point and target-revision-boundary scope. Rows come back rowid
        ascending, so the last element is the most recently written report of the
        current revision in this workspace. The loop orders that history by
        round and portable report fields in :meth:`_loop_reports`.
        """
        return self.store.current_revision_communications(
            target_id=target_id, kind="report"
        )

    def _report_for_brief(
        self, brief: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        """The report answering one specific brief, matched on the ``brief_id`` FK.

        Target-revision-agnostic by construction: a ``brief_id`` is globally unique,
        so a prior-revision report can never carry this brief's id — the correlation
        already isolates the brief's own revision without a revision filter (adding
        one here would be redundant, and wrong if it scoped to the *current* revision
        while inspecting a prior-revision brief). This is the FK-reader class; the
        enumerating reads (:meth:`current_target_revision_briefs` /
        :meth:`current_target_revision_reports`) are the ones that carry the scope.
        Returns ``None`` when no report references this brief yet (an open brief).

        An **abandoned** brief answers ``None`` outright, before the correlation
        runs: a zombie subagent's late report names the abandoned ``brief_id``,
        and the loop must read that lineage as absent rather than accept the
        report as the round's closing word — the literal scenario the abandon
        marker exists for.
        """
        if brief is None:
            return None
        brief_id = brief.get("id")
        target_id = brief.get("target_id")
        if brief_id is None or target_id is None:
            return None
        if self.store.brief_is_abandoned(brief_id):
            return None
        return self.store.report_for_brief(str(brief_id))

    def _report_is_incomplete(self, report: dict[str, Any]) -> bool:
        payload = report.get("payload")
        return isinstance(payload, dict) and payload.get("incomplete") is True

    def _report_is_blocked(self, report: dict[str, Any]) -> bool:
        payload = report.get("payload")
        return isinstance(payload, dict) and payload.get("blocked") is True

    def _latest_current_target_revision_report(
        self, target_id: str
    ) -> dict[str, Any] | None:
        """The most recent report of the target's current target-revision, of any
        role set.

        It is not the loop's closing report, which passes over an Analyst's
        report and a bystander's (:meth:`_closing_report`). Scoped to the
        current revision so a prior-revision report (a bumped target preserves
        its earlier revisions' reports) does not stand in for the current one.
        Returns ``None`` when the current revision has no report.
        """
        with self.store.read_transaction() as conn:
            loop = self._review_history(conn, self.store.target_get(target_id, conn=conn))
            return max(loop.reports, key=loop.report_order, default=None)

    def _tag_completed_target(self, target_id: str) -> None:
        """Tag the target-completion milestone on the round commit the MCP process
        already made. The commit SHA is stamped on an author
        report's ``payload_json.git_commit``; find the newest current-revision
        author report carrying one and tag its commit ``target/<hexid>.<rev>``.
        Best-effort: no author SHA (round commit was skipped / git disabled) → no
        tag; a git failure never affects the completion transition."""
        try:
            from .capabilities.git import tag_commit
            from .project import target_dir_id

            if not self._git_enabled():
                return
            # The round commit SHA is stamped on the author report only (critics
            # never get one), so the newest report carrying git_commit is the one to
            # tag — no role-set resolution needed (and a stored role_set may not
            # resolve to a current staff member).
            reports = reversed(self._loop_reports(target_id))
            sha = None
            revision = 0
            for report in reports:
                candidate = (report.get("payload") or {}).get("git_commit")
                if candidate:
                    sha = candidate
                    revision = int(report.get("revision") or 0)
                    break
            if not sha:
                return
            hexid = target_dir_id(str(target_id))
            tag_commit(self.paths, tag=f"target/{hexid}.{revision}", commit=sha)
        except Exception:
            return

    def _review_off(self, review_off: bool | None = None) -> bool:
        """Whether Critic review is off (:func:`review_is_off`), or the answer a
        caller that already read the setting hands in.

        While it is off a target reads and settles as one that a loop with no
        Critic worked: the readers of "the loop has a Critic" take it from here,
        and which reports are the loop's is read from the declarations as ever.
        """
        if review_off is not None:
            return review_off
        return review_is_off(self.get_settings())

    def _role_set_counts_as_reviewed(self, key: str) -> bool:
        """Whether a report under ``key`` belongs to a loop with a Critic.

        A Critic's role set, or an author's that holds a role some Critic
        reviews (:meth:`_role_set_is_review_loop`: the catalogue's ``reviews``
        declarations, never the staffing, so an author whose Critic is not
        staffed is still reviewed). A key no retained manifest resolves counts
        as reviewed: a loop that cannot be shown to have no Critic is held to
        the review gate, where the unresolved key is itself an unmet condition.
        Kept per key for the composition's epoch (:meth:`_role_set_readings`).
        """
        member = self._role_set_readings().member(key)
        return member is None or member.reviewed

    def _role_set_readings(self, *, conn=None) -> _RoleSetReadings:
        """The readings of the role sets kept for the composition's epoch.

        Taken off the keying spine (:meth:`_role_set_key_spine`) and the roles'
        declarations (the built-in role library), and kept while both are the
        same objects: a composition landing gives the spine a new epoch, and a
        skill-source edit reloads the library; either starts them afresh.
        """
        from .skills import load_builtin_source_library

        spine = self._role_set_key_spine(conn=conn)
        library = load_builtin_source_library()
        readings = self._role_set_readings_memo
        if readings is None or readings.spine is not spine or readings.library is not library:
            readings = _RoleSetReadings(spine=spine, library=library)
            self._role_set_readings_memo = readings
        return readings

    def _loop_reports(self, target_id: str) -> list[dict[str, Any]]:
        """The loop's reports on the target's current revision, oldest first.

        The revision's reports less an abandoned dispatch's
        (:meth:`current_target_revision_reports` excludes that lineage) and an
        Analyst's (:meth:`_analyst_role_set_keys`), which asks about the target
        rather than working its loop. Where one of them is by a reviewed role
        set (:meth:`_role_set_counts_as_reviewed`), those by reviewed role sets
        alone: a Curator's or a Reviewer's report on a target a reviewed loop
        worked is no part of that loop, and only a history with no reviewed
        role set is a loop with no Critic.
        """
        with self.store.read_transaction() as conn:
            target = self.store.target_get(target_id, conn=conn)
            return self._review_history(conn, target).history_reports

    def _brief_works_the_loop(
        self, target_id: str, brief: Mapping[str, Any]
    ) -> bool:
        """Whether a brief the stop envelope singled out is one of the loop's.

        An Analyst's brief is not, and neither is a brief of a role set with no
        Critic on a target whose loop has reports by a reviewed role set
        (:meth:`_loop_reports`). A brief that is not the loop's settles nothing:
        the verdict then reads the target's current revision as a whole, as the
        reconciliation does.
        """
        key = str(brief.get("role_set") or "")
        member = self._role_set_readings().member(key)
        if member and member.analyst:
            return False
        if self._role_set_counts_as_reviewed(key):
            return True
        return not any(
            self._role_set_counts_as_reviewed(str(report.get("role_set") or ""))
            for report in self._loop_reports(target_id)
        )

    def _closing_report(
        self, target_id: str, brief: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        """The report that closed the most recent run for ``target_id``.

        When the envelope singles out a brief, the closing report is *that
        brief's* report (:meth:`_report_for_brief`, FK-correlated,
        revision-agnostic); otherwise it is the newest of the loop's reports
        (:meth:`_loop_reports`), so an Analyst's report closes no loop. One read
        for the verdict, the dispatch row's flags, the blocked-or-incomplete
        serve key, the acceptance tools and the report a resume answers; with
        no brief singled out, whether there is one at all is the first half of
        the reopened reading (:meth:`_target_reopened`).
        """
        if brief is not None:
            return self._report_for_brief(brief)
        reports = self._loop_reports(target_id)
        return reports[-1] if reports else None

    def _completion_conditions(
        self,
        target_id: str,
        brief: dict[str, Any] | None = None,
        *,
        review_off: bool | None = None,
        loop: ReviewLoop | None = None,
        conn: sqlite3.Connection | None = None,
        unapproved: list[str] | None = None,
    ) -> CompletionConditions:
        """What is unmet of the target's completion, every condition at once.

        The conditions, in the order the verdict reads them: a closing report
        exists (:meth:`_closing_report`; with no brief singled out, some brief of
        the current revision has closed as well); no other brief of the target
        is open (:meth:`_target_has_open_briefs`); the closing report was not
        answered by a resume (:meth:`_resume_answered`); it is not blocked; it is
        not incomplete; and, where the loop has a Critic, the review gate. The
        loop has a Critic where the closing report's role set counts as reviewed
        (:meth:`_role_set_counts_as_reviewed`); the gate then needs the role set
        to resolve, the closing report to be the Critic's (grounded in
        ``reviews`` via :meth:`_role_set_is_critic`, so a subagent in the loop
        never self-certifies), and every product of the current revision —
        the open prenodes, the files and directories written under judged
        locations, and the target completion, so an empty round is adjudicated
        too — to carry a standing judgment that counts and clears the effective
        ``verdict_threshold``, whichever Critic cast it
        (:meth:`unapproved_products`). A loop with no Critic has no gate, and
        never completes on its own.

        While Critic review is off (:meth:`_review_off`; ``review_off`` is the
        answer of a caller that already read it) a closing report whose role set
        resolves reads as one of a loop with no Critic: an author's is not unmet
        as the author's, and a Critic's is not held to the review gate. A role
        set that does not resolve is unmet as at any budget.

        A brief the envelope singled out that is not the loop's is read as no
        brief singled out: a brief of an earlier revision (the loop's briefs are
        the current revision's, ``loop.by_id``), so a stop from a subagent
        that worked a superseded revision settles nothing on the revision that
        replaced it, and one :meth:`_brief_works_the_loop` rules out. The
        result carries each unmet condition's code and clause, whether the loop
        has a Critic, whether its Critic's report closed it, and the closing
        report itself.
        """
        if loop is None:
            with self.store.read_transaction() as snapshot:
                target = self.store.target_get(target_id, conn=snapshot)
                return self._completion_conditions(
                    target_id, brief, review_off=review_off, conn=snapshot,
                    loop=self._review_history(snapshot, target, review_off=review_off),
                )
        if brief is not None and (
            brief.get("id") not in loop.by_id
            or not self._brief_works_the_loop(target_id, brief)
        ):
            brief = None
        unmet: list[UnmetCondition] = []
        if loop.contested:
            unmet.append(UnmetCondition("loop_contested", "the review loop needs a person's blessing"))
        closing = (self._report_for_brief(brief) if brief else
                   (loop.history_reports[-1] if loop.history_reports else None))
        if brief is None:
            no_closing_report = closing is None or not self.store.revision_has_answered_brief(target_id=target_id, conn=conn)
        else:
            no_closing_report = closing is None
        if no_closing_report:
            unmet.append(
                UnmetCondition(NO_CLOSING_REPORT, "no closing report")
            )
        if any(brief is None or b["id"] != brief["id"] for b in loop.open):
            unmet.append(
                UnmetCondition(
                    BRIEF_OPEN,
                    "another brief of the target is open",
                )
            )
        has_critic = False
        closed_by_critic = False
        if closing is not None:
            if self._resume_answered(target_id, closing, conn=conn):
                unmet.append(
                    UnmetCondition(
                        RESUME_ANSWERED,
                        "the closing report was answered by a resume",
                    )
                )
            if self._report_is_blocked(closing):
                unmet.append(
                    UnmetCondition(REPORT_BLOCKED, "the closing report is blocked")
                )
            if self._report_is_incomplete(closing):
                unmet.append(
                    UnmetCondition(
                        REPORT_INCOMPLETE,
                        "the closing report is incomplete",
                    )
                )
            role_set = str(closing.get("role_set") or "")
            member = loop.members.get(role_set)
            if member is None:
                has_critic = True
                unmet.append(
                    UnmetCondition(
                        ROLE_SET_UNRESOLVED,
                        f"the closing report's role set {role_set!r} does not "
                        f"resolve to a staff member",
                    )
                )
            else:
                is_critic = member.critic
                closed_by_critic = is_critic
                has_critic = not self._review_off(review_off) and member.reviewed
                if has_critic and not is_critic:
                    unmet.append(
                        UnmetCondition(
                            AUTHOR_CLOSING,
                            "the closing report is the author's, not the Critic's",
                        )
                    )
                elif has_critic:
                    if unapproved is None:
                        unapproved = [r["ref"] for r in self._open_product_approval_rows(
                            target_id, role_set, revision=closing["revision"], conn=conn
                        ) if not r["approved"]]
                    if unapproved:
                        shown = ", ".join(unapproved[:5])
                        more = (
                            f" (+{len(unapproved) - 5} more)"
                            if len(unapproved) > 5
                            else ""
                        )
                        unmet.append(
                            UnmetCondition(
                                UNAPPROVED_PRODUCTS,
                                f"the Critic has not approved every product: "
                                f"{shown}{more}",
                            )
                        )
        return CompletionConditions(
            unmet=tuple(unmet),
            has_critic=has_critic,
            closed_by_critic=closed_by_critic,
            closing=closing,
        )

    def _open_product_approval_rows(
        self,
        target_id: str,
        critic_role_set: str,
        *,
        revision: int | None = None,
        pending_round: int | None = None,
        conn=None,
    ) -> list[dict[str, Any]]:
        """Every product of the target's current revision with the approval facts
        of its standing judgment, whichever Critic cast it, at the effective
        ``verdict_threshold``.

        One enumeration — the open prenodes from the graph, the file and
        directory products from the revision's product-carrying reports and its
        briefs' shared directories, and the target completion — each row
        carrying ``ref``, ``kind``, the live hash, the standing judgment, and
        ``judged`` and ``approved`` derived from it.
        The one seam the point-of-use reads below slice, so the gate, the refusal
        and the notes an agent is handed cannot speak from different sets.
        ``critic_role_set`` selects no row: it names the Critic whose
        ``pending_round`` is closing.
        """
        return self.store.open_product_approval_rows_for_target(
            target_id=target_id,
            critic_role_set=critic_role_set,
            verdict_threshold=self._config_verdict_threshold(),
            revision=(
                self._current_target_revision(target_id)
                if revision is None
                else revision
            ),
            pending_round=pending_round, conn=conn,
        )

    def unapproved_products(
        self, target_id: str, critic_role_set: str
    ) -> list[str]:
        """Refs of the target's current-revision products whose standing
        judgment, whichever Critic cast it, is not APPROVED at the effective
        ``verdict_threshold``.

        The review gate's condition (:meth:`_completion_conditions`), read
        under the closing report's key, which selects no row.
        """
        return [
            row["ref"]
            for row in self._open_product_approval_rows(target_id, critic_role_set)
            if not row["approved"]
        ]

    def unjudged_products(
        self,
        target_id: str,
        critic_role_set: str,
        *,
        revision: int | None = None,
        pending_round: int | None = None,
    ) -> list[str]:
        return [
            row["ref"]
            for row in self.unjudged_product_rows(
                target_id, critic_role_set, revision=revision, pending_round=pending_round
            )
        ]

    def unjudged_product_rows(
        self,
        target_id: str,
        critic_role_set: str,
        *,
        revision: int | None = None,
        pending_round: int | None = None,
    ) -> list[dict[str, Any]]:
        """Rows of the revision's products with no standing
        judgment that counts, whichever Critic cast it — no latest closed-round
        verdict at the product's current content, whatever verdicts it may carry
        at older content. ``pending_round`` is ``critic_role_set``'s round, read
        as closed.

        The never-judged half of :meth:`unapproved_products`, and the half a
        Critic's own closing report can still act on: nothing stands at this
        content, so the refusal asks for a judgment rather than for a verdict
        already cast to be reconsidered.
        """
        return [
            row
            for row in self._open_product_approval_rows(
                target_id,
                critic_role_set,
                revision=revision,
                pending_round=pending_round,
            )
            if not row["judged"]
        ]

    def untouched_failing_open_prenodes(
        self, target_id: str, critic_role_set: str, *, since: str
    ) -> list[str]:
        """Labels of the target's open current-revision prenodes that carry a
        standing failing verdict, whichever Critic cast it, and were neither
        created nor edited at or after ``since``.

        The stale tombstones an Author's round carried forward untouched. Prenode
        scope on purpose: it is the Author's own carried-forward note. It slices
        the product seam, so its meaning moves with ``judged`` — a prenode whose
        failing verdict lapsed through an edit is no longer a failure carried
        forward untouched (work was done on it and the verdict no longer stands)
        and leaves the note, showing on the Author's worklist as lapsed instead.
        Both node timestamps are compared against the boundary, so a prenode this
        round minted (``created_at``) or revised (``updated_at``, which
        ``store_prenode``'s re-emission and every node edit bump) is excluded —
        the note is about what the round did *not* touch.
        """
        return [
            row["label"]
            for row in self._open_product_approval_rows(target_id, critic_role_set)
            if row["kind"] == "prenode"
            and row["judged"]
            and not row["approved"]
            and str(row["created_at"] or "") < since
            and str(row["updated_at"] or "") < since
        ]

    def _terminal_verdict_for_target(
        self,
        target_id: str,
        brief: dict[str, Any] | None,
        *,
        nothing_to_dispatch: bool | None = None,
        conditions: CompletionConditions | None = None,
    ) -> tuple[str | None, str, bool]:
        """The terminal verdict the committed record warrants for ``target_id``.

        Returns ``(verdict, reason, reads_closed)``: ``"completed" | "blocked"``
        when the record carries a terminal verdict, ``None`` when it does not. A
        ``brief`` names the closing brief the stop envelope singled out; ``None``
        reads the target's current revision as a whole.

        The verdict rests on :meth:`_completion_conditions`: ``"blocked"`` where
        the first unmet condition is the blocked closing report, ``"completed"``
        where nothing is unmet and the loop has a Critic, and otherwise ``None``
        with the first unmet condition's clause for its reason. A loop with no
        Critic never completes on its own.

        ``reads_closed`` is the shape that makes a refused verdict worth
        surfacing: no open brief, a complete unblocked closing report from the
        loop's Critic that no resume answered, **and** nothing left for the loop
        to dispatch. The first part alone is the ordinary between-rounds gap — a
        Critic's round report closes and the author's next round is the loop's
        own next move. The stall is the shape where the record also names no next
        dispatch (:meth:`_loop_decision`): every surface reads the
        target as progressing while the verdict declines to settle it on every
        pass. A closing report under an unresolvable role-set key reads as not
        closed. ``nothing_to_dispatch`` supplies the dispatch half for a caller
        that already computed the target's ``next_dispatch``
        (``dispatch_state``); ``None`` reads it here
        (:meth:`_nothing_left_to_dispatch`), and only where the first part holds.
        ``conditions`` supplies the evaluation for a caller that already made it
        for ``target_id`` and ``brief`` (``dispatch_state``, which reads its
        ``completes_by`` from the same one).

        The one place the verdict is decided, so the advisory ``SubagentStop``
        hook (:meth:`on_subagent_stop`) and the reconciliation
        (:meth:`_reconcile_inflight_targets`) cannot drift apart. The target's own
        state is deliberately not read here — each caller carries its own gates.
        """
        if conditions is None:
            conditions = self._completion_conditions(target_id, brief)
        codes = conditions.codes
        reads_closed = (
            bool(conditions.unmet)
            and conditions.closing is not None
            and conditions.closed_by_critic
            and not codes & {BRIEF_OPEN, RESUME_ANSWERED, REPORT_BLOCKED, REPORT_INCOMPLETE}
            and (
                self._nothing_left_to_dispatch(target_id)
                if nothing_to_dispatch is None
                else nothing_to_dispatch
            )
        )
        if conditions.unmet:
            first = conditions.unmet[0]
            if first.code == REPORT_BLOCKED:
                return "blocked", first.clause, reads_closed
            return None, first.clause, reads_closed
        if conditions.has_critic:
            return "completed", "closing report passed the review gate", reads_closed
        # The verdict's reason for a loop with no Critic.
        return None, "the loop has no Critic", reads_closed

    def _log_completion_refusal(
        self,
        target_id: str,
        reason: str,
        *,
        reads_closed: bool,
        source: str,
    ) -> None:
        """Record the gate's refusal of a loop whose record reads closed
        (``reads_closed``, as :meth:`_terminal_verdict_for_target` decided it);
        ordinary mid-loop refusals stay quiet.

        Deduped per (target, reason): the refusal is re-derived on every stop and
        every reconciliation pass, and one stalled target would otherwise write a
        row per turn for as long as it lives.
        """
        if not reads_closed:
            return
        self.logger.degraded(
            "warning",
            "workflow",
            "completion_refused",
            "The completion gate refused a target whose review loop reads "
            "closed; it stays inflight until the blocking condition clears.",
            context={"target_id": target_id, "reason": reason, "source": source},
            dedupe_key={"target": target_id, "reason": reason},
        )

    # States a target's result may be accepted from (non-terminal, non-blocked).
    # `blocked` has its own human-gated path (:meth:`accept_blocked`).
    _ACCEPTABLE_STATES = ("inflight", "ready", "queued")

    def accept_incomplete_report(
        self, target_id: str, *, reason: str, actor: str = "agent"
    ) -> dict[str, Any]:
        """Accept the remainder of an incomplete closing report: the target completes.

        It overrides the closing report's unchecked items and nothing else: the
        target completes where its closing report is incomplete and
        :meth:`_completion_conditions` finds nothing else unmet, through the
        acceptance edge of its state (``inflight``/``ready``/``queued →
        completed``), with ``reason`` recorded under ``actor``. A closing report
        that is complete, blocked or missing is refused as no incomplete report;
        otherwise the refusal names every other unmet condition, and a target in
        a state with no acceptance edge is refused by its state. An already
        completed target is refused first; then an agent is refused unless the
        effective ``workflow.auto_target`` delegates the decision
        (:meth:`_require_delegated_lifecycle_commitment`). The conditions are
        the same for every actor.
        """
        target = self.store.target_get(target_id)
        state = target["state"]
        label = str(target.get("label") or "")
        if state == "completed":
            raise ValidationError(self._already_completed_message(label))
        self._require_delegated_lifecycle_commitment(actor, completion=True)
        conditions = self._completion_conditions(target_id)
        codes = conditions.codes
        if NO_CLOSING_REPORT in codes or REPORT_BLOCKED in codes or (
            REPORT_INCOMPLETE not in codes
        ):
            # The conditions' order puts a missing closing report before a
            # blocked one, so the first of the two is the clause.
            clause = next(
                (
                    c.clause
                    for c in conditions.unmet
                    if c.code in (NO_CLOSING_REPORT, REPORT_BLOCKED)
                ),
                "the closing report is complete",
            )
            raise ValidationError(
                f"target '{label}' has no incomplete closing report to accept: {clause}."
            )
        clauses = [
            condition.clause
            for condition in conditions.unmet
            if condition.code != REPORT_INCOMPLETE
        ]
        if state not in self._ACCEPTABLE_STATES:
            clauses.append(self._state_clause(state))
        if clauses:
            raise ValidationError(self._cannot_complete_message(label, clauses))
        return self._complete_accepted_target(target_id, state, actor=actor, reason=reason)

    @staticmethod
    def _already_completed_message(label: str) -> str:
        return f"target '{label}' is already completed."

    @staticmethod
    def _state_clause(state: str) -> str:
        return f"the target is {state}"

    @staticmethod
    def _cannot_complete_message(label: str, clauses: Sequence[str]) -> str:
        return f"target '{label}' cannot be completed: {'; '.join(clauses)}."

    def agent_complete_target(
        self, target_id: str, *, reason: str, actor: str = "agent"
    ) -> dict[str, Any]:
        """``target.complete``: an agent completes a target.

        An already completed target is refused first. Then, unless the effective
        ``workflow.auto_target`` delegates the decision, the agent is refused
        (:meth:`_require_delegated_lifecycle_commitment`): the completion is the
        user's, through the dashboard's mark-completed action. Under the setting
        it completes any target that is not completed, as that action does
        (``hand_complete``), another brief open or not; no condition of
        completion is read. The round's commit is tagged as a completion's is,
        ``reason`` is recorded under ``actor``, and the ``target_completed:<id>``
        confirm-done item is raised and not acknowledged: it stays the user's.
        """
        from .workflow.transitions import hand_complete

        target = self.store.target_get(target_id)
        state = target["state"]
        label = str(target.get("label") or "")
        if state == "completed":
            raise ValidationError(self._already_completed_message(label))
        self._require_delegated_lifecycle_commitment(actor, completion=True)
        outcome = hand_complete.apply(
            self.store, target_id, from_state=state, actor=actor, reason=reason
        )
        self._tag_completed_target(target_id)
        return outcome

    def _complete_accepted_target(
        self, target_id: str, state: str, *, actor: str, reason: str
    ) -> dict[str, Any]:
        """Apply the ``<state> → completed`` acceptance edge + tag the round commit.

        Resolves the edge matching the target's actual current state (the acceptance
        tools call the module's ``apply`` directly, bypassing the requestable-edge
        dispatcher — the edge is SYSTEM_OWNED to stay off ``target.transition``)."""
        from .workflow.transitions import _MODULE_BY_EDGE

        module = _MODULE_BY_EDGE[(state, "completed")]
        outcome = module.apply(self.store, target_id, actor=actor, reason=reason)
        # Auto-commit: an accepted completion also tags the round commit.
        self._tag_completed_target(target_id)
        return outcome

    def _require_delegated_lifecycle_commitment(
        self, actor: str, *, completion: bool = False
    ) -> None:
        """Refuse an agent's lifecycle decision the setting does not delegate.

        Resuming a settled target, accepting a blocked result, completing a
        target and accepting an incomplete report's remainder are the user's
        decisions, committed in the dashboard. An agent commits one only while
        the effective ``workflow.auto_target`` setting delegates them, the same
        gate the ``draft → ready`` promotion edge reads
        (:meth:`target_transition`). ``completion`` picks the refusal's sentence:
        the two completions' (:meth:`agent_complete_target`,
        :meth:`accept_incomplete_report`), or the resume's and the blocked
        acceptance's. A human actor passes.
        """
        if actor == "human":
            return
        if effective_workflow_flag(self.get_settings(), "auto_target"):
            return
        if completion:
            raise ValidationError(
                # The refusal of target.complete and target.accept_incomplete with the setting off.
                "completing a target or accepting an incomplete report's remainder "
                "is the user's decision: it is committable by agents only under the "
                "effective workflow.auto_target setting (or workflow.full_auto). Ask "
                "the user to use the dashboard's Mark completed, or to enable the "
                "setting."
            )
        raise ValidationError(
            "resume/accepting a blocked target is the user's decision: it is "
            "committable by agents only under the effective "
            "workflow.auto_target setting (or workflow.full_auto). Ask the "
            "user to use the dashboard's Resume / Accept blocked, or to enable "
            "the setting."
        )

    def accept_blocked(
        self, target_id: str, *, reason: str, actor: str = "human"
    ) -> dict[str, Any]:
        """Acceptance of a *blocked* target's result as complete.

        A blocked closing report routes the target to ``blocked`` and normally must
        be resolved and resumed, or superseded by a plan-changing edit. This is the
        explicit, recorded escape: when the blocker is judged non-essential, accept the
        blocked result and complete the target directly (via ``blocked → completed``),
        with no revision bump.

        The user's decision, committed in the dashboard
        (``POST /target/{id}/accept-blocked``); an **agent** commits it through
        ``target.accept_blocked`` while the effective ``workflow.auto_target``
        setting delegates it (:meth:`_require_delegated_lifecycle_commitment`).
        Requires the target to be
        ``blocked`` with a blocked closing report; ``reason`` is recorded in
        ``change_log`` under the committing actor."""
        self._require_delegated_lifecycle_commitment(actor)
        target = self.store.target_get(target_id)
        state = target["state"]
        label = str(target.get("label") or "")
        if state != "blocked":
            raise ValidationError(
                # The refusal of target.accept_blocked on a target that is not blocked.
                f"target '{label}' cannot be accepted as blocked: the target is {state}."
            )
        closing = self._closing_report(target_id, None)
        if closing is None:
            raise ValidationError(
                # The refusal of target.accept_blocked where the loop has no closing report.
                f"target '{label}' cannot be accepted as blocked: no closing report."
            )
        if not self._report_is_blocked(closing):
            raise ValidationError(
                # The refusal of target.accept_blocked where the closing report is not blocked.
                f"target '{label}' cannot be accepted as blocked: the closing report "
                f"is not blocked."
            )
        return self._complete_accepted_target(
            target_id, state, actor=actor, reason=reason
        )

    def _resume_answered(
        self, target_id: str, closing: Mapping[str, Any], *, conn=None
    ) -> bool:
        """Whether a closing report was answered by a later resume.

        Resume continues the revision, so the settled report stays the loop's
        closing report — but the user has already routed it, and the resume
        *is* its routing. Every surface that reads a closing report as standing
        (the serve-state keys, the dispatch row's markers and its terminal
        verdict; ``list_recent_blockers`` / ``list_recent_incomplete_warnings``
        apply the same predicate in SQL) treats it as answered until the loop
        writes a newer report, which stands on its own.

        Matched on the report's **id**, from the companion row the resume wrote
        (``store.resume_answered_report_ids``). Not on timestamps: both stamps
        are per-second and they live in different tables, so a loop that reports
        in the same second as the resume would otherwise read as already
        answered — silently dropping a live blocker."""
        report_id = closing.get("id")
        if not report_id:
            return False
        return str(report_id) in self.store.resume_answered_report_ids(target_id, conn=conn)

    def resume_target(
        self, target_id: str, *, reason: str, actor: str = "human"
    ) -> dict[str, Any]:
        """Resume of a *blocked* or *completed* target on its revision.

        Out of ``blocked``: the blocker was an answer the loop was waiting on —
        a planning question, a round budget, an environment failure — rather
        than a defect in the target. Out of ``completed``: the plan stands and
        the user wants more of it, a review pass or another round. Either way
        the target's definition is untouched, so the revision continues: the
        loop's briefs, reports, and judgments stay linked and ``dispatch_state``
        derives the next dispatch from them. A plan change is the other route —
        a substantive content edit, which bumps and re-readies.

        The user's decision, committed in the dashboard
        (``POST /target/{id}/resume``); an **agent** commits it through
        ``target.resume`` while the effective ``workflow.auto_target`` setting
        delegates it (:meth:`_require_delegated_lifecycle_commitment`).
        ``reason`` records what
        the resume answers and is written to ``change_log`` under
        ``operation='resume'``; the transition rejoins the target to the active
        set and, from ``completed``, retires the confirm-done ack. The report
        the resume answers is the loop's closing report
        (:meth:`_closing_report`), recorded by the transition: an Analyst's
        report, or a report by a role set with no Critic on a reviewed loop's
        target, written after it is not what the resume answers.
        """
        from .workflow.transitions import resume

        self._require_delegated_lifecycle_commitment(actor)
        target = self.store.target_get(target_id)
        state = target["state"]
        if state not in resume.FROM_STATES:
            raise ValidationError(
                # The refusal of target.resume on a target that is neither blocked nor completed.
                f"target '{target.get('label') or ''}' cannot be resumed: the target "
                f"is {state}; a resume continues a blocked or a completed target."
            )
        answered = self._closing_report(target_id, None)
        return resume.apply(
            self.store,
            target_id,
            from_state=state,
            actor=actor,
            reason=reason,
            answered_report_id=str(answered["id"]) if answered is not None else None,
        )

    def complete_target(
        self, target_id: str, *, reason: str | None = None, actor: str = "human"
    ) -> dict[str, Any]:
        """Human hand-completion: mark a target completed from any state.

        The dashboard's "Mark completed" action, behind a confirm dialog. It
        bypasses every completion gate — C46's review gate for an ``inflight``
        target, the acceptance tools' closing-report requirements for the rest —
        because the user's click is the sign-off, and it acks its own
        ``target_completed`` gate for the same reason (the confirm already asked).
        Audited as ``operation='hand_complete'``, distinct from the report-gated
        ``*_to_completed`` operations. The human's route: an agent's
        ``target.complete`` (:meth:`agent_complete_target`) has this reach only
        under the effective ``workflow.auto_target``, and acknowledges nothing.
        """
        from .workflow.transitions import hand_complete

        state = self.store.target_get(target_id)["state"]
        if state == "completed":
            raise ValidationError(f"target {target_id!r} is already completed.")
        outcome = hand_complete.apply(
            self.store, target_id, from_state=state, actor=actor, reason=reason
        )
        self._tag_completed_target(target_id)
        self.store.ack_attention_item(f"target_completed:{target_id}")
        return outcome

    def _current_target_revision(self, target_id: str) -> int | None:
        """The target's current target-revision, or ``None`` if the target is gone.

        The scalar revision read for the **non-enumerating** callers: the
        ``dispatch_state`` round read needs the bare value for its raw ``GROUP BY``
        aggregate (which scopes ``WHERE revision IS ?`` itself). Enumerating a
        target's briefs/reports goes through the store choke point
        (:meth:`store.current_revision_communications`), which resolves the revision
        and filters in one statement — do **not** pair this with a raw
        ``list_communications`` to re-implement that scope. The judgment layer's
        sibling is ``product_judgments._node_current_revision`` (node-keyed, same
        target-revision-boundary concept).
        """
        try:
            return self.store.target_get(target_id).get("revision")
        except Exception:
            return None

    def _target_has_open_briefs(
        self, target_id: str, *, exclude: dict[str, Any] | None
    ) -> bool:
        """Whether a loop is still open on the target's current revision.

        The completion gate's brief condition, and the boolean form of
        :meth:`open_brief_role_sets`: the same open-brief set under the same
        Analyst exemption, since an Analyst brief asks *about* a target rather
        than working its loop. ``exclude`` drops the brief the stop envelope
        singled out — the one whose report the caller is deciding on.
        """
        # The store asks the question whole: the current revision's briefs that
        # no report names, a prior revision's orphaned brief and an abandoned
        # one left out. A brief is *closed* when a report references it by the
        # globally-unique brief_id FK, on whichever revision.
        readings = self._role_set_readings()
        excluded = exclude.get("id") if exclude is not None else None
        return any(
            brief["id"] != excluded and not ((m := readings.member(brief["role_set"])) and m.analyst)
            for brief in self.store.open_revision_briefs(target_id=target_id)
        )

    def list_targets(
        self, state: str | None = None, active: bool | None = None
    ) -> list[dict[str, Any]]:
        """``GET /targets``: the store's rows, each carrying ``dispatch_in_motion``
        and ``incomplete_report``.

        The dashboard decides whether a content edit must first stop a loop. The
        store's gate decides that by an open current-revision brief, not by the
        state alone — an ``inflight`` target whose round has fully reported
        takes the edit — and the dashboard cannot see briefs, so the row says
        it. Read through :meth:`open_brief_role_sets`, the same open-brief set
        under the same Analyst exemption the gate applies.

        ``incomplete_report`` is true for an ``inflight`` target with no
        dispatch in motion whose loop's closing report came back incomplete,
        is not blocked and was not answered by a resume
        (:meth:`_closing_report_left_incomplete`): the
        dispatch row's ``incomplete``, read without evaluating the conditions
        of completion. The card shows it in place of the state.
        """
        rows = self.store.list_targets(state=state, active=active)
        for row in rows:
            target_id = str(row["id"])
            in_motion = bool(
                row.get("state") in ("inflight", "queued")
                and self.open_brief_role_sets(target_id)
            )
            row["dispatch_in_motion"] = in_motion
            row["incomplete_report"] = bool(
                row.get("state") == "inflight"
                and not in_motion
                and self._closing_report_left_incomplete(target_id)
            )
        return rows

    def _closing_report_left_incomplete(self, target_id: str) -> bool:
        """Whether the loop's closing report is incomplete, not blocked, and
        not answered by a resume.

        The two flags the dispatch row reads off the closing report
        (:meth:`_closing_report`, no brief singled out): a report a resume
        answered (:meth:`_resume_answered`) is neither; otherwise ``blocked``
        where the report is blocked, ``incomplete`` where it is incomplete and
        not ``blocked``. A target with no report of its loop answers ``False``.
        """
        closing = self._closing_report(target_id, None)
        if closing is None or not self._report_is_incomplete(closing):
            return False
        if self._report_is_blocked(closing):
            return False
        return not self._resume_answered(target_id, closing)

    def agent_list_targets(
        self,
        *,
        state: str | None = None,
        active: bool | None = None,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        """``target.list_targets``: every target the filters keep, in label order.

        The store's read (:meth:`store.list_targets`) filters by ``state`` and
        ``active`` and refuses an unknown state as ``GET /targets`` does. A
        ``query`` keeps the targets whose label or any deliverable holds it,
        whatever the letter case; one of blanks is no filter. Label order
        ignores the letter case, and the id decides between equal labels, so a
        page boundary falls in the same place on every call.
        """
        rows = self.store.list_targets(state=state, active=active)
        needle = (query or "").strip().casefold()
        if needle:
            rows = [
                row
                for row in rows
                if needle in str(row.get("label") or "").casefold()
                or any(
                    needle in str(item).casefold()
                    for item in row.get("deliverables") or []
                )
            ]
        return sorted(
            rows,
            key=lambda row: (str(row.get("label") or "").casefold(), str(row.get("id"))),
        )

    def open_brief_role_sets(
        self, target_id: str, *, conn: sqlite3.Connection | None = None
    ) -> set[str]:
        """Distinct ``role_set`` keys of open briefs on the target's current revision.

        An *open* brief is one with no report referencing it by ``brief_id`` yet —
        a loop still in flight. Drives ``comm.write_brief``'s one-loop-per-target
        guard and the ``dispatch_state`` ``mid_dispatch`` signal. Scoped to the
        current target-revision (via the brief surface): a prior revision's brief
        (e.g. one orphaned by a bumping content edit) is not a live open
        loop on the current revision. An abandoned brief is likewise absent: its
        dispatch was declared dead. The store asks the question whole
        (:meth:`store.open_revision_briefs`).
        """
        # Non-review-loop role-sets are excluded: an Analyst asking *about* a
        # target is not a loop in flight on it. Without this, an open Analyst
        # brief both reports `mid_dispatch` (contradicting its documented meaning,
        # "a subagent is in flight") and trips the one-loop-per-target guard,
        # rejecting a subsequent Calculator brief as "a different adversarial
        # loop".
        readings = self._role_set_readings(conn=conn)
        return {
            brief["role_set"]
            for brief in self.store.open_revision_briefs(target_id=target_id, conn=conn)
            if brief["role_set"] and not ((m := readings.member(brief["role_set"])) and m.analyst)
        }

    def _analyst_in_snapshot(self, conn, key):
        return self._role_set_readings(conn=conn).is_analyst(key)

    def _analyst_role_set_keys(self) -> frozenset[str]:
        """Role-set keys whose brief asks *about* a target (Analyst only).

        The Analyst is dispatched to answer a question about a target — most often
        to write its plan — rather than to produce its deliverables. So its brief
        names a `target_label` for context without dispatching the target, and its
        own brief/report rows are not work a later content edit would supersede.

        Deliberately Analyst-specific, not "every non-review-loop role". The other
        targetless roles (Scout, Curator, Reviewer, Editor, Cartographer) keep the
        ordinary lifecycle behavior: no observed case calls for exempting them, and
        a narrow carve-out is auditable where a structural one silently widens as
        roles are added.

        A composed member carrying `analyst` alongside a review-loop author (e.g.
        `calculator--analyst`) is **excluded**: it does produce deliverables, so
        the exemption would be wrong for the calculator half.

        Read from the keys every retained manifest resolves (the keying spine,
        :meth:`_role_set_key_spine`) and the roles' ``reviews`` declarations, as
        a Critic is, never from the running staff: an Analyst no longer staffed
        is still an Analyst, so its earlier brief and report stay outside the
        loop. Kept for the composition's epoch (:meth:`_role_set_readings`).
        """
        readings = self._role_set_readings()
        if readings.analyst_keys is None:
            readings.analyst_keys = frozenset(
                key
                for key in readings.spine if readings.is_analyst(key)
            )
        return readings.analyst_keys

    def _target_has_closed_brief(self, target_id: str) -> bool:
        """True when at least one ``(brief, report)`` pair exists for the target's
        current target-revision.

        Positive-evidence counterpart to :meth:`_target_has_open_briefs`.
        Used as the fallback gate in :meth:`on_subagent_stop` when the
        envelope does not single out a specific brief, so we still
        require *some* brief of the current revision to have closed before
        transitioning ``inflight → complete`` — a prior revision's closed brief is
        not evidence the current revision produced work. The store asks the
        question whole (:meth:`store.revision_has_answered_brief`).
        """
        return self.store.revision_has_answered_brief(target_id=target_id)


    def _harness_is_parallel_dispatch(self) -> bool:
        """True when the active provider dispatches subagents in parallel within
        one session (``ProviderCapabilities.parallel_dispatch``). Defensive: any
        failure to resolve the provider/capabilities returns ``False``. Read by the
        hook-firing diagnostic (``_hook_firing_signal``) to decide whether an
        all-id-less brief window means a not-firing attribution hook (only a
        parallel harness needs the per-subagent id). The id-less active-brief bind
        path is gated by the ``integration.serial_dispatch`` knob, not this."""
        try:
            return bool(self.provider.capabilities().parallel_dispatch)
        except Exception:
            return False

    def set_active_brief(
        self,
        brief: dict[str, Any] | None,
        *,
        subagent_session_id: str | None = None,
    ) -> None:
        """Establish (or clear) the durable active-brief binding.

        When the harness injects a ``subagent_session_id`` (Layer-1) it keys the
        binding; otherwise a per-dispatch ``seq:`` id is synthesized for the shared
        id-less slot.

        The id-less path is governed by the ``integration.serial_dispatch`` knob:

        - **knob true** (user-asserted sequential): supersede any prior open
          id-less binding and proceed. The user's guarantee that subagents run
          serially makes superseding safe (the prior subagent is done).
        - **knob false** (default; assume parallel): proceed only when the id-less
          slot is empty. If an id-less binding is already open, refuse — the prior
          subagent is a live peer or a crashed/unreported binding nothing closed,
          and binding a second id-less subagent would break the ≤1-open invariant
          id-less resolution relies on. The user clears it by repairing the hook
          (calls become id-ful), asserting the knob, or reaping the stale binding.

        The id-ful (Layer-1) path is unaffected: each per-subagent id keys its own
        binding, so there is no shared-slot collision and no overlap check.
        """
        if brief is None:
            if subagent_session_id is not None:
                self.store.clear_active_brief(session_id=subagent_session_id)
            return
        # Guard the reserved ``seq:`` namespace: the id-less/id-ful split is
        # decided by the ``seq:`` prefix everywhere (overlap check, resolution,
        # attention filter). A harness-injected id starting with ``seq:`` would be
        # misclassified as id-less and corrupt resolution scoping, so reject it.
        if subagent_session_id is not None and subagent_session_id.startswith("seq:"):
            raise ValidationError(
                "comm.get_brief: subagent_session_id may not start with the "
                "reserved 'seq:' prefix (it names the synthesized id-less slot)."
            )
        serial_dispatch = bool(
            (self.paths.load_config().get("integration") or {}).get("serial_dispatch", False)
        )
        staffing = json.dumps(self.get_settings().get("staff", []), sort_keys=True)
        if subagent_session_id is None and not serial_dispatch:
            # Assume-parallel: the id-less slot must be empty to bind. An open
            # id-less binding means a live peer or an unreconciled crash;
            # binding alongside it would let two id-less subagents' writes collide
            # on the shared slot (resolution returns the latest open binding for
            # both). The check-and-bind is atomic (one BEGIN IMMEDIATE in the
            # store), so the refusal is guaranteed even under a concurrent race.
            # Not a permanent wedge: repairing the hook makes calls id-ful (which
            # skip this path), or the user asserts serial_dispatch, or reaps the
            # stale binding.
            bound = self.store.bind_idless_if_slot_empty(
                session_id=f"seq:{uuid4()}",
                brief_id=str(brief["id"]),
                staffing_snapshot=staffing,
            )
            if not bound:
                raise ValidationError(
                    "comm.get_brief: another subagent's id-less brief binding is "
                    "still open, and this call also carries no per-subagent id, so "
                    "the two would collide on the shared active-brief slot (their "
                    "reports would mis-attribute). Resolve one of: (1) repair the "
                    "PreToolUse attribution hook so each subagent's comm.* calls "
                    "carry their own subagent_session_id (re-run the provider setup "
                    "action / recompose skills — .claude/settings.json for Claude "
                    "Code, ~/.codex/config.toml for Codex). "
                    "On OpenCode, check that `.opencode/opencode.json` registers "
                    "the OpenPhysics plugin in the form the installed OpenCode "
                    "major loads (the readiness OpenCode CLI row names the form "
                    "when the file is in the other major's, the Attribution "
                    "plugin row otherwise), then start a new session. (2) if "
                    "this harness dispatches subagents strictly serially, set "
                    "integration.serial_dispatch=true so prior bindings are "
                    "superseded; (3) if a prior subagent crashed, reap its stale "
                    "binding (the dashboard attention item links the reap)."
                )
            # Lone id-less brief on an empty slot: legitimate (no peer to collide
            # with), but the ``seq:`` binding is the durable signal the
            # firing-readiness row and the Tier-1 attention item read to surface a
            # not-firing hook on a parallel harness.
            self.logger.info(
                "service.attribution",
                "idless_brief",
                "comm.get_brief carried no per-subagent id; proceeding on the "
                "shared id-less slot (attribution hook may not be firing on a "
                "parallel harness).",
                context={"brief_id": str(brief.get("id"))},
            )
            return
        session_id = subagent_session_id or f"seq:{uuid4()}"
        self.store.bind_active_brief(
            session_id=session_id,
            brief_id=str(brief["id"]),
            staffing_snapshot=staffing,
            # Supersede only when the user asserts serial dispatch — the single
            # place supersede happens (scoped to seq: bindings in the store). The
            # id-ful path keys its own session and needs no supersede.
            supersede_prior=subagent_session_id is None and serial_dispatch,
        )

    def list_open_bindings(self) -> dict[str, Any]:
        """Enumerate the open active-brief bindings for the reap/resolution surface
        Read-only sibling of :meth:`reap_active_brief`: returns
        ``{open_bindings}`` with the same row shape the reap response carries
        (``session_id``, ``brief_id``, ``started_at``, ``idless``, ``reported``), so
        the extension's attribution surface can render the list before any reap.
        """
        return {"open_bindings": self.store.list_open_bindings()}

    def reap_active_brief(self, *, session_id: str) -> dict[str, Any]:
        """Close one specific open active-brief binding on user evidence.

        The user-evidenced replacement for a stale-binding timeout: having
        confirmed a subagent crashed, the user closes its binding so the next
        id-less ``get_brief`` sees a clean slate. Returns ``{ok, reaped,
        open_bindings}`` with the refreshed open-binding list.
        """
        reaped = self.store.reap_binding(session_id=session_id)
        return {
            "ok": True,
            "reaped": reaped,
            "open_bindings": self.store.list_open_bindings(),
        }

    def resolve_active_brief(
        self, subagent_session_id: str | None = None
    ) -> tuple[dict[str, Any], str | None, Literal["1", "legacy"]] | None:
        """Resolve the active binding to ``(brief, binding_session_id, layer)``.

        ``binding_session_id`` is the session id the binding is keyed on — the
        harness-injected subagent id on the Layer-1 path, the synthesized
        per-dispatch ``seq:<uuid>`` id on the sequential path. It is the
        per-dispatch key artifact records are recorded and consumed under, so
        one dispatch's artifacts can never drain into another's report.
        Only the Layer-1 id is additionally stamped on the report row for the
        transcript watcher (``comm_tools._stamp_attribution_metadata``); the
        watcher correlates the sequential path by ``brief_id``.
        """
        binding = self.store.resolve_active_brief_binding(
            subagent_session_id=subagent_session_id
        )
        if binding is None:
            return None
        brief_id, binding_session_id = binding
        try:
            brief = self.store.get_communication(brief_id)
        except Exception:
            return None
        if subagent_session_id is not None:
            return brief, subagent_session_id, "1"
        return brief, binding_session_id, "legacy"

    def get_active_brief(
        self, subagent_session_id: str | None = None
    ) -> dict[str, Any] | None:
        resolved = self.resolve_active_brief(subagent_session_id)
        return None if resolved is None else resolved[0]

    def record_papercut(
        self,
        *,
        note: str,
        surface: str | None = None,
        subagent_session_id: str | None = None,
    ) -> dict[str, Any]:
        """Append one friction row to ``.openphysics/logs/papercuts.jsonl``.

        The row carries the calling session id and, when an active brief
        resolves, that brief's ``role_set`` / ``target_id`` / ``round``, so a
        recorded papercut can be read back against the dispatch that hit it;
        those three are ``null`` on a call outside any brief. The row is
        appended in one write to an unrotated file beside the daemon log and
        nothing reaches the database.
        """
        resolved = self.resolve_active_brief(subagent_session_id)
        brief = resolved[0] if resolved is not None else None
        row: dict[str, Any] = {
            "ts": utc_now(),
            "session_id": subagent_session_id,
            "role_set": brief.get("role_set") if brief else None,
            "target_id": brief.get("target_id") if brief else None,
            "round": brief.get("round") if brief else None,
            "surface": surface,
            "note": note,
        }
        path = self.paths.papercut_log_path
        with self.live_brief_write(brief) if brief else nullcontext():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n")
        return {"ok": True, "papercut": row}

    def _build_component(self, component: str) -> Any:
        if component == "store":
            from .store import OpenPhysicsStore

            return OpenPhysicsStore(self.paths, logger=self.logger)
        if component == "navigation":
            from .navigation import NavigationEngine
            return NavigationEngine(StoreNavigationView(self.store))
        if component == "search":
            from .search import SearchEngine
            return SearchEngine(StoreNavigationView(self.store), weights=self.get_settings().get("search_weights"))
        if component == "formatting":
            from . import formatting

            return formatting
        if component == "capabilities":
            from .capabilities.base import CapabilityRegistry
            from .capabilities.cartography import CartographyCapability
            from .capabilities.git import GitCapability
            from .capabilities.julia import JuliaCapability
            from .capabilities.latex import LatexCapability
            from .capabilities.literature import LiteratureCapability
            from .capabilities.maple import MapleCapability
            from .capabilities.mathematica import MathematicaCapability
            from .capabilities.python import PythonCapability

            registry = CapabilityRegistry()
            # The two CAS plugins take the store for what is observed only
            # where compute runs (the MCP process) and is needed where the
            # inbox, the readiness rows and the composed skills are served (the
            # daemon): a license verdict, the recent compute timeouts and, for
            # Mathematica, the kernel's identity. The two processes share
            # nothing else.
            registry.register(
                MathematicaCapability(self.paths, store=self.store, logger=self.logger)
            )
            registry.register(MapleCapability(self.paths, store=self.store, logger=self.logger))
            registry.register(LatexCapability(self.paths, logger=self.logger))
            registry.register(
                PythonCapability(self.paths, store=self.store, logger=self.logger)
            )
            registry.register(JuliaCapability(self.paths, logger=self.logger))
            registry.register(GitCapability(self.paths, logger=self.logger))
            registry.register(CartographyCapability(self.paths, logger=self.logger))
            registry.register(LiteratureCapability(self.paths, self.store, registry=registry, logger=self.logger))
            return registry
        if component == "provider":
            from .providers.registry import provider_adapter_classes
            from .vocab import PROVIDER

            classes = provider_adapter_classes()
            provider_name = self.settings.get("provider", PROVIDER.default)
            adapter_class = classes.get(provider_name, classes[PROVIDER.default])
            return adapter_class(logger=self.logger)
        if component == "transcripts":
            from .transcripts import TranscriptWatcher

            cursor_state = self.paths.load_transcript_cursors()
            return TranscriptWatcher(
                self.provider,
                self.paths.root,
                cursor_state=cursor_state,
                logger=self.logger,
                reading_enabled=self._transcript_reading_enabled,
                should_stop=self._stop_requested.is_set,
            )
        raise AttributeError(component)

    def _get_runtime_component(self, component: str) -> Any:
        """Build and publish one settings-derived component generation-safely.

        Constructors stay outside ``_runtime_components_lock``.  If settings
        invalidation advances the generation while construction is in flight,
        that candidate is discarded and the lookup retries against current
        settings.  Same-generation races converge on the first installed object.

        The transcript watcher is the one component a rebuild can hand back:
        after a drop, :meth:`_rebuilt_transcripts` decides between the dropped
        watcher and a new one, and the dropped one leaves its holding slot
        once a candidate is published. Publishing the dropped watcher also
        puts its adapter in the provider slot, in the same critical section,
        so the watcher's adapter and the service's provider stay one
        instance. A provider published while a dropped watcher is held lets
        that watcher go when the provider's class is not exactly its
        adapter's: no later rebuild could take it back.
        """
        slot = f"_{component}"
        while True:
            with self._runtime_components_lock:
                current = getattr(self, slot)
                if current is not None:
                    return current
                generation = self._runtime_components_generation
                retired = (
                    self._retired_transcripts if component == "transcripts" else None
                )

            if retired is not None:
                candidate = self._rebuilt_transcripts(retired)
            else:
                candidate = self._build_component(component)

            with self._runtime_components_lock:
                if generation != self._runtime_components_generation:
                    continue
                if retired is not None and self._retired_transcripts is retired:
                    self._retired_transcripts = None
                current = getattr(self, slot)
                if current is None:
                    setattr(self, slot, candidate)
                    if retired is not None and candidate is retired:
                        self._provider = candidate.adapter
                    elif component == "provider" and self._retired_transcripts is not None:
                        held = getattr(self._retired_transcripts, "adapter", None)
                        if type(candidate) is not type(held):
                            self._retired_transcripts = None
                    return candidate
                return current

    def _rebuilt_transcripts(self, retired: Any) -> Any:
        """The transcript watcher for the build after ``retired`` was dropped.

        While the configured provider resolves to an adapter of exactly the
        class the dropped watcher's adapter has, the dropped watcher comes
        back with the adapter it was built with, and with it the sessions it
        holds and the parse state of the sources it has read: no adapter's
        discovery or parse reads a project setting. Otherwise the watcher is
        built anew. Either way one adapter instance serves both: the publish
        in :meth:`_get_runtime_component` makes the kept watcher's adapter the
        service's provider, and a new watcher is built over the provider.
        """
        adapter = getattr(retired, "adapter", None)
        if adapter is not None and type(self.provider) is type(adapter):
            return retired
        return self._build_component("transcripts")

    def _invalidate_git_identity_cache(self) -> None:
        """Clear Git identity and fence any probe already in flight."""
        with self._runtime_components_lock:
            self._git_identity_generation += 1
            self._git_identity_cache = None
            self._git_identity_cache_at = 0.0

    @property
    def settings(self) -> dict[str, Any]:
        return self.paths.load_config()

    @property
    def logger(self) -> ProjectLogger:
        return self._logger

    @property
    def store(self) -> Any:
        if self._store is None:
            self._store = self._build_component("store")
        return self._store

    @property
    def navigation(self) -> Any:
        if self._navigation is None:
            self._navigation = self._build_component("navigation")
        return self._navigation

    @property
    def search(self) -> Any:
        return self._get_runtime_component("search")

    @property
    def formatting(self) -> Any:
        if self._formatting is None:
            self._formatting = self._build_component("formatting")
        return self._formatting

    @property
    def capabilities(self) -> Any:
        return self._get_runtime_component("capabilities")

    def _resolve_harness_version(self) -> None:
        """Resolve the active provider's installed harness version, where it has
        one (``ProviderAdapter.resolve_harness_version``); the provider read
        after it is the accessor's, rebuilt if the major moved."""
        resolve = getattr(self.provider, "resolve_harness_version", None)
        if callable(resolve):
            resolve(self.paths.root)

    @property
    def provider(self) -> Any:
        """The active provider's adapter, rebuilt when its implementation major
        no longer matches the installed harness.

        An adapter class whose majors have separate implementations (OpenCode)
        carries a non-zero ``harness_major`` and is chosen at construction from
        the version memo; an instance keeps its class for life. So an instance
        whose class major differs from the memo's implementation major is
        dropped together with the transcript watcher and the search index —
        the three a provider change rebuilds — and rebuilt. Every other object
        in the slot carries 0 (a single-implementation adapter), no attribute,
        or the memo's major, and is returned untouched. The comparison runs
        after the component lookup; the drop runs under
        ``_runtime_components_lock`` only if the slot still holds the instance
        read, and the report invalidation after it, outside the lock.
        """
        instance = self._get_runtime_component("provider")
        major = getattr(type(instance), "harness_major", 0)
        if not major:
            return instance
        from .providers.opencode import probe as opencode_probe

        if major == opencode_probe.installed_major():
            return instance
        # The check and the drop are one critical section, so of two readers
        # that saw the same stale instance only one drops it; the other finds
        # the slot already moved on and takes what the first rebuilds.
        with self._runtime_components_lock:
            dropped = self._provider is instance
            if dropped:
                self._drop_runtime_components_locked(
                    {"provider", "transcripts", "search"}
                )
        if dropped:
            self.invalidate_reports()
        return self._get_runtime_component("provider")

    @property
    def transcripts(self) -> Any:
        return self._get_runtime_component("transcripts")

    @property
    def sharing(self) -> Any:
        """This process's sharing surface: origin handles, reads, the watcher."""
        if self._sharing is None:
            with self._sharing_lock:
                if self._sharing is None:
                    from .sharing_surface import SharingSurface

                    self._sharing = SharingSurface(self.store, self.paths)
        return self._sharing

    def initialized(self) -> bool:
        return self.paths.exists()

    def resolve_component_method(self, method_name: str) -> Callable[..., Any]:
        """Return the bound callable ``_call_component`` would invoke.

        The daemon's request-body validation inspects the resolved method's
        signature to reject unknown payload keys with a 400 before dispatch.
        """
        own_method = getattr(type(self), method_name, None)
        if callable(own_method):
            return getattr(self, method_name)
        for component in (self.navigation, self.search, self.store, self.capabilities, self.provider, self.transcripts):
            method = getattr(component, method_name, None)
            if callable(method):
                return method
        raise AttributeError(f"No component provides method '{method_name}'")

    def _call_component(self, method_name: str, *args: Any, **kwargs: Any) -> Any:
        return self.resolve_component_method(method_name)(*args, **kwargs)

    def log_tool_call(
        self,
        surface: str,
        method: str,
        duration_ms: int,
        ok: bool,
        *,
        level: Literal["debug", "info"] = "info",
        **extra: Any,
    ) -> None:
        """Emit the canonical ``tool_call`` audit-log entry.

        Shared by the daemon dispatch path (:meth:`_dispatch`) and the MCP tool
        boundary (``mcp.server._wrap_for_fastmcp``) so both surfaces produce one
        uniform record shape; ``surface`` discriminates (``daemon`` vs ``mcp``).
        ``extra`` keys with a ``None`` value are dropped. ``level`` demotes a
        call that did no work — a host report answered from cache — so the
        record is still there but the log reads as probes rather than polls.
        """
        context: dict[str, Any] = {
            "surface": surface,
            "method": method,
            "duration_ms": duration_ms,
            "ok": ok,
            "project_root": str(self.paths.root),
        }
        context.update({key: value for key, value in extra.items() if value is not None})
        emit = self.logger.debug if level == "debug" else self.logger.info
        emit(
            "dispatch",
            "tool_call",
            f"{surface} {method} {duration_ms}ms",
            context=context,
        )

    def _dispatch(self, surface: str, method_name: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        started = time.perf_counter()
        ok = True
        try:
            return self._call_component(method_name, *args, **kwargs)
        except BaseException:
            ok = False
            raise
        finally:
            duration_ms = int((time.perf_counter() - started) * 1000)
            self.log_tool_call(surface, method_name, duration_ms, ok)

    def daemon_call(self, method_name: str, *args: Any, **kwargs: Any) -> Any:
        if not self.initialized() and method_name not in _METHODS_WITHOUT_PROJECT:
            raise ProjectNotInitializedError("OpenPhysics project not initialized")
        if method_name in {
            "store_prenode",
            "store_node",
            "store_nodes_batch",
            "mark_draft_resolved",
            "judge_node",
            "delete_node",
            "flag_node",
        } and "actor" not in kwargs:
            kwargs["actor"] = "human"
        if method_name in {"flag_node", "reject_node_edit_proposal", "accept_and_clear_node_edit_proposal"}:
            reason = kwargs.get("reason")
            if reason is not None and not isinstance(reason, str):
                raise InvalidReasonError(REASON_MUST_BE_TEXT)
        if method_name in {"flag_node", "accept_and_clear_node_edit_proposal"}:
            if kwargs.get("flag_token") is not None and not isinstance(kwargs["flag_token"], str):
                raise ValidationError("The flag token must be a string.")
        result = self._dispatch("daemon", method_name, args, kwargs)
        return _json_safe(result)

    def health(self) -> dict[str, Any]:
        # `/health` is unauthenticated so a client can identify a daemon before
        # it holds the token. It therefore publishes a salted digest of the
        # project root rather than the path itself: a client that knows its own
        # root can still verify identity, while anything else — another local
        # process, or a browser that reached the port through DNS rebinding —
        # learns nothing about the researcher's filesystem.
        salt = secrets.token_hex(16)
        return {
            "ok": True,
            "version": backend_version(),
            "fingerprint_salt": salt,
            "project_fingerprint": project_fingerprint(self.paths.root, salt),
            "initialized": self.initialized(),
            "db_path": relative_path(self.paths.db_path, self.paths.root),
        }

    def initialize_progress(self) -> dict[str, Any]:
        """Snapshot of the initialization running on this service, if any.

        Callers poll this while ``POST /project/initialize`` is in flight and
        read the completed run's outcome from it afterwards. The returned dict
        is the caller's own; the holder itself is never handed out.
        """
        snapshot = self._init_progress
        return dict(snapshot) if snapshot is not None else {"active": False}

    def _init_progress_begin(self, client_request_id: str | None = None) -> None:
        """Open a snapshot for an initialization about to run.

        The first stage is published here rather than at the first step, so a
        poll that lands between the request arriving and the store-create step
        still names where the run is.
        """
        snapshot: dict[str, Any] = {"active": True, "stage": "creating"}
        if client_request_id is not None:
            snapshot["client_request_id"] = client_request_id
        self._init_progress = snapshot

    def _init_progress_stage(self, stage: str) -> None:
        """Advance the running initialization to ``stage``."""
        snapshot = self._init_progress
        if snapshot is None or not snapshot.get("active"):
            return
        advanced: dict[str, Any] = {"active": True, "stage": stage}
        if snapshot.get("client_request_id") is not None:
            advanced["client_request_id"] = snapshot["client_request_id"]
        self._init_progress = advanced

    def _init_progress_finish(self, outcome: Mapping[str, Any] | None) -> None:
        """Close the snapshot, retaining the completed run's outcome.

        ``outcome`` is the response object the HTTP caller is about to receive,
        so the retained copy is built independently of it — nothing reachable
        from the response is mutated or aliased here. ``None`` records a run
        whose handler raised, which leaves nothing to retain.
        """
        if outcome is None:
            self._init_progress = {"active": False}
            return
        retained_outcome = copy.deepcopy(dict(outcome))
        snapshot = self._init_progress
        retained: dict[str, Any] = {"active": False, "outcome": retained_outcome}
        if snapshot is not None and snapshot.get("client_request_id") is not None:
            retained["client_request_id"] = snapshot["client_request_id"]
        self._init_progress = retained

    def import_progress(self) -> dict[str, Any]:
        """The import running on this service, for a panel drawing the copy.

        ``{"active": False}`` between imports. While :meth:`import_material`
        runs: ``{"active": True, "client_request_id"?, "path"?, "done_items"?,
        "total_items"?, "url"?}`` — ``path`` names the source being copied
        with its per-item file counter (reset as each source begins), ``url``
        the share link being fetched (no counter: a fetch has no file count).
        The returned dict is the caller's own.
        """
        snapshot = self._import_progress
        return dict(snapshot) if snapshot is not None else {"active": False}

    def _import_progress_begin(self, client_request_id: str | None = None) -> None:
        snapshot: dict[str, Any] = {"active": True}
        if client_request_id is not None:
            snapshot["client_request_id"] = client_request_id
        self._import_progress = snapshot

    def _import_progress_item(
        self, *, path: str | None = None, url: str | None = None, total: int = 0
    ) -> None:
        """Name the item the running import is on, resetting its counter.

        A no-op unless an import is running, so the copy helpers stay silent
        under any other caller.
        """
        snapshot = self._import_progress
        if snapshot is None or not snapshot.get("active"):
            return
        advanced: dict[str, Any] = {"active": True}
        if snapshot.get("client_request_id") is not None:
            advanced["client_request_id"] = snapshot["client_request_id"]
        if path is not None:
            advanced.update({"path": path, "done_items": 0, "total_items": int(total)})
        if url is not None:
            advanced["url"] = url
        self._import_progress = advanced

    def _import_progress_tick(self, count: int = 1) -> None:
        """Advance the current item's file counter by ``count``."""
        snapshot = self._import_progress
        if snapshot is None or not snapshot.get("active") or "done_items" not in snapshot:
            return
        self._import_progress = {
            **snapshot,
            "done_items": int(snapshot["done_items"]) + int(count),
        }

    def _import_progress_finish(self) -> None:
        self._import_progress = None

    def first_initialization_phase(self) -> Literal["stages", "compose"] | None:
        if self.paths.authoring_mode:
            return None
        return self.paths.read_initialization_phase(on_unreadable=self._log_unreadable_init_marker)

    def _log_unreadable_init_marker(self, error: OSError) -> None:
        self.logger.degraded(
            "warning",
            "daemon",
            "initialization_marker_unreadable",
            "The first-initialization marker could not be read as a regular file and was ignored.",
            context={"path": str(self.paths.initialization_pending_path), "reason": str(error)},
            dedupe_key="initialization_marker_unreadable",
        )

    def begin_first_initialization(self) -> None:
        """Record first initialization before writing the config or store."""
        if (
            not self.paths.authoring_mode
            and not self.initialized()
            and self.first_initialization_phase() is None
        ):
            self.paths.write_initialization_phase("stages")

    def compose_for_initialization(self) -> dict[str, Any] | None:
        outcome = self.request_compose(trigger="init", wait=True)
        if not outcome.failed:
            return None
        cause = outcome.first_error_diagnostic() or "no diagnostic recorded"
        return {
            "ok": False,
            "errors": [{
                "field": "_compose",
                "message": (
                    f"Skill composition failed: {cause}. The project "
                    "was created; fix the cause and submit again to compose."
                ),
            }],
        }

    def initialize_project(
        self, *, on_created: Callable[[], Any] | None = None
    ) -> dict[str, Any]:
        """Create the project and bring it into normal initialized-project mode.

        ``on_created`` fires once, as soon as the store is ready —
        the moment ``.openphysics/``, ``graph.db`` and ``config.json`` all
        exist — and before the slower capability screen, provider setup and
        (in the caller) compose and onboarding work. The daemon publishes its
        lock there, so a client activating mid-initialization discovers and
        attaches to this daemon.

        First-run setup advances the marker from ``stages`` to ``compose``.
        A successful compose clears that phase through any compose route.

        Where the database is stamped below this build's schema version, the
        store-create step runs the migration chain, and it does so under the
        migration lock (``ProjectPaths.migration_lock_path``), waited for up to
        :data:`.project.MIGRATION_LOCK_WAIT_S`, as the daemon's start-up
        migration runs it; a wait that runs out raises.
        """
        was_initialized = self.initialized()
        self.begin_first_initialization()
        phase = self.first_initialization_phase()
        if hasattr(self.store, "ensure_project"):
            from . import project
            from .oscompat import FileLock
            from .store import migration

            stamped = migration.stamped_schema_version(self.paths.db_path)
            if stamped is not None and 0 < stamped < migration.SCHEMA_VERSION:
                with FileLock(
                    self.paths.migration_lock_path,
                    timeout_seconds=project.MIGRATION_LOCK_WAIT_S,
                ).acquire():
                    with migration.schema_migration_lock_held(self.paths.migration_lock_path):
                        self.store.ensure_project()
            elif stamped != migration.SCHEMA_VERSION or phase != "compose" or not was_initialized:
                self.store.ensure_project()
        elif hasattr(self.store, "initialize_project"):
            self.store.initialize_project()
        else:
            self.paths.ensure_dirs()
            self.paths.save_config(self.settings)
        if on_created is not None:
            on_created()
        health = self.health()
        if phase == "stages" and health["initialized"]:
            # Applicability changed from the pre-init empty readiness envelope to
            # a research project. Advance both report epochs synchronously,
            # before setup, composition or any new result can publish. Creating
            # `.openphysics/` changes what the reports say about the project,
            # not what the host has installed.
            self.invalidate_reports()
            if not was_initialized:
                self.logger.info(
                    "daemon",
                    "daemon_initialized_project",
                    "Pre-init daemon promoted into initialized-project mode.",
                    context={"project_root": str(self.paths.root)},
                )
            if self.paths.settings_layers()["project"].get("capability_host_screened") is not True:
                self._init_progress_stage("capabilities")
                self._disable_absent_capabilities()
            # After the screen, so a Python the screen just disabled builds no
            # environment; before composition, because the Python capability
            # advertises the venv's interpreter and the bundles name it.
            self.ensure_project_venv(trigger="initialize_project")
            # Run the setup actions the provider names for init, in the order it
            # names them (the configure step of every provider retires a
            # previous harness's OpenPhysics artifacts before it writes), so the
            # harness is MCP-ready by the time the wizard opens Step 2 (the
            # Assistant fill-helper calls a post-init MCP tool). The rest of a
            # provider's actions — dismissing readiness findings — are answers
            # to a workspace a person has looked at, and run only through
            # ``POST /provider/setup-action``. A provider switch runs this same
            # step from ``update_provider_setting``.
            self._init_progress_stage("provider_setup")
            if not self.paths.authoring_mode:
                self.run_initial_provider_setup()
                # A new project starts on the provider's default staffing
                # preset; the wizard wrote the provider before init.
                self.seed_default_staffing(trigger="initialize_project")
            # Set the research project up as a git workspace — but only once the
            # capability choice is finalized, so a user who declines git in the
            # wizard never gets a repo. A bare wizard Step-1 submit reaches here
            # with no research_question and capabilities still at defaults, so it
            # defers to commit_wizard_step2. The CLI single-shot path applies the
            # full payload (capabilities included) before this transition, so
            # research_question is already set and the git choice is known — set
            # up now. Best effort: the helper returns a status dict and never
            # raises, so a git problem cannot abort initialization.
            # Gate on bootstrap being finished, not on a field being present:
            # Step-2 fields are written live, so `research_question` lands as the
            # user types — long before they have chosen the git capability. The
            # two-step wizard defers this to `commit_wizard_step2`; only the CLI
            # single-shot path (which supplies everything up front and flips the
            # flag at init) reaches it here.
            if not self.paths.load_config().get("wizard_active", True):
                self._ensure_git_workspace()
            self.paths.write_initialization_phase("compose")
            self.invalidate_readiness_report()
        return health

    def _disable_absent_capabilities(self) -> list[str]:
        """Fresh-init host screen: disable capabilities the host cannot locate.

        The seeded config enables every capability but Cartography; this pass
        runs the same
        screen the wizard panel greys entries with
        (:func:`capabilities.base.screen_availability` — only a ``blocking``
        check screens out, so a network warning never disables anything) and
        flips ``capabilities.<id>.enabled`` off for the absent ones, actor
        ``system``, before the first automatic compose. Parent
        capabilities only: a child composes through its parent plus its own
        package probe (``state.<child>_active``), and its packages may be
        provisioned into the project env after init. A completed screen writes
        its stamp and disables together. An exception while probing leaves the
        screen unstamped.
        Returns the disabled capability ids.
        """
        try:
            host_snapshot = self._capability_host_snapshot_for_ui()
            if self._host_snapshot_has_probe_errors(host_snapshot):
                return []
            availability_fn = self._capability_availability
            # Focused callers historically replace this screening seam with a
            # one-argument ``lambda settings``. Production receives the owned
            # snapshot explicitly, while retaining that narrow compatibility
            # surface avoids treating a test/embedding screen result as a
            # fail-open probe error.
            parameters = inspect.signature(availability_fn).parameters
            availability = (
                availability_fn(self.paths.load_config(), host_snapshot)
                if len(parameters) >= 2
                else availability_fn(self.paths.load_config())
            )
        except Exception:
            return []  # fail open: a screening error never strips anything
        disabled: list[str] = []
        for cap_id, record in sorted(availability.items()):
            if record.get("is_child"):
                continue
            if record.get("available") or record.get("venv_available"):
                continue
            disabled.append(cap_id)
        was_git = self._git_enabled()
        self.store.record_capability_host_screen(disabled)
        if disabled:
            self._reconcile_git_on_enable(was_git)
            self._invalidate_for_config_paths(f"capabilities.{cap}.enabled" for cap in disabled)
            self.logger.info(
                "capability",
                "init_disabled_absent_capabilities",
                "Host screen disabled capabilities not located at project "
                "init: " + ", ".join(disabled),
                context={"capabilities": disabled},
            )
        return disabled

    def upgrade_project(
        self,
        *,
        backup: bool = False,
        harnesses: list[str] | tuple[str, ...] | None = None,
    ) -> dict[str, Any]:
        """Re-run adapter regeneration for the project's configured harness(es)
        under the authored-source-safety contract.

        Default (``backup=False``): any existing file the regeneration would
        overwrite with different bytes blocks the upgrade — the drift is
        reported and the project snapshot is restored (``blocked`` / ``ok=False``),
        so the caller can inspect the pre-update diff and opt in. ``backup=True`` stages
        the files of the pre-upgrade surface to
        ``.openphysics/upgrade-backup/<timestamp>/`` (the fixed recovery
        location) BEFORE regenerating, so an
        interrupted run always leaves an on-disk pre-image; the stage is kept
        only where a file drifted or the regeneration removed one, and is
        then pruned to those files. Each copy has its file's mode. A stage
        that cannot be pruned is kept as it stands, and the answer's
        ``backup`` lists what it holds. A copy that cannot be written raises
        :class:`UpgradeBackupError`, the partial copy removed and nothing
        changed in the project outside the staging directory. A copy that
        cannot be discarded is named.

        Reuses :func:`openphysics.adapters.regenerate` (no parallel render
        path). Drift is measured by snapshotting the paths a regeneration of
        the upgrade's harnesses can write or remove
        (:func:`.providers._regeneration_surface.regeneration_surface`),
        regenerating in place, and diffing on-disk bytes; a blocked run, one
        whose composition or render fails, and one that raises anywhere
        between the snapshot and the decision restore the snapshot. Writes to
        the shared Codex config persist and are reported on a blocked or failed
        upgrade. An exception is logged with its traceback before the restore.
        Where the restore succeeded, the upgrade raises
        :class:`UpgradeRegenerationError`, whose cause it is.
        A restore that cannot put a path back raises
        :class:`UpgradeRestoreError`, which names it. User prose
        outside adapter-managed blocks — including the seeded USER RULES region
        — is preserved by the merge writers by construction and so never
        registers as drift.
        """
        from .adapters import regenerate
        from .providers.codex_global_config import track_config_writes
        from .providers.registry import provider_names

        config = (
            self.store.load_config()
            if hasattr(self.store, "load_config")
            else self.paths.load_config()
        )
        staff = config.get("staff", [])
        capabilities = config.get("capabilities", {})
        compose_state = self.compose_state_snapshot(settings=config)
        if harnesses:
            target_harnesses: tuple[str, ...] = tuple(harnesses)
        else:
            configured = config.get("provider")
            target_harnesses = (configured,) if configured else provider_names()

        def _response(**overrides: Any) -> dict[str, Any]:
            base: dict[str, Any] = {
                "ok": True,
                "blocked": False,
                "drift": [],
                "regenerated": [],
                "backup_dir": None,
                "backup": [],
                "version": backend_version(),
                "harnesses": list(target_harnesses),
            }
            base.update(overrides)
            return base

        # The critical section: from the pre-image snapshot through the
        # restore-or-apply decision. Held against every other writer of the
        # adapter surface, in this process and across processes, so a compose
        # cannot land between the regeneration and the restore and leave
        # regenerated bytes on disk under a "no changes were made" report.
        # ``compose_state_snapshot`` above stays outside: it reads host
        # inputs and writes nothing.
        def _regenerate_under_mutex() -> dict[str, Any]:
            snapshot = _snapshot_adapter_outputs(self.paths, harnesses=target_harnesses)
            root = self.paths.root

            # With --backup, stage the full pre-upgrade adapter surface to disk
            # BEFORE regenerating, so an interrupted run always leaves an on-disk
            # pre-image (the in-memory snapshot alone would be lost on a crash).
            # Discarded below when nothing actually drifts.
            backup_root: Path | None = None
            if backup:
                backup_root = _upgrade_backup_root(self.paths)
                _stage_backup(root, backup_root, snapshot)

            def _discard_backup() -> dict[str, Any]:
                if backup_root is None or _remove_copy(backup_root):
                    return {}
                backup_dir = _shown(root, backup_root)
                return {
                    "backup_dir": backup_dir,
                    "backup": _held_files(backup_root),
                    "warnings": [_BACKUP_DISCARD_FAILED.format(backup_dir=backup_dir)],
                }

            def _kept_backup() -> str | None:
                # A restore that could not put everything back keeps the copy
                # the failure paths would otherwise discard, and names it.
                if backup_root is None or _lstat_or_none(backup_root) is None:
                    return None
                return _shown(root, backup_root)

            warnings: list[str] = []

            def _restore(why: list[str]) -> dict[str, Any]:
                # Raises UpgradeRestoreError, the staged copy kept, where
                # anything could not be put back.
                _restore_adapter_outputs(
                    self.paths, snapshot, why=[*why, *warnings], backup_dir=_kept_backup()
                )
                return _discard_backup()

            def _failure(why: list[str], **fields: Any) -> dict[str, Any]:
                kept = _restore(why)
                notices = [*warnings, *kept.pop("warnings", [])]
                if notices:
                    fields["warnings"] = notices
                return _response(ok=False, **fields, **kept)

            # From the regeneration through the drift decision, any exception
            # logs the exception before trying to restore the snapshot, which
            # can itself fail.
            try:
                with track_config_writes() as codex_writes:
                    try:
                        result = regenerate(
                            self.paths.root,
                            staff=staff,
                            capabilities=capabilities,
                            harnesses=target_harnesses,
                            compose_state=compose_state,
                        )
                    finally:
                        warnings = [
                            _CODEX_CONFIG_KEPT.format(path=path) for path in sorted(codex_writes)
                        ]
                measured = (
                    self._upgrade_drift(result, snapshot, staff, capabilities, compose_state)
                    if result.ok
                    else None
                )
            except Exception as exc:
                why = [_RESTORED_AFTER_ERROR, f"  - {type(exc).__name__}: {exc}"]
                self.logger.error(
                    "upgrade",
                    "upgrade_regeneration_error",
                    "\n".join(why),
                    context={
                        "harnesses": list(target_harnesses),
                        "traceback": "".join(traceback.format_exception(exc)),
                    },
                )
                kept = _restore(why)
                restored = _PROJECT_FILES_PUT_BACK if warnings else _PUT_BACK_AFTER_ERROR
                lines = [*why, restored, *warnings, *kept.get("warnings", [])]
                raise UpgradeRegenerationError("\n".join(lines)) from exc

            if not result.composition.ok:
                # Composition failed; undo any in-place writes and drop the backup.
                errors = [
                    d.message
                    for d in result.composition.diagnostics
                    if getattr(d, "severity", None) == "error"
                ]
                return _failure(
                    [_RESTORED_AFTER_COMPOSITION, *(f"  - {e}" for e in errors)],
                    error="composition_failed",
                    diagnostics=errors,
                )
            if measured is None:
                # A harness failed to render; the pass went on past it, so the
                # others' writes are undone with it and the backup dropped.
                diagnostics = [
                    message
                    for per in result.per_harness.values()
                    for message in per.diagnostics
                ]
                return _failure(
                    [_RESTORED_AFTER_RENDER, *(f"  - {m}" for m in diagnostics)],
                    error="render_failed",
                    diagnostics=diagnostics,
                )

            drift, regenerated = measured
            if drift and not backup:
                return _failure(
                    [
                        _RESTORED_AFTER_DRIFT.format(
                            count=len(drift), version=backend_version()
                        ),
                        *(f"  ~ {rel}" for rel in drift),
                    ],
                    blocked=True,
                    drift=drift,
                )

            removed = _removed_files(root, snapshot) if backup else []
            if backup and (drift or removed):
                # Prune the pre-staged surface to the files that drifted and the
                # files the regeneration removed — the rest were staged only as
                # crash-safety during the overwrite window and need not linger
                # in the recovery dir. A copy that cannot be pruned is kept as
                # it stands and named, with what it holds.
                assert backup_root is not None
                kept = set(drift) | set(removed)
                backup_dir_rel = _shown(root, backup_root)
                fields: dict[str, Any] = {"backup_dir": backup_dir_rel}
                if _prune_backup(backup_root, kept):
                    fields["backup"] = sorted(kept)
                else:
                    fields["backup"] = _held_files(backup_root)
                    fields["warnings"] = [_BACKUP_PRUNE_STOPPED.format(backup_dir=backup_dir_rel)]
            else:
                # --backup with nothing drifted or removed (nothing to
                # recover), or no backup asked.
                fields = _discard_backup()

            return _response(
                drift=drift,
                regenerated=regenerated,
                **fields,
            )

        try:
            with self._compose_mutex():
                return _regenerate_under_mutex()
        except ComposeLockTimeout:
            # The wait expired before the snapshot, so no byte was touched.
            return _response(ok=False, error="compose_lock_timeout")

    def _upgrade_drift(
        self,
        result: Any,
        snapshot: _AdapterSnapshot,
        staff: Any,
        capabilities: dict[str, Any],
        compose_state: Any,
    ) -> tuple[list[str], list[str]]:
        """What an upgrade's regeneration ``result`` drifted from the
        ``snapshot``, and what it regenerated: the destinations, from the
        project root, whose bytes differ from the snapshot's outside the
        spans of the substitution tokens."""
        root = self.paths.root
        # Each rendered destination keeps the harness and RenderTarget that
        # produced it: the substitution mask needs the harness to compose its
        # sentinel counterpart and the target's ``bundle_id`` to find the bundle
        # inside it. A destination two harnesses both claim has no single
        # producer, so it is never masked (today `.claude/`, `.codex/`,
        # `.opencode/` and `.openphysics/generated/<harness>/` do not
        # collide).
        target_owner: dict[Path, tuple[str, Any]] = {}
        shared_destinations: set[Path] = set()
        for harness_name, per in result.per_harness.items():
            for target in per.targets:
                dest = Path(target.destination)
                owner = target_owner.get(dest)
                if owner is None:
                    target_owner[dest] = (harness_name, target)
                elif (owner[0], owner[1].bundle_id) != (harness_name, target.bundle_id):
                    shared_destinations.add(dest)

        masker = _SubstitutionDriftMask(
            staff=staff,
            capabilities=capabilities,
            compose_state=compose_state,
        )

        target_paths: set[Path] = set()
        for per in result.per_harness.values():
            for dest in per.written_files:
                target_paths.add(Path(dest))
        drift: list[str] = []
        regenerated: list[str] = []
        for dest in sorted(target_paths, key=str):
            try:
                rel = dest.relative_to(root)
            except ValueError:
                # A global target (e.g. ~/.codex/config.toml) — outside the
                # project's authored-source surface; not drift-tracked.
                continue
            regenerated.append(str(rel))
            before = snapshot.get(dest)
            # A destination the snapshot left out is not counted: the
            # restore cannot put it back.
            current = _harness_files.read_bytes(dest)
            after = None if isinstance(current, _harness_files.Cannot) else current
            if before is None or after is None or before == after:
                continue
            owner = target_owner.get(dest)
            if (
                dest not in shared_destinations
                and owner is not None
                and masker.differs_only_in_substitutions(
                    harness=owner[0],
                    bundle_id=owner[1].bundle_id,
                    before=before,
                    after=after,
                )
            ):
                continue
            drift.append(str(rel))
        return drift, regenerated

    def get_settings(self) -> dict[str, Any]:
        return self.store.load_config() if hasattr(self.store, "load_config") else self.paths.load_config()

    def get_settings_resolved(self) -> dict[str, Any]:
        """Return the Settings-webview's effective config plus the
        three cascade layers (install-default -> user-global -> project) and
        per-leaf provenance, so the panel can show each setting's applied value,
        where it comes from, and its override stack."""
        return self.paths.settings_with_provenance()

    def list_cluster_graphs(self) -> dict[str, Any]:
        """Read state for the cluster-graph panel and base-DAG overlay.

        Enumerates cluster graphs, computes derived edges + recently-changed-members + quality
        warnings per cluster, and returns a snapshot the panel can
        consume directly. ``cluster_graph_changed`` invalidations cue the
        panel to re-call.

        Rendered files under
        ``.openphysics/generated/cluster_graphs/`` are daemon-rendered
        derived artifacts. The base-DAG mutation path bumps the
        ``cluster_graph`` revision, the SSE event fires, and the panel
        re-fetches here — so this is the right place to refresh the
        rendered files lazily on read.
        """
        from .capabilities.cartography import (
            cluster_graph_snapshot,
            render_cluster_graph,
        )

        graph_ids = self.store.list_cluster_graph_ids()
        if not graph_ids:
            return {"cluster_graphs": []}
        snapshots: list[dict[str, Any]] = []
        for graph_id in graph_ids:
            snapshot = cluster_graph_snapshot(self.store, graph_id)
            # Re-render the disk artifact only when the revision changed since
            # this process last rendered it — not on every read.
            revision = snapshot["revision"]
            if self._cluster_render_revision.get(graph_id) != revision:
                render_cluster_graph(
                    self.store, self.paths, graph_id, snapshot=snapshot
                )
                self._cluster_render_revision[graph_id] = revision
            snapshots.append(snapshot)
        return {"cluster_graphs": snapshots}

    # ---- Wizard payload validation -----------------------------------

    def validate_wizard_draft(
        self,
        draft: dict[str, Any] | None,
        *,
        step: int | None = None,
    ) -> dict[str, Any]:
        """Validate a wizard draft without mutating project state.

        ``step=1`` validates Step-1 preferences; ``step=2`` validates the
        Step-2 project-info form; ``step=None`` validates the full draft
        (the shape ``/project/initialize`` accepts).
        """
        from .wizard import validate_full, validate_step

        if step is None:
            result = validate_full(draft)
        else:
            result = validate_step(int(step), draft)
        return result.to_payload()

    @staticmethod
    def _apply_project_fields_to_config(
        config: dict[str, Any], normalized: dict[str, Any]
    ) -> None:
        for name, value in normalized.items():
            if name == "provider":
                config["provider"] = value
            elif name in {
                "make_plan_if_none_present",
                "knowledge_source_strictness",
                "max_rounds",
                "verdict_threshold",
                # Must match `_WORKFLOW_FIELD_NAMES`, the live path's flattener:
                # a field in one set and not the other lands at a different config
                # location depending on which path wrote it.
                "review_threshold",
            }:
                config.setdefault("workflow", {})[name] = value
            elif name == "capabilities":
                merged = dict(config.get("capabilities") or {})
                for cap_id, payload in value.items():
                    existing = dict(merged.get(cap_id) or {})
                    if isinstance(payload, dict):
                        existing.update(payload)
                    merged[cap_id] = existing
                config["capabilities"] = merged
            else:
                config[name] = value

    # ---- Target REST shadow ------------------------------------------
    #
    # The store-level writers bump ``project_state_revisions.targets``
    # inside their SQL transaction, so cross-process MCP writes share
    # the same revision the daemon SSE generator polls (MCP server
    # independence).

    # ``target_create`` / ``target_propose`` deliberately have no service
    # shim: ``_call_component`` falls through to the store methods, whose
    # concrete keyword-only signatures carry the actor defaults (human /
    # agent) and give the daemon's ``_splat`` a real signature to validate
    # request bodies against (a ``**kwargs`` shim skips the unknown-key 400
    # and surfaces a TypeError 500 instead).

    def target_update(self, target_id: str, **changes: Any) -> dict[str, Any]:
        actor = changes.pop("actor", "human")
        # ``active`` is dashboard-only — never accepted via REST or MCP.
        changes.pop("active", None)
        # With the effective `workflow.auto_target` off, an agent's content edit
        # while the current revision has work to supersede stages for user review
        # instead of applying — accepting it restarts the review loop, and that
        # call belongs to the user. Under the setting the decision is delegated:
        # the agent's edit takes the path a human's takes, with every refusal of
        # a bump, and a staged edit stands for the user to resolve. The store
        # applies the gate inside the update's own transaction; the actor policy
        # deciding who gates is this layer's.
        # The Analyst's own brief/report rows are not work its edit would
        # supersede — it is dispatched to plan a target, not to produce the
        # target's deliverables. Computed here because the role machinery lives
        # in the service; the store calls the classifier on the keys in its write snapshot.
        gated = actor == "agent" and not effective_workflow_flag(
            self.get_settings(), "auto_target"
        )
        result = self.store.target_update(
            target_id,
            actor=actor,
            ignore_role_sets=self._analyst_in_snapshot,
            stage_when_gated=gated,
            **changes,
        )
        gate = result.pop("_gate", "apply")
        if result.get("staged_pending_edit"):
            return result
        content_changed = result.pop("_content_changed", False)
        # A gated agent content edit on a revision with no produced work applies
        # without a bump, but the sign-off the target carried predates it — so
        # the target falls back to `draft` and the existing draft gate is the
        # re-sanction surface. The gate already classified this
        # (``"reapprove"``); the disposition travels here rather than being
        # re-derived, so the two cannot drift. A human edit, and an agent's under
        # the setting, applies in place.
        if gated and gate == "reapprove" and content_changed:
            demoted_from = result.get("state")
            refreshed = self.store.demote_target_on_edit(target_id, actor=actor)
            if "revision_warning" in result:
                refreshed["revision_warning"] = result["revision_warning"]
            # The caller's own edit caused the demotion; the payload says so,
            # or the agent reads the draft state as someone else's doing.
            refreshed["demoted_from"] = demoted_from
            result = refreshed
        return result

    def resolve_target_pending_edit(
        self,
        target_id: str,
        *,
        accept: bool,
        actor: str = "human",
        edit_token: Any = None,
        require_token: bool = False,
    ) -> dict[str, Any]:
        """Apply or discard the staged agent edit, with the Analyst exemption.

        The accept runs the ordinary edit path, so it must read the same work
        and dispatch-in-motion sets a direct edit does — including the Analyst
        carve-out, which is resolved here because the role machinery lives in
        the service and the store stays role-agnostic. ``edit_token`` names the
        staged edit the person was shown, and ``require_token`` says an accept
        must carry one; the store judges both inside its transaction.
        """
        return self.store.resolve_target_pending_edit(
            target_id,
            accept=accept,
            actor=actor,
            ignore_role_sets=self._analyst_in_snapshot,
            edit_token=edit_token,
            require_token=require_token,
        )

    def target_get(self, target_id: str) -> dict[str, Any]:
        row = self.store.target_get(target_id)
        deps = row.get("dependencies")
        if deps:
            # Enrich for the get_target completion markers (agent + dashboard).
            return {**row, "dependency_states": self.store.dependency_states(deps)}
        return row

    def resolve_target(self, ref: str) -> str:
        """Resolve an agent/CLI target reference (id or label) to the internal id.

        The shared chokepoint for the label-addressing surfaces (MCP target and
        comm tools; the CLI resolves via the daemon). Errors are phrased by the
        caller's reference, never a different internal id."""
        return self.store.resolve_target_ref(ref)

    def target_delete(
        self, target_id: str, *, actor: str = "human", dry_run: bool = False
    ) -> dict[str, Any]:
        return self.store.target_delete(target_id, actor=actor, dry_run=dry_run)

    def target_transition(
        self,
        target_id: str,
        *,
        to_state: str,
        actor: str = "human",
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Apply a requested target lifecycle transition over the validated graph.

        Resolves ``current → to_state`` to its transition module; daemon-owned
        edges (``inflight → complete``, decided on subagent stop) and edges
        absent from the graph raise :class:`InvalidTransition`.
        """
        from .workflow.transitions import apply_target_transition

        current = self.store.target_get(target_id)
        # Readying a draft is the user's sign-off: the
        # edge marks the target dispatchable AND joins it to the active set in
        # one transaction, so an agent promoting its own proposals would put
        # them straight into the dispatch flow. `workflow.auto_target` delegates
        # that sign-off deliberately.
        if (
            actor != "human"
            and current.get("state") == "draft"
            and to_state == "ready"
            and not effective_workflow_flag(self.get_settings(), "auto_target")
        ):
            raise ValidationError(
                "draft → ready is the user's sign-off: it marks the target "
                "dispatchable and adds it to the active set. Ask the user to "
                "ready it, or the user may enable the workflow.auto_target "
                "setting (or workflow.full_auto) to delegate promotion."
            )
        return apply_target_transition(
            self.store,
            target_id,
            to_state,
            actor=actor,
            reason=reason,
            ignore_role_sets=self._analyst_in_snapshot,
        )

    def compose_state_snapshot(
        self,
        *,
        settings: dict[str, Any] | None = None,
        _host_snapshot: Mapping[str, Any] | None = None,
        provider: Any = None,
    ) -> Any:
        """Return a :class:`ComposeState` reflecting current project state.

        Merges config (durable settings) with live ``project_state_values``
        rows so the compositor's predicate evaluator sees the
        same view dashboards / startup briefs do. Non-persisted
        conceptual keys (see ``_derive_compose_state``) are
        overlaid last so predicates can gate on derived state without a
        daemon write surface.

        ``provider`` is the adapter a compose pass bound; without one the
        active provider's is resolved and read through :attr:`provider`.
        """
        from .skills import load_builtin_source_library
        from .skills.composer import build_compose_state

        if settings is None:
            settings = self.get_settings()
        if _host_snapshot is None:
            # Compose/diagnostic/artifact reads are ordinary host-snapshot
            # consumers. Acquire once at this public boundary and thread the
            # immutable copy through every derived capability predicate; only an
            # explicit force/no-cache boundary advances host/report epochs.
            _host_snapshot = self._capability_host_snapshot_for_ui()
        project_state_values: dict[str, Any] = {}
        list_values = getattr(self.store, "list_state_values", None)
        if callable(list_values):
            try:
                project_state_values = list_values() or {}
            except Exception:
                project_state_values = {}
        derived = self._derive_compose_state(
            settings,
            project_state_values,
            _host_snapshot=_host_snapshot,
            provider=provider,
        )
        if derived:
            project_state_values = {**project_state_values, **derived}
        # Pass the role metadata so induced Critics reach the ``staffing.*``
        # predicate keys. The library load itself is signature-cached;
        # passing it spares build_compose_state rebuilding this lookup map.
        try:
            known_roles = {
                r.role_id: r
                for r in load_builtin_source_library().list_role_metadata()
            }
        except Exception:
            known_roles = None
        return build_compose_state(settings, project_state_values, known_roles)

    def _derive_compose_state(
        self,
        settings: dict[str, Any],
        project_state_values: dict[str, Any],
        *,
        _host_snapshot: Mapping[str, Any] | None = None,
        provider: Any = None,
    ) -> dict[str, Any]:
        """Compute non-persisted compose-state keys — the conceptual frame.

        Some predicate-gating keys live as conceptual vocabulary rather
        than tracked workflow state: they
        do not persist, do not drive compose triggers, and have no
        daemon write surface. The composer still needs them in the
        ``ComposeState`` so fragments can gate on them. This method
        derives those keys from observable persisted state at compose
        time.
        """
        derived: dict[str, Any] = {}
        derived["state.merged_main"] = self._derive_merged_main(settings)
        # The configured agent-harness provider id, so fragments can gate
        # harness-specific instruction (e.g. Codex subagent-spawn rules).
        from .vocab import PROVIDER

        harness = str(settings.get("provider") or PROVIDER.default)
        derived["state.harness"] = harness
        # That harness's skill-invocation character, so authored text naming a
        # skill to invoke (and the generated cold-open sentence) spells it the
        # way this harness does. Read off the adapter beside `state.harness`,
        # from the same settings: the compositor never maps a harness to a
        # character itself. For the active provider it is the instance's own —
        # the class a version resolution chose, resolved first unless a compose
        # pass already resolved and bound it — and for any other harness the
        # registered class's.
        if provider is None:
            self._resolve_harness_version()
            provider = self.provider
        if getattr(provider, "provider_name", None) == harness:
            prefix_source: Any = provider
        else:
            from .providers.registry import provider_adapter_classes

            prefix_source = provider_adapter_classes().get(harness)
        derived["state.skill_prefix"] = str(
            getattr(prefix_source, "skill_command_prefix", "") or ""
        )
        derived.update(
            self._derive_capability_active(settings, _host_snapshot=_host_snapshot)
        )
        return derived

    def _derive_capability_active(
        self,
        settings: dict[str, Any],
        *,
        _host_snapshot: Mapping[str, Any] | None = None,
    ) -> dict[str, bool]:
        """Derive ``state.<cap>_active`` for every parent + child capability.

        Projects the ``active`` bool from :meth:`_capability_availability` into the
        ``state.<cap>_active`` keys the compose gate reads. Keys are statically
        registered in ``KNOWN_STATE_KEYS``.
        """
        if _host_snapshot is None:
            # Preserve the historical explicit private characterization seam:
            # direct callers ask to derive from live host facts. Production
            # compose/diagnostic/artifact paths enter through
            # ``compose_state_snapshot`` and always inject its ordinary TTL-joined
            # snapshot, so they never reach this force boundary.
            self.invalidate_host_topology()
            _host_snapshot = self._capability_host_snapshot_for_ui()
        avail = self._capability_availability(settings, _host_snapshot)
        return {f"state.{cap_id}_active": rec["active"] for cap_id, rec in avail.items()}

    def _capability_host_snapshot_uncached(self) -> dict[str, Any]:
        """Probe capability-host topology once, with no configuration overlays.

        The snapshot owns every expensive host fact shared by readiness,
        capabilities, compose-state and configured-tool comparison: each parent's
        as-if-enabled machine probes and the availability they screen to, plus
        every composed child's system/venv package-presence result. ``enabled``,
        install jobs and identity are deliberately absent because those are
        current outer-report state — and the probes are taken through
        ``host_readiness_checks`` for the same reason, so a capability the user
        switches off leaves this snapshot untouched and the assembly layers
        synthesize its disabled view from live config.

        This method is called only by :meth:`_capability_host_snapshot_for_ui`,
        which registers a single owner before entering it. No report/cache lock is
        held here.
        """
        from .capabilities.base import (
            clear_package_presence_cache,
            screen_availability,
        )

        # Package presence has its own process-wide memo. The shared snapshot is
        # now the topology lifetime authority, so a new 30-second snapshot owner
        # must not inherit a 60-second child-package result from the old epoch.
        clear_package_presence_cache()
        registry = self.capabilities
        capabilities: dict[str, dict[str, Any]] = {}
        availability: dict[str, dict[str, Any]] = {}
        plugins_by_id: dict[str, Any] = {}
        for capability in registry.list():
            cap_id = capability.capability_id
            plugins_by_id[cap_id] = capability
            error: dict[str, str] | None = None
            try:
                checks = list(capability.host_readiness_checks())
                available, reason = screen_availability(checks)
            except Exception as exc:
                # Availability screening fails open; the readiness and
                # capabilities assemblies degrade the errored capability onto
                # its own warning row while every sibling's checks stand.
                checks = []
                available, reason = True, ""
                error = {
                    "exception_type": type(exc).__name__,
                    "exception": str(exc),
                }
            capabilities[cap_id] = {
                "readiness_checks": copy.deepcopy(checks),
                "available": available,
                "unavailable_reason": reason,
                "error": error,
            }
            availability[cap_id] = {
                "available": available,
                "venv_available": self._parent_venv_available(capability),
                "is_child": False,
                "parent_id": None,
            }

        for child_id, child_info in self._composed_children_info().items():
            if child_id in plugins_by_id:
                # Defensive: validated source metadata forbids a plugin-backed
                # capability from also being a composed child.
                continue
            parent_id = child_info["parent_id"]
            package_name = child_info["package_name"]
            parent_plugin = plugins_by_id.get(parent_id)
            parent_ok = bool(availability.get(parent_id, {}).get("available"))
            system_presence = self._child_package_presence(
                parent_plugin, "package_present", package_name
            )
            venv_presence = self._child_package_presence(
                parent_plugin, "venv_package_present", package_name
            )
            availability[child_id] = {
                "available": parent_ok
                and self._presence_counts_available(system_presence),
                "venv_available": self._presence_counts_available(venv_presence),
                "is_child": True,
                "parent_id": parent_id,
                "package_name": package_name,
                "system_presence": system_presence,
                "venv_presence": venv_presence,
                "env_probe_error": self._child_env_probe_error(
                    parent_plugin, system_presence, venv_presence
                ),
            }
        return {
            "capabilities": capabilities,
            "availability": availability,
        }

    def _capability_availability(
        self,
        settings: dict[str, Any],
        host_snapshot: Mapping[str, Any] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Per-capability availability record: ``{available, venv_available, active,
        is_child, parent_id}`` for every parent + child.

        ``active = enabled && (available || venv_available)``; a **child**
        additionally conjoins its parent's ``enabled`` (``state.<child>_active`` means
        "this content composes", and a disabled parent composes nothing). ``enabled``
        reads ``capabilities.<id>.enabled`` (absent⇒``False``, the compose-gate
        default). A **parent**'s ``available`` is the
        2-way host screen (``screen_availability``); ``venv_available`` is whether it
        exposes a project-venv interpreter (Python; ``False`` for no-venv caps). A
        child (from a parent's ``composes_capabilities``) reuses the parent's
        environments:
        ``available = available(parent) && package_present(child, system)`` and
        ``venv_available = venv_available(parent) && package_present(child, venv)`` — each
        parent-gated (the dependency guarantee), each three-way (present /
        confident-absent / error→fail-open). The probe form is per-family:
        Python children run a find-don't-load ``find_spec`` under the respective
        interpreter; Julia children read the project ``Project.toml`` ``[deps]``
        (declared-in-project-env semantics — no Julia spawn). Julia is a no-venv
        capability: no venv probe, so its children's venv axis is ``False``.

        This is the source-library ↔ plugin-registry join and the single source
        the compose-state overlay and ``capabilities_report`` read.
        """
        capabilities_config = settings.get("capabilities") or {}
        if host_snapshot is None:
            host_snapshot = self._capability_host_snapshot_for_ui()
        raw_availability = host_snapshot.get("availability") or {}
        out: dict[str, dict[str, Any]] = {}
        for cap_id, raw_record in raw_availability.items():
            record = copy.deepcopy(dict(raw_record))
            child_enabled = self._capability_enabled(capabilities_config, str(cap_id))
            if record.get("is_child"):
                parent_enabled = self._capability_enabled(
                    capabilities_config, str(record.get("parent_id") or "")
                )
                record["active"] = bool(
                    child_enabled
                    and parent_enabled
                    and (record.get("available") or record.get("venv_available"))
                )
            else:
                record["active"] = bool(
                    child_enabled
                    and (record.get("available") or record.get("venv_available"))
                )
            out[str(cap_id)] = record
        return out

    @staticmethod
    def _child_package_presence(parent_plugin: Any, method: str, package_name: str):
        """Raw :class:`PackagePresence` from the parent's ``method`` probe, or ``None``
        when the parent has no such probe (a no-venv parent has no venv probe)."""
        from .capabilities.base import PackagePresence

        probe = getattr(parent_plugin, method, None)
        if not callable(probe):
            return None
        try:
            return probe(package_name)
        except Exception:
            return PackagePresence.ERROR  # fail open

    @staticmethod
    def _presence_counts_available(presence: Any) -> bool:
        """``True`` when a presence counts as available (present OR error — fail
        open); ``False`` on a confident absent or no probe (``None``)."""
        from .capabilities.base import PackagePresence

        return presence is not None and presence is not PackagePresence.ABSENT

    @staticmethod
    def _has_venv_axis(plugin: Any) -> bool:
        """``True`` when the capability plugin carries the project-venv axis — the
        one venv-family predicate every consumer shares (availability, dead-cell,
        install control, install pre-flight): the plugin exposes
        ``resolve_venv_interpreter``. Python-family today; Julia/latex/… do not."""
        return callable(getattr(plugin, "resolve_venv_interpreter", None))

    def _child_env_probe_error(
        self, parent_plugin: Any, system_presence: Any, venv_presence: Any
    ) -> bool:
        """``True`` when the probe for the environment Install would provision errored
        — the dead-cell condition: the child renders fail-open ``active`` while
        Install stays fail-closed hidden, with no affordance to repair. For a
        venv-family parent (Python) that is the venv probe erroring while the venv
        interpreter resolves (a venv exists to answer); for a no-venv parent (Julia)
        it is the single project-env probe erroring (an unreadable ``Project.toml``).
        A clean present/absent is never a dead cell."""
        from .capabilities.base import PackagePresence

        if not self._has_venv_axis(parent_plugin):
            return system_presence is PackagePresence.ERROR
        if venv_presence is not PackagePresence.ERROR:
            return False
        return self._parent_venv_available(parent_plugin)

    @staticmethod
    def _capability_enabled(capabilities_config: Mapping[str, Any], cap_id: str) -> bool:
        """``capabilities.<id>.enabled`` with the absent⇒``False`` compose-gate default."""
        cap_config = capabilities_config.get(cap_id)
        if isinstance(cap_config, Mapping):
            return bool(cap_config.get("enabled", False))
        return bool(cap_config)

    @classmethod
    def _parent_venv_available(cls, capability: Any) -> bool:
        """``True`` when the capability exposes a resolvable project-venv interpreter
        (Python). A no-venv capability (Julia, latex, …) has no venv axis
        (:meth:`_has_venv_axis`) and returns ``False`` — its ``active`` collapses to
        ``enabled && available``."""
        if not cls._has_venv_axis(capability):
            return False
        try:
            return bool(capability.resolve_venv_interpreter())
        except Exception:
            return False

    def _composed_children_info(self) -> dict[str, dict[str, str]]:
        """Map ``child_id -> {parent_id, package_name}`` from the source library's
        ``composes_capabilities``. ``package_name`` is the child's importable /
        installable name (``resolved_package_name`` — differs from the id for Julia's
        Symbolics / DifferentialEquations). Empty when no children are authored.

        Best-effort: a library-load failure yields an empty map (no children derived)
        rather than raising through the compose-state path.
        """
        from .skills import load_builtin_source_library

        try:
            library = load_builtin_source_library()
            caps = library.list_capability_metadata()
        except Exception:
            return {}
        by_id = {c.capability_id: c for c in caps}
        info: dict[str, dict[str, str]] = {}
        for cap in caps:
            for child_id in getattr(cap, "composes_capabilities", ()) or ():
                if child_id in info:
                    # Defensive only: the loader hard-errors on multi-parent
                    # composition (composes_capabilities_duplicate), so a
                    # validated library never reaches this branch.
                    continue
                child_meta = by_id.get(child_id)
                package_name = (
                    child_meta.resolved_package_name if child_meta is not None else child_id
                )
                info[child_id] = {
                    "parent_id": cap.capability_id,
                    "package_name": package_name,
                }
        return info

    def _derive_merged_main(self, settings: dict[str, Any]) -> bool:
        """Derive ``state.merged_main`` from the staff list.

        ``True`` (joint-AO) when one enabled ``slot: main`` member carries **both**
        the Orchestrator and the Assistant — they compose as a single merged thread
        (a member carrying both plus extra roles, e.g.
        ``orchestrator--assistant--calculator``, still counts as joint).
        ``False`` (split-AO) otherwise — the two run as separate main threads, the
        default. The gating keys on the Orchestrator/Assistant pair, not on "any
        member with more than one ``must_be_main`` role", so the meaning is stable
        if the roster grows another main-only role. The shape is the staffing, not a
        stored field.
        """
        staff = settings.get("staff")
        if not isinstance(staff, (list, tuple)):
            return False
        for entry in staff:
            if not isinstance(entry, Mapping):
                continue
            if entry.get("slot") != "main" or not entry.get("enabled", True):
                continue
            # A `roles` that is no list, or a role that is no text, is the
            # composer's to refuse in its own diagnostic; it carries no role here.
            roles = set(staff_member_roles(entry))
            if {ORCHESTRATOR_ROLE_ID, ASSISTANT_ROLE_ID} <= roles:
                return True
        return False

    def invalidate_runtime_state(self, *components: str) -> None:
        """Drop rebuilt components and invalidate the report inputs they own.

        Mutation-local callers use this as their one service boundary. Keep the
        host-report policy here rather than making every dedicated setter know
        the cache internals: provider/capability replacement rebuilds the
        registry every report reads through, so both report shapes change, while
        a staffing replacement changes only skill/readiness assembly. Search,
        transcript and ambient graph state do not feed either report and
        deliberately remain cache-neutral.

        Reports only: the components rebuilt here read configuration, not the
        machine. A config path that can repoint an executable or a probe knob
        adds its own topology invalidation at the write site
        (:meth:`_host_report_invalidation_scope_for_config_path`).
        """
        targets = (
            set(components)
            if components
            else {"provider", "capabilities", "transcripts", "search"}
        )
        runtime_targets = targets & {
            "provider",
            "capabilities",
            "transcripts",
            "search",
        }
        if runtime_targets:
            with self._runtime_components_lock:
                self._drop_runtime_components_locked(runtime_targets)
        if targets & {"provider", "capabilities"}:
            self.invalidate_reports()
        elif "staffing" in targets:
            self.invalidate_readiness_report()

    def _drop_runtime_components_locked(self, components: set[str]) -> None:
        """Drop ``components`` and advance the generation; the caller holds
        ``_runtime_components_lock``. A dropped transcript watcher is held for
        the next build of the component (:meth:`_rebuilt_transcripts`)."""
        self._runtime_components_generation += 1
        if "transcripts" in components and self._transcripts is not None:
            self._retired_transcripts = self._transcripts
        for component in components:
            setattr(self, f"_{component}", None)
        if "capabilities" in components:
            # Capability config includes Git enablement and identity
            # fields. Fence an identity probe that captured the old
            # effective capability settings along with the registry.
            self._git_identity_generation += 1
            self._git_identity_cache = None
            self._git_identity_cache_at = 0.0

    def invalidate_external_settings_revision(self) -> None:
        """Synchronize this process after another service changed settings.

        ``BackendService`` instances are intentionally process-local lazy
        loaders, while config/revisions are shared through the project store.
        A daemon observer therefore needs one public boundary which drops
        every component that derives effective settings, clears the short Git
        identity cache, and advances both outer reports exactly once.  The
        transcript watcher it drops is held for the next build to take back
        (:meth:`_rebuilt_transcripts`).  It must
        be called by revision observation, not by normal in-process setters
        (which retain their narrower mutation policy).

        A foreign settings write is a configuration change, so it invalidates
        reports and leaves the host snapshot standing.  State that follows: an
        executable path hand-edited into another process's config is observed
        here with the machine facts still cached, so availability can read up to
        the snapshot TTL stale.  ``Cache-Control: no-cache`` on ``/readiness``
        is the immediate rescan.
        """
        with self._runtime_components_lock:
            self._drop_runtime_components_locked(
                {"provider", "capabilities", "transcripts", "search"}
            )
        self.invalidate_reports()

    def update_staff_setting(self, staff: list[Any]) -> dict[str, Any]:
        # A staffed Cartographer composes only while cartography is enabled:
        # ``common.effective_staff`` drops the role at the composition boundary,
        # so the roster is stored as given, with no special-case write here.
        config = self.store.update_staff_roster(
            lambda _roster: list(staff), validate=self._validate_main_staffing
        )
        # Staffing changes effective bundles and their readiness/staleness checks,
        # but it cannot change capability host probes or the capability report.
        self.invalidate_runtime_state("staffing")
        return config

    def save_staff_members(
        self, staff: Sequence[Any] | None = None, remove: Sequence[Any] | None = None
    ) -> dict[str, Any]:
        """Add, change and remove members, applied onto the roster as it stands.

        ``POST /settings/staff``. A member of ``staff`` whose ``uid`` a member of
        the roster carries is laid over it: each field the body's member
        carries is set, each it does not carry keeps the stored value, and the
        stored member keeps its place and the ``uid`` it is stored under. One
        whose ``uid`` no member carries, or that has none (it is given a
        ``uuid4``), is added as it is sent: a main member after the last main,
        first where the roster has none, and a subagent at the end. In a
        member of ``staff``, ``model: None`` and ``effort: None`` are the value
        none, and ``None`` in another field is the field not carried.
        ``remove`` takes out every member that carries one of its ``uid``s; one
        no member carries is passed over. A member the body names in neither
        stays. A ``uid`` is compared with its white space stripped, and a blank
        one is none. A member of the roster that has no ``uid`` is given one
        made from its place, the same at every attempt, so a refusal can name
        it and a ``remove`` take it out. Where several members carry one
        ``uid``, a member of ``staff`` is laid over the first and the others
        go; a roster entry that is no mapping is dropped.

        The body's own faults are refused first, a ``staff`` list nested deeper
        than the sharing bound among them; then the roster that results, with
        every error of the composer's staff plan of it, the main-staffing
        guards, and a role held by two enabled main members. The roster is read
        and written inside one lock (``update_staff_roster``). A save that
        leaves the roster as it was writes nothing and keeps runtime state.
        """
        members, removing = self._staff_save_parts(staff, remove)
        changed = {"roster": False}

        def merge(roster: list[Any]) -> list[Any]:
            # A stored entry that is no mapping is dropped: no body can name
            # it, and the composer refuses every roster that holds it.
            merged = [
                member
                for member in _name_unnamed_staff_members(roster)
                if isinstance(member, Mapping) and _staff_uid(member) not in removing
            ]
            for uid, member in members:
                places = [
                    index for index, held in enumerate(merged) if _staff_uid(held) == uid
                ]
                if places:
                    # Laid over the first carrier of the uid, which keeps the
                    # uid it is stored under; the others go.
                    held = merged[places[0]]
                    merged[places[0]] = {**held, **member, "uid": held.get("uid")}
                    for index in reversed(places[1:]):
                        del merged[index]
                    continue
                written = {**member, "uid": uid}
                if written.get("slot") == "main":
                    mains = [
                        index for index, held in enumerate(merged) if held.get("slot") == "main"
                    ]
                    merged.insert(mains[-1] + 1 if mains else 0, written)
                else:
                    merged.append(written)
            changed["roster"] = json.dumps(merged, sort_keys=True) != json.dumps(
                roster, sort_keys=True
            )
            return merged

        def validate(roster: list[Any]) -> None:
            from .skills import build_staff_plan, load_builtin_source_library

            known = {r.role_id: r for r in load_builtin_source_library().list_role_metadata()}
            _plan, diagnostics = build_staff_plan(list(roster), known)
            refusals = [d.message for d in diagnostics if d.severity == "error"]
            try:
                self._validate_main_staffing(roster)
            except ValidationError as exc:
                refusals.append(str(exc))
            holders: dict[str, int] = {}
            for member in roster:
                if not isinstance(member, Mapping) or member.get("slot") != "main":
                    continue
                if not member.get("enabled", True):
                    continue
                for role in dict.fromkeys(staff_member_roles(member)):
                    holders[role] = holders.get(role, 0) + 1
            for role, count in holders.items():
                if count > 1:
                    # A refusal of the staffing save.
                    refusals.append(f"Role {role} is held by two enabled main members.")
            if refusals:
                raise ValidationError("\n".join(dict.fromkeys(refusals)))

        config = self.store.update_staff_roster(merge, validate=validate)
        if changed["roster"]:
            self.invalidate_runtime_state("staffing")
        return config

    @staticmethod
    def _staff_save_parts(
        staff: Any, remove: Any
    ) -> tuple[list[tuple[str, Mapping[str, Any]]], set[str]]:
        """The staffing save's two parts, checked before the roster is read.

        ``None`` is a part left out. Each member comes back with its ``uid``,
        a ``uuid4`` for a member that has none, and without each field other
        than ``model`` and ``effort`` that it carries as ``None``, the field
        not carried. A refusal names a member by its ``uid``, or by its place
        in ``staff`` where it has none.
        """
        from .sharing.canonical import NESTING_BOUND, nesting

        if staff is not None and nesting(staff) > NESTING_BOUND:
            # The bound's refusal at a writer, the
            # sharing library's sentence.
            raise ValidationError(f"{'staff'!r} nests deeper than {NESTING_BOUND} levels")
        if staff is None:
            staff = ()
        if not isinstance(staff, (list, tuple)) or not all(
            isinstance(member, Mapping) for member in staff
        ):
            # A refusal of the staffing save.
            raise ValidationError("staff must be a list of members.")
        if remove is None:
            remove = ()
        if not isinstance(remove, (list, tuple)) or not all(
            isinstance(uid, str) for uid in remove
        ):
            # A refusal of the staffing save.
            raise ValidationError("remove must be a list of member uids.")
        removing = {uid.strip() for uid in remove if uid.strip()}
        members: list[tuple[str, Mapping[str, Any]]] = []
        named: set[str] = set()
        for index, member in enumerate(staff):
            supplied = member.get("uid")
            if supplied is not None and not isinstance(supplied, str):
                # A refusal of the staffing save.
                raise ValidationError("A member's uid must be a string.")
            uid = (supplied or "").strip()
            # How a refusal names a member with no uid.
            name = f"Member {uid}" if uid else f"The member at index {index}"
            slot = member.get("slot")
            roles = member.get("roles")
            enabled = member.get("enabled")
            # The refusals of a member's field of the
            # wrong type.
            if slot is not None and not isinstance(slot, str):
                raise ValidationError(f"{name}: slot must be text.")
            if roles is not None and not (
                isinstance(roles, list) and all(isinstance(role, str) for role in roles)
            ):
                raise ValidationError(f"{name}: roles must be a list of text.")
            if enabled is not None and not isinstance(enabled, bool):
                raise ValidationError(f"{name}: enabled must be true or false.")
            for field in ("model", "effort"):
                if member.get(field) is not None and not isinstance(member.get(field), str):
                    raise ValidationError(f"{name}: {field} must be text.")
            # `null` in a field other than `model` and `effort` is the field
            # not carried: a stored member keeps its value, and an added
            # member is stored without it (`enabled` left out reads enabled).
            member = {
                key: value
                for key, value in member.items()
                if value is not None or key in ("model", "effort")
            }
            if not uid:
                members.append((str(uuid4()), member))
                continue
            if uid in removing:
                # A refusal of the staffing save.
                raise ValidationError(f"Member {uid} is both saved and removed.")
            if uid in named:
                # A refusal of the staffing save.
                raise ValidationError(f"Member {uid} appears twice.")
            named.add(uid)
            members.append((uid, member))
        return members, removing

    def patch_staff_setting(
        self, patch: Mapping[str, Any], *, _seed_preset: str | None = None
    ) -> dict[str, Any]:
        """Apply a staffing member patch onto the roster as it stands.

        The member patch is the whole-roster write's replacement wherever one
        member's model or effort changes: the roster is read and written inside
        one lock, so a second edit arriving before the first has been read back
        cannot carry a stale copy of the first member's value.

        ``_staff_patch_refusal``'s member lookup reads the roster outside that
        lock. A member removed between the check and the apply makes the patch a
        no-op for that member, which is accepted — the alternative is holding the
        lock across a validation that names roles the roster no longer has.
        """
        from .store.project_state import apply_staff_patch

        message = self._staff_patch_refusal(patch)
        if message is not None:
            raise ValidationError(message)
        config = self.store.update_staff_roster(
            lambda roster: apply_staff_patch(roster, patch),
            validate=self._validate_main_staffing,
            **({"seed_preset": _seed_preset} if _seed_preset is not None else {}),
        )
        self.invalidate_runtime_state("staffing")
        return config

    def seed_default_staffing(self, *, trigger: str) -> dict[str, Any] | None:
        """Seed an untouched roster with the active provider's default
        staffing preset, once per project.

        Runs at project initialization and at daemon startup (the upgrade path
        for a project that predates presets). The ``staff_seeded_preset`` leaf
        is the once-only guard: the seeding applies only while it is None. A
        roster that is already customized when the seeding first looks at it is
        stamped ``"custom"`` and left alone. The preset and its patch are
        resolved first, so a preset that cannot apply writes nothing. The
        marker and preset changes are committed in the same config write.
        A provider switch staffs the
        incoming harness on its own terms
        (:meth:`_apply_provider_staffing`). Returns the preset and patch
        applied, or None.
        """
        from .providers.model_catalog import CATALOGS
        from .providers.staffing_presets import preset_patch, roster_is_untouched

        if not self.paths.exists() or self.paths.authoring_mode:
            return None
        config = self.store.load_config()
        if config.get("staff_seeded_preset") is not None:
            return None
        staff = list(config.get("staff") or [])
        if not roster_is_untouched(staff):
            self.patch_config_setting(
                path="staff_seeded_preset",
                value="custom",
                actor="system",
                daemon_owned_write=True,
            )
            return None
        provider = str(config.get("provider") or "")
        catalog = CATALOGS.get(provider) or {}
        preset_id = catalog.get("default_preset")
        if not preset_id:
            return None
        presets = self.provider.capabilities().staffing_presets
        preset = next((p for p in presets if p.get("id") == preset_id), None)
        if preset is None:
            return None
        patch = preset_patch(preset, staff, catalog)
        if not patch:
            return None
        saved = self.patch_staff_setting(patch, _seed_preset=preset_id)
        if saved.get("staff_seeded_preset") != preset_id:
            return None
        self.logger.info(
            "provider",
            "staff_default_seeded",
            "Seeded the untouched roster with the provider's default staffing preset.",
            context={
                "provider": provider,
                "preset": str(preset_id),
                "trigger": trigger,
                "members": sorted(patch),
            },
        )
        return {"preset": str(preset_id), "patch": patch}

    def apply_staffing_preset(self, preset_id: str) -> dict[str, Any]:
        """Apply the active provider's staffing preset ``preset_id`` to the
        roster as it stands, as one member patch through
        :meth:`patch_staff_setting` (so the same refusals and the same lock
        apply). Main members are never touched. Returns the patch applied and
        the resulting config."""
        patch = self._staffing_preset_patch(preset_id)
        config = self.patch_staff_setting(patch)
        return {"preset": preset_id, "patch": patch, "config": config}

    def _staffing_preset_patch(
        self, preset_id: str, *, roster: Sequence[Any] | None = None, provider_name: str | None = None,
    ) -> dict[str, Any]:
        """The member patch the provider's preset ``preset_id`` makes of
        the roster as it stands, writing nothing.

        Raises :class:`ValidationError` for an id the provider does not offer.
        A manual preset that assigns none of the roster's subagent roles is
        refused.
        """
        from .providers.model_catalog import CATALOGS
        from .providers.staffing_presets import preset_patch

        if provider_name is None:
            provider = self.provider
            provider_name = str(getattr(provider, "provider_name", None) or "")
            presets = provider.capabilities().staffing_presets
        else:
            presets = (CATALOGS.get(provider_name) or {}).get("presets", ())
        preset = next((p for p in presets if p.get("id") == preset_id), None)
        if preset is None:
            offered = ", ".join(str(p.get("id")) for p in presets) or "none"
            raise ValidationError(
                f"unknown staffing preset {preset_id!r}; this provider offers: {offered}."
            )
        patch = preset_patch(
            preset, self.get_settings().get("staff", []) if roster is None else roster,
            CATALOGS.get(provider_name) or {},
        )
        if not patch and roster is None:
            raise ValidationError(
                f"staffing preset {preset_id!r} assigns none of the roster's subagent roles."
            )
        return patch

    def validate_staff_roster(self, staff: Sequence[Any]) -> None:
        """The roster write's validation without the write.

        What ``update_staff_setting`` refuses, this refuses, writing nothing: a
        sharing install checks the roster it brings before it stages anything.
        """
        self._validate_main_staffing(list(staff))

    def _validate_main_staffing(self, staff: list[Any]) -> None:
        """Reject an unrunnable main staffing on the user-facing write path.

        Two v0.1 guards on what may sit on a ``slot: main`` member (the deferred
        relaxation for richer main configurations is deferred cleanup):

        - a non-main-agent role may not ride a main — a subagent role cold-started
          as a main thread has no brief and would compose a broken thread;
        - the Orchestrator must be staffed on some main — it is the dispatcher, so a
          main staffing without it has no workflow driver. (The Assistant is left
          optional at v0.1; whether to require it too is part of that cleanup.)

        Enforced here, at the only path a user persists a staffing (the daemon
        ``/settings/staff`` write and the AO-flip both route through this method),
        not in ``build_staff_plan`` — composition runs on every turn and on partial
        rosters, so the validator stays permissive and the gate sits at the write.
        """
        must_be_main = self._must_be_main_roles()
        orchestrator_on_main = False
        for entry in staff or ():
            if not isinstance(entry, Mapping) or entry.get("slot") != "main":
                continue
            if not entry.get("enabled", True):
                continue
            roles = entry.get("roles")
            if not isinstance(roles, (list, tuple)):
                roles = ()
            for rid in roles:
                if not isinstance(rid, str) or rid not in must_be_main:
                    raise ValidationError(
                        f"Role {rid!r} is not a main-agent role and may not be "
                        "staffed on the main slot; staff it as a subagent."
                    )
            if ORCHESTRATOR_ROLE_ID in roles:
                orchestrator_on_main = True
        if not orchestrator_on_main:
            raise ValidationError(
                "Staff configuration must include the Orchestrator on a main slot."
            )

    @staticmethod
    def _must_be_main_roles() -> set[str]:
        from .skills import load_builtin_source_library

        return {
            r.role_id
            for r in load_builtin_source_library().list_role_metadata()
            if r.must_be_main
        }

    def assistant_orchestrator_shape(self) -> str:
        """Return the current main staffing shape: ``split`` / ``joint`` / ``custom``.

        Derived from the live staff list (the dashboard mirrors this client-side
        from ``settings.staff``). ``custom`` means a non-AO role rides a main member
        or the AO roles are distributed unusually — flipping to a canonical shape
        then demotes the extra roles to subagents.
        """
        staff = self.get_settings().get("staff") or []
        return assistant_orchestrator_shape(list(staff), self._must_be_main_roles())

    def set_assistant_orchestrator(self, value: str) -> dict[str, Any]:
        """Flip the main staffing between split-AO and joint-AO.

        ``value`` is ``"split"`` or ``"joint"``. The daemon owns the translation:
        the caller sends the choice, never a staff array. Rewrites the main slot —
        subagents preserved, a non-AO role on a main demoted to its own subagent —
        and persists via the staff-write path so the manifest recomposes. A
        choice the roster already has, over main members that can be composed
        as they stand, leaves the roster as it is
        (:func:`roster_for_assistant_orchestrator`), so the write changes
        nothing and moves no revision.
        """
        from .skills import load_builtin_source_library

        if value not in {"split", "joint"}:
            raise ValidationError(
                f"assistant_orchestrator must be 'split' or 'joint', got {value!r}."
            )
        known = {r.role_id: r for r in load_builtin_source_library().list_role_metadata()}
        # The rewrite reads the roster inside the lock it is written under, so a
        # subagent's model or effort landing beside the flip is not overwritten
        # by a copy read before it. Validated there too, so the main-staffing
        # guards hold for every persistence path: `rewrite_main_staff` always
        # emits a full AO main, so a well-formed flip never trips them, and the
        # check defends against a future edit that could emit an invalid main.
        config = self.store.update_staff_roster(
            lambda roster: roster_for_assistant_orchestrator(roster, value, known),
            validate=self._validate_main_staffing,
        )
        self.invalidate_runtime_state("staffing")
        return config

    def preview_critic_induction(self, staff: list[Any]) -> dict[str, Any]:
        """Induced Critic staff members for a *draft* staff list (no persistence).

        Runs the composer's staff-plan rule (the single source of truth for
        induction) over the draft and returns the Critic staff members it would
        induce — so the staffing panel can show them read-only as the user edits
        authors. ``errors`` carries any blocking staff diagnostics (e.g. a
        user-staffed Critic) so the panel can surface them live.
        """
        from .skills import build_staff_plan, load_builtin_source_library

        known = {r.role_id: r for r in load_builtin_source_library().list_role_metadata()}
        plan, diagnostics = build_staff_plan(list(staff or []), known)
        errors = [
            {"code": d.code, "message": d.message}
            for d in diagnostics
            if d.severity == "error"
        ]
        induced: list[dict[str, Any]] = []
        if plan is not None:
            # An induced member is a Critic staff member: all its roles declare
            # `reviews` (the induction source of truth). Authored members never
            # contain a Critic role (Rule 7), so this cleanly identifies the
            # induced ones without reverse-engineering via uid comparison.
            for member in plan.members:
                metas = [known.get(rid) for rid in member.roles]
                if not member.roles or not all(m and m.reviews for m in metas):
                    continue
                induced.append(
                    {
                        "uid": member.uid,
                        "key": member.role_set_key,
                        "roles": list(member.roles),
                        "model": member.model,
                        "effort": member.effort,
                        "enabled": member.enabled,
                    }
                )
        return {"induced_critics": induced, "errors": errors}

    def update_flag_repair_mode(self, enabled: Any = None) -> dict[str, Any]:
        # ``flag_repair_mode`` is serve-time operational state, deliberately not
        # a compose/readiness input (see compose_state_builder.py). Keep this
        # mutation ambient to avoid turning a dashboard toggle into a host probe.
        return self.store.update_flag_repair_mode(enabled)

    def _agent_flag_clearing_on(self) -> bool:
        """The **effective** agent-flag-clearing value: the leaf, or the
        umbrella that delegates it."""
        try:
            config = self.store.load_config()
        except Exception:
            return False
        return effective_workflow_flag(config, "auto_flag_clearing")

    def _sweep_flags_on_effective_rise(
        self, was_on: bool, result: dict[str, Any]
    ) -> dict[str, Any]:
        """Attach the flag-clearing sweep when the **effective** value just rose.

        The three paths that can raise it — the dedicated setter, the scoped
        config patch (through which the accept of a staged edit writes) and the
        reset — call this one helper, so the umbrella (``workflow.full_auto``,
        which has no dedicated setter) sweeps exactly like the leaf does. A
        write or a reset that leaves the effective value where it was sweeps
        nothing.
        """
        if was_on or not self._agent_flag_clearing_on():
            return result
        # Enabling the toggle lets standing below-threshold judgments take
        # effect: sweep the graph and surface what cleared.
        sweep = self.store.sweep_agent_clearable_flags()
        if not isinstance(result, dict):
            return result
        return {**result, "agent_flag_clearing_sweep": sweep}

    def update_agent_flag_clearing(self, enabled: Any = None) -> dict[str, Any]:
        was_on = self._agent_flag_clearing_on()
        config = self.store.update_agent_flag_clearing(enabled)
        self._invalidate_host_reports_for_config_paths(
            ("workflow.auto_flag_clearing",)
        )
        return self._sweep_flags_on_effective_rise(was_on, config)

    def update_labels_locked(self, enabled: Any = None) -> dict[str, Any]:
        config = self.store.update_labels_locked(enabled)
        self._invalidate_host_reports_for_config_paths(("workflow.labels_locked",))
        return config

    def sync_transcripts(self) -> dict[str, Any]:
        from .transcripts import TranscriptReadStatus

        idle = {
            "changed_sources": 0,
            "sessions": 0,
            "attributions_updated": 0,
            "provenance_inserted": 0,
        }
        if not self.initialized():
            return idle
        if self._stop_requested.is_set():
            return idle
        if not self._transcript_reading_enabled():
            # Transcript reading disabled by the user (integration consent):
            # observe nothing, so no attribution is derived from transcripts.
            return idle
        with self._sync_lock:
            # Cheap-when-quiet gate. The poll is the cycle's cheap half — one
            # discovery and one stat per source, parsing only what grew — and
            # it reports what it saw as a fingerprint. Paired with the revision
            # counters behind the store-side inputs, an unchanged pair means
            # nothing the rest of the pipeline reads has moved, so the queue is
            # never materialized and the sweep never runs. The counters are
            # read before the work, so a row written while this tick runs is
            # evidence the next tick still sees; the pass's own writes bump
            # `changes`, so a sync that attributed anything is followed by one
            # convergence pass, and then rest. The drift check can request
            # another tick to finish its work while these inputs stay quiet.
            #
            # The poll reports what moved since the last report that was not
            # handed back. Until the tick has stored it, every way out (an
            # exception, a stop) hands it back to the watcher that made it,
            # which reports it again at the next poll; the cursor file is
            # written only from a stored report, so it never runs ahead of the
            # store, which may lead it by the sessions a read after the poll
            # moved.
            #
            # The tick takes the watcher once: a watcher rebuilt while it runs
            # (a settings change) would answer its later questions from
            # another ledger.
            watcher = self.transcripts
            poll_result = watcher.poll()
            hand_back = True
            try:
                fingerprint = (
                    poll_result.fingerprint,
                    self._transcript_input_revisions(),
                )
                if (
                    # A poll that did parse something is never skipped, whatever
                    # the fingerprint says: this tick owns that session.
                    not poll_result.changed_sources
                    and fingerprint == self._transcript_sync_fingerprint
                    and not self._transcript_drift_pending
                ):
                    hand_back = False
                    return self._quiet_sync_summary()
                if self._stop_requested.is_set():
                    return idle
                changed_sessions = poll_result.sessions
                observed_sessions = []
                self._store_session_records(changed_sessions)
                if self._stop_requested.is_set():
                    return idle
                # Select before scoring. A candidate call at time `t` can attribute
                # only rows within the attribution window of `t`, so the rows this
                # tick can change are exactly: the young rows, whose own window is
                # still open, and the rows inside the widened span of every call
                # this poll parsed for the first time. Everything else keeps the
                # answer it has: `unattributed` and `ambiguous` are the persisted
                # final answers for a row no new evidence can reach.
                windows = self._attribution_windows(poll_result.new_call_spans)
                change_rows = self.store.list_change_rows_for_attribution(windows=windows)
                updated = 0
                attributions: list[Any] = []
                if change_rows:
                    # The read comes after the selection, so every row selected
                    # has the call that wrote it in the sessions the matcher
                    # scores. What the read moved since the poll is stored first,
                    # whichever reader moved it, so every turn the matcher can
                    # name is stored; it stays pending, and the next poll reports
                    # it as it would have.
                    observed_sessions = watcher.observe_sessions(poll_result.discovery)
                    self._store_session_records(watcher.pending_sessions())
                    if not self._transcript_reading_enabled():
                        # Reading went off after the read and before the peek,
                        # which then answered nothing: the turns the read found
                        # are not stored, so nothing is attributed to them. The
                        # report goes back for the tick after reading is on.
                        return idle
                    try:
                        attributions = watcher.adapter.match_change_attribution(
                            change_rows,
                            observed_sessions,
                            should_stop=self._stop_requested.is_set,
                        )
                    except Exception as exc:
                        self.logger.error(
                            "transcripts",
                            "change_attribution_apply_failed",
                            "Failed while matching transcript-visible change attribution.",
                            context={
                                "change_count": len(change_rows),
                                "exception_type": type(exc).__name__,
                                "exception": str(exc),
                            },
                        )
                        raise
                    if self._stop_requested.is_set():
                        # The scorer stopped early, so what it returned covers only
                        # part of the queue. A partial pass is not applied: the next
                        # daemon re-selects the same rows and scores them whole.
                        return idle
                    self._log_attribution_events(change_rows, attributions)
                    # Apply only the verdicts that move a row. Re-writing a row's
                    # own persisted answer bumps the `changes` revision, which the
                    # quiet gate reads as fresh evidence — so a queue of rows that
                    # will never attribute would keep waking the loop forever.
                    movers = self._attributions_that_move_a_row(change_rows, attributions)
                    try:
                        updated = self.store.apply_change_attributions(
                            [asdict(item) for item in movers]
                        )
                    except Exception as exc:
                        self.logger.error(
                            "store",
                            "change_attribution_apply_failed",
                            "Failed while applying change attribution updates to the store.",
                            context={
                                "change_count": len(movers),
                                "exception_type": type(exc).__name__,
                                "exception": str(exc),
                            },
                        )
                        raise
                elif poll_result.changed_sources:
                    observed_sessions = changed_sessions
                provenance_inserted = self._record_passive_provenance(observed_sessions)
                drift_batch = self._select_attribution_drift_batch()
                has_reports = drift_batch is not None and bool(drift_batch.reports)
                read_status = TranscriptReadStatus()
                maintained_sessions = watcher.observe_sessions(
                    None if has_reports else poll_result.discovery,
                    status=read_status,
                    retry_failed_restores=has_reports,
                )
                if (
                    not read_status.reading_enabled
                    or not self._transcript_reading_enabled()
                    or self._stop_requested.is_set()
                ):
                    return idle
                eligible_session_ids = sorted(self._stored_session_ids(maintained_sessions))
                role_backfilled = self.store.backfill_session_role_attribution(
                    _derive_role_attribution_from_staffing,
                    session_ids=eligible_session_ids,
                )
                kind_backfilled = self._backfill_session_kind(maintained_sessions)
                if drift_batch is not None:
                    attribution_drift_findings, self._transcript_drift_pending = (
                        self._run_attribution_assumption_checks(
                            batch=drift_batch,
                            watcher=watcher,
                            observed_sessions=maintained_sessions,
                            read_complete=read_status.complete,
                        )
                    )
                else:
                    self._transcript_drift_pending = True
                    attribution_drift_findings = {"checked": 0, "drift": 0, "unobserved": 0}
                # The report is stored: from here on nothing is handed back, and
                # the cursor file takes the state the poll reported up to, so a
                # cursor on disk never covers a parse the store has not taken.
                hand_back = False
                try:
                    self._persist_transcript_cursor_state(poll_result.cursor_state)
                except Exception as exc:
                    self.logger.error(
                        "transcripts",
                        "transcript_cursor_persist_failed",
                        "Failed to persist transcript watcher cursor state.",
                        context={
                            "exception_type": type(exc).__name__,
                            "exception": str(exc),
                        },
                    )
                self._transcript_sync_fingerprint = fingerprint
                summary = {
                    "changed_sources": len(poll_result.changed_sources),
                    "sessions": len(observed_sessions),
                    "attributions_updated": updated,
                    "provenance_inserted": provenance_inserted,
                    "role_attribution_backfilled": role_backfilled,
                    "session_kind_backfilled": kind_backfilled,
                    "attribution_drift_findings": attribution_drift_findings,
                }
                self.logger.info(
                    "transcripts",
                    "transcript_sync_summary",
                    "Completed transcript synchronization cycle.",
                    context=summary,
                    profile="verbose",
                )
                return summary
            finally:
                if hand_back:
                    watcher.report_again(poll_result)

    @staticmethod
    def _attributions_that_move_a_row(
        change_rows: Sequence[Mapping[str, Any]], attributions: Sequence[Any]
    ) -> list[Any]:
        """The verdicts that differ from what the row already carries.

        ``apply_change_attributions`` writes session, turn and status
        unconditionally, so re-applying a row's own answer still counts as a
        write and still bumps the ``changes`` revision. That revision is one of
        the sync's own quiet-gate inputs, so a queue of rows no evidence can
        resolve would wake the loop on every tick forever.
        """
        persisted = {str(row.get("change_id")): row for row in change_rows}
        movers: list[Any] = []
        for item in attributions:
            row = persisted.get(str(item.change_id))
            if row is None:
                movers.append(item)
                continue
            attributed = item.status in {"certain", "probable"}
            if (
                str(row.get("attribution_status") or "") != item.status
                or (row.get("session_id") or None)
                != (item.session_id if attributed else None)
                or (row.get("turn_id") or None)
                != (item.turn_id if attributed else None)
            ):
                movers.append(item)
        return movers

    def _attribution_windows(
        self,
        new_call_spans: Sequence[tuple[Any, Any]],
    ) -> list[tuple[str, str]]:
        """The ``created_at`` windows this tick's evidence can reach.

        Two sources, merged into one list the store query ORs together:

        - the **young window**, every unresolved row written recently enough
          that a call arriving now could still be inside its attribution
          window. ``_ATTRIBUTION_CLOCK_SLACK_SECONDS`` widens it for clock skew
          between the transcript's writer and this machine.
        - one window per **span of newly parsed calls**, widened by the
          attribution window on both sides. A span of ``(None, None)`` is
          unbounded — a new call with no timestamp — and selects everything.
        """
        window = timedelta(seconds=CHANGE_ATTRIBUTION_WINDOW_SECONDS)
        slack = timedelta(seconds=_ATTRIBUTION_CLOCK_SLACK_SECONDS)
        now = datetime.now(tz=UTC)
        windows: list[tuple[str, str]] = [
            (_attribution_bound(now - window - slack), _ATTRIBUTION_TIME_MAX)
        ]
        for low, high in new_call_spans:
            if low is None or high is None:
                return [(_ATTRIBUTION_TIME_MIN, _ATTRIBUTION_TIME_MAX)]
            windows.append(
                (_attribution_bound(low - window), _attribution_bound(high + window))
            )
        return windows

    def _transcript_input_revisions(self) -> tuple[int, ...]:
        """The revision counters behind the sync's store-side inputs, in one read.

        One statement over a table of counters, so asking "did anything move?"
        costs the same whatever the attribution queue holds.
        """
        snapshot = self.store.get_revision_snapshot()
        return tuple(
            int(snapshot.get(key, 0)) for key in _TRANSCRIPT_SYNC_REVISION_KEYS
        )

    @staticmethod
    def _quiet_sync_summary() -> dict[str, Any]:
        """The summary of a tick that found none of its inputs changed.

        Same shape as a completed cycle's, every counter zero because nothing
        ran, plus ``skipped``.
        """
        return {
            "changed_sources": 0,
            "sessions": 0,
            "attributions_updated": 0,
            "provenance_inserted": 0,
            "role_attribution_backfilled": 0,
            "session_kind_backfilled": 0,
            "attribution_drift_findings": {"checked": 0, "drift": 0, "unobserved": 0},
            "skipped": True,
        }

    def _transcript_reading_enabled(self) -> bool:
        integration = self.paths.load_config().get("integration") or {}
        return bool(integration.get("transcript_reading", True))

    async def run_transcript_sync_loop(self, *, interval_seconds: float = 2.0) -> None:
        while True:
            try:
                await asyncio.to_thread(self.sync_transcripts)
                self.logger.recovered(
                    "daemon",
                    "transcript_sync_recovered",
                    "Background transcript sync loop recovered after a prior failure.",
                    dedupe_key={"loop": "transcript_sync"},
                )
            except Exception as exc:
                self.logger.degraded(
                    "error",
                    "daemon",
                    "transcript_sync_loop_failed",
                    "Background transcript sync loop failed.",
                    context={
                        "exception_type": type(exc).__name__,
                        "exception": str(exc),
                    },
                    dedupe_key={"loop": "transcript_sync"},
                )
            await asyncio.sleep(interval_seconds)

    # ---------------------------------------------------------------- host reports

    def readiness_epoch(self) -> int:
        """Return the current desired readiness epoch for a daemon task record.

        Reading the epoch also applies completion-TTL expiry, so a route which
        captures it before selecting its app-local task cannot publish an outer
        report whose shared host snapshot has aged out.
        """
        with self._host_reports_lock:
            self._expire_outer_report_locked(
                self._readiness_report_state, time.monotonic()
            )
            return self._readiness_report_state.epoch

    def capabilities_epoch(self) -> int:
        """Return the current desired capabilities-report epoch."""
        with self._host_reports_lock:
            self._expire_outer_report_locked(
                self._capabilities_report_state, time.monotonic()
            )
            return self._capabilities_report_state.epoch

    def invalidate_host_topology(self) -> tuple[int, int]:
        """Synchronously invalidate host topology and both dependent reports.

        For a change in what the machine offers: software installed or removed,
        an executable or probe knob repointed, an explicit rescan, and the TTL
        boundary that re-asks the question on its own. Both reports derive from
        the snapshot, so the downward cascade advances all three in one critical
        section.

        Last-good outer values remain available to the agent/display layers, but
        UI/CLI calls capture the advanced epochs and fresh-join. If an owner is in
        flight, its completion schedules exactly one rerun for the latest epoch;
        no invalidator starts overlapping work.
        """
        with self._host_reports_lock:
            self._host_snapshot_state.epoch += 1
            self._readiness_report_state.epoch += 1
            self._capabilities_report_state.epoch += 1
            return (
                self._readiness_report_state.epoch,
                self._capabilities_report_state.epoch,
            )

    def invalidate_reports(self) -> tuple[int, int]:
        """Synchronously invalidate both dependent reports, keeping the snapshot.

        For a change in what to show or derive from host facts already taken: a
        config write, a project-state transition, a display overlay. Reports
        assemble from the retained snapshot plus live configuration, so nothing
        flows upward and the machine is not re-probed. Returns the two advanced
        epochs, as :meth:`invalidate_host_topology` does.
        """
        with self._host_reports_lock:
            self._readiness_report_state.epoch += 1
            self._capabilities_report_state.epoch += 1
            return (
                self._readiness_report_state.epoch,
                self._capabilities_report_state.epoch,
            )

    def invalidate_readiness_report(self) -> int:
        """Invalidate only non-capability readiness assembly inputs."""
        with self._host_reports_lock:
            self._readiness_report_state.epoch += 1
            return self._readiness_report_state.epoch

    def invalidate_capabilities_report(self) -> int:
        """Invalidate only non-host capability-report overlays."""
        with self._host_reports_lock:
            self._capabilities_report_state.epoch += 1
            return self._capabilities_report_state.epoch

    def _refresh_readiness_if_epoch_was_consumed(self, epoch: int) -> bool:
        """Fence a compose whose readiness invalidation was deliberately folded.

        Install completion advances all report epochs *before* composing. With no
        readiness reader that one terminal invalidation is sufficient. A reader
        which owns or completes the *current* epoch during the compose, however,
        assembled against the pre-compose manifest. The current epoch may have
        advanced beyond ``epoch`` through an independent invalidation; its
        consumption still needs fencing. Advance readiness only in that case.
        An old-epoch flight is deliberately ignored because its retained rerun
        starts after compose; a current in-flight owner retains its own latest
        rerun, while an already-completed owner needs one scheduled here.
        """
        schedule_refresh = False
        with self._host_reports_lock:
            state = self._readiness_report_state
            if state.epoch < epoch:
                return False
            current_epoch = state.epoch
            current_flight = (
                state.flight is not None and state.flight.epoch == current_epoch
            )
            current_completed = (
                state.completed is not None and state.completed.epoch == current_epoch
            )
            if not current_flight and not current_completed:
                return False
            state.epoch += 1
            schedule_refresh = current_completed and not current_flight
        if schedule_refresh:
            self._schedule_retained_host_report_rerun("readiness")
        return True

    def _host_snapshot_is_fresh_locked(self, epoch: int, now: float) -> bool:
        completed = self._host_snapshot_state.completed
        return bool(
            completed is not None
            and completed.epoch == epoch
            and self._host_snapshot_state.epoch == epoch
            and now - completed.completed_at < _READINESS_CACHE_TTL_SECONDS
        )

    def _expire_host_snapshot_locked(self, now: float) -> None:
        completed = self._host_snapshot_state.completed
        if (
            completed is not None
            and completed.epoch == self._host_snapshot_state.epoch
            and now - completed.completed_at >= _READINESS_CACHE_TTL_SECONDS
        ):
            # Host expiry is a topology invalidation, so dependent outer entries
            # advance in the same critical section exactly once.
            self._host_snapshot_state.epoch += 1
            self._readiness_report_state.epoch += 1
            self._capabilities_report_state.epoch += 1

    def _expire_outer_report_locked(self, state: _HostReportCache, now: float) -> None:
        self._expire_host_snapshot_locked(now)
        completed = state.completed
        if completed is None or completed.epoch != state.epoch:
            return
        if (
            now - completed.completed_at >= _READINESS_CACHE_TTL_SECONDS
            or completed.host_epoch is None
            or not self._host_snapshot_is_fresh_locked(completed.host_epoch, now)
        ):
            state.epoch += 1

    def _capability_host_snapshot_for_ui(self) -> dict[str, Any]:
        value, _epoch = self._capability_host_snapshot_entry()
        return value

    @staticmethod
    def _host_snapshot_has_probe_errors(value: Any) -> bool:
        """Whether a host owner captured any per-capability probe exception."""
        if not isinstance(value, Mapping):
            return False
        capabilities = value.get("capabilities")
        return bool(
            isinstance(capabilities, Mapping)
            and any(
                isinstance(record, Mapping) and record.get("error")
                for record in capabilities.values()
            )
        )

    def _capability_host_snapshot_entry(self) -> tuple[dict[str, Any], int]:
        """Fresh-join the shared host snapshot and return ``(copy, epoch)``."""
        requested_epoch: int | None = None
        while True:
            owner = False
            same_epoch = False
            with self._host_reports_lock:
                now = time.monotonic()
                self._expire_host_snapshot_locked(now)
                state = self._host_snapshot_state
                if requested_epoch is None:
                    requested_epoch = state.epoch
                completed = state.completed
                if (
                    completed is not None
                    and completed.epoch == requested_epoch
                    and self._host_snapshot_is_fresh_locked(requested_epoch, now)
                ):
                    return copy.deepcopy(completed.value), requested_epoch
                flight = state.flight
                if flight is None:
                    if requested_epoch != state.epoch:
                        requested_epoch = state.epoch
                        continue
                    flight = _HostReportFlight(
                        epoch=requested_epoch, done=threading.Event()
                    )
                    state.flight = flight
                    owner = True
                else:
                    same_epoch = flight.epoch == requested_epoch

            if owner:
                try:
                    value = self._capability_host_snapshot_uncached()
                except BaseException as exc:
                    needs_rerun = self._finish_host_report_flight(
                        "host", flight, error=exc
                    )
                    if needs_rerun:
                        self._schedule_retained_host_report_rerun("host")
                    raise
                needs_rerun = self._finish_host_report_flight(
                    "host",
                    flight,
                    value=value,
                    host_epoch=flight.epoch,
                    cacheable=not self._host_snapshot_has_probe_errors(value),
                )
                if needs_rerun:
                    self._schedule_retained_host_report_rerun("host")
                return copy.deepcopy(value), flight.epoch

            flight.done.wait()
            if same_epoch:
                if flight.error is not None:
                    raise flight.error
                return copy.deepcopy(flight.value), flight.epoch
            # This caller arrived for a newer epoch while the previous owner was
            # still registered. The old owner was only an ownership barrier;
            # collapse any intermediate invalidations to the latest desired epoch.
            requested_epoch = None

    def _outer_report_for_ui(
        self,
        kind: Literal["readiness", "capabilities"],
        assemble: Callable[[Mapping[str, Any]], Any],
    ) -> tuple[Any, bool]:
        """The report, and whether a still-fresh completed value alone served it.

        Only the first branch below is a cache read. Owning a flight means this
        caller ran the probes; joining one means the probes ran for it — both
        are work the caller is accountable for.
        """
        state = (
            self._readiness_report_state
            if kind == "readiness"
            else self._capabilities_report_state
        )
        requested_epoch: int | None = None
        while True:
            owner = False
            same_epoch = False
            with self._host_reports_lock:
                now = time.monotonic()
                self._expire_outer_report_locked(state, now)
                if requested_epoch is None:
                    requested_epoch = state.epoch
                completed = state.completed
                if (
                    completed is not None
                    and completed.epoch == requested_epoch
                    and completed.host_epoch is not None
                    and now - completed.completed_at
                    < _READINESS_CACHE_TTL_SECONDS
                    and self._host_snapshot_is_fresh_locked(
                        completed.host_epoch, now
                    )
                ):
                    return copy.deepcopy(completed.value), True
                flight = state.flight
                if flight is None:
                    if requested_epoch != state.epoch:
                        requested_epoch = state.epoch
                        continue
                    flight = _HostReportFlight(
                        epoch=requested_epoch, done=threading.Event()
                    )
                    state.flight = flight
                    owner = True
                else:
                    same_epoch = flight.epoch == requested_epoch

            if owner:
                try:
                    host_snapshot, host_epoch = self._capability_host_snapshot_entry()
                    value = assemble(host_snapshot)
                except BaseException as exc:
                    needs_rerun = self._finish_host_report_flight(
                        kind, flight, error=exc
                    )
                    if needs_rerun:
                        self._schedule_retained_host_report_rerun(kind)
                    raise
                needs_rerun = self._finish_host_report_flight(
                    kind,
                    flight,
                    value=value,
                    host_epoch=host_epoch,
                )
                if needs_rerun:
                    self._schedule_retained_host_report_rerun(kind)
                return copy.deepcopy(value), False

            flight.done.wait()
            if same_epoch:
                if flight.error is not None:
                    raise flight.error
                return copy.deepcopy(flight.value), False
            requested_epoch = None

    def _finish_host_report_flight(
        self,
        kind: Literal["host", "readiness", "capabilities"],
        flight: _HostReportFlight,
        *,
        value: Any = None,
        error: BaseException | None = None,
        host_epoch: int | None = None,
        cacheable: bool = True,
    ) -> bool:
        """Publish/broadcast one owner completion; return whether latest reruns."""
        state = {
            "host": self._host_snapshot_state,
            "readiness": self._readiness_report_state,
            "capabilities": self._capabilities_report_state,
        }[kind]
        completed_at = time.monotonic()
        needs_rerun = False
        with self._host_reports_lock:
            registered = state.flight is flight
            if kind != "host":
                self._expire_host_snapshot_locked(completed_at)
            flight.error = error
            flight.host_epoch = host_epoch
            if error is None:
                flight.value = copy.deepcopy(value)
            if registered:
                if (
                    error is None
                    and cacheable
                    and state.epoch == flight.epoch
                    and (
                        kind == "host"
                        or (
                            host_epoch is not None
                            and self._host_snapshot_is_fresh_locked(
                                host_epoch, completed_at
                            )
                        )
                    )
                ):
                    state.completed = _CompletedHostReport(
                        epoch=flight.epoch,
                        completed_at=completed_at,
                        value=copy.deepcopy(value),
                        host_epoch=host_epoch,
                    )
                    install_agent_cache = kind == "readiness" and bool(
                        isinstance(value, Mapping) and value.get("checks")
                    )
                    if install_agent_cache:
                        # Host-report eligibility and the agent-facing mirror are
                        # one publication. Keep the lock order host -> readiness:
                        # all other call sites release either lock before taking
                        # the other. An N+1 owner therefore cannot install its
                        # mirror and then be overwritten by this N completion.
                        with self._readiness_cache_lock:
                            self._readiness_cache = copy.deepcopy(value)
                            self._readiness_cache_at = completed_at
                            self._readiness_cache_epoch = flight.epoch
                needs_rerun = state.epoch != flight.epoch
                state.flight = None
        flight.done.set()
        return needs_rerun

    def _schedule_retained_host_report_rerun(
        self, kind: Literal["host", "readiness", "capabilities"]
    ) -> None:
        """Run the one retained latest epoch after an invalidated owner settles."""

        def _rerun() -> None:
            try:
                if kind == "host":
                    self._capability_host_snapshot_for_ui()
                elif kind == "readiness":
                    self.readiness_for_ui()
                else:
                    self.capabilities_for_ui()
            except Exception:
                # A retained refresh is background work. No failed entry is
                # installed; a later foreground call retries the current epoch.
                pass

        try:
            threading.Thread(
                target=_rerun,
                name=f"openphysics-{kind}-retained-refresh",
                daemon=True,
            ).start()
        except Exception:
            pass

    def readiness(self) -> dict[str, Any]:
        """Force a fresh readiness probe through the common owner gate.

        Sequential direct/CLI calls retain the historical force-refresh
        semantics. Concurrent force calls advance epochs but cannot overlap:
        invalidations collapse to one latest retained rerun.
        """
        self.invalidate_host_topology()
        return self.readiness_for_ui()

    def readiness_for_ui(self) -> dict[str, Any]:
        """Return current-epoch readiness, joining one fresh owner on a miss."""
        return self.host_report_for_ui("readiness")[0]

    def schema_readiness_for_ui(self) -> dict[str, Any]:
        """Report a schema refusal without probing the host or requesting composition."""
        from .vocab import PROVIDER

        checks = [_json_safe(check) for check in self._project_readiness_checks()]
        return {
            "project_root": str(self.paths.root),
            "provider": self.settings.get("provider", PROVIDER.default),
            "overall_status": _overall_readiness_status(checks),
            "checks": checks,
            "setup_actions": [],
        }

    def host_report_for_ui(
        self, kind: Literal["readiness", "capabilities"]
    ) -> tuple[Any, bool]:
        """One UI host report, plus whether the fresh cache alone served it.

        The flag is what lets the HTTP surface record a poll that cost a probe
        differently from one that read the envelope it already held: the two
        are the same request, and only this layer can tell them apart.
        """
        if kind == "readiness":
            return self._outer_report_for_ui(
                "readiness", lambda snapshot: self._readiness_uncached(snapshot)
            )
        return self._outer_report_for_ui(
            "capabilities", self._capabilities_report_uncached
        )

    def readiness_for_agent(self) -> dict[str, Any]:
        """The readiness envelope for an agent-facing tool. Same shape as
        :meth:`readiness`, never probed inline.

        A tool call must not wait on the capability probes (subprocess spawns,
        HTTP reachability with multi-second timeouts), so a stored envelope is
        served whatever its age and a refresh is handed to a background thread
        once it passes :data:`_READINESS_CACHE_TTL_SECONDS`. Only a cold cache —
        the first agent-facing read in a process that has not run
        :meth:`readiness` yet — computes inline.

        Past that lifetime the copy carries ``checked_seconds_ago``, the whole
        seconds since the stored envelope was assembled, so each agent-facing
        render can say how old the result is; a fresher copy carries no such
        key, and neither does the envelope :meth:`readiness_for_ui` serves.
        """
        with self._readiness_cache_lock:
            cached = self._readiness_cache
            cached_epoch = self._readiness_cache_epoch
            age = time.monotonic() - self._readiness_cache_at
        if cached is None:
            return self.readiness_for_ui()
        expired = age >= _READINESS_CACHE_TTL_SECONDS
        if expired or cached_epoch != self.readiness_epoch():
            self._schedule_readiness_refresh()
        envelope = copy.deepcopy(cached)
        if expired and isinstance(envelope, dict):
            envelope["checked_seconds_ago"] = int(age)
        return envelope

    def cached_readiness_envelope(self) -> dict[str, Any] | None:
        """The readiness envelope this process last computed, or ``None``.

        A pure read: unlike :meth:`readiness_for_agent` it never computes and
        never schedules a refresh, because its caller is the attention
        derivation — which runs on the dashboard's refresh path and must stay
        cheap. The stored value is replaced wholesale rather than mutated, so
        the reference handed out here is stable for the reader's pass.
        """
        with self._readiness_cache_lock:
            return self._readiness_cache

    def _readiness_cache_signature(self) -> tuple[int, float]:
        """``(epoch, recorded_at)`` of the stored envelope, for the attention key.

        The blocking-check items are derived from that envelope, so the list has
        to re-derive when it is replaced. A cold cache reads ``(-1, 0.0)``.
        """
        with self._readiness_cache_lock:
            return (self._readiness_cache_epoch, self._readiness_cache_at)

    def prewarm_readiness(self) -> None:
        """Fill the agent-facing readiness cache off the calling thread.

        :meth:`readiness_for_agent` computes inline when it finds the cache
        cold, which is the first agent-facing read in a process that has not run
        :meth:`readiness` yet — the capability probes land on that call. A
        process that will serve agent tools calls this as it starts so the probes
        run while the agent is still connecting.

        Returns as soon as the refresh is scheduled, and no-ops on a cache that
        is still fresh. The refresh runs through :meth:`_schedule_readiness_refresh`,
        so it shares that latch: at most one readiness computation is ever in
        flight in this process.
        """
        with self._readiness_cache_lock:
            fresh = (
                self._readiness_cache is not None
                and (time.monotonic() - self._readiness_cache_at)
                < _READINESS_CACHE_TTL_SECONDS
            )
            cached_epoch = self._readiness_cache_epoch
        if fresh and cached_epoch == self.readiness_epoch():
            return
        self._schedule_readiness_refresh()

    def _store_readiness(self, envelope: dict[str, Any]) -> None:
        """Park a full envelope as the agent-facing surface's answer.

        Stored as a copy, and handed out as a copy, so neither side can reach
        into the other's rows.
        """
        epoch = self.readiness_epoch()
        with self._readiness_cache_lock:
            self._readiness_cache = copy.deepcopy(envelope)
            self._readiness_cache_at = time.monotonic()
            self._readiness_cache_epoch = epoch

    def _schedule_readiness_refresh(self) -> None:
        """Re-run :meth:`readiness` off the calling thread, one refresh at a time.

        The MCP server holds its own :class:`BackendService`, so nothing else in
        that process re-probes; without this a session-long cache would freeze at
        whatever the first agent-facing read saw. The store opens a connection per
        operation, so the refresh contends with the caller only through SQLite's
        own WAL locking.
        """
        with self._readiness_cache_lock:
            if self._readiness_refreshing:
                return
            self._readiness_refreshing = True
        with self._host_reports_lock:
            flight_running = self._readiness_report_state.flight is not None
        if flight_running:
            with self._readiness_cache_lock:
                self._readiness_refreshing = False
            return

        def _refresh() -> None:
            try:
                self.readiness_for_ui()
            except Exception:
                # A refresh is opportunistic: the previous envelope stays served
                # and the next expiry tries again.
                pass
            finally:
                with self._readiness_cache_lock:
                    self._readiness_refreshing = False

        try:
            worker = threading.Thread(
                target=_refresh,
                name="openphysics-readiness-refresh",
                daemon=True,
            )
            # Publish the handle before start: a fast worker may finish before
            # ``start()`` returns, and lifecycle shutdown must still be able to
            # join the exact refresh it scheduled.
            with self._readiness_cache_lock:
                self._readiness_refresh_thread = worker
            worker.start()
        except Exception:
            # The latch is released by the worker's `finally`, so a worker that
            # never starts (thread exhaustion) would hold it for the life of the
            # process and no later expiry could ever refresh again.
            with self._readiness_cache_lock:
                self._readiness_refreshing = False
                self._readiness_refresh_thread = None

    def wait_for_readiness_refresh(self, timeout: float | None = None) -> bool:
        """Join an opportunistic refresh at a process-lifecycle boundary.

        Startup remains non-blocking. Daemon shutdown uses this boundary so a
        service-owned probe cannot outlive its application instance (or, in the
        test suite, race the next test's process-level substitution-cache reset).
        ``True`` means no production worker remains alive after the wait.
        """
        with self._readiness_cache_lock:
            worker = self._readiness_refresh_thread
        if worker is None:
            return True
        join = getattr(worker, "join", None)
        if not callable(join):
            return True
        join(timeout=timeout)
        is_alive = getattr(worker, "is_alive", None)
        return not callable(is_alive) or not bool(is_alive())

    def _readiness_uncached(
        self, host_snapshot: Mapping[str, Any]
    ) -> dict[str, Any]:
        provider_name = getattr(self.provider, "provider_name", None)
        if not self.initialized():
            return {
                "project_root": str(self.paths.root),
                "provider": provider_name,
                "overall_status": "unknown",
                "checks": [],
                "setup_actions": [],
            }
        # The `skills` and `provider_settings` rows both want signals
        # derived from a fresh skill compose (stale-check hash, per-bundle
        # visibility resolution). Compute once and share so we don't
        # walk the source library twice per readiness call.
        compose_signals = self._reconcile_stale_composition(
            self._readiness_compose_signals(_host_snapshot=host_snapshot),
            _host_snapshot=host_snapshot,
        )
        checks = self._project_readiness_checks()
        checks.extend(self._provider_settings_readiness_checks(compose_signals))
        checks.extend(self._skills_readiness_checks(compose_signals))
        checks.extend(self._provider_readiness_checks())
        checks.extend(self._hook_firing_readiness_checks())
        checks.extend(self._capability_readiness_checks(host_snapshot))
        checks.extend(self._mcp_tool_list_readiness_checks(host_snapshot))
        self._log_readiness_checks(checks)
        serialized_checks = [_json_safe(item) for item in checks]
        if self.paths.authoring_mode:
            setup_actions = []
        else:
            try:
                setup_actions = _json_safe(self.provider.setup_actions())
            except Exception:
                setup_actions = []
        return {
            "project_root": str(self.paths.root),
            "provider": provider_name,
            "overall_status": _overall_readiness_status(serialized_checks),
            "checks": serialized_checks,
            "setup_actions": setup_actions,
        }

    def provider_capabilities(self) -> dict[str, Any]:
        from .providers.model_catalog import CATALOGS
        from .providers.staffing_presets import matching_preset

        settings = self.get_settings()
        capabilities = self.provider.capabilities()
        provider_name = getattr(self.provider, "provider_name", None)
        return {
            "provider": provider_name,
            "capabilities": _json_safe(capabilities),
            "model_effort_resolution": _json_safe(
                self.provider.resolve_model_effort(settings.get("staff", []))
            ),
            # The preset the roster currently carries, derived by matching, so a
            # hand edit after applying one reads as custom rather than as the
            # preset's name.
            "staffing_preset_current": matching_preset(
                capabilities.staffing_presets,
                settings.get("staff", []),
                CATALOGS.get(str(provider_name or "")) or {},
            ),
            "setup_actions": (
                []
                if self.paths.authoring_mode
                else _json_safe(self.provider.setup_actions())
            ),
        }

    def capabilities_report(self) -> Any:
        """Force a fresh capabilities assembly through the common owner gate."""
        self.invalidate_host_topology()
        return self.capabilities_for_ui()

    def capabilities_for_ui(self) -> Any:
        """Return current-epoch capabilities, joining one owner on a miss."""
        return self.host_report_for_ui("capabilities")[0]

    def _capabilities_report_uncached(
        self, host_snapshot: Mapping[str, Any]
    ) -> Any:
        registry = self.capabilities
        children_by_parent = self._capability_children_report(host_snapshot)
        host_capabilities = host_snapshot.get("capabilities") or {}
        report: list[dict[str, Any]] = []
        for capability in registry.list():
            host = host_capabilities.get(capability.capability_id) or {}
            enabled = capability.enabled()
            error = host.get("error")
            if not enabled:
                # A switched-off capability shows its placeholder, whatever the
                # retained snapshot holds. Its probe rows are not what the user
                # asked to see, and a probe failure recorded while it was still
                # on is not a reason to refuse the whole report.
                checks = capability.disabled_readiness_checks()
            elif error:
                # One row degrades; the rest of the report is unaffected, and
                # the row keeps the snapshot's fail-open `available` — a probe
                # that crashed did not establish that the software is missing.
                checks = [
                    _capability_probe_error_check(
                        capability.capability_id, capability.display_name, error
                    )
                ]
            else:
                checks = copy.deepcopy(host.get("readiness_checks") or [])
            report.append(
                {
                    "capability_id": capability.capability_id,
                    "display_name": capability.display_name,
                    "description": capability.definition.description,
                    "enabled": enabled,
                    "available": bool(host.get("available", True)),
                    "unavailable_reason": str(host.get("unavailable_reason") or ""),
                    "definition": _json_safe(capability.definition),
                    "readiness_checks": _json_safe(checks),
                    # Composed child capabilities — the Settings panel renders
                    # a per-child enable toggle nested under the parent, greyed when
                    # the child is unavailable (`active=false`).
                    "children": children_by_parent.get(capability.capability_id, []),
                }
            )
            if capability.capability_id == "python":
                # Python-specific, the way git's identity rows are: the Settings
                # panel's Rebuild environment control needs two facts no
                # capability extension point carries — whether there is a
                # project environment to rebuild, and what the last rebuild on
                # this daemon did. Its own state pair rather than Install's, so
                # the panel can tell a package install from an environment
                # rebuild and render each in its own control.
                from .oscompat import resolve_project_venv_interpreter

                report[-1]["environment"] = {
                    "rebuildable": bool(
                        enabled
                        and not self.paths.authoring_mode
                        and resolve_project_venv_interpreter(self.paths.root)
                    ),
                    **self.project_venv_rebuild_status(),
                }
            if capability.capability_id == "git":
                # Git-specific, unlike `children`/`definition.override` which are
                # generic: the Settings identity rows need two facts no capability
                # extension point carries — whether the host can supply an identity
                # (which decides if "Use global" is offerable) and what the repo
                # currently commits as.
                report[-1]["identity"] = self._git_identity_report()
        return report

    def _git_identity_report(self) -> dict[str, Any]:
        """The Settings panel's git-identity inputs. Every field is `None` when git
        is unusable (absent, or the macOS stub) — the panel then leaves the fields
        editable and blocks the toggle, since we cannot verify a host identity
        without running git.

        TTL-cached: this costs five git subprocesses, and it rides
        `GET /capabilities`, which the Settings panel refetches on every
        `settings_changed` — an event any config write raises. The write-through
        invalidates it, so the cache only ever hides a `git config` the user ran
        outside OpenPhysics, and then for seconds."""
        from .capabilities.git import (
            current_committer_identity,
            inheritable_identity_present,
        )
        from .capabilities.git import GitConfig, identity_write_scope

        while True:
            with self._runtime_components_lock:
                now = time.monotonic()
                cached = self._git_identity_cache
                if cached is not None and (
                    now - self._git_identity_cache_at < _GIT_IDENTITY_CACHE_TTL_SECONDS
                ):
                    return dict(cached)
                # Make same-generation cold readers converge on whichever fresh
                # probe publishes first instead of retaining an expired value as
                # an apparent competitor at publication time.
                if cached is not None:
                    self._git_identity_cache = None
                    self._git_identity_cache_at = 0.0
                generation = self._git_identity_generation

            enabled = self._git_enabled()
            if enabled:
                # Git config loads and every identity helper may invoke git; none
                # of that work belongs under the publication lock.
                cfg = GitConfig.from_project(self.paths)
                name, email = current_committer_identity(self.paths, config=cfg)
                report = {
                    "inheritable_present": inheritable_identity_present(
                        self.paths, config=cfg
                    ),
                    "effective_name": name,
                    "effective_email": email,
                    # Where a `--local` write would land. Drives the inbox item's
                    # remedy. `config=cfg` avoids reloading it.
                    "write_scope": identity_write_scope(self.paths, config=cfg),
                }
            else:
                # Five subprocesses to describe an identity nothing will use.
                # This path is reached pre-init too, where capabilities are
                # served before a project exists; retain its former no-cache
                # behavior while still checking the generation before return.
                report = {
                    "inheritable_present": None,
                    "effective_name": None,
                    "effective_email": None,
                    "write_scope": "unknown",
                }

            with self._runtime_components_lock:
                if generation != self._git_identity_generation:
                    continue
                if not enabled:
                    return report
                now = time.monotonic()
                cached = self._git_identity_cache
                if cached is not None and (
                    now - self._git_identity_cache_at < _GIT_IDENTITY_CACHE_TTL_SECONDS
                ):
                    return dict(cached)
                self._git_identity_cache = report
                self._git_identity_cache_at = now
                return dict(report)

    def _capability_children_report(
        self, host_snapshot: Mapping[str, Any] | None = None
    ) -> dict[str, list[dict[str, Any]]]:
        """Per-parent composed-child rows for ``capabilities_report``.

        Each child row: ``{id, display_name, enabled, active, available,
        venv_available, install_control, install_state, install_message,
        env_probe_error, installable}``. The two availability axes (system / venv),
        the ``install_control`` the Settings child row renders (Install-only;
        the placement toggle was cut), the in-flight/failed Install job state,
        and the dead-cell flag. Best-effort: a library-load failure yields no
        children.
        """
        from .skills import load_builtin_source_library

        settings = self.get_settings()
        capabilities_config = settings.get("capabilities") or {}
        if host_snapshot is None:
            host_snapshot = self._capability_host_snapshot_for_ui()
        avail = self._capability_availability(settings, host_snapshot)
        try:
            caps = load_builtin_source_library().list_capability_metadata()
        except Exception:
            return {}
        try:
            registry = self.capabilities
        except Exception:
            registry = None
        display_by_id = {c.capability_id: c.display_name for c in caps}
        out: dict[str, list[dict[str, Any]]] = {}
        for cap in caps:
            children = getattr(cap, "composes_capabilities", ()) or ()
            if not children:
                continue
            parent_plugin = registry.get(cap.capability_id) if registry else None
            rows: list[dict[str, Any]] = []
            for child_id in children:
                record = avail.get(child_id, {})
                enabled = self._capability_enabled(capabilities_config, child_id)
                available = bool(record.get("available"))
                venv_available = bool(record.get("venv_available"))
                installable = self._install_family(child_id) is not None
                with self._install_jobs_lock:
                    job = dict(self._install_jobs.get(child_id) or {})
                rows.append(
                    {
                        "id": child_id,
                        "display_name": display_by_id.get(child_id, child_id),
                        "enabled": enabled,
                        "active": bool(record.get("active")),
                        "available": available,
                        "venv_available": venv_available,
                        "install_control": self._install_control(
                            parent_plugin, available, venv_available, installable
                        ),
                        # Install job state: "running" | "failed" | None (idle). A
                        # failed job carries its message for the row's error note.
                        "install_state": job.get("state"),
                        "install_message": job.get("message", ""),
                        "env_probe_error": bool(record.get("env_probe_error")),
                        "installable": installable,
                    }
                )
            out[cap.capability_id] = rows
        return out

    @classmethod
    def _install_control(
        cls, parent_plugin: Any, available: bool, venv_available: bool, installable: bool
    ) -> str:
        """The control the Settings child row shows (Install-only):

        - ``"install"`` — offer a provisioned copy: the environment Install targets
          confidently lacks the package (Python-family: the venv axis; no-venv family
          (Julia): the single project env — the package may still run from the system
          interpreter meanwhile).
        - ``"none"``    — nothing to decide: the Install-target environment has the
          package (or fail-open counts it maybe-present). The badge reflects ``active``.
        - ``"absent"``  — unavailable and not installable (nothing to offer).

        Install fails **closed**: the availability inputs count a probe *error*
        as available (fail-open), so an errored probe routes to ``"none"``, never
        to ``"install"`` — a transient error must not pop Install for a maybe-present
        package. The venv-family test is the shared plugin-surface predicate
        (:meth:`_has_venv_axis`), not a capability-id compare.
        """
        if cls._has_venv_axis(parent_plugin):
            provisioned_axis_available = venv_available
        else:
            provisioned_axis_available = available
        if provisioned_axis_available:
            return "none"
        return "install" if installable else "absent"

    def install_capability_package(self, *, capability_id: str) -> dict[str, Any]:
        """Start the human-triggered Install action for a composed child.

        Fire-and-notify: pre-flight (family resolution, toolchain resolution, the
        in-flight guard) runs synchronously and returns clear errors; a validated
        install then runs on a worker thread and this returns immediately with
        ``{ok, started, message}``. On completion the worker records the outcome
        (:meth:`_finish_install_job`), invalidates the package-presence cache,
        records the pin in ``requirements.txt`` (Python family), recomposes
        and bumps the ``settings`` revision so the extension refreshes over
        the existing ``settings_changed`` SSE channel; the refreshed children report
        carries ``install_state`` / ``install_message``. Subprocesses run outside
        any SQLite transaction.
        """
        family = self._install_family(capability_id)
        if family is None:
            return {"ok": False, "message": f"'{capability_id}' is not an installable capability."}
        parent_plugin, package_name = family

        uses_venv = self._has_venv_axis(parent_plugin)
        try:
            if uses_venv:
                uv_path = resolve_uv(explicit_path=self._configured_uv_path())
                if not uv_path:
                    return {
                        "ok": False,
                        "message": "uv not found (checked the integration.uv_path "
                        "override, the backend install's recorded uv, and PATH). "
                        "Repair the OpenPhysics backend installation or set "
                        "integration.uv_path.",
                    }
                commands = parent_plugin.install_package_commands(
                    package_name, uv_path=uv_path
                )
            else:
                commands = parent_plugin.install_package_commands(package_name)
                if not commands:
                    return {
                        "ok": False,
                        "message": "Julia interpreter not found on this host.",
                    }
        except Exception as exc:  # command construction failed
            return {"ok": False, "message": f"Could not build install command: {exc}"}

        with self._install_jobs_lock:
            job = self._install_jobs.get(capability_id)
            if job is not None and job.get("state") == "running":
                return {
                    "ok": False,
                    "message": f"An install for '{capability_id}' is already running.",
                }
            self._install_jobs[capability_id] = {"state": "running", "message": ""}

        # The running overlay must be visible before the worker can complete.
        # Keep cache invalidation outside ``_install_jobs_lock``: report assembly
        # snapshots this map while its own host probe runs independently. The
        # overlay is report state — nothing is installed yet.
        self.invalidate_reports()

        try:
            worker = threading.Thread(
                target=self._run_install_job,
                args=(capability_id, package_name, commands, uses_venv),
                name=f"openphysics-install-{capability_id}",
                daemon=True,
            )
            worker.start()
        except Exception as exc:
            message = f"Could not start the {package_name} install worker: {exc}"
            # Running was already published before ``start`` so a very fast
            # worker cannot finish invisibly. Publish the synchronous failure
            # through the same terminal path; this clears the running guard and
            # makes a retry possible immediately.
            self._finish_install_job(capability_id, error=message)
            return {
                "ok": False,
                "started": False,
                "message": message,
            }
        return {
            "ok": True,
            "started": True,
            "message": f"Installing {package_name}… This may take minutes "
            "(Julia packages precompile on install).",
        }

    def _run_install_job(
        self,
        capability_id: str,
        package_name: str,
        commands: list[list[str]],
        uses_venv: bool,
    ) -> None:
        """Worker body for one Install job. Never raises.

        Runs the provision commands under a generous per-command timeout (SciML
        precompiles can take many minutes), then hands the outcome to
        :meth:`_finish_install_job`.

        Under the bootstrap's containment environment, from the project root:
        an install is the same uv, on the same interpreter set, with the same
        cache as the environment it installs into. Creating that environment
        when it is absent is the first thing this worker does — the repair path
        for a project whose environment was never built or was removed, taking
        the same creation initialization uses so Install never produces a venv
        on a different interpreter. It belongs here rather than in the
        pre-flight because it can take as long as a CPython download, and the
        endpoint answers immediately.
        """
        environment = {**os.environ, **containment_env()}
        try:
            # Counted as a write for the whole body, and for **every** install
            # family. The question is what writes the project, not what writes
            # `.venv`: a Python install lands in `.venv/lib/.../site-packages`
            # and a Julia one runs `Pkg.add` under `--project=<root>`, recording
            # itself in the project's own `Project.toml`/`Manifest.toml` — both
            # for as long as `INSTALL_COMMAND_TIMEOUT_S` allows. The counter
            # rather than the lock: taking the lock would newly serialize an
            # install against a creation, which is a different guarantee than
            # the one a shutdown wait asks for. Nesting is sound because this is
            # a count under its own mutex — the creation below enters it again
            # and leaves it at one, not at zero.
            with self._project_venv_write():
                if uses_venv:
                    # A failure here needs no message of its own: the install
                    # commands run against the absent environment and report what
                    # uv says, and the creation failure is already logged and
                    # parked on the `capability_python_venv` readiness row.
                    self.ensure_project_venv(trigger="capability_install")
                for command in commands:
                    try:
                        completed = subprocess.run(
                            command,
                            cwd=str(self.paths.root),
                            env=environment,
                            capture_output=True,
                            text=True,
                            timeout=INSTALL_COMMAND_TIMEOUT_S,
                            check=False,
                        )
                    except (OSError, subprocess.TimeoutExpired) as exc:
                        self._finish_install_job(
                            capability_id, error=f"Install command failed to run: {exc}"
                        )
                        return
                    if completed.returncode != 0:
                        tail = (
                            completed.stderr or completed.stdout or ""
                        ).strip()[-500:]
                        self._finish_install_job(
                            capability_id,
                            error=f"Install failed (exit {completed.returncode}): {tail}",
                        )
                        return
                if uses_venv:
                    self._record_python_requirement(package_name)
                self._finish_install_job(capability_id, error=None)
        except Exception as exc:  # a worker must never die silently
            self._finish_install_job(capability_id, error=f"Install failed: {exc}")

    def _finish_install_job(self, capability_id: str, *, error: str | None) -> None:
        """Record an Install outcome and signal the UI.

        Success clears the job row (the probes now answer "installed"); failure
        parks ``{state: failed, message}`` for the children report to surface.
        Either way the presence cache drops stale entries (step one may have
        created a venv even when a later step failed) and the ``settings`` revision
        bumps so the extension refreshes over ``settings_changed``. Success
        additionally recomposes — the blessed recompose-on-install path.
        """
        from .capabilities.base import clear_package_presence_cache

        observer = getattr(self, "_daemon_host_report_revision_observer", None)
        begin_local_write = getattr(observer, "begin_local_settings_write", None)
        complete_local_write = getattr(observer, "complete_local_settings_write", None)
        observer_ticket: Any | None = None
        acknowledge_local_write = callable(begin_local_write) and callable(
            complete_local_write
        )
        if acknowledge_local_write:
            try:
                observer_ticket = begin_local_write(self)
            except Exception:
                # Observer acknowledgement is an optimization over the daemon's
                # conservative revision observation, never part of the Install
                # outcome. A broken duck-typed hook must not prevent terminal
                # state from landing or make the worker invoke this method twice.
                acknowledge_local_write = False
        composed = False
        observer_completion: Any = None
        try:
            with self._install_jobs_lock:
                if error is None:
                    self._install_jobs.pop(capability_id, None)
                else:
                    self._install_jobs[capability_id] = {
                        "state": "failed",
                        "message": error,
                    }
            clear_package_presence_cache()
            # The terminal overlay is report content, and successful installs also
            # change package topology. No installation lock is held while advancing
            # epochs or waking a later report owner.
            terminal_readiness_epoch, _ = self.invalidate_host_topology()
            if error is None:
                composed = self.request_compose(
                    trigger="capability_install",
                    _invalidate_readiness=False,
                ).composed
                if composed:
                    self._refresh_readiness_if_epoch_was_consumed(
                        terminal_readiness_epoch
                    )
            try:
                self.store.bump_settings_revision()
            except Exception:
                pass  # signal-only; the outcome is already recorded in the job map
        finally:
            if acknowledge_local_write:
                try:
                    observer_completion = complete_local_write(self, observer_ticket)
                except Exception:
                    # The outcome, report invalidation, compose and revision bump
                    # have already completed. Let the daemon's ordinary observer
                    # reconcile conservatively instead of escaping to
                    # ``_run_install_job`` and repeating the terminal transition.
                    pass
        if error is None and composed and observer_completion is False:
            # The daemon found that the worker-local settings bump was not the
            # sole revision since ``begin`` (for example an external provider
            # write landed during the initial compose). Its conservative
            # invalidation rebuilt current runtime components; compose once more
            # outside the terminal transition so the persisted artifacts cannot
            # remain stamped from the pre-invalidation settings generation.
            with self._host_reports_lock:
                repair_readiness_epoch = self._readiness_report_state.epoch
            repaired = self.request_compose(
                trigger="capability_install_settings_repair",
                _invalidate_readiness=False,
            ).composed
            if repaired:
                self._refresh_readiness_if_epoch_was_consumed(repair_readiness_epoch)

    def _configured_uv_path(self) -> str | None:
        """The ``integration.uv_path`` config override for the uv executable
        (``resolve_uv`` layer 1 — fails closed when set but missing), or ``None``."""
        try:
            integration = self.get_settings().get("integration") or {}
        except Exception:
            return None
        value = integration.get("uv_path")
        return project_executable_path(str(value), self.paths.root, explicit=True) if value else None

    def _record_python_requirement(self, package_name: str) -> None:
        """Record the just-installed pin in ``<project>/requirements.txt``.

        Julia installs are recorded in the project ``Project.toml``/``Manifest.toml``
        by ``Pkg.add`` itself; the Python counterpart is a ``requirements.txt`` line.
        The pinned version is read from the venv via ``importlib.metadata``; an
        existing line for the package (any specifier) is replaced, other lines are
        untouched, and the file is created when absent. Best-effort: a failure here
        never fails the install (the venv state is still correct; only the record
        is missing).
        """
        import subprocess

        from .oscompat import resolve_project_venv_interpreter

        try:
            interpreter = resolve_project_venv_interpreter(self.paths.root)
            if not interpreter:
                return
            # The name rides argv (like the Julia Pkg.add path) — never interpolated
            # into the -c source, so the code string is constant.
            completed = subprocess.run(
                [
                    interpreter,
                    "-I",
                    "-c",
                    "import importlib.metadata as m, sys; "
                    "print(m.version(sys.argv[1]))",
                    package_name,
                ],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            version = completed.stdout.strip() if completed.returncode == 0 else ""
            pin = f"{package_name}=={version}" if version else package_name
            requirements = Path(self.paths.root) / "requirements.txt"
            existing = (
                requirements.read_text(encoding="utf-8")
                if requirements.is_file()
                else ""
            )
            requirements.write_text(
                merge_requirement_line(existing, pin), encoding="utf-8"
            )
        except Exception:
            pass  # best-effort record; the install itself already succeeded

    def _install_family(self, capability_id: str) -> tuple[Any, str] | None:
        """Resolve an installable capability to ``(parent_plugin, package_name)`` —
        or ``None`` when it is not installable.

        Installable = a composed child of a package-provisioning parent (a plugin
        exposing ``install_package_commands``); the child installs under its
        ``resolved_package_name`` via that plugin. Parents themselves are **not**
        installable — python/julia are executable distributions on the install axis
        (there is no meaningful ``pip install python``), exactly like
        mathematica/maple/latex. The family test is the plugin surface, not a
        capability-id compare.
        """
        try:
            registry = self.capabilities
        except Exception:
            return None
        child = self._composed_children_info().get(capability_id)
        if child is None:
            return None
        plugin = registry.get(child["parent_id"])
        if plugin is None or not callable(
            getattr(plugin, "install_package_commands", None)
        ):
            return None
        return plugin, child["package_name"]

    def request_compose(
        self,
        *,
        trigger: str,
        wait: bool = True,
        _host_snapshot: Mapping[str, Any] | None = None,
        _invalidate_readiness: bool = True,
        _repair_external_drift: bool = False,
    ) -> "ComposeOutcome":
        """Demand a composition through the single-flight seam.

        Every *autonomous* compose arrives here — startup, the reconcile loop,
        install completion, a provider switch, a post-write recompute,
        initialization — so this is where
        ``OPENPHYSICS_SUPPRESS_AUTONOMOUS_COMPOSE`` is honored and where the
        project-initialization gate sits. An explicit ``POST /skills/compose``
        calls :meth:`compose_skills` directly and is deliberately not
        suppressed: a client asking for a compose is a deliberate action, and
        the compose mutex serializes it against an upgrade's critical section.

        ``wait`` false leaves the pass to an owner thread and returns at once.
        ``_repair_external_drift`` bypasses the inputs-match shortcut so daemon
        startup can restore adapter-owned outputs a hand edit changed. A failed
        pass rolls nothing back — none of these triggers has an action to roll
        back — and is memoized against its inputs hash. The readiness ``skills``
        row carries the failure until the inputs move or initialization
        explicitly retries its pending composition.
        """
        from .skills.compose_coordinator import ComposeOutcome

        if self._suppress_autonomous_compose:
            self._log_best_effort_compose(
                level="info",
                event="skill_auto_compose_suppressed",
                message=(
                    "Automatic skill composition suppressed: this daemon "
                    "initiates no composition of its own."
                ),
                trigger=trigger,
            )
            return ComposeOutcome(status="suppressed")
        try:
            initialized = bool(self.initialized())
        except Exception as exc:
            self._log_best_effort_compose(
                level="error",
                event="skill_auto_compose_init_check_failed",
                message="Skill auto-compose skipped because project initialization state could not be checked.",
                trigger=trigger,
                exception=exc,
            )
            return ComposeOutcome(status="suppressed")
        if not initialized:
            return ComposeOutcome(status="suppressed")
        phase = self.first_initialization_phase()
        if phase == "stages":
            self._log_best_effort_compose(
                level="info",
                event="skill_auto_compose_suppressed",
                message="Automatic skill composition is paused while first-time setup is unfinished.",
                trigger=trigger,
                reason="initialization_pending",
            )
            return ComposeOutcome(status="suppressed")
        outcome = self.compose_coordinator.request(
            trigger=trigger,
            wait=wait,
            repair_external_drift=_repair_external_drift or (trigger == "init" and phase == "compose"),
            retry_failed=trigger == "init" and phase == "compose",
            options={
                "host_snapshot": _host_snapshot,
                "invalidate_readiness": _invalidate_readiness,
            },
        )
        if outcome.status == "unchanged":
            # The one outcome no pass produced, so the seam's completion
            # callback never sees it: record it here, where the demand was
            # made.
            self._log_best_effort_compose(
                level="info",
                event="skill_auto_compose_skipped_unchanged",
                message=(
                    "Automatic skill composition skipped: the composition "
                    "inputs match the persisted manifest."
                ),
                trigger=trigger,
            )
        return outcome

    @property
    def compose_coordinator(self) -> "ComposeCoordinator":
        """The one compose seam for this project, built on first demand."""
        with self._compose_coordinator_lock:
            coordinator = self._compose_coordinator
            if coordinator is None:
                from .skills.compose_coordinator import ComposeCoordinator

                coordinator = ComposeCoordinator(
                    signals=self._compose_seam_signals,
                    compose=self._compose_seam_pass,
                    log=self._log_best_effort_compose,
                    on_settled=self._on_compose_settled,
                    # A compose that never ran because another process held
                    # the project's compose lock is not a verdict on these
                    # inputs, so it is not remembered as one: memoizing it
                    # would leave the project un-composable until something
                    # else moved the hash.
                    memoizable=lambda error: not isinstance(error, ComposeLockTimeout),
                )
                self._compose_coordinator = coordinator
            return coordinator

    def _compose_seam_signals(
        self, options: Mapping[str, Any]
    ) -> tuple[str | None, str | None]:
        """``(current inputs hash, newest manifest's hash)`` for the seam."""
        signals = self._readiness_compose_signals(
            _host_snapshot=options.get("host_snapshot")
        )
        if signals.get("error"):
            return None, None
        return signals.get("current_hash"), signals.get("latest_manifest_hash")

    def _compose_seam_pass(
        self, trigger: str, options: Mapping[str, Any]
    ) -> dict[str, Any]:
        """One pass, as the seam's owner runs it."""
        compose_kwargs: dict[str, Any] = {}
        host_snapshot = options.get("host_snapshot")
        if host_snapshot is not None:
            compose_kwargs["_host_snapshot"] = host_snapshot
        # Preserve the historical zero/private-argument test seam on the
        # ordinary path; only Install completion opts into the folded
        # readiness invalidation contract.
        if options.get("invalidate_readiness") is False:
            compose_kwargs["_invalidate_readiness"] = False
        return self.compose_skills(**compose_kwargs)

    def _on_compose_settled(self, trigger: str, outcome: "ComposeOutcome") -> None:
        """Record one settled compose pass.

        The seam calls this from the thread that ran the pass, exactly once
        per flight, with that flight's own trigger — so a pass is recorded
        whoever owned it. Reading the demand's return value instead would
        record only the passes a *waiting* caller happened to own, and the
        readiness-driven recompose is precisely the demand that never waits.
        """
        if outcome.error is not None:
            self._log_best_effort_compose(
                level="error",
                event="skill_auto_compose_failed",
                message="Automatic skill composition failed.",
                trigger=trigger,
                exception=outcome.error
                if isinstance(outcome.error, Exception)
                else None,
            )
            return
        result = outcome.result if isinstance(outcome.result, dict) else None
        if result is not None and result.get("ok") is False:
            self._log_best_effort_compose(
                level="warning",
                event="skill_auto_compose_reported_diagnostics",
                message="Automatic skill composition completed with diagnostics.",
                trigger=trigger,
                result=result,
            )
            return
        self._log_best_effort_compose(
            level="info",
            event="skill_auto_compose_completed",
            message="Automatic skill composition completed.",
            trigger=trigger,
            result=result,
        )
        # A pass that stamped a manifest and still leaves the inputs reading
        # stale is the loop `recompose-loop-stale-manifest-hash` chased. The
        # pass that ran is the one caller that can see it: two hash prefixes
        # do not say what moved, so name the leaf.
        refreshed = self._readiness_compose_signals()
        if (
            not refreshed.get("error")
            and refreshed.get("latest_manifest_hash")
            and refreshed.get("current_hash") != refreshed.get("latest_manifest_hash")
        ):
            self._log_stale_composition_divergence(refreshed, trigger=trigger)


    def _log_best_effort_compose(
        self,
        *,
        level: str,
        event: str,
        message: str,
        trigger: str,
        exception: Exception | None = None,
        result: dict[str, Any] | None = None,
        **extra_context: Any,
    ) -> None:
        logger = getattr(self, "logger", None)
        log_method = getattr(logger, level, None)
        if not callable(log_method):
            return
        context: dict[str, Any] = {"trigger": trigger}
        context.update(
            {key: value for key, value in extra_context.items() if value is not None}
        )
        if exception is not None:
            context.update(
                {
                    "exception_type": type(exception).__name__,
                    "exception": str(exception),
                }
            )
        if result is not None:
            diagnostics = result.get("diagnostics")
            context["ok"] = result.get("ok")
            context["diagnostic_count"] = (
                len(diagnostics) if isinstance(diagnostics, list) else 0
            )
        try:
            log_method("daemon", event, message, context=context)
        except Exception:
            pass

    def record_mcp_handshake(
        self, *, started_at: Any = None, tools: Any = None
    ) -> dict[str, Any]:
        """Store the running MCP server's one-shot startup handshake.

        The MCP subprocess POSTs its start time + registered tool list right
        after it registers tools; the daemon persists it in project_state so the
        readiness surface and compose can compare the running toolset against the
        current config-enabled set. Ignores a malformed payload (best-effort)."""
        tool_ids = sorted(
            {str(tool) for tool in tools if isinstance(tool, str) and tool}
        ) if isinstance(tools, (list, tuple)) else []
        self.store.set_state_value(
            _MCP_HANDSHAKE_STATE_KEY,
            {
                "started_at": str(started_at) if started_at is not None else utc_now(),
                "tools": tool_ids,
            },
        )
        # The handshake only changes the MCP tool-list row in readiness; it
        # neither changes host topology nor the capability report.
        self.invalidate_readiness_report()
        return {"ok": True, "tools": tool_ids}

    def _stored_mcp_handshake(self) -> dict[str, Any] | None:
        """The last stored MCP startup handshake, or ``None`` when none received.

        Absence of a handshake is absence of evidence, never staleness. The
        stored handshake deliberately survives daemon restarts: clearing it at
        daemon boot would trade the between-sessions stale-cite (harmless — the
        remedy is "restart your session" either way, and the next session's
        handshake overwrites it) for a missed-detection window whenever the
        daemon restarts under a live MCP session."""
        try:
            value = self.store.get_state_value(_MCP_HANDSHAKE_STATE_KEY)
        except Exception:
            return None
        return value if isinstance(value, dict) else None

    def _running_server_tool_ids(self) -> frozenset[str] | None:
        """The tool ids the running MCP server registered, or ``None`` when no
        handshake was ever received (compose treats ``None`` as no-evidence)."""
        handshake = self._stored_mcp_handshake()
        if handshake is None:
            return None
        tools = handshake.get("tools")
        if not isinstance(tools, list):
            return frozenset()
        return frozenset(str(tool) for tool in tools if isinstance(tool, str))

    def _config_enabled_tool_ids(
        self, host_snapshot: Mapping[str, Any] | None = None
    ) -> frozenset[str]:
        """The tool ids the MCP server *would* register under the current config.

        The same capability-gated filter the live server applies at startup
        (``mcp.server._enabled_tools``), read against current config — so a diff
        against the running set is exactly the toggle-since-startup delta."""
        from .mcp.server import build_registry

        if host_snapshot is None:
            host_snapshot = self._capability_host_snapshot_for_ui()
        host_capabilities = host_snapshot.get("capabilities") or {}
        try:
            plugins = {
                capability.capability_id: capability
                for capability in self.capabilities.list()
            }
        except Exception:
            plugins = {}

        enabled_tool_names: dict[str, set[str]] = {}
        for cap_id, capability in plugins.items():
            host = host_capabilities.get(cap_id) or {}
            if not capability.enabled() or not bool(host.get("available", True)):
                continue
            names = {
                tool.name
                for tool in capability.definition.tool_surface
                if tool.surface == "mcp"
            }
            # Literature is currently the sole fine-grained mcp_tools override.
            # Mirror that current-config overlay here instead of calling
            # CapabilityPlugin.mcp_tools(), whose base implementation calls
            # available() and would run the capability's screening checks again. A future
            # override must add its configuration-only filtering at this seam.
            if cap_id == "literature" and not capability.config.scholar_enabled:
                names.discard("search_scholar")
            enabled_tool_names[cap_id] = names

        out: set[str] = set()
        for metadata, _handler in build_registry().values():
            if metadata.capability_owner is None:
                out.add(metadata.tool_id)
                continue
            names = enabled_tool_names.get(metadata.capability_owner)
            if names is None:
                continue
            if (
                metadata.capability_tool_name is None
                or metadata.capability_tool_name in names
            ):
                out.add(metadata.tool_id)
        return frozenset(out)

    def _compose_inputs(
        self,
        *,
        settings: dict[str, Any] | None = None,
        _host_snapshot: Mapping[str, Any] | None = None,
        provider: Any = None,
    ) -> "ComposeInputs":
        """Assemble the one snapshot every stale-check hash is computed from.

        :meth:`compose_skills` stamps a manifest from these inputs and
        :meth:`_readiness_compose_signals` recomputes the current hash from
        these inputs. Assembling them in one place is what makes the two hashes
        comparable: an input either reaches both or neither.

        The harness version is resolved before the capabilities snapshot, so
        the hash carries the resolved major in the same pass. ``provider`` is
        the adapter a compose pass bound; without one the active provider is
        resolved and bound here, so the snapshot and the compose state read one
        instance even if the memo moves mid-pass.
        """
        from .skills import ComposeInputs, load_builtin_source_library

        if settings is None:
            settings = self.get_settings()
        if _host_snapshot is None:
            _host_snapshot = self._capability_host_snapshot_for_ui()
        if provider is None:
            self._resolve_harness_version()
            provider = self.provider
        return ComposeInputs(
            library=load_builtin_source_library(),
            staff=effective_staff(settings),
            capabilities=settings.get("capabilities", {}),
            provider_capabilities=provider.capabilities(),
            compose_state=self.compose_state_snapshot(
                settings=settings, _host_snapshot=_host_snapshot, provider=provider
            ),
            project_paths=self.paths,
            running_server_tool_ids=self._running_server_tool_ids(),
        )

    def compose_skills(
        self,
        *,
        _host_snapshot: Mapping[str, Any] | None = None,
        _invalidate_readiness: bool = True,
    ) -> dict[str, Any]:
        """Compose the library, render it, and stamp the artifact manifest.

        The whole body runs under the compose mutex, so two composes — and a
        compose racing ``upgrade_project``'s regeneration — never interleave
        their writes to the adapter surface. :class:`ComposeLockTimeout`
        propagates: the best-effort caller logs it, the explicit
        ``POST /skills/compose`` route maps it to an error envelope.
        """
        with self._compose_mutex():
            pending = self.first_initialization_phase() == "compose"
            response = self._compose_skills_locked(
                _host_snapshot=_host_snapshot,
                _invalidate_readiness=_invalidate_readiness,
            )
            if pending and response.get("ok"):
                self.paths.initialization_pending_path.unlink(missing_ok=True)
            return response

    def _compose_skills_locked(
        self,
        *,
        _host_snapshot: Mapping[str, Any] | None = None,
        _invalidate_readiness: bool = True,
    ) -> dict[str, Any]:
        settings = self.get_settings()
        # Resolve the harness version, then bind the provider once: the
        # capabilities snapshot, the compose state's prefix, the render and the
        # resolutions below all read this one instance, so a version recorded
        # on another thread mid-pass cannot hash one implementation and write
        # the other's files.
        self._resolve_harness_version()
        provider = self.provider
        inputs = self._compose_inputs(
            settings=settings, _host_snapshot=_host_snapshot, provider=provider
        )
        provider_capabilities = inputs.provider_capabilities
        result = inputs.compose()
        response: dict[str, Any] = {
            "ok": result.ok,
            "diagnostics": _json_safe(result.diagnostics),
            "bundles": [
                {
                    "bundle_id": bundle.bundle_id,
                    "bundle_kind": bundle.bundle_kind,
                    "roles": list(bundle.roles),
                    "word_count": bundle.word_count,
                    "content_hash": bundle.content_hash,
                    "source_block_ids": list(bundle.source_block_ids),
                    "visibility_request": _json_safe(bundle.visibility_request),
                }
                for bundle in result.bundles
            ],
            "render_targets": [],
            "manifest": _json_safe(result.manifest),
            "stored_manifest": None,
            "diagnostic_report": self._composition_diagnostic_report(
                result.bundles,
                render_targets=[],
                visibility_resolution=[],
                diagnostics=_json_safe(result.diagnostics),
            ),
        }
        if not result.ok or result.manifest is None:
            return response

        role_summaries_lookup = {
            rid: {
                "role_summary": result.role_summaries.summaries.get(rid, ""),
                "delegation_summary": result.role_summaries.delegation_summaries.get(
                    rid, ""
                ),
            }
            for rid in result.role_summaries.summaries
        }
        render_targets = provider.render_skill_artifacts(
            result.bundles,
            self.paths,
            role_summaries=role_summaries_lookup,
            canon_body=result.canon_body,
        )
        visibility_resolution = [
            provider.resolve_instruction_visibility(bundle.visibility_request)
            for bundle in result.bundles
        ]
        model_effort_resolution = provider.resolve_model_effort(
            settings.get("staff", [])
        )
        render_target_payload = _json_safe(render_targets)
        final_diagnostic_report = self._composition_diagnostic_report(
            result.bundles,
            render_targets=render_target_payload,
            visibility_resolution=visibility_resolution,
            diagnostics=_json_safe(result.diagnostics),
        )
        from dataclasses import is_dataclass

        from .skills.compositor import provider_snapshot

        # The stored provider-level hash follows the stale-check snapshot: it
        # carries the implementation major and not the patch-level version
        # fields, so a patch upgrade records no changed manifest.
        provider_snapshot = (
            provider_snapshot(provider_capabilities)
            if is_dataclass(provider_capabilities)
            else provider_capabilities
        )
        provider_inputs_hash = stable_hash(
            {
                "provider": getattr(provider, "provider_name", None),
                "provider_capabilities": _json_safe(provider_snapshot),
                "render_targets": render_target_payload,
                "visibility_resolution": visibility_resolution,
                "model_effort_resolution": model_effort_resolution,
            }
        )
        final_stale_check_hash = stable_hash(
            {
                "composition_stale_check_hash": result.manifest.stale_check_hash,
                "provider_inputs_hash": provider_inputs_hash,
            }
        )
        manifest_payload = {
            "manifest_version": result.manifest.manifest_version,
            "provider": getattr(provider, "provider_name", None),
            "provider_adapter_version": _provider_adapter_version(provider),
            "composition": _json_safe(result.manifest),
            "render_targets": render_target_payload,
            "visibility_resolution": visibility_resolution,
            "model_effort_resolution": model_effort_resolution,
            "bundle_size_metrics": final_diagnostic_report["bundles"],
            "diagnostic_report": final_diagnostic_report,
            "stale_check_hash": final_stale_check_hash,
        }
        stored_manifest = self.store.record_provider_artifact_manifest(
            provider=str(getattr(provider, "provider_name", "unknown")),
            provider_adapter_version=_provider_adapter_version(provider),
            staffing_snapshot=settings.get("staff", []),
            settings_snapshot=settings,
            capability_snapshot=settings.get("capabilities", {}),
            source_inputs_hash=result.manifest.source_inputs_hash,
            provider_inputs_hash=provider_inputs_hash,
            stale_check_hash=final_stale_check_hash,
            diagnostics=_json_safe(result.diagnostics),
            manifest=manifest_payload,
            project_fingerprint=stable_hash({"project_root": str(self.paths.root)}),
        )
        response["render_targets"] = render_target_payload
        response["manifest"] = manifest_payload
        response["stored_manifest"] = stored_manifest
        response["diagnostic_report"] = final_diagnostic_report
        # A stored artifact manifest is the input to the skill-staleness rows in
        # readiness. It does not alter a capability host fact or the Settings
        # capability report; keep this deliberately narrower than source-library
        # reload observation, which belongs to the daemon reconciliation seam.
        if _invalidate_readiness:
            self.invalidate_readiness_report()
        return response

    def list_skill_manifests(self, limit: int = 20) -> list[dict[str, Any]]:
        """The manifest-history listing: metadata rows, newest first.

        A listing surface, so it reads
        :meth:`~openphysics.store.OpenPhysicsStore.list_provider_artifact_manifest_summaries`
        — identity, provenance and staleness per row, plus the newest
        manifest's render targets. A caller that needs a recorded payload reads
        the store's full rows directly.
        """
        return self.store.list_provider_artifact_manifest_summaries(limit=limit)

    def list_skill_source_blocks(self) -> dict[str, Any]:
        """Return a Workshop-friendly source tree of skill blocks + fragments.

        Skill blocks (roles, capabilities, canon) and fragments (grouped by
        kind) appear as siblings so the Workshop's source pane can render
        a single tree.
        """
        from .skills import load_builtin_fragment_registry, load_builtin_source_library

        library = load_builtin_source_library()
        registry, _ = load_builtin_fragment_registry()
        role_metadata = {role.block_id: role for role in library.list_role_metadata()}

        skill_blocks = [
            {
                "block_id": block.block_id,
                "kind": block.kind,
                "role_id": block.metadata.get("role_id"),
                "display_name": block.metadata.get("display_name")
                or block.metadata.get("title")
                or block.block_id,
                "path": block.path if Path(block.path).exists() else None,
                "relative_path": block.relative_path,
                "raw_hash": block.raw_hash,
                "word_count": block.word_count(),
                "role_summary": getattr(role_metadata.get(block.block_id), "role_summary", None),
            }
            for block in library.blocks
        ]

        fragments_by_kind: dict[str, list[dict[str, Any]]] = {}
        for fragment in registry.fragments:
            entry = {
                "fragment_id": fragment.fragment_id,
                "kind": fragment.kind.value,
                "display_name": fragment.display_name,
                "path": fragment.path if Path(fragment.path).exists() else None,
                "relative_path": fragment.relative_path,
                "raw_hash": fragment.raw_hash,
                "word_count": fragment.word_count(),
            }
            fragments_by_kind.setdefault(fragment.kind.value, []).append(entry)

        return {
            "skill_blocks": skill_blocks,
            "fragments": fragments_by_kind,
        }

    def get_skill_source_block(self, block_id: str) -> dict[str, Any]:
        """Look up a skill block or fragment by id.

        Accepts either a skill ``block_id`` (e.g. ``role.calculator``) or a
        ``fragment_id`` (e.g. ``startup_step.call_comm_get_brief``). The
        Workshop's click-to-source affordance routes through here.
        """
        from .skills import load_builtin_fragment_registry, load_builtin_source_library

        library = load_builtin_source_library()
        block = library.get_block(block_id)
        if block is not None:
            return {
                "kind_class": "skill_block",
                "block_id": block.block_id,
                "kind": block.kind,
                "metadata": block.metadata,
                "body": block.body,
                "path": block.path if Path(block.path).exists() else None,
                "relative_path": block.relative_path,
                "raw_hash": block.raw_hash,
                "word_count": block.word_count(),
            }

        registry, _ = load_builtin_fragment_registry()
        fragment = registry.get(block_id)
        if fragment is not None:
            return {
                "kind_class": "fragment",
                "fragment_id": fragment.fragment_id,
                "kind": fragment.kind.value,
                "display_name": fragment.display_name,
                "metadata": fragment.metadata,
                "body": fragment.body,
                "path": fragment.path if Path(fragment.path).exists() else None,
                "relative_path": fragment.relative_path,
                "raw_hash": fragment.raw_hash,
                "word_count": fragment.word_count(),
            }

        from .skills import get_state_subscription

        sub_doc = get_state_subscription(block_id)
        if sub_doc is not None:
            return {
                "kind_class": "state_subscription",
                "fragment_id": sub_doc.fragment_id,
                "kind": "state_subscription",
                "display_name": sub_doc.display_name,
                "metadata": sub_doc.to_payload(),
                "body": sub_doc.purpose,
                "path": None,
                "relative_path": "src/openphysics/skills/state_subscriptions.py",
                "raw_hash": "",
                "word_count": 0,
            }

        raise ValidationError(f"Skill source block or fragment not found: {block_id}")

    def list_skill_substitutions(self) -> list[dict[str, Any]]:
        """Return the active capability-supplied substitution catalog.

        Powers the Workshop / extension authoring catalog: each entry
        names a token, the capability that owns it, the formatted current
        value (computed by invoking the source callable now), and an
        ``error`` field when invocation or formatting failed.
        """
        from .skills import load_builtin_source_library
        from .skills.compositor import _resolve_substitution_sources

        library = load_builtin_source_library()
        capabilities = library.list_capability_metadata()

        # Build entries one capability at a time so source-callable failures
        # for one capability do not poison the catalog for the others.
        entries: list[dict[str, Any]] = []
        for capability in capabilities:
            for source in capability.provides_substitutions:
                resolved, diagnostics = _resolve_substitution_sources(
                    [capability],
                    source_path=capability.block_id,
                    bundle_id=f"catalog.{capability.capability_id}",
                )
                entry: dict[str, Any] = {
                    "token": source.token,
                    "owning_capability": capability.capability_id,
                    "summary": capability.display_name,
                    "source_callable": source.source_callable,
                    "formatter": source.formatter,
                    "current_value": resolved.get(source.token),
                    "error": None,
                }
                if source.token not in resolved:
                    matching = next(
                        (
                            d
                            for d in diagnostics
                            if d.code == "substitution_source_error"
                        ),
                        None,
                    )
                    entry["error"] = matching.message if matching else "unknown error"
                entries.append(entry)
        entries.sort(key=lambda item: item["token"])
        return entries

    def get_skill_authoring_catalog(self) -> dict[str, Any]:
        """Return the editor-language-server-tailored authoring catalog.

        Single payload sourced from the live fragment registry, skill library,
        agent-tool registry, state-subscription docs, and capability
        substitution sources. The VSCode extension's CompletionItemProvider /
        HoverProvider / DefinitionProvider / DiagnosticCollection consume
        this. Refreshed by the extension on the SSE
        ``skill_library_reloaded`` event.
        """
        from .skills import (
            iter_state_subscriptions,
            load_builtin_fragment_registry,
            load_builtin_source_library,
        )

        _maybe_bump_revision_from_signature()
        library = load_builtin_source_library()
        registry, _ = load_builtin_fragment_registry()

        fragments_payload: list[dict[str, Any]] = []
        for fragment in registry.fragments:
            entry: dict[str, Any] = {
                "kind": fragment.kind.value,
                "id": fragment.fragment_id,
                "display_name": fragment.display_name,
                "summary": _first_paragraph(fragment.body),
                "source_path": _FRAGMENTS_WORKSPACE_PREFIX + fragment.relative_path,
            }
            fragments_payload.append(entry)
        fragments_payload.sort(key=lambda row: row["id"])

        skill_blocks_payload: list[dict[str, Any]] = []
        for role in library.list_role_metadata():
            skill_blocks_payload.append(
                {
                    "kind": "role",
                    "id": role.role_id,
                    "display_name": role.display_name,
                    "summary": role.role_summary,
                    "source_path": _block_relative_path(library, role.block_id),
                }
            )
        for capability in library.list_capability_metadata():
            skill_blocks_payload.append(
                {
                    "kind": "capability",
                    "id": capability.capability_id,
                    "display_name": capability.display_name,
                    "summary": _first_paragraph(capability.skill_summary or capability.body or capability.pointer or ""),
                    "source_path": _block_relative_path(library, capability.block_id),
                }
            )
        skill_blocks_payload.sort(key=lambda row: (row["kind"], row["id"]))

        from .mcp.server import build_registry  # lazy: avoids import cycle with mcp.server.

        tools_payload: list[dict[str, Any]] = []
        for tool_id, (metadata, _) in build_registry().items():
            entry: dict[str, Any] = {
                "id": tool_id,
                "display_name": tool_id,
                "summary": _first_paragraph(metadata.description or ""),
            }
            # Capability tools carry a flat user-facing alias used by the
            # capability's ``provides_tools`` list. The TS extension's
            # provides_tools resolver matches against this alias rather
            # than the namespaced ``tool_id``.
            if metadata.capability_tool_name:
                entry["capability_tool_name"] = metadata.capability_tool_name
            if metadata.capability_owner:
                entry["capability_owner"] = metadata.capability_owner
            tools_payload.append(entry)
        tools_payload.sort(key=lambda row: row["id"])

        state_subscriptions_payload: list[dict[str, Any]] = []
        for doc in iter_state_subscriptions():
            state_subscriptions_payload.append(
                {
                    "id": doc.fragment_id,
                    "display_name": doc.display_name,
                    "summary": doc.purpose,
                    "source_path": "src/openphysics/skills/state_subscriptions.py",
                }
            )
        state_subscriptions_payload.sort(key=lambda row: row["id"])

        substitutions_payload: list[dict[str, Any]] = [
            {
                "token": "capabilities",
                "summary": "Compose-time list of attached capability skill blocks.",
                "owning_capability": None,
            }
        ]
        for capability in library.list_capability_metadata():
            for source in capability.provides_substitutions:
                substitutions_payload.append(
                    {
                        "token": source.token,
                        "summary": capability.display_name,
                        "owning_capability": capability.capability_id,
                    }
                )
        substitutions_payload.sort(key=lambda row: row["token"])

        return {
            "registry_revision": _registry_revision(),
            "fragments": fragments_payload,
            "skill_blocks": skill_blocks_payload,
            "tools": tools_payload,
            "state_subscriptions": state_subscriptions_payload,
            "substitutions": substitutions_payload,
            "source_roots": _authoring_source_roots(self.paths.root),
        }

    def list_skill_state_subscriptions(self) -> list[dict[str, Any]]:
        """Daemon-served introspection of state-subscription fragments.

        Powers the Workshop's State Subscriptions documentation pane so
        authors can see what each `state_subscription.<bare_name>` id
        provides at runtime without grepping `launch.py`.
        """
        from .skills import iter_state_subscriptions

        return [doc.to_payload() for doc in iter_state_subscriptions()]

    def list_skill_block_references(self, fragment_id: str) -> list[dict[str, Any]]:
        """Return every skill block that references ``fragment_id``.

        Powers the Workshop's References view: click a fragment, see who uses
        it. Inspects role manifests and capability section-contribution lists.
        """
        from .skills import load_builtin_source_library

        library = load_builtin_source_library()
        references: list[dict[str, Any]] = []

        from .skills.sections import get_builtin_section_registry

        section_registry = get_builtin_section_registry()
        for role in library.list_role_metadata(section_registry=section_registry):
            if fragment_id in role.startup_state_subscription:
                references.append(
                    {
                        "block_id": role.block_id,
                        "kind": "role",
                        "role_id": role.role_id,
                        "display_name": role.display_name,
                        "field": "startup_state_subscription",
                    }
                )
            for section_id, values in role.section_lists.items():
                if fragment_id in values:
                    references.append(
                        {
                            "block_id": role.block_id,
                            "kind": "role",
                            "role_id": role.role_id,
                            "display_name": role.display_name,
                            "field": section_id,
                        }
                    )

        for cap in library.list_capability_metadata(section_registry=section_registry):
            for section_id, values in cap.contributions.items():
                if fragment_id in values:
                    references.append(
                        {
                            "block_id": cap.block_id,
                            "kind": "capability",
                            "capability_id": cap.capability_id,
                            "display_name": cap.display_name,
                            "field": section_id,
                        }
                    )
        references.sort(
            key=lambda item: (item["kind"], item["block_id"], item["field"])
        )
        return references

    def get_skill_diagnostics(
        self, *, include_fixture_matrix: bool = False
    ) -> dict[str, Any]:
        """Compose the current project once and report on that composition.

        ``include_fixture_matrix`` adds :meth:`_skill_diagnostic_fixture_matrix`
        under ``fixture_matrix``: five more compositions over hard-coded staffing
        fixtures, each one library × roles. That is the Workshop's fixture-matrix
        section, which asks for it when opened; the polled read leaves the key
        off and pays for the one composition it reports on.
        """
        from .skills import load_builtin_fragment_registry, validate_source_library

        settings = self.get_settings()
        host_snapshot = self._capability_host_snapshot_for_ui()
        inputs = self._compose_inputs(settings=settings, _host_snapshot=host_snapshot)
        library = inputs.library
        fragment_registry, _ = load_builtin_fragment_registry()
        provider_capabilities = inputs.provider_capabilities
        # The compose seam's own last pass answers this read whenever it was
        # over the inputs in front of us: diagnostics is a report on a
        # composition, not a reason to run another one. Only a miss composes,
        # and then only in memory.
        seam_result = self._compose_seam_last_result(_host_snapshot=host_snapshot)
        if seam_result is None:
            current = inputs.compose(fragment_registry=fragment_registry)
            current_ok = current.ok
            current_bundles = [
                {
                    "bundle_id": bundle.bundle_id,
                    "bundle_kind": bundle.bundle_kind,
                    "roles": list(bundle.roles),
                    "word_count": bundle.word_count,
                    "content_hash": bundle.content_hash,
                    "source_block_ids": list(bundle.source_block_ids),
                }
                for bundle in current.bundles
            ]
            current_diagnostics = _json_safe(current.diagnostics)
            visibility_resolution = [
                self.provider.resolve_instruction_visibility(bundle.visibility_request)
                for bundle in current.bundles
            ]
            diagnostic_report = self._composition_diagnostic_report(
                current.bundles,
                render_targets=[],
                visibility_resolution=visibility_resolution,
                diagnostics=current_diagnostics,
            )
            current_hash = (
                current.manifest.stale_check_hash
                if current.manifest is not None
                else None
            )
        else:
            current_ok = bool(seam_result.get("ok"))
            current_bundles = [
                {
                    key: value
                    for key, value in bundle.items()
                    if key != "visibility_request"
                }
                for bundle in seam_result.get("bundles", [])
                if isinstance(bundle, dict)
            ]
            current_diagnostics = seam_result.get("diagnostics") or []
            diagnostic_report = seam_result.get("diagnostic_report") or {}
            current_hash = (
                (seam_result.get("manifest") or {})
                .get("composition", {})
                .get("stale_check_hash")
                if isinstance(seam_result.get("manifest"), dict)
                else None
            )
        # The full row: the response hands the whole manifest back under
        # `latest_manifest`, which is more than the metadata listing carries.
        manifests = self.store.list_provider_artifact_manifests(limit=1)
        latest_manifest = manifests[0] if manifests else None
        latest_composition_hash = None
        if latest_manifest:
            latest_composition_hash = (
                latest_manifest.get("manifest", {})
                .get("composition", {})
                .get("stale_check_hash")
            )
        response: dict[str, Any] = {
            "ok": current_ok,
            "source_validation": _json_safe(
                validate_source_library(library, fragment_registry=fragment_registry)
            ),
            "current": {
                "bundles": current_bundles,
                "diagnostics": current_diagnostics,
                "diagnostic_report": diagnostic_report,
                "composition_stale_check_hash": current_hash,
            },
            "stale_summary": {
                "latest_manifest_id": latest_manifest.get("manifest_id")
                if latest_manifest
                else None,
                "latest_composition_stale_check_hash": latest_composition_hash,
                "current_composition_stale_check_hash": current_hash,
                "composition_matches_latest": bool(
                    latest_composition_hash
                    and current_hash
                    and latest_composition_hash == current_hash
                ),
                "latest_provider_stale_check_hash": latest_manifest.get(
                    "stale_check_hash"
                )
                if latest_manifest
                else None,
            },
            "latest_manifest": latest_manifest,
            "generated_at": utc_now(),
        }
        if include_fixture_matrix:
            # Shares the endpoint-owned host snapshot with the composition
            # above, so the fixtures cost compositions and no extra probes.
            response["fixture_matrix"] = self._skill_diagnostic_fixture_matrix(
                settings,
                provider_capabilities,
                _host_snapshot=host_snapshot,
            )
        return response

    def get_skill_artifact_preview(
        self,
        *,
        manifest_id: str | None = None,
        target_id: str | None = None,
    ) -> dict[str, Any]:
        # Full rows: the preview reads a chosen manifest's render targets, over
        # a window deep enough to reach a manifest the caller names by id.
        manifests = self.store.list_provider_artifact_manifests(limit=50)
        if manifest_id:
            manifest = next(
                (item for item in manifests if item.get("manifest_id") == manifest_id),
                None,
            )
        else:
            manifest = manifests[0] if manifests else None
        if manifest is None:
            raise ValidationError("Skill artifact manifest not found.")
        if (manifest.get("manifest") or {}).get("slimmed") is True:
            raise ValidationError(
                f"Skill artifact manifest {manifest.get('manifest_id')!r} was "
                "slimmed by retention; render targets are kept on the newest "
                "manifests only. Preview one of those."
            )

        targets = manifest.get("manifest", {}).get("render_targets", [])
        if not isinstance(targets, list):
            targets = []
        if target_id:
            target = next(
                (item for item in targets if item.get("target_id") == target_id), None
            )
        else:
            target = targets[0] if targets else None
        if not isinstance(target, dict):
            raise ValidationError("Skill artifact render target not found.")

        destination = target.get("destination")
        if not isinstance(destination, str) or destination in {"", "manual"}:
            raise ValidationError(
                "Selected skill artifact target has no readable project-local destination."
            )
        path = Path(destination)
        if not path.is_absolute():
            path = self.paths.root / path
        resolved = path.resolve()
        project_root = self.paths.root.resolve()
        if not resolved.is_relative_to(project_root):
            raise ValidationError(
                "Skill artifact preview is limited to generated files under the project root."
            )
        if not resolved.exists() or not resolved.is_file():
            raise ValidationError(f"Skill artifact file does not exist: {destination}")
        return {
            "manifest_id": manifest.get("manifest_id"),
            "target_id": target.get("target_id"),
            "destination": str(resolved),
            "artifact_kind": target.get("artifact_kind"),
            "bundle_id": target.get("bundle_id"),
            "content_hash": target.get("content_hash"),
            "content": resolved.read_text(encoding="utf-8"),
        }

    def get_skill_artifact_diff(
        self, *, target_id: str | None = None
    ) -> dict[str, Any]:
        from .skills import compose_instruction_bundles, load_builtin_source_library

        settings = self.get_settings()
        # Resolved first, so the "current" side renders the installed major.
        self._resolve_harness_version()
        provider = self.provider
        provider_capabilities = provider.capabilities()
        compose_state = self.compose_state_snapshot(settings=settings, provider=provider)
        diff_library = load_builtin_source_library()
        # Compose over ``effective_staff`` — the roster ``compose_skills`` actually
        # renders — so the "current" side of the diff faithfully reproduces the
        # canonical composition rather than fabricating bundles (e.g. a Cartographer
        # while cartography is off) that a real recompose would never emit.
        composition = compose_instruction_bundles(
            diff_library,
            effective_staff(settings),
            settings.get("capabilities", {}),
            provider_capabilities=provider_capabilities,
            compose_state=compose_state,
            project_paths=self.paths,
        )
        if not composition.ok or composition.manifest is None:
            raise ValidationError(
                "Skill composition is not currently valid; resolve diagnostics before diffing."
            )

        # Full row: the diff replays the persisted render targets against a
        # fresh render of the same composition.
        manifests = self.store.list_provider_artifact_manifests(limit=1)
        if not manifests:
            raise ValidationError(
                "No persisted skill manifest exists; run Compose first."
            )
        persisted_manifest = manifests[0].get("manifest", {}) or {}
        persisted_targets_raw = persisted_manifest.get("render_targets", []) or []
        persisted_targets: list[dict[str, Any]] = [
            target for target in persisted_targets_raw if isinstance(target, dict)
        ]
        if not persisted_targets:
            raise ValidationError(
                "Latest manifest has no render targets to diff against."
            )

        with tempfile.TemporaryDirectory(prefix="openphysics-skill-diff-") as tmp:
            tmp_root = Path(tmp)
            diff_paths = ProjectPaths(tmp_root)
            current_targets_raw = provider.render_skill_artifacts(
                composition.bundles,
                diff_paths,
                canon_body=composition.canon_body,
            )
            current_targets: list[dict[str, Any]] = []
            for target in _json_safe(current_targets_raw) or []:
                if not isinstance(target, dict):
                    continue
                tmp_destination = target.get("destination")
                content = ""
                if isinstance(tmp_destination, str) and tmp_destination:
                    tmp_path = Path(tmp_destination)
                    if tmp_path.exists() and tmp_path.is_file():
                        content = tmp_path.read_text(encoding="utf-8")
                current_targets.append({**target, "_content": content})

        def _pick(
            targets: list[dict[str, Any]], wanted: str | None
        ) -> dict[str, Any] | None:
            if not targets:
                return None
            if wanted is None:
                return targets[0]
            return next((t for t in targets if t.get("target_id") == wanted), None)

        persisted = _pick(persisted_targets, target_id)
        if persisted is None:
            raise ValidationError(
                f"Render target '{target_id}' not found in latest manifest."
            )
        chosen_target_id = persisted.get("target_id")
        current = _pick(
            current_targets,
            chosen_target_id if isinstance(chosen_target_id, str) else None,
        )
        if current is None:
            raise ValidationError(
                f"Render target '{chosen_target_id}' is no longer produced by the current composition."
            )

        destination = persisted.get("destination")
        persisted_content = ""
        resolved_destination: Path | None = None
        if isinstance(destination, str) and destination and destination != "manual":
            path = Path(destination)
            if not path.is_absolute():
                path = self.paths.root / path
            resolved_destination = path.resolve()
            project_root = self.paths.root.resolve()
            if not resolved_destination.is_relative_to(project_root):
                raise ValidationError(
                    "Skill artifact diff is limited to generated files under the project root."
                )
            if resolved_destination.exists() and resolved_destination.is_file():
                persisted_content = resolved_destination.read_text(encoding="utf-8")

        current_content = str(current.get("_content", ""))
        current_hash = current.get("content_hash")
        persisted_hash = persisted.get("content_hash")
        return {
            "target_id": chosen_target_id,
            "destination": str(resolved_destination)
            if resolved_destination
            else destination,
            "artifact_kind": persisted.get("artifact_kind"),
            "bundle_id": persisted.get("bundle_id"),
            "current_content": current_content,
            "persisted_content": persisted_content,
            "current_hash": current_hash,
            "persisted_hash": persisted_hash,
            "in_sync": current_hash == persisted_hash
            and current_content == persisted_content,
            "available_targets": [
                {
                    "target_id": t.get("target_id"),
                    "bundle_id": t.get("bundle_id"),
                    "destination": t.get("destination"),
                }
                for t in persisted_targets
            ],
        }

    def _skill_diagnostic_fixture_matrix(
        self,
        settings: dict[str, Any],
        provider_capabilities: Any,
        *,
        _host_snapshot: Mapping[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        from .skills import compose_instruction_bundles, load_builtin_source_library

        capabilities = settings.get("capabilities", {})

        def _entry(uid: str, slot: str, roles: list[str]) -> dict[str, Any]:
            return {
                "uid": uid,
                "slot": slot,
                "enabled": True,
                "roles": roles,
                "model": None,
                "effort": None,
            }

        fixtures = {
            "calculator_on_main": [
                _entry("fix-main-orch-calc", "main", ["orchestrator", "calculator"]),
            ],
            "delegate_curator_and_reviewer": [
                _entry("fix-main-orch", "main", ["orchestrator"]),
                _entry("fix-sub-cur", "subagent", ["curator"]),
                _entry("fix-sub-rev", "subagent", ["reviewer"]),
            ],
            "curator_on_main": [
                _entry("fix-main-orch-cur", "main", ["orchestrator", "curator"]),
            ],
            "reviewer_on_main": [
                _entry("fix-main-orch-rev", "main", ["orchestrator", "reviewer"]),
            ],
            "all_on_main": [
                _entry("fix-main-all", "main", ["orchestrator", "calculator", "curator", "reviewer"]),
            ],
        }
        library = load_builtin_source_library()
        compose_state = self.compose_state_snapshot(
            settings=settings,
            _host_snapshot=_host_snapshot,
        )
        rows: list[dict[str, Any]] = []
        for fixture_id, staff in fixtures.items():
            result = compose_instruction_bundles(
                library,
                staff,
                capabilities,
                provider_capabilities=provider_capabilities,
                compose_state=compose_state,
            )
            rows.append(
                {
                    "fixture_id": fixture_id,
                    "ok": result.ok,
                    "bundle_ids": [bundle.bundle_id for bundle in result.bundles],
                    "bundle_word_counts": {
                        bundle.bundle_id: bundle.word_count for bundle in result.bundles
                    },
                    "diagnostics": _json_safe(result.diagnostics),
                    "stale_check_hash": result.manifest.stale_check_hash if result.manifest else None,
                }
            )
        return rows

    def _composition_diagnostic_report(
        self,
        bundles: Any,
        *,
        render_targets: list[dict[str, Any]],
        visibility_resolution: list[dict[str, Any]],
        diagnostics: list[dict[str, Any]],
    ) -> dict[str, Any]:
        bundle_reports: list[dict[str, Any]] = []
        salience_risk_warnings: list[str] = []
        for bundle in bundles:
            body = str(getattr(bundle, "body", ""))
            bundle_id = str(getattr(bundle, "bundle_id", ""))
            section_weights = self._bundle_section_weights(body)
            # The startup-token guard applies only to staff bundles (an agent's
            # role bundle). Standalone capability bundles have no startup contract.
            # Each staff bundle names the startup tool it must call first:
            # main-agent bundles (Orchestrator, Assistant, or a joint slot) open
            # every turn with workflow.get_status; subagent bundles open by reading
            # their brief via comm.get_brief (Model A).
            required_tokens: list[str] = []
            if getattr(bundle, "bundle_kind", None) == "staff":
                required_tokens = (
                    ["workflow.get_status"]
                    if getattr(bundle, "member_slot", None) == "main"
                    else ["comm.get_brief"]
                )
            for token in required_tokens:
                if token not in body:
                    salience_risk_warnings.append(f"Bundle {bundle_id} does not mention required startup/update token {token}.")
            bundle_reports.append(
                {
                    "bundle_id": bundle_id,
                    "bundle_kind": getattr(bundle, "bundle_kind", None),
                    "roles": list(getattr(bundle, "roles", ())),
                    "word_count": getattr(bundle, "word_count", 0),
                    "source_block_ids": list(getattr(bundle, "source_block_ids", ())),
                    "section_weights": section_weights,
                    "required_tokens_present": {token: token in body for token in required_tokens},
                }
            )
        compatibility_degradations: list[dict[str, Any]] = []
        for item in diagnostics:
            if item.get("severity") == "warning":
                compatibility_degradations.append({"source": "diagnostic", "code": item.get("code"), "message": item.get("message")})
        for item in visibility_resolution:
            if item.get("status") in {"advisory_only", "unsupported", "invalid"}:
                compatibility_degradations.append(
                    {
                        "source": "visibility",
                        "bundle_id": item.get("bundle_id"),
                        "status": item.get("status"),
                        "notes": item.get("notes") or [],
                    }
                )
        for target in render_targets:
            if target.get("visibility_status") in {"advisory_only", "unsupported", "invalid"}:
                compatibility_degradations.append(
                    {
                        "source": "render_target",
                        "bundle_id": target.get("bundle_id"),
                        "status": target.get("visibility_status"),
                        "target_id": target.get("target_id"),
                    }
                )
        return {
            "bundle_count": len(bundle_reports),
            "bundle_sizes": {item["bundle_id"]: item["word_count"] for item in bundle_reports},
            "bundles": bundle_reports,
            "compatibility_degradations": compatibility_degradations,
            "salience_risk_warnings": salience_risk_warnings,
        }

    def _bundle_section_weights(self, body: str) -> list[dict[str, Any]]:
        sections: list[dict[str, Any]] = []
        current_title = "preamble"
        current_words: list[str] = []
        for line in body.splitlines():
            if line.startswith("## "):
                sections.append({"section": current_title, "word_count": len(" ".join(current_words).split())})
                current_title = line.removeprefix("## ").strip()
                current_words = []
            else:
                current_words.append(line)
        sections.append({"section": current_title, "word_count": len(" ".join(current_words).split())})
        return [section for section in sections if section["word_count"] or section["section"] != "preamble"]

    def get_startup_brief(
        self,
        role_set: str,
        *,
        brief_id: str | None = None,
        targets: list[str] | str | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        """Operational-state subscription bundle for a brief's staff member.

        ``role_set`` is the staff member's **role-set key** (the brief's ``role_set``).
        Subscriptions resolve through the same path as ``get_workflow_status`` —
        matching the key against the running composition's ``bundle_subscriptions``
        — so both resolvers share one mechanism. The key is never re-parsed
        into roles.
        """
        role_set = str(role_set).strip()
        warnings: list[str] = []
        resolution = self._resolve_role_set_subscriptions(role_set)
        warnings.extend(resolution["warnings"])
        primary_role = resolution["primary_role"]

        brief = self._safe_brief(brief_id, warnings)
        effective_targets = self._normalize_targets(targets)
        if not effective_targets and brief is not None:
            target_id = brief.get("target_id")
            if target_id:
                try:
                    effective_targets = [self.store.target_get(target_id)["label"]]
                except Exception as exc:
                    warnings.append(
                        f"Brief target '{target_id}' could not be resolved: {exc}"
                    )

        subscription_data: dict[str, dict[str, Any]] = {}
        bare_subscription: list[str] = []
        capability_scope = resolution["capability_scope"]
        config = self.store.load_config()  # loaded once for the whole brief assembly
        for bare_id in resolution["subscription_ids"]:
            bare_subscription.append(bare_id)
            result = self._produce_subscription(
                bare_id,
                role=primary_role,
                targets=effective_targets,
                scope=scope,
                capability_scope=capability_scope,
                config=config,
                # The guidance producer serves the entries addressed to this
                # member. The relay and composition producers also read the
                # key, and produce nothing here: they need a status serve's
                # session and first-serve state, which a brief has none of.
                role_set_key=role_set,
            )
            # Producer warnings live inside each subscription result, where the
            # block that renders them owns them; the flat envelope carries
            # assembly/resolution diagnostics only, so nothing renders twice.
            subscription_data[bare_id] = result

        return {
            "role_set": role_set,
            "brief_id": brief_id,
            "targets": effective_targets,
            "scope": scope,
            "subscription_ids": bare_subscription,
            "subscriptions": subscription_data,
            "warnings": warnings,
            "generated_at": utc_now(),
        }

    def _bundle_subscription_entries(self, *, conn=None) -> list[dict[str, Any]]:
        """The latest manifest's ``bundle_subscriptions`` — the running composition.

        Each entry carries ``key`` (canonical role-set string), ``roles``,
        ``state_subscriptions``, and ``composed_tool_ids`` (the role-set's
        resolved tool grant). Empty when the configured provider never composed.

        Provider-scoped: this is "the running composition", the set a dispatch is
        validated against (:meth:`is_known_role_set_key`). Unscoped, a project
        that ever composed for a second harness would take that harness's newest
        manifest, making the configured provider's own staff undispatchable.
        Contrast :meth:`_roles_for_role_set_key`, whose cross-provider scan is
        deliberate: resolving a *retained* key is a different question from
        listing the currently dispatchable ones.
        """
        from .vocab import PROVIDER

        manifests = self.store.list_provider_artifact_manifests(
            limit=1,
            provider=self.store.load_config().get("provider") or PROVIDER.default,
            conn=conn,
        )
        if not manifests:
            return []
        composition = (manifests[0].get("manifest", {}) or {}).get("composition", {}) or {}
        return list(composition.get("bundle_subscriptions", []) or [])

    def _role_set_capability_scope(
        self, roles: list[str]
    ) -> tuple[frozenset[str], bool]:
        """Resolve a role-set's ``(capability_ids, is_main)`` from the role library.

        ``capability_ids`` is the union of every role's ``capability_skills``
        attachment ids — the capabilities a dispatched staff member actually
        wields, and so the set its scoped ``readiness_summary`` filters to.
        ``is_main`` is true when every role is ``must_be_main``: main-agent
        bundles (Orchestrator / Assistant / a merged main slot) are the
        whole-project dispatch gate and read the **unscoped** readiness
        envelope, so the caller skips capability filtering for them.
        """
        from .skills import load_builtin_source_library

        library = load_builtin_source_library()
        capability_ids: set[str] = set()
        metas = [library.get_role_metadata(rid) for rid in roles]
        for meta in metas:
            if meta is None:
                continue
            for attachment in meta.capability_skills:
                capability_ids.add(attachment.id)
        # ``is_main`` (→ unscoped) when every role is ``must_be_main``. An empty or
        # all-unresolvable role list is degenerate (composition does not emit it),
        # but treat it as unscoped too rather than scoped-to-empty, matching the
        # resolver's "a degraded resolution never blanks readiness" default.
        resolved = [m for m in metas if m is not None]
        is_main = not resolved or all(m.must_be_main for m in resolved)
        return frozenset(capability_ids), is_main

    def resolved_baseline_checklists(
        self, role_set_key: str
    ) -> dict[str, list[str]] | None:
        """The role-set bundle's own ``success_criteria`` / ``failure_modes`` bodies.

        Reads the report-checklist bodies the composer captured on the running
        composition's bundle for this role-set — the exact merged, capability-
        inclusive, override-resolved, predicate-filtered set the agent's bundle
        shows. Reading the composer's own output (rather than re-deriving the
        section merge) makes the seeded/enforced checklist byte-identical to the
        bundle by construction. Failure modes stay in authored ``DO NOT …`` form;
        the caller applies the ``I DID NOT`` report swap.

        Returns ``None`` when no manifest carries this key (no composition yet, or
        an unrecognized role-set), so the caller falls back to brief-only criteria
        rather than blanking the checklist.

        Scoped to the **latest** manifest (``_bundle_subscription_entries``,
        ``limit=1``), deliberately narrower than ``_roles_for_role_set_key``'s
        all-manifests scan: the seeded checklist must reflect the *currently
        running* composition (the Bug-7 goal). A key present only in an older
        manifest (staffing changed between write_brief and the first get_brief)
        degrades to brief-only rather than pinning a stale baseline.
        """
        key = str(role_set_key or "").strip()
        for entry in self._bundle_subscription_entries():
            if str(entry.get("key") or "") != key:
                continue
            checklist = entry.get("report_checklist") or {}
            return {
                "success_criteria": list(checklist.get("success_criteria") or []),
                "failure_modes": list(checklist.get("failure_modes") or []),
            }
        return None

    def _resolve_role_set_subscriptions(self, role_set_key: str) -> dict[str, Any]:
        """Resolve a staff-member role-set key → its subscriptions.

        Returns ``{subscription_ids, primary_role, capability_scope, warnings}``.
        ``subscription_ids`` are bare (kind-prefix stripped) ids ready for
        ``_produce_subscription``. ``capability_scope`` is the
        ``(capability_ids, is_main)`` pair (see :meth:`_role_set_capability_scope`)
        that scopes the ``readiness_summary`` producer to the staff member's
        attached capabilities — a subagent reads only the readiness checks for the
        tools its role-set wields, while a main-agent bundle reads the unscoped
        whole-project envelope. The match is a pure string compare against each
        ``bundle_subscriptions`` entry's ``key`` (the agent-supplied token is never
        re-parsed into roles) on the latest persisted ``BundleManifest`` — the
        agent's *running* composition. On no manifest or no matching bundle the
        result carries an actionable warning naming the composed main-slot keys so
        the caller can correct the token; the scope defaults to unscoped so a
        degraded resolution never silently blanks readiness.
        """
        key = str(role_set_key or "").strip()
        # Unscoped default: empty capability set + ``is_main`` true so the readiness
        # producer applies no filter when the role-set can't be resolved.
        unscoped: tuple[frozenset[str], bool] = (frozenset(), True)
        entries = self._bundle_subscription_entries()
        if not entries:
            return {
                "subscription_ids": [],
                "status_instructions": [],
                "primary_role": key or "orchestrator",
                "capability_scope": unscoped,
                "warnings": [
                    "No provider artifact manifest exists; run skill composition "
                    "before resolving subscriptions."
                ],
            }
        for entry in entries:
            if str(entry.get("key") or "") == key:
                bare = [
                    sub.split(".", 1)[1] if str(sub).startswith("state_subscription.") else str(sub)
                    for sub in (entry.get("state_subscriptions") or [])
                ]
                entry_roles = [r.strip() for r in staff_member_roles(entry)]
                primary = entry_roles[0] if entry_roles else "orchestrator"
                return {
                    "subscription_ids": bare,
                    "status_instructions": [
                        str(item) for item in (entry.get("status_instructions") or [])
                    ],
                    "primary_role": primary,
                    "capability_scope": self._role_set_capability_scope(entry_roles),
                    "warnings": [],
                }
        # Two failure shapes with different remedies. A key no manifest has
        # ever composed is a caller-side miss (an entry prompt passing an
        # elementary role name, a typo) — the roster is the actionable fact,
        # and no wind-down thread can hold such a key. A historically
        # composed key is a thread whose role set left the composition — a
        # wind-down serve whose instruction is to stop, where a roster would
        # invite the one action the serve exists to prevent; there the fact
        # stands alone (dispatchers get the roster on the dispatch
        # validation error).
        #
        # The roster is main-slot keys only. A subagent never picks its own key
        # (it is dispatched under one), so only a main agent can arrive here
        # holding a key nothing composed — and offering it a Curator's or
        # Calculator's key invites it to re-key itself as a subagent it is not.
        # Main-ness is the manifest entry's own roles read through the role
        # library's ``must_be_main`` (:meth:`_role_set_capability_scope`), so a
        # restaffing changes the roster without changing this code.
        warning = f"No composed staff member has the role-set key '{key}'."
        if not self._role_set_key_ever_composed(key):

            def sits_in_the_main_slot(entry: Mapping[str, Any]) -> bool:
                roles = [role.strip() for role in staff_member_roles(entry)]
                # An entry with no roles is degenerate (composition does not emit
                # one); ``_role_set_capability_scope`` calls it main so readiness
                # stays unscoped, which is not a claim about the staffing slot.
                return bool(roles) and self._role_set_capability_scope(roles)[1]

            roster = ", ".join(
                f"'{entry.get('key')}'"
                for entry in entries
                if entry.get("key") and sits_in_the_main_slot(entry)
            )
            if roster:
                warning = (
                    f"{warning} Composed keys: {roster}. If you have not been "
                    "assigned a role by the user, stop immediately and ask."
                )
        return {
            "subscription_ids": [],
            "status_instructions": [],
            "primary_role": key or "orchestrator",
            "capability_scope": unscoped,
            "warnings": [warning],
        }

    # The persisted keying spine: the accumulated ``{key: entry}`` map plus the
    # manifest id it accumulates through, as
    # ``{"manifest_id": <id>, "entries": {<key>: <entry>}}``. Written by the
    # store, in the manifest insert's own transaction; rewritten here from the
    # manifest rows whenever the stamp does not name the newest manifest.
    _ROLE_SET_SPINE_STATE_KEY = "composition.role_set_key_spine"

    def _role_set_key_spine(self, *, conn=None) -> dict[str, dict[str, Any]]:
        """Role-set key → the ``bundle_subscriptions`` entry that resolves it.

        The one scan behind the three keying-spine readers
        (:meth:`_roles_for_role_set_key`, :meth:`_role_set_key_ever_composed`,
        :meth:`_historical_status_instructions`), each of which resolves a single
        key. Entries arrive newest-manifest-first
        (``store.list_manifest_role_set_entries``) and the first one carrying a
        key wins, which is the resolution order those readers scanned for.

        Memoized on the composition epoch — the newest manifest id, read *before*
        the entries, so a composition landing mid-build stamps the older epoch on
        newer contents and costs a rebuild rather than a stale answer. Beneath the
        memo the same accumulation persists (:meth:`_load_role_set_spine_record`),
        folded by the manifest insert itself, so a fresh process joins the
        current epoch without the scan. A record the newest manifest id does not
        stamp is not read: the scan runs and rewrites it.
        """
        epoch = self.store.newest_provider_artifact_manifest_id(conn=conn)
        memo = self._role_set_spine_memo
        if memo is None or memo[0] != epoch:
            spine = self._load_role_set_spine_record(epoch, conn=conn)
            if spine is None:
                spine = {}
                for entry in self.store.list_manifest_role_set_entries(conn=conn):
                    spine.setdefault(str(entry.get("key") or ""), entry)
                if conn is None:
                    self._write_role_set_spine_record(epoch, spine)
            memo = (epoch, spine)
            self._role_set_spine_memo = memo
        return memo[1]

    def _load_role_set_spine_record(
        self, epoch: str | None, *, conn=None
    ) -> dict[str, dict[str, Any]] | None:
        """The persisted spine when ``epoch`` stamps it, else ``None`` for "scan".

        Every departure from the expected record answers ``None``: no manifest
        yet, no record, a stamp naming an older manifest, an undecodable value, a
        shape that is not ``{"manifest_id": ..., "entries": {key: entry}}``. The
        manifest table stays the source of truth, so a damaged or deleted record
        costs the one scan that rewrites it and never reaches the caller as an
        error.
        """
        if epoch is None:
            return None
        try:
            record = self.store.get_state_value(self._ROLE_SET_SPINE_STATE_KEY, conn=conn)
        except Exception:
            return None
        if not isinstance(record, Mapping) or record.get("manifest_id") != epoch:
            return None
        entries = record.get("entries")
        if not isinstance(entries, Mapping):
            return None
        spine: dict[str, dict[str, Any]] = {}
        for key, entry in entries.items():
            if not isinstance(key, str) or not isinstance(entry, Mapping):
                return None
            spine[key] = dict(entry)
        return spine

    def _write_role_set_spine_record(
        self, epoch: str | None, spine: Mapping[str, Mapping[str, Any]]
    ) -> None:
        """Persist ``spine`` under ``epoch``'s stamp.

        Skipped before the first composition, where the spine is empty by
        construction and the scan it would spare reads no rows. A failed write
        leaves the readers on the scan they already run.
        """
        if epoch is None:
            return
        try:
            self.store.set_state_value(
                self._ROLE_SET_SPINE_STATE_KEY,
                {"manifest_id": epoch, "entries": dict(spine)},
                source="system",
            )
        except Exception as exc:
            self.logger.degraded(
                "warning",
                "daemon",
                "role_set_spine_record_write_failed",
                "Could not persist the role-set keying spine; key resolution "
                "reads it back off a full manifest scan.",
                context={
                    "exception_type": type(exc).__name__,
                    "exception": str(exc),
                },
            )

    def _historical_status_instructions(self, key: str) -> list[str]:
        """The receivable instruction set a now-removed role-set once declared.

        Reads the same keying spine as :meth:`_roles_for_role_set_key`: a thread
        whose role set left the composition still resolves against the manifest
        it ran under, so the ``composition_state`` fallback serve can carry the
        stale-composition instruction that role set declared. Empty when the key
        was never composed (or predates the field).
        """
        entry = self._role_set_key_spine().get(str(key or "").strip())
        if entry is None:
            return []
        return [str(item) for item in (entry.get("status_instructions") or [])]

    def role_set_tool_grant(self, key: str) -> frozenset[str] | None:
        """A role-set key's composed tool grant, or ``None`` when it is unknown.

        The runtime read of what a dispatched staff member may actually call:
        the ``composed_tool_ids`` the compositor resolved for that role-set
        (primary + capability + tool_group), taken off the keying spine
        (:meth:`_role_set_key_spine`) so a key retained from a prior staffing
        still resolves — the same reach :meth:`_historical_status_instructions`
        needs, and wider than the latest-manifest-only
        ``_bundle_subscription_entries``.

        ``None`` means *no grant knowledge*, not an empty grant: the key
        resolves against no retained manifest, or the entry that resolves it
        predates ``composed_tool_ids``. Callers distinguish the two — the brief
        warning stays silent rather than guessing, the worklist gate serves
        rather than withholding.
        """
        entry = self._role_set_key_spine().get(str(key or "").strip())
        if entry is None:
            return None
        tool_ids = entry.get("composed_tool_ids")
        if tool_ids is None:
            return None
        return frozenset(str(tool_id) for tool_id in tool_ids)

    def _role_set_key_ever_composed(self, key: str) -> bool:
        """Whether any persisted manifest ever composed ``key``.

        The same keying spine as :meth:`_historical_status_instructions`: it
        distinguishes a wind-down thread (key once composed, since removed) from
        a key nothing ever composed. Slimmed manifest rows keep
        ``bundle_subscriptions``, so the spine holds across retention slimming.
        """
        token = str(key or "").strip()
        return bool(token) and token in self._role_set_key_spine()

    def is_known_role_set_key(self, role_set_key: str) -> bool:
        """True when ``role_set_key`` matches a composed staff member's key.

        The validation source for ``comm.write_brief`` (a brief's role_set must name a
        staffed role-set). Returns False when no manifest exists yet.
        """
        key = str(role_set_key or "").strip()
        return any(str(e.get("key") or "") == key for e in self._bundle_subscription_entries())

    def composed_role_set_keys(self) -> list[str]:
        """Composed staff-member keys, for actionable error messages."""
        return [str(e.get("key") or "") for e in self._bundle_subscription_entries()]

    def _roles_for_role_set_key(self, key: str) -> list[str]:
        """Resolve a stored role-set key to its elementary roles.

        The role-set key is matched as an opaque token against retained
        ``bundle_subscriptions`` entries (each carries ``{key, roles}``) — never
        re-parsed, per the keying spine. The spine
        (:meth:`_role_set_key_spine`) spans every manifest newest-first, so a
        live key resolves against the current composition while a key from a
        prior staffing — still present in an earlier append-only manifest —
        resolves too. It is unbounded by design: a key that was *ever* staffed
        always resolves, so a valid key never depends on how many recompositions
        have happened since. Only a key absent from *every* retained manifest
        (corrupt or hand-inserted) raises :class:`UnresolvedRoleSetKey`.
        """
        token = str(key or "").strip()
        entry = self._role_set_key_spine().get(token)
        if entry is None:
            raise UnresolvedRoleSetKey(token)
        return [r.strip() for r in staff_member_roles(entry)]

    def _role_set_is_critic(self, key: str) -> bool:
        """Whether a role-set key names a Critic staff member, grounded in ``reviews``.

        Resolves the key to its roles (:meth:`_roles_for_role_set_key`) and asks
        whether any of them declares ``reviews`` — the induction rule's source of
        truth for critic-ness, replacing the ``-critic`` id-suffix heuristic.
        Induced critic role-sets are pure-critic by construction, so this is True
        for an induced critic and False for an author. Propagates
        :class:`UnresolvedRoleSetKey` for an unresolvable key; callers on the
        write path let it raise, read-only dashboards catch it.
        """
        member = self._role_set_readings().member(key)
        if member is None:
            raise UnresolvedRoleSetKey(key)
        return member.critic

    def _role_set_is_review_loop(self, key: str) -> bool:
        """Whether a role-set key names a review-loop staff member.

        A review-loop role-set is either a Critic (:meth:`_role_set_is_critic`) or an
        author carrying an adversary-bearing role (:meth:`_author_adversary_roles`
        non-empty — a role some Critic reviews). These are exactly the
        target-required roles (Calculator/Coder/Writer/Digester and their Critics);
        the targetless roles (Scout/Curator/Reviewer/Analyst/Editor/Cartographer)
        return False. Grounded in the ``reviews`` declaration, the same source of
        truth as critic induction. Propagates :class:`UnresolvedRoleSetKey` for an
        unresolvable key.
        """
        member = self._role_set_readings().member(key)
        if member is None:
            raise UnresolvedRoleSetKey(key)
        return member.reviewed

    def _role_set_reviewed_authors(self, key: str) -> set[str]:
        """The set of elementary author roles a (critic) role-set key reviews.

        Each critic role declares ``reviews: <author_role_id>``; this collects
        those targets across the key's roles. Empty for a pure-author key.
        Propagates :class:`UnresolvedRoleSetKey` for an unresolvable key.
        """
        from .skills import load_builtin_source_library

        roles = self._roles_for_role_set_key(key)
        library = load_builtin_source_library()
        reviewed: set[str] = set()
        for rid in roles:
            meta = library.get_role_metadata(rid)
            if meta is not None and meta.reviews:
                reviewed.add(str(meta.reviews).strip())
        return reviewed

    def _author_adversary_roles(self, key: str) -> set[str]:
        """The subset of a role-set's roles that have an induced Critic.

        An author role ``r`` has an adversary iff some role declares ``reviews: r``
        (the induction map in ``compositor._induce_critic_staff``). This is exactly
        the set the author's induced Critic reviews — so it is what a critic key's
        reviewed-author set must equal to be *that author's* Critic. Non-adversary
        roles (e.g. ``scout``) are excluded. Propagates :class:`UnresolvedRoleSetKey`
        for an unresolvable key.
        """
        from .skills import load_builtin_source_library

        roles = self._roles_for_role_set_key(key)
        library = load_builtin_source_library()
        reviewed_targets = {
            str(meta.reviews).strip()
            for meta in library.list_role_metadata()
            if meta.reviews
        }
        return {rid for rid in roles if rid in reviewed_targets}

    def role_sets_same_loop(self, key_a: str, key_b: str) -> bool:
        """Whether two role-set keys are the same adversarial loop on one target.

        True when the keys are equal, or one is exactly the induced Critic of the
        other. A composed author may carry roles without an adversary (e.g. a
        ``calculator``+``scout`` member); the induced Critic reviews only the
        author's *adversary-bearing* roles (``compositor._induce_critic_staff``).
        So the pairing test is **exact**: a critic key is the author's iff its
        reviewed-author set equals the author's adversary-bearing roles — not merely
        a subset of all the author's roles. A bare ``calculator-critic`` is *not*
        the Critic of a ``calculator--coder`` author (whose induced Critic is the
        merged ``calculator-critic--coder-critic``), so it must not pair with it.
        Used by ``comm.write_brief`` to allow an author re-brief and its critic
        brief on a target while rejecting an unrelated second author
        (one-loop-per-target). Propagates :class:`UnresolvedRoleSetKey` for an
        unresolvable key.
        """
        key_a = str(key_a or "").strip()
        key_b = str(key_b or "").strip()
        if key_a == key_b:
            return True
        reviewed_a = self._role_set_reviewed_authors(key_a)
        reviewed_b = self._role_set_reviewed_authors(key_b)
        # key_a is the Critic iff it reviews exactly key_b's adversary-bearing
        # roles (and vice versa). An empty reviewed-set means the key is a pure
        # author, which pairs with no other key here.
        if reviewed_a and reviewed_a == self._author_adversary_roles(key_b):
            return True
        if reviewed_b and reviewed_b == self._author_adversary_roles(key_a):
            return True
        return False

    def _loop_report_links(self, key: str, target_id: str | None) -> dict:
        if not target_id:
            return {}
        with self.store.read_transaction() as conn:
            target = self.store.target_get(target_id, conn=conn)
            decision = self._loop_decision(conn, target)
            if key in decision.action.predecessors:
                return decision.action.predecessors[key]
            loop = decision.loop
            member = loop.members.get(key)
            if member is None:
                return {}
            side = "critic" if member.critic else "author"
            if member.reviewed and key not in loop.scores(side):
                return {}
            return loop.links(key)

    def resolve_author_report_id(self, critic_role_set, target_id):
        return self._loop_report_links(critic_role_set, target_id).get("author_report_id")

    def resolve_critic_report_id(self, author_role_set, target_id):
        return self._loop_report_links(author_role_set, target_id).get("critic_report_id")

    def resolve_prior_report_id(self, author_role_set, target_id):
        return self._loop_report_links(author_role_set, target_id).get("prior_report_id")

    def _role_set_is_main_orchestrator(self, key: str) -> bool:
        """Whether a role-set key carries ``orchestrator``.

        Resolves the key to its roles (:meth:`_roles_for_role_set_key`) and asks
        only whether ``orchestrator`` is among them. True for split-AO
        ``orchestrator`` and joint-AO ``orchestrator--assistant``; False for an
        assistant-only main key and for any subagent key. Carrying the role *is*
        the qualification: the orchestrator is a main-thread role by declaration,
        so a composition that includes it is orchestration context whatever else
        it wears. Requiring every co-worn role to be ``must_be_main`` as well
        answered a different question — whether the staff member is *exclusively*
        main — and refused a custom main that pairs the orchestrator with an
        ordinary role. Propagates :class:`UnresolvedRoleSetKey` for an
        unresolvable key; the write path lets it raise (callers gate on
        :meth:`is_known_role_set_key` first, so only resolvable keys reach here).
        """
        return "orchestrator" in self._roles_for_role_set_key(key)

    def _role_set_is_main(self, key: str) -> bool:
        """Whether a role-set key names a main-agent staff member.

        Resolves the key to its roles (:meth:`_roles_for_role_set_key`) and asks
        whether any of them is declared ``must_be_main``
        (:meth:`_must_be_main_roles` — ``orchestrator`` and ``assistant``). True
        for either split-AO main key and for the joint-AO merged key; False for
        any subagent key. The relay-write gate: a relay is a main thread's note
        to its successor, and each main has a successor of its own. Propagates
        :class:`UnresolvedRoleSetKey` for an unresolvable key; the write path
        lets it raise (callers gate on :meth:`is_known_role_set_key` first, so
        only resolvable keys reach here).
        """
        return bool(
            set(self._roles_for_role_set_key(key)) & self._must_be_main_roles()
        )

    def get_workflow_status(
        self,
        *,
        role_set: str | None = None,
        scope: str | None = None,
        baseline_token: dict[str, Any] | str | None = None,
        session_id: str | None = None,
        full: bool = False,
    ) -> dict[str, Any]:
        """Return the role-set-driven curated workflow dashboard.

        Every curated datum is a state subscription. The payload body is one
        ``subscriptions`` map (``{subscription_id: {status, summary, data,
        warnings}}``); the envelope is ``scope``, ``generated_at``, and a
        ``warnings`` list (resolution-level warnings plus each subscription's own).
        The curated blocks — daemon pokes, recent blockers, recent
        incomplete-warnings, per-target dispatch state, prenode counts, the project
        description, recent sessions/delegations, and the baseline-refresh trio
        (``state_revision_snapshot`` / ``delta_since_baseline`` /
        ``caller_needs_full_snapshot``) — are ordinary subscriptions a role receives
        only when it declares them. A droppable block with nothing to show carries
        ``status="empty"`` (the renderer skips it; it stays in the payload).

        On the role path the payload is also the delivery: the agent render is
        bounded here (:meth:`_bound_status_render`) ahead of the serve-cursor
        write, so a block the budget sheds leaves the payload and its cursor
        diff bases stay where the last delivered serve left them.

        ``role_set`` is the calling agent's composed staff-member key (e.g.
        ``"orchestrator"`` split-AO, ``"orchestrator--assistant"`` joint-AO) — the
        token the agent copies verbatim from its bundle. The delivered
        ``subscriptions`` are that staff member's persisted operational-state
        subscription union, resolved from the running composition's manifest by
        matching the key — so a role's declared ``startup_state_subscription``
        drives what ``get_status`` surfaces. With no ``role_set`` (the role-agnostic
        daemon/extension dashboard path) the named DASHBOARD profile is resolved
        instead — the full set of curated blocks. Subscription results are scoped to
        the active target set (``targets.active``).
        """
        from .skills import DASHBOARD_SUBSCRIPTION_PROFILE

        # The orchestrator's get_status is where an
        # active ``ready`` target is picked up as ``queued`` (and a since-deactivated
        # ``queued`` one falls back to ``ready``), and where an ``inflight`` target
        # whose record already carries a terminal verdict is settled — both ahead of
        # the target list this serve reads, so a completed target drops out of the
        # same payload. Gate on the orchestrator role-set
        # so only the dispatcher drives the pill; skip an unresolvable key.
        if role_set is not None:
            try:
                if self._role_set_is_main_orchestrator(role_set):
                    self._reconcile_queued_targets()
                    self._reconcile_inflight_targets()
            except UnresolvedRoleSetKey:
                pass
        targets = [target["label"] for target in self.store.list_targets(active=True)]

        # Single mechanism (resolve → produce → return). Every curated datum is a
        # subscription; the only envelope is ``scope`` + ``generated_at`` + the
        # produced map. ``role_set is None`` is the role-agnostic dashboard/extension
        # path: it resolves the named DASHBOARD profile (the full level-A set) so its
        # payload carries every former unconditional block, unchanged. An explicit
        # value — including an empty string, an agent mistake — goes through role
        # resolution so it earns the actionable "pass your running bundle's key"
        # warning rather than degrading silently.
        if role_set is None:
            subscription_ids = list(DASHBOARD_SUBSCRIPTION_PROFILE)
            receivable_instructions: list[str] = []
            primary_role = "orchestrator"
            capability_scope: tuple[frozenset[str], bool] | None = None
            resolution_warnings: list[str] = []
            unresolved_key = False
        else:
            resolution = self._resolve_role_set_subscriptions(role_set)
            subscription_ids = resolution["subscription_ids"]
            receivable_instructions = resolution["status_instructions"]
            primary_role = resolution["primary_role"]
            capability_scope = resolution["capability_scope"]
            resolution_warnings = resolution["warnings"]
            unresolved_key = not subscription_ids
            if not subscription_ids and session_id:
                # A key that resolves to no composed member may be a thread
                # whose role set was removed by a staffing change — exactly
                # the caller ``composition_state`` exists to warn. Serve it
                # the one block its (former) declarations can no longer
                # reach; the producer stays empty unless a bind stamp proves
                # the thread once ran under a real composition. The receivable
                # instruction set comes from the manifest the thread ran under
                # (the attachment filter below keeps only what can ride the
                # one served block, i.e. the stale-composition remedy).
                subscription_ids = ["composition_state"]
                receivable_instructions = self._historical_status_instructions(
                    role_set
                )
            if full and resolution_warnings and not subscription_ids:
                # ``full`` expands collapsed blocks; a key that resolved to no
                # subscriptions has none. The wind-down substitution above
                # leaves one expandable block, so the note stays off there.
                resolution_warnings = [
                    *resolution_warnings,
                    "full=true has no effect while the role_set key is unresolved.",
                ]

        # Load config once for the whole call; the curated producers that need
        # workflow knobs read it instead of each loading from disk.
        config = self.store.load_config()

        # ---- Serve cursor (daemon-held) -------------------------------------
        # With a stored cursor for this session and full=False, the serve is a
        # delta: a subscription whose declared revision domains are all
        # unchanged since the last serve is skipped outright (absent from the
        # payload and the render). No cursor / unknown session / full=True is
        # a full serve. The fresh cursor is written in the same call either
        # way, so the *next* call diffs against this one.
        from .skills.state_subscriptions import (
            subscription_collapse_rules,
            subscription_domains,
        )

        current_revisions = self.store.get_project_state_revision_snapshot()
        flat_settings = self._flatten_settings_leaves(self.get_settings())
        # ``stored_cursor`` is the session's cursor as the store holds it —
        # whether or not this serve diffs against it. ``cursor`` is the delta
        # base, which ``full`` gives up.
        stored_cursor = self.store.load_serve_cursor(session_id) if session_id else None
        cursor = None if full else stored_cursor
        changed_domains: set[str] | None = None
        if cursor is not None:
            previous_revisions = cursor.get("revisions") or {}
            changed_domains = {
                key
                for key in set(previous_revisions) | set(current_revisions)
                if previous_revisions.get(key) != current_revisions.get(key)
            }
        serve_meta = {
            "mode": "delta" if changed_domains is not None else "full",
            # Two first-serve flags, two questions. ``first_serve`` is "this
            # serve has no delta base", which ``full`` also produces — the
            # re-inlining a refresh asks for. ``session_first_serve`` is the
            # session's own edge: no cursor is stored for it at all, so this is
            # the thread's opening serve and nothing has been said to it yet.
            "first_serve": bool(session_id) and cursor is None,
            "session_first_serve": bool(session_id) and stored_cursor is None,
            "changed_domains": (
                sorted(changed_domains) if changed_domains is not None else None
            ),
            "last_served_at": (cursor or {}).get("served_at"),
        }
        if role_set and session_id:
            user_context = self._user_context_meta(
                role_set_key=role_set, session_id=session_id
            )
            if user_context is not None:
                serve_meta["user_context"] = user_context
        # The install-level last-use stamp: read before this serve touches it,
        # so the derived keys see the gap this sitting opened on.
        from .system_use import read_system_use, touch_system_use

        serve_meta["system_use"] = read_system_use().as_meta()
        touch_system_use()
        domains_by_id = subscription_domains()
        collapse_by_id = subscription_collapse_rules()

        warnings: list[str] = list(resolution_warnings)
        subscription_data: dict[str, dict[str, Any]] = {}
        # Delta-annotation counters are computed every
        # cursor-backed serve so the diff base never goes stale behind a
        # collapsed block. One count query; the derivation below reuses it.
        approved_pending = self.store.count_approved_pending_curation(
            verdict_threshold=self._config_verdict_threshold(config)
        )
        counters = {"approved_pending_curation": approved_pending}
        prev_digest = (cursor or {}).get("digest") or {}
        # Readiness change edge. The readiness blocks declare the ``host``
        # pseudo-domain, which no revision key ever bumps, so a delta serve
        # collapses them unconditionally and a mid-session change — a kernel
        # that disappeared, a service that came back — was invisible until the
        # next full serve. The digest carries the failing set instead, and the
        # diff against it is the edge. Reads the same cached envelope the
        # producer reads, so this costs no probe.
        readiness_failing = self._readiness_failing_map()
        readiness_edge = self._readiness_change_edge(
            previous=(
                prev_digest.get("readiness") or {} if cursor is not None else None
            ),
            current=readiness_failing,
        )
        produce_kwargs = dict(
            role=primary_role,
            targets=targets,
            scope=scope,
            capability_scope=capability_scope,
            baseline_token=baseline_token,
            session_id=session_id,
            config=config,
            role_set_key=role_set,
            serve_first_serve=bool(serve_meta["first_serve"]),
            serve_last_served_at=serve_meta["last_served_at"],
            serve_prev_settings=(cursor or {}).get("settings"),
            serve_prev_counters=(prev_digest.get("counters") or None),
            serve_system_use=serve_meta.get("system_use"),
            # The guidance entries this session was last shown; ``None`` on a
            # full serve and where the digest holds no set.
            serve_prev_guidance=prev_digest.get("guidance"),
        )
        for subscription_id in subscription_ids:
            collapse = collapse_by_id.get(subscription_id)
            if changed_domains is not None:
                if collapse == "readiness_edge":
                    # Readiness collapses on its own edge, not on a revision
                    # domain: no revision key tracks host state, and the block
                    # must not re-render every serve (readiness never nags).
                    # An unchanged failing set collapses; a changed one renders
                    # once, carrying the regression's own rows.
                    if readiness_edge is None:
                        continue
                elif collapse != "guidance_set":
                    domains = domains_by_id.get(subscription_id, ())
                    if domains and not (set(domains) & changed_domains):
                        continue  # collapsed: all its domains unchanged since last serve
            result = self._produce_subscription(subscription_id, **produce_kwargs)
            if (
                changed_domains is not None
                and collapse == "guidance_set"
                and (result.get("data") or {}).get("served_set")
                == self._guidance_served_set(prev_digest.get("guidance"))
            ):
                # The guidance block collapses on what the session was shown,
                # whatever moved: produced on every serve, it collapses where
                # the set it would serve is the set the digest holds, so a
                # thread whose role-set key moved is shown the list addressed
                # to it now.
                continue
            subscription_data[subscription_id] = result
            # Surface each subscription's own warnings to the agent — the renderer
            # only shows the top-level list, so a per-block warning (a baseline that
            # failed to parse, a dispatch row with an unresolvable role-set key)
            # would otherwise be invisible. Matches get_startup_brief.
            warnings.extend(result.get("warnings", []))

        # ---- Serve-time instructions ---------------------------------------
        # Evaluate the caller's receivable ``status_instruction`` set against
        # the derived serve keys; the cursor's stored active set turns level
        # conditions into per-session edges (full text once, standing
        # reminder while held).
        # That edge is per-session, not per-serve-mode: ``full`` re-baselines
        # the served *data*, not the instruction edge, so the ids come off the
        # stored cursor, which a full serve holds but does not diff against.
        # ``first_serve`` (relay-handoff inlining) and the settings/digest
        # bases keep riding the delta cursor.
        previous_instructions: list[str] = list(
            (stored_cursor or {}).get("instructions") or []
        )
        active_instruction_ids: list[str] = []
        if role_set is not None and receivable_instructions:
            active_instruction_ids = self._apply_status_instructions(
                receivable=receivable_instructions,
                subscription_ids=subscription_ids,
                subscription_data=subscription_data,
                serve_meta=serve_meta,
                previous_active=previous_instructions,
                produce_kwargs=produce_kwargs,
                config=config,
                role_set_key=role_set,
                session_id=session_id,
                warnings=warnings,
            )

        # Per-item delta. A report block re-renders whenever any communication
        # lands, so its unchanged rows were re-serving their whole summary
        # behind every new one. A row this session already saw is marked here
        # and renders as its identity line alone.
        if cursor is not None:
            for block_id, rows_key in _REPORT_ROW_BLOCKS.items():
                block = subscription_data.get(block_id)
                if block is None:
                    continue
                seen = set((prev_digest.get("reports") or {}).get(block_id) or ())
                for row in (block.get("data") or {}).get(rows_key) or []:
                    if isinstance(row, dict) and str(row.get("id") or "") in seen:
                        row["unchanged"] = True

        # The active-targets clause for the headline: rebuilt when this serve
        # produced dispatch rows, carried forward from the digest when the
        # block collapsed (unchanged domains ⇒ the stored clause is exact),
        # cleared when it produced empty. A digest that holds no clause under
        # this key carries none forward: the clause returns with the next serve
        # whose rows moved.
        dispatch_block = subscription_data.get("dispatch_state")
        if dispatch_block is not None:
            targets_clause = self._active_targets_clause(
                (dispatch_block.get("data") or {}).get("dispatch_state") or []
            )
        else:
            targets_clause = prev_digest.get("active_targets")
        serve_meta["active_targets"] = targets_clause
        # The one-time edge notice. Rendered on the serve it fires and on no
        # other: the next serve's digest already carries the new failing set, so
        # a standing failure collapses again — the point-of-use channel (the
        # failed call, the report's ``blocked_on``) stays the primary one.
        if readiness_edge is not None:
            serve_meta["readiness_edge"] = readiness_edge
        # The resume gap: surfaced only when the thread sat idle long enough
        # that "what happened meanwhile" is a real question (>= 1h); the
        # ordinary turn-to-turn cadence carries no gap prefix.
        if serve_meta["last_served_at"]:
            try:
                from datetime import datetime, timezone

                last_served = datetime.fromisoformat(
                    str(serve_meta["last_served_at"]).replace("Z", "+00:00")
                )
                idle_seconds = (
                    datetime.now(timezone.utc) - last_served
                ).total_seconds()
            except ValueError:
                idle_seconds = 0.0
            if idle_seconds >= 3600:
                serve_meta["gap"] = self._age_label(serve_meta["last_served_at"])

        served = {
            "scope": scope,
            "serve": serve_meta,
            "subscriptions": subscription_data,
            # Resolution-level warnings plus each subscription's own warnings, so the
            # agent's single rendered warnings block carries everything.
            "warnings": warnings,
            "generated_at": utc_now(),
        }
        # The render is bounded here, ahead of the cursor commit, so the commit
        # covers exactly what the reply carries. The role-agnostic dashboard
        # path returns a payload its consumers read programmatically — there is
        # no render to bound and nothing is shed from it.
        dropped = self._bound_status_render(served) if role_set is not None else {}

        # A key that named no composed staff member and had no wind-down block to
        # put in its place delivered its warning and nothing else. A cursor over
        # that would claim the session had been served this snapshot: the next
        # call — the one carrying the right key — would diff against blocks it
        # never saw, and the first-serve relay handoff would go with them. The
        # substituted ``composition_state`` block is a serve and keeps its
        # cursor, which is what collapses it on the thread's next call.
        served_nothing = unresolved_key and all(
            (block or {}).get("status") == "empty"
            for block in subscription_data.values()
        )
        if session_id and not served_nothing:
            digest: dict[str, Any] = {"counters": counters}
            if targets_clause:
                digest["active_targets"] = targets_clause
            # Always written, empty included: an absent key is what "this
            # cursor predates the field" looks like, and a healthy project whose
            # failing set is empty must still have a baseline to regress from.
            digest["readiness"] = readiness_failing
            # Report rows this serve delivered, read off the delivered blocks:
            # a block that collapsed or was shed is absent here, so its stored
            # ids carry forward untouched.
            digest["reports"] = dict(prev_digest.get("reports") or {})
            for block_id, rows_key in _REPORT_ROW_BLOCKS.items():
                block = subscription_data.get(block_id)
                if block is None:
                    continue
                digest["reports"][block_id] = [
                    str(row["id"])
                    for row in (block.get("data") or {}).get(rows_key) or []
                    if isinstance(row, dict) and row.get("id")
                ]
            # The guidance entries the session was shown: the set the block
            # answered where it is in the reply, an empty one included (served
            # none is not never served); the earlier set where it collapsed,
            # was shed, or is not the caller's.
            guidance_block = subscription_data.get("project_guidance")
            if guidance_block is not None:
                digest["guidance"] = list(
                    (guidance_block.get("data") or {}).get("served_set") or []
                )
            elif "guidance" in prev_digest:
                digest["guidance"] = prev_digest["guidance"]
            revisions = dict(current_revisions)
            settings_base = flat_settings
            if dropped:
                # A shed block never reached the agent: its diff bases stay
                # where the last delivered serve left them, so the next serve
                # re-offers it instead of diffing against unseen content.
                previous_revisions = (cursor or {}).get("revisions") or {}
                for sub_id, shed_block in dropped.items():
                    for domain in domains_by_id.get(sub_id, ()):
                        if domain in previous_revisions:
                            revisions[domain] = previous_revisions[domain]
                        else:
                            revisions.pop(domain, None)
                    for field in _DROPPED_CURSOR_BASES.get(sub_id, ()):
                        if field == "settings":
                            settings_base = (cursor or {}).get("settings") or {}
                        elif field == "counters":
                            digest["counters"] = prev_digest.get("counters") or {}
                        elif field == "readiness":
                            digest["readiness"] = prev_digest.get("readiness") or {}
                    # An instruction whose body rode a shed block never
                    # shipped, so the edge that would suppress it next serve
                    # must not record it as served.
                    for item in shed_block.get("instructions") or []:
                        fragment_id = str(item.get("fragment_id") or "")
                        if fragment_id in active_instruction_ids:
                            active_instruction_ids.remove(fragment_id)
            self.store.write_serve_cursor(
                session_id,
                revisions=revisions,
                settings=settings_base,
                instructions=active_instruction_ids,
                digest=digest,
            )

        return served

    def _bound_status_render(
        self, served: dict[str, Any]
    ) -> dict[str, dict[str, Any]]:
        """Bring the agent render under its budget: shed tiers, then degrade rows.

        Sheds in :data:`_RENDER_SHED_ORDER` — least load-bearing tier first,
        act-now never — and names what it shed in ``serve["dropped"]`` so the
        render can say so. Returns the shed blocks by subscription id, already
        removed from ``served``: the reply the tool layer formats is the reply
        measured here, and the caller commits a cursor over exactly that.

        An act-now tier that is over the budget on its own has nothing left to
        shed, so the second lever runs on what stayed:
        :func:`degrade_report_rows` gives up report-row depth rather than any
        row. Every step re-measures, and each lever runs until the render fits
        or the lever is spent. The budget sits below the MCP layer's generic
        reply cap, so a render brought under it never reaches the truncation
        notice that would replace the serve whole.
        """
        subscriptions = served.get("subscriptions") or {}
        if not subscriptions:
            return {}
        render = self.formatting.format_workflow_get_status

        def over_budget() -> bool:
            return len(render(served).encode("utf-8")) > STATUS_RENDER_BUDGET_BYTES

        if not over_budget():
            return {}

        from .formatting.status_assembly import status_render_tiers

        tiers = status_render_tiers(served)
        dropped: dict[str, dict[str, Any]] = {}
        for tier in _RENDER_SHED_ORDER:
            shed = [
                sub_id
                for sub_id, block_tier in tiers.items()
                if block_tier == tier and sub_id in subscriptions
            ]
            if not shed:
                continue
            for sub_id in shed:
                dropped[sub_id] = subscriptions.pop(sub_id)
            served["serve"]["dropped"] = sorted(dropped)
            if not over_budget():
                return dropped
        degrade_report_rows(subscriptions, over_budget)
        return dropped

    @staticmethod
    def _flatten_settings_leaves(
        settings: Mapping[str, Any], prefix: str = ""
    ) -> dict[str, Any]:
        """Flatten the effective settings cascade to dotted leaves for the
        serve cursor's settings diff. ``staff`` is excluded — roster edits
        surface through composition staleness, not the knob delta."""
        flat: dict[str, Any] = {}
        for key, value in settings.items():
            if not prefix and key == "staff":
                continue
            path = f"{prefix}{key}"
            if isinstance(value, Mapping):
                flat.update(BackendService._flatten_settings_leaves(value, f"{path}."))
            else:
                flat[path] = value
        return flat

    @staticmethod
    def _parse_utc_timestamp(value: Any) -> Any:
        from datetime import datetime

        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None

    def _user_context_meta(
        self, *, role_set_key: str, session_id: str
    ) -> dict[str, Any] | None:
        """When the calling main thread last heard from the user, and whether
        that gap crosses ``STALE_USER_CONTEXT_SECONDS``.

        Two anchors share the threshold: ``in_turn_seconds`` is this turn's own
        age (a long autonomous stretch inside one turn), ``dormancy_seconds``
        is the gap between this turn's start and the user interaction before it
        (a resumption after time away). The previous interaction resolves
        through this session's prior turns, then the lineage predecessor's
        ingested turns, then that row's serve bookkeeping, then the latest
        lineage-matching relay — hook-fed and reader-fed sources cover each
        other's blind spots, and everything is derived from rows that already
        exist. Returns ``None`` when no anchor is derivable.
        """
        from datetime import UTC, datetime

        own = self.store.main_session_liveness(session_id) or {}
        now = datetime.now(tz=UTC)
        current_turn_at = own.get(
            "current_turn_started_at"
        ) or self.store.latest_turn_started_at(session_id)
        current_turn = (
            self._parse_utc_timestamp(current_turn_at) if current_turn_at else None
        )
        in_turn_seconds = (
            max(0, int((now - current_turn).total_seconds()))
            if current_turn is not None
            else None
        )

        previous_at: str | None = None
        anchor: str | None = None
        if current_turn_at:
            previous_at = self.store.latest_turn_started_at(
                session_id, before=str(current_turn_at)
            )
            anchor = "prior_turn" if previous_at else None
        if previous_at is None:
            predecessor = self.store.previous_main_session(
                role_set=role_set_key, exclude_session_id=session_id
            )
            if predecessor is not None:
                previous_at = (
                    self.store.latest_turn_started_at(
                        str(predecessor["session_id"])
                    )
                    or predecessor.get("last_served_at")
                    or predecessor.get("ended_at")
                )
                anchor = "previous_session" if previous_at else None
        if previous_at is None:
            relay = self.store.get_latest_relay(role_set_key)
            if relay is not None:
                previous_at = str(relay.get("created_at") or "") or None
                anchor = "relay" if previous_at else None

        dormancy_seconds: int | None = None
        previous = self._parse_utc_timestamp(previous_at) if previous_at else None
        if previous is not None:
            boundary = current_turn if current_turn is not None else now
            dormancy_seconds = max(0, int((boundary - previous).total_seconds()))

        if in_turn_seconds is None and dormancy_seconds is None:
            return None
        threshold = STALE_USER_CONTEXT_SECONDS
        stale = (in_turn_seconds or 0) >= threshold or (
            dormancy_seconds or 0
        ) >= threshold
        return {
            "current_turn_started_at": current_turn_at,
            "previous_user_turn_at": previous_at,
            "previous_anchor": anchor,
            "in_turn_seconds": in_turn_seconds,
            "dormancy_seconds": dormancy_seconds,
            "threshold_seconds": threshold,
            "stale": stale,
        }

    def _apply_status_instructions(
        self,
        *,
        receivable: list[str],
        subscription_ids: list[str],
        subscription_data: dict[str, dict[str, Any]],
        serve_meta: dict[str, Any],
        previous_active: list[str],
        produce_kwargs: dict[str, Any],
        config: dict[str, Any],
        role_set_key: str,
        session_id: str | None,
        warnings: list[str],
    ) -> list[str]:
        """Resolve, gate, and attach the caller's serve-time instructions.

        Mutates ``subscription_data`` (attaching instruction payloads, and
        force-producing a collapsed attachment block when a full-form
        instruction needs its signal) and ``serve_meta`` (the ``standing``
        reminder list). Returns the active fragment ids for the cursor write.

        An instruction ships with its signal, so it re-ships whenever that
        signal does: an instruction whose predicate holds renders **full**
        when this serve already carries one of its attachment blocks, when it
        is newly active (absent from the previous serve's active set), or when
        its ``render`` is ``while_active`` — which is also the mode that
        forces a collapsed attachment open. Only a serve carrying none of its
        blocks collapses an ``on_entry`` instruction to one ``standing``
        entry, which is what keeps a quiet serve quiet. The edge is the
        session's, independent of serve mode: a caller with no cursor to hold
        it (no session, or its first serve) reads every instruction as newly
        active.
        """
        from .skills.fragments import FragmentKind, load_builtin_fragment_registry

        registry, _ = load_builtin_fragment_registry()
        declared = set(subscription_ids)
        candidates: list[Any] = []
        for instruction_id in receivable:
            fragment = registry.get(instruction_id)
            if fragment is None or fragment.kind != FragmentKind.STATUS_INSTRUCTION:
                continue
            attaches_to = [
                str(item) for item in (fragment.metadata.get("attaches_to") or [])
            ]
            # Datum contract: an instruction with no reachable signal block on
            # this serve never ships (also how the removed-role-set fallback
            # serve strips everything but the stale-composition remedy).
            if not (set(attaches_to) & declared):
                continue
            candidates.append((fragment, attaches_to))
        if not candidates:
            return []

        serve_state, details = self._derive_serve_state(
            config=config,
            role_set_key=role_set_key,
            session_id=session_id,
            user_context=serve_meta.get("user_context"),
            session_first_serve=bool(serve_meta.get("session_first_serve")),
            system_use=serve_meta.get("system_use"),
        )

        from .skills.composer import ComposeState, evaluate

        compose_view = ComposeState(state=serve_state)
        previous = set(previous_active)
        active_ids: list[str] = []
        standing: list[dict[str, Any]] = []
        # The blocks this serve produced on its own, read before the loop can
        # force one open: an instruction rides the signal the serve found, not
        # one an earlier instruction dragged in.
        signalled = set(subscription_data)
        for fragment, attaches_to in candidates:
            if not evaluate(fragment.metadata.get("applies_when"), compose_view):
                continue
            active_ids.append(fragment.fragment_id)
            render = str(fragment.metadata.get("render") or "on_entry")
            newly_active = fragment.fragment_id not in previous
            full_form = (
                render == "while_active"
                or newly_active
                or any(sub_id in signalled for sub_id in attaches_to)
            )
            if not full_form:
                # Held on_entry edge: one standing clause, no block forcing.
                label = str(
                    fragment.metadata.get("standing_label")
                    or fragment.display_name
                )
                detail = next(
                    (
                        details[key]
                        for key in (fragment.metadata.get("applies_when") or {})
                        if key in details
                    ),
                    None,
                )
                standing.append(
                    {
                        "fragment_id": fragment.fragment_id,
                        "label": label,
                        "detail": detail,
                    }
                )
                continue
            # Full form: the instruction renders with its signal block.
            # Force-produce any declared attachment the collapse skipped,
            # then attach to the first one with live data — an instruction
            # under an empty block while a sibling attachment carries the
            # actual row would compose the imperative with the wrong datum.
            # All-empty falls back to the first present (the absence case).
            for sub_id in attaches_to:
                if sub_id in declared and sub_id not in subscription_data:
                    result = self._produce_subscription(sub_id, **produce_kwargs)
                    subscription_data[sub_id] = result
                    warnings.extend(result.get("warnings", []))
            present = [s for s in attaches_to if s in subscription_data]
            attachment = next(
                (
                    s
                    for s in present
                    if subscription_data[s].get("status") != "empty"
                ),
                present[0],
            )
            subscription_data[attachment].setdefault("instructions", []).append(
                {
                    "fragment_id": fragment.fragment_id,
                    "body": self._expand_instruction_body(
                        fragment.fragment_id,
                        fragment.body.strip(),
                        harness=str(serve_state.get("state.harness") or ""),
                        warnings=warnings,
                    ),
                    "render": render,
                }
            )
        if standing:
            serve_meta["standing"] = standing
        return active_ids

    def _expand_instruction_body(
        self,
        fragment_id: str,
        body: str,
        *,
        harness: str,
        warnings: list[str],
    ) -> str:
        """Expand ``{{skill:<id>}}`` in a serve-delivered instruction body.

        The serve path is the one delivery that bypasses the compositor's
        substitution pass, so an instruction body gets the same
        provider-correct skill references a bundle does, and nothing else: any
        other token stays as written and is reported, never silently blanked.
        """
        import re

        from .skills import load_builtin_source_library
        from .skills.compositor import serve_skill_reference_tokens

        if "{{" not in body:
            return body
        tokens = serve_skill_reference_tokens(load_builtin_source_library(), harness)

        def _replace(match: re.Match[str]) -> str:
            name = match.group(1)
            if name in tokens:
                return tokens[name]
            warnings.append(
                f"Instruction '{fragment_id}' names an unknown token "
                f"{{{{{name}}}}}; serve bodies expand skill:<id> tokens only."
            )
            return match.group(0)

        return re.sub(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_:]*)\s*\}\}", _replace, body)

    def _derive_serve_state(
        self,
        *,
        config: dict[str, Any],
        role_set_key: str,
        session_id: str | None,
        user_context: Mapping[str, Any] | None = None,
        session_first_serve: bool = False,
        system_use: Mapping[str, Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, str]]:
        """The derived serve-time ``state.*`` keys, plus per-key datum details.

        The serve-time half of the single ``state.*`` namespace
        (``composer.state_namespaces.SERVE_STATE_KEYS``): each key is derived
        fresh per serve from the same store state the producers read. The
        ``details`` map carries a short datum string per truthy key for the
        standing-reminder line ("Standing: curator poke active (6 awaiting).")
        — producer-owned data, never instruction prose. ``state.stale_surfaces``
        is absent (not false) while the composition is current, so equality
        predicates on it can never match a current thread.
        """
        from .vocab import PROVIDER

        state: dict[str, Any] = {}
        details: dict[str, str] = {}
        state["state.harness"] = str(config.get("provider") or PROVIDER.default)

        curator_cfg = config.get("curator") or {}
        threshold = curator_cfg.get("poke_when_approved_prenodes_exceeds")
        poke_active = False
        if isinstance(threshold, int) and threshold >= 0:
            count = self.store.count_approved_pending_curation(
                verdict_threshold=self._config_verdict_threshold(config)
            )
            poke_active = count > threshold
            if poke_active:
                details["state.curator_poke_active"] = f"{count} awaiting"
        state["state.curator_poke_active"] = poke_active

        cartography_active = False
        if cartography_enabled(config):
            cart_threshold = cartography_config(config).get(
                "suggest_when_unclustered_count_exceeds"
            )
            if isinstance(cart_threshold, int) and cart_threshold >= 0:
                unclustered = self._count_unclustered_stable_nodes()
                cartography_active = unclustered > cart_threshold
                if cartography_active:
                    details["state.cartography_poke_active"] = (
                        f"{unclustered} unclustered"
                    )
        state["state.cartography_poke_active"] = cartography_active

        drifted = self.store.count_stale_stages()
        if drifted > 0:
            details["state.stage_drift_active"] = f"{drifted} behind"
        state["state.stage_drift_active"] = drifted > 0

        all_targets = self.store.list_targets()
        non_completed = [
            t for t in all_targets if str(t.get("state")) != "completed"
        ]

        reopened_label: str | None = None
        for target in non_completed:
            if not target.get("active"):
                continue
            # The dispatch row's own reading: the marker (and the continuation
            # instruction's edge) clears once a report of the loop lands.
            if self._target_reopened(target):
                reopened_label = str(target.get("label") or target.get("id"))
                break
        state["state.reopened_target_active"] = reopened_label is not None
        if reopened_label is not None:
            details["state.reopened_target_active"] = reopened_label

        blocked_label: str | None = None
        incomplete_label: str | None = None
        for target in non_completed:
            target_id = str(target.get("id"))
            label = str(target.get("label") or target_id)
            if str(target.get("state")) == "blocked":
                blocked_label = blocked_label or label
                continue
            closing = self._closing_report(target_id, None)
            if closing is None:
                continue
            if self._resume_answered(target_id, closing):
                # The user has already routed this report — the resume is its
                # answer. It stops standing until the loop reports again.
                continue
            if self._report_is_blocked(closing):
                blocked_label = blocked_label or label
            elif (
                self._report_is_incomplete(closing)
                and not self._target_loop_continues(target_id)
            ):
                # An incomplete report inside a loop is the next round's to
                # answer, as the act-now rows have it: it stands for the user
                # only where the loop has nothing left to dispatch.
                incomplete_label = incomplete_label or label
        state["state.blocked_or_incomplete_target_active"] = (
            blocked_label is not None or incomplete_label is not None
        )
        if blocked_label or incomplete_label:
            details["state.blocked_or_incomplete_target_active"] = str(
                blocked_label or incomplete_label
            )

        # A standing cycle stops layout and promotion for every node on it, and
        # no write path refuses one, so the serve is where an agent hears about
        # it. The datum is the first path, which is also the block's first row.
        cycles = self._standing_dependency_cycles()
        state["state.dependency_cycle_active"] = bool(cycles)
        if cycles:
            details["state.dependency_cycle_active"] = " -> ".join(cycles[0])

        # The session's opening serve, from the caller's ``session_first_serve``
        # (no serve cursor stored for the session — the cursor for this serve is
        # written after this derivation). The thread has heard nothing from the
        # user yet, so every next action on the serve is someone else's.
        state["state.first_serve"] = bool(session_first_serve)

        stale_user_context = bool(user_context and user_context.get("stale"))
        state["state.stale_user_context"] = stale_user_context
        if stale_user_context and user_context is not None:
            threshold = int(user_context.get("threshold_seconds") or 0)
            dormant = int(user_context.get("dormancy_seconds") or 0)
            anchor_at = (
                user_context.get("previous_user_turn_at")
                if dormant >= threshold
                else user_context.get("current_turn_started_at")
            )
            details["state.stale_user_context"] = (
                f"{self._age_label(anchor_at)} since the user's last turn"
            )

        # The install-level last-use stamp (``system_use``): a first use on
        # this machine, or a gap since the previous sitting at or beyond
        # ``system_use.REFRESH_GAP_SECONDS``, is when the refresher and
        # staffing pokes fire. The datum is the gap.
        from .system_use import REFRESH_GAP_SECONDS

        use = system_use or {}
        gap = use.get("gap_seconds")
        first_use = bool(use.get("first_use"))
        refresh_due = first_use or (
            isinstance(gap, int) and gap >= REFRESH_GAP_SECONDS
        )
        state["state.system_refresh_due"] = refresh_due
        if refresh_due:
            details["state.system_refresh_due"] = (
                "first use on this machine"
                if first_use
                else f"{int(gap) // 86400} days since the last sitting"
            )

        staleness = self._composition_staleness(
            role_set_key=role_set_key, session_id=session_id
        )
        if staleness is not None:
            state["state.stale_surfaces"] = staleness["stale_surfaces"]
            details["state.stale_surfaces"] = staleness["stale_surfaces"]
        return state, details

    def _standing_dependency_cycles(self) -> list[list[str]]:
        """Every dependency cycle standing in the graph, one path per back edge.

        The whole adjacency, every label a start. Starting everywhere is what a
        serve can afford because the black set in
        :func:`navigation.find_dependency_cycles` persists across starts: k
        starts cost one O(V+E) pass, not k of them, over an edge read that
        carries no node bodies.

        Derived, never stored. Both serve surfaces call this fresh, so a repaired
        edge empties them on the next serve with nothing to retract. Keyed on the
        joined path and sorted by it — the daemon log's own dedupe key — so one
        cycle reads the same on every surface and in the same order twice
        running.
        """
        from .navigation import find_dependency_cycles

        adjacency = self.store.load_dependency_edges()
        standing = {
            " -> ".join(cycle): cycle
            for cycle in find_dependency_cycles(adjacency, list(adjacency))
        }
        return [standing[path] for path in sorted(standing)]

    def _readiness_failing_map(self) -> dict[str, str]:
        """``check_id -> status`` for every non-``ready`` readiness check.

        The serve digest's readiness baseline. A *status* map rather than a bare
        id set, so a check that hardens from ``warning`` to ``blocking`` reads as
        a change rather than as standing. Disabled capabilities need no filter:
        a disabled capability contributes exactly one ``ready`` info row, so it
        is absent from this map by construction — which is the scope the edge
        wants (a dependency appearing for a capability the user never enabled is
        the settings panel's business, not the serve's).

        Reads the cached agent-facing envelope, which never probes inline.
        """
        envelope = self.readiness_for_agent()
        checks = envelope.get("checks") if isinstance(envelope, dict) else None
        if not isinstance(checks, list):
            return {}
        failing: dict[str, str] = {}
        for check in checks:
            if not isinstance(check, Mapping):
                continue
            status = str(check.get("status") or "")
            if status in ("ready", ""):
                continue
            failing[str(check.get("id") or "")] = status
        failing.pop("", None)
        return failing

    @staticmethod
    def _readiness_change_edge(
        *,
        previous: Mapping[str, Any] | None,
        current: Mapping[str, str],
    ) -> dict[str, Any] | None:
        """The one-time readiness change notice, or ``None`` when nothing moved.

        ``previous`` is ``None`` on a serve with no cursor to diff against (a
        full serve, or a session's first): there is no edge without a baseline,
        and the full serve's own failing-only render already carries the state.
        A cursor whose digest predates this field reads as an empty baseline —
        the first delta after the upgrade reports the standing failures once
        rather than staying silent about them forever.

        Both directions are edges. A regression (a check newly failing, or one
        whose status hardened) is act-now: it gates the dispatches that depend
        on the capability. A recovery is a one-line all-clear.
        """
        if previous is None:
            return None
        prior = {
            str(key): str(value)
            for key, value in previous.items()
            if isinstance(key, str)
        }
        regressed = [
            {"check_id": check_id, "status": status, "was": prior.get(check_id)}
            for check_id, status in sorted(current.items())
            if prior.get(check_id) != status
        ]
        recovered = sorted(set(prior) - set(current))
        if not regressed and not recovered:
            return None
        edge: dict[str, Any] = {}
        if regressed:
            edge["regressed"] = regressed
        if recovered:
            edge["recovered"] = recovered
        return edge

    @staticmethod
    def _active_targets_clause(rows: list[dict[str, Any]]) -> str | None:
        """A compact standing summary of the active targets for the headline.

        Every dispatch row counts — one per active target — and the first three
        are named by what they await, a closed loop and a blocked target as
        such. Stored on the serve digest so a quiet serve (dispatch domains
        unchanged) can restate context without re-deriving dispatch state.
        Labels verbatim, quoted — the label is the retrieval key.
        """
        if not rows:
            return None
        parts: list[str] = []
        for row in rows[:3]:
            label = str(row.get("label") or row.get("target_id") or "?")
            if row.get("blocked"):
                parts.append(f"'{label}' (blocked)")
            elif row.get("loop_closed"):
                parts.append(f"'{label}' (loop closed)")
            else:
                awaiting = str(row.get("awaiting") or "author")
                round_number = int(row.get("next_round") or 0)
                parts.append(f"'{label}' (awaiting {awaiting} r{round_number})")
        more = f", +{len(rows) - 3} more" if len(rows) > 3 else ""
        plural = "s" if len(rows) != 1 else ""
        return f"{len(rows)} active target{plural}: {', '.join(parts)}{more}"

    def _target_reopened(
        self, target: Mapping[str, Any], *, loop_reported: bool | None = None
    ) -> bool:
        """Whether ``target`` is reopened: the loop has no report on its current
        revision (:meth:`_loop_reports`) and an earlier revision has one.

        The one reading of the dispatch row's ``reopened`` and of
        ``state.reopened_target_active``, so an Analyst's report on the new
        revision, which is no part of the loop, leaves both standing until a
        report of the loop lands. ``loop_reported`` supplies the first half for
        a caller that already read the loop's reports.
        """
        revision = int(target.get("revision") or 0)
        if revision <= 0:
            return False
        target_id = str(target.get("id"))
        if loop_reported is None:
            loop_reported = bool(self._loop_reports(target_id))
        if loop_reported:
            return False
        return self._target_has_prior_report(target_id, before_revision=revision)

    def _target_has_prior_report(
        self, target_id: str, *, before_revision: int | None = None
    ) -> bool:
        """Whether any report exists for ``target_id`` across **all** revisions,
        or, with ``before_revision``, on a revision before it.

        Deliberately cross-revision (unlike the store's
        ``current_revision_communications`` choke point): the marker means
        prior-revision work exists, which is exactly the boundary that scope
        excludes. Abandoned lineage is still excluded — a declared-dead
        dispatch's zombie report is not the prior work the marker promises the
        continuation round will build on. Bare existence only — nothing is
        enumerated.
        """
        from .store.communications import abandoned_lineage_exclusion

        revision_clause = "" if before_revision is None else " AND c.revision < ?"
        parameters: tuple[Any, ...] = (target_id,)
        if before_revision is not None:
            parameters += (before_revision,)
        with self.store._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM communications c WHERE c.target_id = ? AND "
                f"c.kind = 'report' AND {abandoned_lineage_exclusion('c')}"
                f"{revision_clause} LIMIT 1",
                parameters,
            ).fetchone()
        return row is not None

    def _prenode_state_counts(self, *, verdict_threshold: str) -> dict[str, Any]:
        """Counts driving the smart-stat ``prenode_state`` block.

        ``approved_pending_curation`` delegates to the store's
        ``count_approved_pending_curation`` — the prenodes the Curator may
        curate, on the curation bases the store derives (no parallel
        enumeration here).
        """
        with self.store._connect() as conn:
            total_prenodes = int(
                conn.execute(
                    "SELECT COUNT(*) AS n FROM nodes WHERE status = 'prenode'"
                ).fetchone()["n"]
            )
        approved_pending = self.store.count_approved_pending_curation(
            verdict_threshold=verdict_threshold
        )
        return {
            "total_prenodes": total_prenodes,
            "approved_pending_curation": approved_pending,
            "unapproved": total_prenodes - approved_pending,
        }

    def _smart_stat_pokes(
        self,
        *,
        config: dict[str, Any],
        prenode_state: dict[str, Any],
    ) -> dict[str, dict[str, Any]]:
        """Threshold-crossed daemon pokes; omitted entries when not triggered."""
        pokes: dict[str, dict[str, Any]] = {}
        curator_cfg = config.get("curator") or {}
        threshold = curator_cfg.get("poke_when_approved_prenodes_exceeds")
        if isinstance(threshold, int) and threshold >= 0:
            count = int(prenode_state.get("approved_pending_curation", 0))
            if count > threshold:
                pokes["curator"] = {
                    "suggested": True,
                    "count": count,
                    "threshold": threshold,
                    "reason": (
                        # The curator poke's reason
                        f"{count} prenode(s) await curation "
                        f"(poke threshold {threshold})."
                    ),
                }
        cartography_cfg = cartography_config(config)
        if cartography_enabled(config):
            cart_threshold = cartography_cfg.get("suggest_when_unclustered_count_exceeds")
            if isinstance(cart_threshold, int) and cart_threshold >= 0:
                unclustered = self._count_unclustered_stable_nodes()
                if unclustered > cart_threshold:
                    # The reason states the condition only: what to do about a
                    # poke is instruction prose,
                    # which lives in skill-source, never in a producer string.
                    pokes["cartography"] = {
                        "suggested": True,
                        "count": unclustered,
                        "threshold": cart_threshold,
                        "reason": (
                            f"{unclustered} stable node(s) have no cluster "
                            f"assignment (threshold {cart_threshold})."
                        ),
                    }
        # Stage drift carries no threshold knob: a narrative that contradicts
        # the graph is wrong at one. The instruction dispatches repair per
        # Stage, so the poke names the drifted handles, not just a count. A
        # Stage whose prenode is gone has no narrative to update and is left out.
        drifted_handles = self.store.drifted_stage_handles()
        if drifted_handles:
            pokes["stage_drift"] = {
                "suggested": True,
                "count": len(drifted_handles),
                "handles": drifted_handles,
                "reason": (
                    f"{len(drifted_handles)} Stage(s) behind the graph: "
                    f"{', '.join(drifted_handles)}."
                ),
            }
        compute_timeout = self._compute_timeout_poke(config=config)
        if compute_timeout is not None:
            pokes["compute_timeout"] = compute_timeout
        return pokes

    def _compute_timeout_poke(self, *, config: dict[str, Any]) -> dict[str, Any] | None:
        """The compute-timeout entry, or ``None`` when nothing is unacknowledged.

        A timed-out compute call fails inside a dispatched subagent, which has no
        user-facing channel and cannot raise the ceiling itself: the leaf bounds a
        computation, so an agent's own write to it stages for the user's review.
        The capability records each timeout; this reads them back for the main
        thread, which is the one thread that can put the decision to the user.

        The acknowledgement is the write itself: timeouts older than the last
        write of ``capabilities.<id>.timeout_seconds`` are answered and drop out.
        Threshold 1 — one timeout is already the whole signal, since the run that
        cost this issue abandoned the capability on its first.
        """
        candidates: list[tuple[str, str, int, float]] = []
        capability_config = config.get("capabilities") or {}
        for capability_id in self._CAS_LICENSE_CAPABILITIES:
            try:
                stamps = self.store.get_compute_timeouts(capability_id)
            except Exception:  # noqa: BLE001 — a poke never fails a status read
                continue
            if not stamps:
                continue
            leaf = f"capabilities.{capability_id}.timeout_seconds"
            try:
                acknowledged_at = self.store.latest_config_write_at(leaf)
            except Exception:  # noqa: BLE001
                acknowledged_at = None
            fresh = [
                stamp
                for stamp in stamps
                if acknowledged_at is None or stamp > acknowledged_at
            ]
            if not fresh:
                continue
            # With no bound configured there is no ceiling to raise, so the poke
            # would name a decision the user cannot take.
            timeout_seconds = (capability_config.get(capability_id) or {}).get(
                "timeout_seconds"
            )
            if isinstance(timeout_seconds, bool) or not isinstance(
                timeout_seconds, (int, float)
            ):
                continue
            candidates.append((max(fresh), capability_id, len(fresh), timeout_seconds))
        if not candidates:
            return None
        # One entry, so the newest signal wins; the id breaks a tie.
        _, capability_id, count, timeout_seconds = max(
            candidates, key=lambda item: (item[0], item[1])
        )
        display_name = capability_id
        registry = self.capabilities
        if registry is not None:
            capability = registry.get(capability_id)
            display_name = getattr(capability, "display_name", None) or capability_id
        return {
            "suggested": True,
            "count": count,
            "threshold": 1,
            "capability_id": capability_id,
            "timeout_seconds": timeout_seconds,
            "reason": (
                f"{count} compute call(s) on {display_name} timed out at "
                f"{timeout_seconds} s since the timeout was last set; raising "
                f"`capabilities.{capability_id}.timeout_seconds` is the user's "
                "call — surface it."
            ),
        }

    def _unclustered_stable_node_labels(self) -> list[str]:
        """Stable node labels not (transitively) inside any cluster, sorted.

        The Cartographer's worklist — which stable nodes still need indexing.
        With the cluster tables empty, every stable node is unclustered.
        """
        with self.store._connect() as conn:
            stable_labels = {
                row["label"]
                for row in conn.execute(
                    "SELECT label FROM nodes WHERE status != 'prenode'"
                ).fetchall()
            }
        if not stable_labels:
            return []
        clustered: set[str] = set()
        for cluster in self.store.list_cluster_nodes():
            for member in self.store.transitive_cluster_members(cluster["cluster_id"]):
                clustered.add(member)
        return sorted(stable_labels - clustered)

    def _count_unclustered_stable_nodes(self) -> int:
        """Count of stable nodes not (transitively) inside any cluster."""
        return len(self._unclustered_stable_node_labels())

    def _best_effort_transition(
        self, module: Any, target_id: str, *, actor: Actor, reason: str | None = None
    ) -> bool:
        """Apply a transition module, swallowing the off-edge / missing-target case.

        Dispatch-flow transitions fire as side effects of a read
        (``get_status``) or a write (``comm.write_brief``) whose primary job is
        not the transition, so a target that has since moved on (or away) must not
        fail the host call. Returns whether the transition landed.
        """
        from .errors import NotFoundError
        from .workflow.state_machine import InvalidTransition

        try:
            # Off-edge is the expected case on this surface (a re-brief of an
            # already-inflight target, a reconciliation arriving after the hook),
            # so the edge is checked before the write rather than caught out of
            # it: an ordinary no-op costs no write transaction at all. The check
            # is a fast path, not a guard — this read and ``apply``'s own take
            # different connections, so a concurrent dispatcher can still move
            # the row between them. ``apply`` re-checks the edge inside its
            # transaction and declares that refusal expected, so the race lands
            # as the no-op it is rather than as a storage failure.
            if self.store.target_get(target_id)["state"] != module.FROM_STATE:
                return False
            module.apply(self.store, target_id, actor=actor, reason=reason)
            return True
        except (InvalidTransition, NotFoundError):
            return False

    def _reconcile_queued_targets(self, *, actor: Actor = "system") -> None:
        """Sync the ``queued`` pill to the human's ``active`` selection.

        Called from the orchestrator's ``workflow.get_status`` (the dispatch-queue
        snapshot): an active ``ready`` target advances to ``queued``; a ``queued``
        target the human has since deactivated falls back to ``ready``. Best-effort
        — a target mid-flight (``inflight`` / ``blocked`` / ``completed``) carries
        neither edge and is left untouched.
        """
        from .workflow.transitions import queued_to_ready, ready_to_queued

        for target in self.store.list_targets():
            state = target.get("state")
            active = bool(target.get("active"))
            target_id = target["id"]
            if active and state == "ready":
                self._best_effort_transition(ready_to_queued, target_id, actor=actor)
            elif not active and state == "queued":
                self._best_effort_transition(queued_to_ready, target_id, actor=actor)

    def _reconcile_inflight_targets(self, *, actor: Actor = "system") -> None:
        """Settle every ``inflight`` target its record already gives a verdict.

        The harness-side ``SubagentStop`` hook is advisory and can simply never
        arrive — a subagent killed mid-turn, a topology whose envelope carries no
        attribution — which strands a target that finished its loop at
        ``inflight`` while the dashboard goes on demanding the next round. The
        verdict is a function of committed state, not of the hook
        (:meth:`_terminal_verdict_for_target`), so the same predicate runs from
        the orchestrator's ``get_status`` on the
        :meth:`_reconcile_queued_targets` precedent, from every main-thread
        turn-end receipt (:meth:`on_turn_end`), and from the daemon's own
        startup and slow timer (``daemon._inflight_reconcile_loop``). The
        orchestrator's serve alone left a lost stop waiting on a human to open
        the dashboard; the daemon-side seams need no agent and no envelope.
        Best-effort per target: one that moved on between the read and the write
        keeps its new state.
        """
        from .workflow.transitions import inflight_to_blocked, inflight_to_completed

        for target in self.store.list_targets(state="inflight"):
            target_id = target["id"]
            verdict, reason, reads_closed = self._terminal_verdict_for_target(
                target_id, None
            )
            if verdict == "blocked":
                self._best_effort_transition(
                    inflight_to_blocked, target_id, actor=actor, reason=reason
                )
            elif verdict == "completed":
                if self._best_effort_transition(
                    inflight_to_completed, target_id, actor=actor
                ):
                    self._tag_completed_target(target_id)
            else:
                self._log_completion_refusal(
                    target_id, reason, reads_closed=reads_closed, source="reconcile"
                )

    def advance_target_to_inflight(
        self, target_id: str, *, actor: Actor = "system", expected_revision: int | None = None
    ) -> bool:
        """Drive a brief's target to ``inflight`` when a brief is dispatched.

        Called
        from ``comm.write_brief``). A still-``ready`` target is queued first
        (``ready → queued``) in case the brief precedes the orchestrator's
        ``get_status`` snapshot, then advanced ``queued → inflight``. Best-effort:
        a target already ``inflight`` or in a non-dispatchable state (``draft`` /
        terminal) is left as-is. Returns whether the target reached ``inflight``.
        """
        from .workflow.transitions import queued_to_inflight, ready_to_queued

        if expected_revision is not None:
            with self.store.atomic_write_batch() as conn:
                row = self.store.target_get(target_id, conn=conn)
                if row["revision"] != expected_revision:
                    return False
                state = row["state"]
                if state == "ready":
                    ready_to_queued.apply(self.store, target_id, actor=actor)
                    state = "queued"
                if state == "queued":
                    queued_to_inflight.apply(self.store, target_id, actor=actor, reason="brief created")
                    return True
                return False

        # Queue a still-ready target so the brief dispatches it even if get_status
        # has not run this turn; a no-op once it is already queued or past it.
        self._best_effort_transition(ready_to_queued, target_id, actor=actor)
        return self._best_effort_transition(
            queued_to_inflight, target_id, actor=actor, reason="brief created"
        )

    def _dispatch_state_per_target(
        self,
        warnings: list[str],
        *,
        verdict_threshold: str = "WARNING",
        config: Mapping[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Per active target: latest Author / Critic round + derived status fields.

        Active = ``targets.active = 1``. For each, we surface the highest
        ``communications.round`` per role plus the next action the loop calls
        for — ``awaiting`` and ``next_round``. Rounds are 0-based, so the pair is
        read from which sides have *reported*, never from the round numbers
        alone: with no Author report the loop opens at Author r0; an Author
        report the Critic has not answered awaits Critic at the Author's round;
        a Critic who has answered awaits Author at the round after. A
        ``loop_closed`` target — one whose record already carries the completion
        verdict (:meth:`_terminal_verdict_for_target`) — awaits nothing, and its
        ``awaiting`` / ``next_round`` / ``next_dispatch`` are null; so are a
        blocked row's, whose report the user routes before anything is
        dispatched. A loop whose author has no Critic awaits its author again
        (``no_critic``), and ``completes_by`` names what would complete the
        target as its record stands (:meth:`_completes_by`): the tool, or the
        user where the effective ``workflow.auto_target`` is off. While Critic
        review is off (:meth:`_review_off`) the row of every target whose loop
        has reported reads as one of a loop with no Critic. The settings are read
        once a call, from ``config`` where the serve passes one.

        Each entry also carries derived per-target status (no stored state) so a
        single read serves the dashboard and a resuming Orchestrator: ``mid_dispatch``
        (an open brief has no matching report yet — a subagent is working / did not
        finish), ``blocked`` / ``incomplete`` (the latest report's flags), and
        ``awaiting_curation`` (the target has open prenodes the Curator may
        curate, ``store.curation_bases``). ``open_unapproved`` is the loop's
        progress datum
        (:meth:`_open_unapproved_progress`): what the completion gate still
        refuses on, and the net change the latest closed Critic round made to it.
        These assume one adversarial loop per target (enforced by
        ``comm.write_brief``); multi-loop is deferred.

        The author/critic split is grounded in each role-set's ``reviews``
        declaration (:meth:`_role_set_is_critic`), not the ``-critic`` id suffix.
        A target's report history can carry a role-set key from a since-retired
        staffing that no retained manifest resolves; this read-only dashboard
        never aborts on that — the unresolvable key is logged, surfaced as a
        ``warnings`` entry, and dropped from the split.
        """
        active = self.store.list_targets(active=True)
        result: list[dict[str, Any]] = []
        settings = config if config is not None else self.get_settings()
        delegated = effective_workflow_flag(settings, "auto_target")
        review_off = review_is_off(settings)
        for target in active:
            target_id = target["id"]
            with self.store.read_transaction() as conn:
                target = self.store.target_get(target_id, conn=conn)
                decision = self._loop_decision(conn, target, review_off=review_off)
                loop, action = decision.loop, decision.action
                open_unapproved = self._open_unapproved_progress(
                    target_id, revision=target["revision"], decision=decision, conn=conn
                )

            latest_round_by_role, loop_critic_flags = self._split_history(loop, target_id, warnings)
            author_rounds = [
                latest_round_by_role[rs]
                for rs, is_critic in loop_critic_flags.items()
                if not is_critic
            ]
            critic_rounds = [
                latest_round_by_role[rs]
                for rs, is_critic in loop_critic_flags.items()
                if is_critic
            ]
            author_round = max(author_rounds, default=0)
            critic_round = max(critic_rounds, default=0)
            awaiting, next_round, next_dispatch = action.side, action.round, action.proposal
            # Derived per-target status (no stored state). The conditions of
            # completion are evaluated once a row: the closing report's flags,
            # the verdict and ``completes_by`` all read this one result.
            mid_dispatch = bool(loop.open)
            conditions = decision.conditions
            codes = conditions.codes
            closing = conditions.closing
            # A report a resume answered leaves the row's marker, either one,
            # until the loop writes a newer report.
            answered = RESUME_ANSWERED in codes
            blocked = REPORT_BLOCKED in codes and not answered
            incomplete = REPORT_INCOMPLETE in codes and not blocked and not answered
            awaiting_curation = (
                self.store.count_approved_pending_curation_for_target(
                    target_id=target_id, verdict_threshold=verdict_threshold
                )
                > 0
            )
            # The marker is visible on the row, not inferred: a fresh revision
            # whose loop has not reported yet, with reports on earlier
            # revisions. The closing report is the newest of the loop's.
            reopened = self._target_reopened(target, loop_reported=closing is not None)
            # A loop whose record already carries the completion verdict has
            # nothing left to dispatch. The orchestrator's own get_status
            # reconciles such a target out of the active set before the serve
            # reads it; this covers the serves in between — every other role's,
            # and the dashboard's. The reads-closed shape the verdict returns
            # takes the row's own ``next_dispatch`` rather than re-deriving it.
            verdict, verdict_reason, reads_closed = self._terminal_verdict_for_target(
                target_id,
                None,
                nothing_to_dispatch=not action.continues,
                conditions=conditions,
            )
            loop_closed = verdict == "completed"
            # The refusal a row cannot otherwise show: the loop has run its
            # course with nothing left to dispatch, while the gate declines to
            # settle the target. The datum is the gate's own reason.
            completion_blocked_reason = (
                verdict_reason if verdict is None and reads_closed else None
            )
            # A closed loop awaits nothing, and neither does a blocked one until
            # the user routes its report: the verdict above read the round
            # history first, so clearing the next action here changes no gate.
            no_critic = self._loop_has_no_critic(
                loop_critic_flags, review_off=review_off
            )
            completes_by = self._completes_by(
                conditions, str(target.get("state") or ""), delegated=delegated
            )
            result.append(
                {
                    "target_id": target_id,
                    "label": target.get("label"),
                    "state": target.get("state"),
                    "latest_round_by_role": latest_round_by_role,
                    "latest_author_round": author_round,
                    "latest_critic_round": critic_round,
                    "awaiting": awaiting,
                    "next_round": next_round,
                    "open_unapproved": open_unapproved,
                    "loop_closed": loop_closed,
                    "completion_blocked_reason": completion_blocked_reason,
                    "mid_dispatch": mid_dispatch,
                    "blocked": blocked,
                    "incomplete": incomplete,
                    "awaiting_curation": awaiting_curation,
                    "reopened": reopened,
                    "next_dispatch": next_dispatch,
                    "dispatch_action": {**asdict(action), "core": sorted(loop.core or ()),
                                        "requests": {k: r["id"] for k, r in decision.requests.items()
                                                     if r["status"] == "requested"}},
                    "no_critic": no_critic,
                    "completes_by": completes_by,
                }
            )
        return result

    def _completes_by(
        self, conditions: CompletionConditions, state: str, *, delegated: bool
    ) -> str | None:
        """What would complete the target as its record stands, or ``None``.

        Read from the target's conditions of completion
        (:meth:`_completion_conditions`): ``target.complete`` where nothing is
        unmet and the loop has no Critic (a reviewed loop with nothing unmet is
        a closed loop, which completes on its own), ``target.accept_incomplete``
        where the closing report's unchecked items are all that is unmet; a
        blocked closing report is unmet beside them, so a blocked row names
        neither. Either tool completes through the acceptance edge of the
        target's state, so a state with none (:attr:`_ACCEPTABLE_STATES`) names
        no tool. Either tool refuses an agent unless the effective
        ``workflow.auto_target`` delegates the decision (``delegated``); without
        it the value is ``user`` in place of the tool's name, the user's
        mark-completed being the route.
        """
        if state not in self._ACCEPTABLE_STATES:
            return None
        if not conditions.unmet:
            tool = None if conditions.has_critic else "target.complete"
        elif conditions.codes == {REPORT_INCOMPLETE}:
            tool = "target.accept_incomplete"
        else:
            tool = None
        if tool is None or delegated:
            return tool
        return "user"

    def review_report_rounds(
        self,
        target_id: str,
        revision: int | None,
        *,
        conn: sqlite3.Connection,
        after_brief_id: str | None = None,
    ) -> list[tuple[str, int]]:
        """Review-loop report keys and rounds, in the caller's write snapshot."""
        readings = self._role_set_readings(conn=conn)
        return [
            (key, number) for key, number, judged in self.store.reported_rounds(
                target_id=target_id, revision=revision, conn=conn, after_brief_id=after_brief_id
            )
            if readings.has_review_floor(key, judged)
        ]

    def _review_history(self, conn, target, *, review_off=None, dispatch=False, request_keys=()):
        target_id, revision = target["id"], target["revision"]
        rows = {
            kind: self.store.current_revision_communications(
                target_id=target_id, kind=kind, include_abandoned=True, conn=conn
            ) for kind in ("brief", "report")
        }
        staffed = {entry["key"]: entry for entry in self._bundle_subscription_entries(conn=conn)} if dispatch else {}
        readings = self._role_set_readings(conn=conn)
        keys = staffed.keys() | set(request_keys) | {r["role_set"] for group in rows.values() for r in group}
        members = {k: m for k in keys if (m := readings.member(k)) is not None}
        grants = {k: frozenset(e["composed_tool_ids"]) if "composed_tool_ids" in e else None
                  for k, e in staffed.items()}
        reported = self.review_report_rounds(target_id, revision, conn=conn) if dispatch else []
        return ReviewLoop(members, grants, rows["brief"], rows["report"], reported,
                          self._review_off(review_off))

    def _loop_decision(self, conn, target, *, review_off=None):
        target_id, revision = target["id"], target["revision"]
        saved = self.store.get_state_value(f"loop_dispatch.{target_id}", conn=conn) or {}
        saved = {k: r for k, r in saved.items() if k != ":expired" and r["revision"] == revision}
        loop = self._review_history(conn, target, review_off=review_off, dispatch=True, request_keys=saved)
        unapproved = None
        reviewed = next((r for r in loop.live_reports if loop.members[r["role_set"]].reviewed), None)
        if (reviewed or loop.read_ids or loop.reported) and not loop.review_off:
            products = self._open_product_approval_rows(
                target_id, reviewed["role_set"] if reviewed else "", revision=revision, conn=conn
            )
            pending = [row for row in products if not row["approved"]]
            unapproved = [row["ref"] for row in pending]
            loop.pending_kinds = {row["kind"] for row in pending}
        elif self.store.has_unapproved_prenode(conn, target_id, revision, self._config_verdict_threshold()):
            loop.pending_kinds.add("prenode")
        stale = set()
        for brief in loop.open:
            key, number = brief["role_set"], brief["round"]
            if loop.members.get(key) and loop.members[key].critic and isinstance(number, int) and any(
                other != key and later > number for other, later in loop.reported
            ):
                later_reports = self.review_report_rounds(
                    target_id, revision, conn=conn, after_brief_id=brief["id"]
                )
                if any(other != key and later > number for other, later in later_reports):
                    stale.add(brief["id"])
        ordinary = loop.decision(stale)
        # Recheck old requests as well: an earlier engine offered a blessing
        # for ordinary slot and side refusals on the very same history.
        requests = {}
        changed_allowances = set()
        for key, request in saved.items():
            if request["history"] != loop.fingerprint or not loop.changes_loop(key, ordinary):
                continue
            _, _, retire = loop.takeover(key, stale)
            # A request without a recorded preview predates retirement binding.
            if request.get("retires") == sorted(retire):
                requests[key] = request
            elif request["status"] == "allowed":
                changed_allowances.add(key)
        conditions = self._completion_conditions(
            target_id, review_off=loop.review_off, loop=loop, conn=conn, unapproved=unapproved
        )
        settled = ((conditions.has_critic and not conditions.unmet)
                   or (REPORT_BLOCKED in conditions.codes and RESUME_ANSWERED not in conditions.codes))
        if settled:
            requests = {}
            ordinary = Dispatch("settled", None, None)
        action = ordinary if ordinary.state == "settled" else loop.with_requests(ordinary, requests, stale)
        action.predecessors = {k: loop.links(k) for k in action.keys if k in loop.members}
        return _RevisionDispatch(loop, ordinary, action, stale, requests, changed_allowances,
                                 conditions, unapproved)

    def prenode_authority(self):
        """Read the author's history lazily, once within this write transaction."""
        loop = None

        def carries(conn, brief, origin, current_revision):
            nonlocal loop
            if loop is None:
                target = self.store.target_get(brief["target_id"], conn=conn)
                if target["revision"] != brief["revision"]:
                    return False
                loop = self._review_history(conn, target)
            if brief["id"] not in loop.author_ids or loop.contested:
                return False
            if loop.blessed_ids:
                return brief["revision"] in (origin.get("revision"), current_revision)
            return origin.get("id") in loop.author_ids and origin["revision"] == brief["revision"]

        return carries

    @contextmanager
    def live_brief_write(self, brief):
        """Reserve the writer through the last mutation attributed to this brief."""
        with self.store.atomic_write_batch(expected=(OpenPhysicsError,)) as conn:
            self.store.require_live_brief(brief["id"], conn=conn)
            yield conn

    def _record_loop_refusal(self, target, key, loop, requests, *, stale):
        if key not in requests:
            _, _, retire = loop.takeover(key, stale)
            pending = {
                "id": uuid4().hex, "revision": target["revision"], "role_set": key,
                "history": loop.fingerprint, "core": sorted(loop.core or ()),
                "retires": sorted(retire),
                "side": "critic" if loop.members[key].critic else "author",
                "created_at": utc_now(), "status": "requested",
            }
            self.store.set_loop_request(target["id"], {**requests, key: pending})
        side = "Critic" if loop.members[key].critic else "author"
        return (f"The review loop on revision {target['revision']} of '{target['label']}' "
                f"cannot dispatch '{key}'. A person can allow this dispatch. "
                f"Wait for their decision or choose another {side}.")

    def prepare_loop_brief(self, conn, target, key, number):
        """Check the dispatch and prepare its payload in the brief's write transaction.

        A loop refusal returns its message so its attention item commits. All
        later refusals roll back the retirements and the use of the blessing.
        """
        decision = self._loop_decision(conn, target)
        loop, stale, requests = decision.loop, decision.stale, decision.requests
        if key not in loop.grants or key not in loop.members:
            raise ValidationError(f"Role set {key!r} is no longer staffed.")
        member = loop.members[key]
        pending = requests.get(key)
        authorized = pending and pending["status"] == "allowed"
        side = "critic" if member.critic else "author"
        ordinary = decision.ordinary
        if member.reviewed and ordinary.state == "settled":
            if target["state"] in {"completed", "blocked"}:
                raise ValidationError("This review loop is settled. Resume the target to continue it.")
            raise ValidationError("This review loop has nothing left to dispatch on this revision.")

        retire = stale.copy() if member.critic else set()
        expected = loop.next_round(key) if member.reviewed else None
        keep = None
        if authorized:
            expected, keep, retire = loop.takeover(key, stale)
        own_slot, other = loop.occupied_slot(key, number, retire)
        reusing = own_slot is not None and blessing(own_slot) is not None

        if key in decision.changed_allowances or (
            not authorized and not reusing and loop.changes_loop(key, ordinary)
        ):
            return BriefWrite(refusal=self._record_loop_refusal(target, key, loop, requests, stale=stale))
        if other:
            raise ValidationError(
                f"The review loop has an open brief '{other['id']}' for '{other['role_set']}'. "
                "Await its report or have a fresh subagent read that brief."
            )
        if member.reviewed:
            if own_slot:
                expected = own_slot["round"]
            elif not authorized and ordinary.state == "fresh":
                expected = ordinary.round
            elif not authorized and stale:
                expected = max(n for _, n in loop.reported) + 1
            if (not authorized and not own_slot and ordinary.state != "fresh" and ordinary.side != side
                    and (loop.read_ids or any(loop.members[r["role_set"]].reviewed for r in loop.live_reports))):
                keys = ", ".join(ordinary.keys or sorted(loop.scores(ordinary.side)))
                if keys:
                    raise ValidationError(f"The review loop awaits the {ordinary.side} ({keys}).")
                raise ValidationError(f"Restaff this target with the {ordinary.side} the loop awaits.")
            if number != expected:
                raise ValidationError(f"Write the brief for '{key}' at round {expected} on this revision.")
            if needed := loop.tool_needed(key):
                article = "a critic" if member.critic else "an author"
                raise ValidationError(f"Restaff this target with {article} that can use {needed}.")

        prepared = BriefWrite(payload=loop.links(key))
        if retire:
            reason = ("A blessed dispatch replaced this brief." if authorized
                      else "A later review round superseded this brief.")
            self.store.abandon_open_briefs_in_conn(
                conn, target["id"], actor="system", now=utc_now(), reason=reason,
                eligible=lambda brief_id, _key, _number: brief_id in retire,
            )
            binding = self.store.resolve_active_brief_binding(subagent_session_id=None, conn=conn)
            if binding and binding[0] in retire and not self._serial_dispatch_enabled():
                prepared.warning = (f"Before an id-less fetch, end session '{binding[1]}' "
                                    "or have a person close its binding with POST /sessions/reap-binding.")
        if authorized:
            mark = {"id": pending["id"], "supersedes": sorted(loop.read_ids - {keep})}
            if keep in loop.read_ids:
                self.store.bless_pinned_brief(conn, keep, mark)
                prepared.reuse = loop.by_id[keep]
            else:
                prepared.payload["loop_blessing"] = mark
            self.store.set_loop_request(target["id"], None)
        elif reusing:
            prepared.payload["loop_blessing"] = blessing(own_slot)
        return prepared

    def bless_dispatch(self, target_id: str, *, refusal_id: str | None = None) -> dict:
        with self.store.atomic_write_batch(expected=(ValidationError,)) as conn:
            target = self.store.target_get(target_id, conn=conn)
            requests = self._loop_decision(conn, target).requests
            request = next((r for r in requests.values() if r["id"] == refusal_id), None)
            if request is None:
                saved = self.store.get_state_value(f"loop_dispatch.{target_id}", conn=conn) or {}
                known = refusal_id in saved.get(":expired", []) or any(
                    r["id"] == refusal_id for k, r in saved.items() if k != ":expired"
                )
                if known or (isinstance(refusal_id, str)
                             and self.store.has_dispatch_blessing(conn, target_id, refusal_id)):
                    raise ValidationError("This dispatch request has expired.")
                raise ValidationError("This dispatch request is unknown.")
            if request["status"] != "allowed":
                import getpass

                request = {**request, "status": "allowed"}
                self.store.set_loop_request(target_id, {**requests, request["role_set"]: request})
                self.store.log_dispatch_blessing(conn, target, request, getpass.getuser())
            return {"ok": True, "refusal_id": request["id"], "role_set": request["role_set"],
                    "revision": request["revision"]}

    def _loop_round_split(self, target_id: str, *, warnings=None):
        with self.store.read_transaction() as conn:
            loop = self._review_history(conn, self.store.target_get(target_id, conn=conn))
        return self._split_history(loop, target_id, warnings)

    def _split_history(self, loop, target_id, warnings=None):
        latest, critics = {}, {}
        for r in loop.live_reports:
            key, number = r["role_set"], r["round"]
            if number is not None:
                latest[key] = max(number, latest.get(key, number))
                critics[key] = loop.members[key].critic
        if warnings is not None:
            for key in sorted({r["role_set"] for r in loop.reports} - loop.members.keys()):
                message = (f"Target '{target_id}' has a report under role-set key "
                           f"'{key}' that no retained composition resolves; dropped "
                           "from the dispatch-state author/critic split.")
                warnings.append(message)
        return latest, critics

    def _loop_has_no_critic(
        self,
        loop_critic_flags: Mapping[str, bool],
        *,
        review_off: bool | None = None,
    ) -> bool:
        """Whether the loop's author holds no role a Critic reviews.

        Read from the round split (:meth:`_loop_round_split`), which holds the
        loop's reports alone (:meth:`_loop_reports`): a history with a reviewed
        role set keeps only those, so a split whose authors are none of them
        reviewed (:meth:`_role_set_counts_as_reviewed`, the ``reviews``
        declarations, never the staffing) is a loop with no Critic. An author
        whose Critic is only not staffed is reviewed. A split with no author is
        a loop with no report yet, which this does not call critic-less. While
        Critic review is off (:meth:`_review_off`) every split with an author is
        a loop with no Critic, a Critic's reports among it or not.
        """
        authors = [key for key, is_critic in loop_critic_flags.items() if not is_critic]
        if not authors:
            return False
        if self._review_off(review_off):
            return True
        if len(authors) != len(loop_critic_flags):
            return False
        return not any(self._role_set_counts_as_reviewed(key) for key in authors)

    def _previous_closed_critic_round(
        self, target_id: str, critic_role_set: str, *, revision: int | None
    ) -> tuple[int, str] | None:
        """``(round, closed_at)`` of the Critic round before the latest closed one.

        A Critic round closes when its report lands, so the report rows are the
        round record. The newest closed round is what the present already
        reflects; the round before it is the baseline that says what the latest
        round moved. ``None`` until a second round has closed. Abandoned
        lineage is excluded, as in every other round read: a zombie's late
        report against a declared-dead dispatch is not a round that closed.
        """
        with self.store.read_transaction() as conn:
            target = self.store.target_get(target_id, conn=conn)
            if target["revision"] != revision:
                return None
            return self._review_history(conn, target, dispatch=True).previous_closed_critic_round()

    def _open_unapproved_progress(self, target_id, critic_role_set=None, *, revision=None, decision=None, conn=None):
        """Unapproved products now and their change since the preceding Critic round."""
        if decision is None:
            if critic_role_set is None:
                return {"count": None, "delta": None, "since_round": None}
            with self.store.read_transaction() as snapshot:
                target = self.store.target_get(target_id, conn=snapshot)
                return self._open_unapproved_progress(
                    target_id, revision=target["revision"], conn=snapshot,
                    decision=self._loop_decision(snapshot, target),
                )
        if decision.unapproved is None:
            return {"count": None, "delta": None, "since_round": None}
        count = len(decision.unapproved)
        previous = decision.loop.previous_closed_critic_round()
        if previous is None:
            return {"count": count, "delta": None, "since_round": None}
        round_number, closed_at = previous
        before = self.store.count_unapproved_products_as_of_round(
            target_id=target_id,
            critic_role_set="",
            verdict_threshold=self._config_verdict_threshold(),
            round=round_number,
            closed_at=closed_at,
            revision=revision, conn=conn,
        )
        return {
            "count": count,
            "delta": count - before,
            "since_round": round_number,
        }

    def _nothing_left_to_dispatch(self, target_id: str) -> bool:
        """Whether the loop's own report history names no next dispatch.

        The standalone read of the ``next_dispatch is None`` fact
        (:meth:`_loop_decision`) for the gate-side callers, which have no
        dispatch row in hand. ``dispatch_state`` computes the row's own
        ``next_dispatch`` and threads that answer in instead.
        """
        with self.store.read_transaction() as conn:
            target = self.store.target_get(target_id, conn=conn)
            return not self._loop_decision(conn, target).action.continues

    def _critic_role_set_for_author(self, author_key: str) -> str | None:
        """The running composition's Critic for ``author_key``, or ``None``.

        Names the critic of a loop whose critic has not reported yet, so the
        dispatch row can propose the review round the author's report earned.
        The candidates are the composed staff keys
        (:meth:`composed_role_set_keys` — the currently dispatchable set, since
        this is a dispatch proposal); the one it keeps is the critic paired with
        this author under :meth:`role_sets_same_loop`, the same predicate
        ``comm.write_brief`` admits the critic brief on. ``None`` when the author
        has no composed critic, or when a key no retained manifest resolves
        leaves the pairing undecidable.
        """
        try:
            for key in self.composed_role_set_keys():
                if (
                    key != author_key
                    and self._role_set_is_critic(key)
                    and self.role_sets_same_loop(author_key, key)
                ):
                    return key
        except UnresolvedRoleSetKey:
            return None
        return None

    def _smart_stat_delta_since_baseline(
        self,
        *,
        baseline_token: dict[str, Any] | str | None,
        current: dict[str, Any],
        warnings: list[str],
    ) -> dict[str, Any] | None:
        """Compact change-list when the supplied baseline token parses into a
        snapshot to diff the current state against."""
        if baseline_token is None:
            return None
        baseline = self._parse_snapshot_argument(baseline_token)
        if baseline is None:
            warnings.append("baseline unresolved: the supplied baseline token did not parse")
            return None
        normalized = self._normalize_state_snapshot(baseline)
        return {
            "source": "explicit_revision_token",
            "changes": self._compare_state_snapshots(normalized, current),
        }

    def _caller_needs_full_snapshot(
        self,
        *,
        session_id: str | None,
        brief_id: str | None,
    ) -> bool:
        """True the first time a given ``session_id`` is served a curated
        ``workflow.get_status`` snapshot, False thereafter. A ``/clear`` (or any
        fresh thread) yields a new ``session_id`` ⇒ unseen ⇒ a full snapshot
        rather than an incremental delta. Race-free and hook-independent: the
        marker is owned by this serve path on ``agent_sessions``
        (``mark_session_served_full_snapshot``), not by the identity hook.
        """
        _ = brief_id
        if session_id is None:
            return False
        return self.store.mark_session_served_full_snapshot(session_id)


    def _literature(self):
        capability = self.capabilities.get("literature")
        if capability is None:
            raise ProjectNotInitializedError("Literature capability not available")
        return capability

    def search_inspire(
        self,
        query: str,
        *,
        max_results: int | None = None,
        include_abstracts: bool | None = None,
        sort: str = "mostcited",
        max_authors: int | None = None,
    ) -> Any:
        return _run_coro_blocking(
            self._literature().search_inspire(
                query,
                max_results=max_results,
                include_abstracts=include_abstracts,
                sort=sort,
                max_authors=max_authors,
            )
        )

    def search_arxiv(
        self,
        query: str,
        *,
        category: str | None = None,
        max_results: int | None = None,
        include_abstracts: bool | None = None,
    ) -> Any:
        return _run_coro_blocking(
            self._literature().search_arxiv(
                query,
                category=category,
                max_results=max_results,
                include_abstracts=include_abstracts,
            )
        )

    def search_scholar(self, query: str, *, max_results: int | None = None) -> Any:
        return _run_coro_blocking(self._literature().search_scholar(query, max_results=max_results))

    def register_papers(self, papers: list[Mapping[str, Any]]) -> Any:
        return _run_coro_blocking(self._literature().register_papers(papers))

    def fetch_source(self, identifier: str) -> Any:
        return _run_coro_blocking(self._literature().fetch_source(identifier))

    def fetch_pdf(self, identifier: str) -> Any:
        return _run_coro_blocking(self._literature().fetch_pdf(identifier))

    def fetch_both(self, identifier: str) -> Any:
        return _run_coro_blocking(self._literature().fetch_both(identifier))

    def extract_pdf_text(self, path_or_identifier: str, *, max_pages: int | None = None) -> Any:
        return _run_coro_blocking(
            self._literature().extract_pdf_text(path_or_identifier, max_pages=max_pages)
        )

    def get_references(self, identifier: str, *, max_results: int | None = None) -> Any:
        return _run_coro_blocking(self._literature().get_references(identifier, max_results=max_results))

    def get_citations(self, identifier: str, *, max_results: int | None = None) -> Any:
        return _run_coro_blocking(self._literature().get_citations(identifier, max_results=max_results))

    def find_papers_citing_all(self, identifiers: list[str], *, max_results: int | None = None) -> Any:
        return _run_coro_blocking(
            self._literature().find_papers_citing_all(identifiers, max_results=max_results)
        )

    def find_papers_cited_by_all(self, identifiers: list[str], *, max_results: int | None = None) -> Any:
        return _run_coro_blocking(
            self._literature().find_papers_cited_by_all(identifiers, max_results=max_results)
        )

    def list_papers(
        self,
        *,
        tier: int | None = None,
        tag: str | None = None,
        author: str | None = None,
        year: int | None = None,
        limit: int | None = 100,
    ) -> Any:
        return _run_coro_blocking(
            self._literature().list_papers(tier=tier, tag=tag, author=author, year=year, limit=limit)
        )

    def get_paper(self, identifier: str) -> Any:
        return _run_coro_blocking(self._literature().get_paper(identifier))

    def update_paper(
        self,
        identifier: str,
        *,
        relevance: str | None = None,
        add_tags: list[str] | None = None,
        remove_tags: list[str] | None = None,
        set_tier: int | None = None,
        set_build_policy: str | None = None,
    ) -> Any:
        return _run_coro_blocking(
            self._literature().update_paper(
                identifier,
                relevance=relevance,
                add_tags=add_tags,
                remove_tags=remove_tags,
                set_tier=set_tier,
                set_build_policy=set_build_policy,
            )
        )

    def resolve_equation(
        self,
        paper_key: str,
        *,
        label: str | None = None,
        file_line: str | None = None,
        auto_promote: bool = False,
    ) -> Any:
        return _run_coro_blocking(
            self._literature().resolve_equation(
                paper_key, label=label, file_line=file_line, auto_promote=auto_promote
            )
        )

    def check_literature_consistency(self, *, check_inspire: bool = False) -> Any:
        return _run_coro_blocking(self._literature().check_literature_consistency(check_inspire=check_inspire))

    def get_node_full(self, label: str) -> Any:
        return self.store.get_node_full(label)

    def browse_nodes(
        self,
        status: str | None = None,
        flagged: bool | None = None,
        tag: str | None = None,
        limit: int | None = None,
        sort_by: str = "label",
        target: str | None = None,
        from_draft: str | None = None,
    ) -> list[dict[str, Any]]:
        """Filtered browse over the stable graph — the ``GET /nodes`` surface.

        Every filter is optional and they compose. ``status`` and ``flagged``
        drive status/flag browsing, ``tag`` narrows to one tag, ``target``
        (label or id) narrows to the nodes produced for one workflow target,
        ``from_draft`` narrows to the stable nodes one draft handle resolved
        into, and ``sort_by='updated_at'`` (or ``'created_at'``) with a
        ``limit`` gives the "recent nodes" view; ``sort_by='label'`` is the
        default ascending order. Prenodes are never included: status filters
        operate on stable graph nodes and prenode discovery is
        ``GET /prenode-queue``.
        """
        stable_statuses = [item for item in NODE_STATUS.members if item != "prenode"]
        if status is not None and status not in stable_statuses:
            # The queue pointer answers `status=prenode` — a valid status this
            # surface deliberately does not serve. For any other bad value it
            # would be a non-sequitur, so that case gets the plain enumeration.
            if status == "prenode":
                raise ValidationError(
                    "status='prenode' is not served here; prenode discovery is "
                    "GET /prenode-queue."
                )
            raise ValidationError(f"status must be one of {stable_statuses}")
        if sort_by not in {"label", "updated_at", "created_at"}:
            raise ValidationError(
                "sort_by must be 'label', 'updated_at', or 'created_at'"
            )
        if limit is not None and limit < 0:
            raise ValidationError("limit must be non-negative")

        nodes = [node for node in self.store.list_nodes() if node.status != "prenode"]
        if status is not None:
            nodes = [node for node in nodes if node.status == status]
        if flagged is not None:
            nodes = [node for node in nodes if node.flagged is flagged]
        if tag is not None:
            nodes = [node for node in nodes if tag in node.tags]
        if target is not None:
            # Through the shared label/id chokepoint, so an unknown target is a
            # typed refusal naming the caller's own reference rather than an
            # empty list indistinguishable from a target that produced nothing.
            target_id = self.resolve_target(target)
            nodes = [node for node in nodes if node.target_id == target_id]
        if from_draft is not None:
            resolved = set(self.store.draft_resolution_labels(from_draft))
            nodes = [node for node in nodes if node.label in resolved]
        if sort_by == "label":
            nodes.sort(key=lambda item: item.label)
        else:
            # Recency views read newest first; the label breaks timestamp ties
            # so equal-timestamp rows keep a stable order across calls.
            nodes.sort(key=lambda item: (getattr(item, sort_by), item.label), reverse=True)
        if limit is not None:
            nodes = nodes[:limit]
        return [self._node_summary(node) for node in nodes]

    def list_flagged_node_labels(self) -> list[str]:
        """Labels of currently-flagged stable nodes, for the targets board's
        suggested-node warning. Labels only, where ``browse_nodes`` returns
        rows; prenodes are excluded on both."""
        return self.store.flagged_node_labels()

    @staticmethod
    def _content_preview(content: str) -> str:
        """Statement excerpt for the graph viewer's workbench dependency cards:
        460 chars max, truncated at a word boundary with an ellipsis."""
        text = (content or "").strip()
        if len(text) > 460:
            text = text[:460].rsplit(" ", 1)[0] + " …"
        return text

    def get_full_graph(self) -> Any:
        snapshot = self.store.get_graph_view_snapshot()
        layout = snapshot["layout"]
        hierarchy = derive_graph_hierarchy(snapshot)
        # Derived Stage staleness, read in the same snapshot as the rows it is
        # derived from, so the marker and the products it names cannot disagree.
        # Resolved drafts only: an open or abandoned Stage has no products for
        # its narrative to have drifted from.
        stage_staleness = snapshot.get("stage_staleness") or {}
        draft_context: dict[str, dict[str, Any]] = {}
        for draft in snapshot["drafts"]:
            context = {
                "draft_handle": draft.draft_handle,
                "draft_resolution_state": draft.resolution_state,
                "draft_target_labels": list(draft.target_labels),
            }
            if draft.resolution_state == "resolved":
                drift = stage_staleness.get(draft.draft_handle) or {}
                context["stale"] = bool(drift.get("stale"))
                context["stale_products"] = [
                    dict(product) for product in drift.get("stale_products") or []
                ]
            labels = [
                draft.origin_label,
                *draft.target_labels,
            ]
            for label in labels:
                if label:
                    draft_context.setdefault(label, context)
        # One query for the whole graph, read inside the snapshot transaction so
        # the outline and the node rows cannot disagree: the viewer marks a
        # subject with a proposal waiting, on stable nodes and prenode rows alike.
        pending_proposals = snapshot.get("pending_proposals") or {}
        nodes = []
        for node in snapshot["nodes"]:
            payload = {
                "label": node.label,
                "description": node.description,
                "status": node.status,
                "review_state": node.review_state,
                "flagged": node.flagged,
                "flag_reason": node.flag_reason,
                "flag_source": node.flag_source,
                "flag_source_label": node.flag_source_label,
                "flag_inherited_from": node.flag_inherited_from,
                "uid": node.uid,
                "dependencies": list(node.dependencies),
                "tags": list(node.tags),
                "created_at": node.created_at,
                "updated_at": node.updated_at,
                "paper_references": list(node.paper_references),
                "target_id": node.target_id,
                "content_preview": self._content_preview(node.content),
                "pending_proposals": pending_proposals.get(node.label, []),
                "x": layout.get(node.label, {}).get("x"),
                "y": layout.get(node.label, {}).get("y"),
            }
            context = draft_context.get(node.label)
            if context is not None:
                payload.update(context)
            nodes.append(payload)
        edges = [
            {"label": node["label"], "depends_on": dependency}
            for node in nodes
            for dependency in node.get("dependencies", [])
        ]
        targets = [
            {
                "id": target["id"],
                "label": target["label"],
                "state": target["state"],
                "deliverables": list(target.get("deliverables") or []),
                "stageCount": len(target.get("suggested_stages") or []),
            }
            for target in snapshot["targets"]
        ]
        return {
            "nodes": nodes,
            "edges": edges,
            "hierarchy": hierarchy,
            "targets": targets,
        }

    def save_node_layouts(self, positions: list[dict[str, Any]]) -> Any:
        return self.store.save_node_layouts(positions)

    def get_graph_fold_state(self) -> Any:
        """The graph viewer's frozen fold state (strands, lanes, leans),
        persisted as an opaque blob; the webview owns its schema."""
        return {"fold_state": self.store.get_state_value(GRAPH_FOLD_STATE_KEY)}

    def save_graph_fold_state(self, fold_state: Any) -> Any:
        self.store.set_state_value(
            GRAPH_FOLD_STATE_KEY, fold_state, source="extension"
        )
        return {"saved": True}

    def get_node(self, label: str) -> Any:
        return self.store.get_node(label)

    def get_graph_statistics(self) -> Any:
        stats = _json_safe(self.navigation.compute_graph_statistics())
        nodes = self.store.list_nodes()
        stable_nodes = [node for node in nodes if node.status != "prenode"]
        downstream = {node.label: [] for node in stable_nodes}
        for node in stable_nodes:
            for dep in node.dependencies:
                if dep in downstream:
                    downstream[dep].append(node.label)
        orphan_count = sum(1 for node in stable_nodes if not node.dependencies and not downstream.get(node.label))
        longest_chain = self._longest_chain_length(stable_nodes)
        verification = len(self.navigation.get_frontier(kind="verification"))
        review_blockers = len(self.navigation.get_frontier(kind="review_blockers"))
        pending_closure = len(self.navigation.get_frontier(kind="pending_closure"))
        prenode_frontier = len(self.store.list_drafts(include_resolved=False))
        last_modified = max((node.updated_at for node in nodes), default=None)
        stats.update(
            {
                "orphans": orphan_count,
                "longest_chain_length": longest_chain,
                "verification_frontier_size": verification,
                "pending_closure_size": pending_closure,
                "review_blocker_size": review_blockers,
                "prenode_frontier_size": prenode_frontier,
                "last_modified": last_modified,
            }
        )
        return stats

    def _longest_chain_length(self, nodes: list[Any]) -> int:
        node_map = {node.label: node for node in nodes}
        memo: dict[str, int] = {}

        def depth(label: str, stack: tuple[str, ...]) -> int:
            if label in memo:
                return memo[label]
            if label in stack:
                return 1
            node = node_map[label]
            if not node.dependencies:
                memo[label] = 1
                return 1
            memo[label] = 1 + max(depth(dep, (*stack, label)) for dep in node.dependencies if dep in node_map)
            return memo[label]

        return max((depth(node.label, ()) for node in nodes), default=0)

    def get_session_diff(self, *, session_id: str | None = None, since_time: str | None = None) -> Any:
        self.sync_transcripts()
        if session_id is not None:
            return self.store.get_session_diff(session_id)
        if since_time is not None:
            return self.store.get_diff_since(since_time)
        raise ValidationError("session_id or since_time is required")

    def list_sessions(self, limit: int = 20) -> Any:
        self.sync_transcripts()
        return self._owned_session_rows(limit=limit)

    @staticmethod
    def _stored_session_ids(sessions: Iterable[Any]) -> set[str]:
        """Every id under which these observed sessions may hold stored rows.

        Session records and turns are keyed by ``attribution_identity()``: the
        harness's per-subagent id where the transcript carries one distinct from
        the session's own, the raw ``session_id`` otherwise. Both ids go in the
        set, so a row written under an earlier keying still resolves. On the
        shipped adapters the two coincide — a Claude Code sidechain parses under
        its own ``agentId`` and names the parent thread in
        ``parent_session_id``, and a Codex subagent owns its session id — so the
        raw ids widen nothing today.
        """
        observed = list(sessions)
        return {session.attribution_identity() for session in observed} | {
            session.session_id for session in observed
        }

    def _observed_session_ids(self) -> set[str]:
        """:meth:`_stored_session_ids` over every currently observed session."""

        return self._stored_session_ids(self.transcripts.observe_sessions())

    @staticmethod
    def _sessions_by_stored_id(
        sessions: Iterable[Any], *, wanted: set[str]
    ) -> dict[str, Any]:
        """Map each wanted stored id to the observed session that owns it.

        The identity pass runs first and the raw-id pass only fills gaps. On
        the shipped adapters a session's raw ``session_id`` and its
        ``attribution_identity()`` now coincide (a Claude sidechain parses
        under its own bare agent id), so the raw pass widens nothing today;
        it remains for rows written under an earlier keying.
        """
        observed = list(sessions)
        by_id = {
            session.attribution_identity(): session
            for session in observed
            if session.attribution_identity() in wanted
        }
        for session in observed:
            if session.session_id in wanted:
                by_id.setdefault(session.session_id, session)
        return by_id

    def _owned_session_rows(self, *, limit: int) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        eligible_ids = set()
        if self._transcript_reading_enabled():
            eligible_ids = self._observed_session_ids()
        visible: list[dict[str, Any]] = []
        # Filter before applying the public limit. Any number of stored rows
        # of sessions no longer observed (another project's rows an earlier
        # release stored, a session moved out of the project) may be present
        # and must not crowd older accepted/boundary-owned rows out of the
        # result.
        for stored in self.store.list_sessions(limit=None):
            row = dict(stored)
            has_boundary_state = bool(row.pop("_has_boundary_state", False))
            if row.get("transcript_path") and row["session_id"] not in eligible_ids:
                if not has_boundary_state:
                    continue
                row["provider"] = None
                row["model"] = None
                row["transcript_path"] = None
                row["change_count"] = 0
                row["created_count"] = 0
                row["target_counts"] = {}
                row["attribution_status"] = "unattributed"
                if row.get("role_attribution_confidence") != "certain":
                    row["session_kind"] = "unknown"
                    row["role_attribution"] = None
                    row["role_attribution_confidence"] = "unattributed"
            visible.append(row)
            if len(visible) >= limit:
                break
        return visible

    # --- Sharing: origins, checkpoints, drafts ----------------------------
    #
    # The daemon's sharing routes and the MCP `share.*` tools answer from the
    # same surface (`sharing_surface.py`), which defines their payloads.

    def sharing_origins(self) -> list[dict[str, Any]]:
        return self.sharing.origins()

    def sharing_checkpoints(self, origin_id: str) -> dict[str, Any]:
        return self.sharing.checkpoints(origin_id)

    def sharing_checkpoint(self, origin_id: str, checkpoint_id: str) -> dict[str, Any]:
        return self.sharing.checkpoint(origin_id, checkpoint_id)

    def sharing_contents(
        self, origin_id: str, checkpoint_id: str, *, related: bool = True
    ) -> dict[str, Any]:
        return self.sharing.contents(origin_id, checkpoint_id, related=related)

    def sharing_workspace_unit(
        self, *, family: str, unit_id: str, member: str | None = None,
    ) -> dict[str, Any]:
        return self.sharing.workspace_unit(family=family, unit_id=unit_id, member=member)

    def sharing_push_attempts(self, origin_id: str) -> list[dict[str, Any]]:
        return self.sharing.push_attempts(origin_id)

    def sharing_unit(
        self, origin_id: str, checkpoint_id: str, *, family: str, unit_id: str,
        member: str | None = None,
    ) -> dict[str, Any]:
        return self.sharing.unit(
            origin_id, checkpoint_id, family=family, unit_id=unit_id, member=member
        )

    def sharing_draft(self, origin_id: str) -> dict[str, Any]:
        return self.sharing.draft(origin_id)

    def sharing_create_origin(
        self,
        *,
        folder: str,
        label: str,
        audience: str,
    ) -> dict[str, Any]:
        return self.sharing.create_origin(
            folder=folder, label=label, audience=audience
        )

    def sharing_attach_origin(self, *, folder: str) -> dict[str, Any]:
        return self.sharing.attach_origin(folder=folder)

    def sharing_rebind_origin(self, origin_id: str, *, folder: str) -> dict[str, Any]:
        return self.sharing.rebind_origin(origin_id, folder=folder)

    def sharing_detach_origin(self, origin_id: str) -> dict[str, Any]:
        return self.sharing.detach_origin(origin_id)

    def sharing_select_scope(
        self, origin_id: str, *, scope: Sequence[str]
    ) -> dict[str, Any]:
        return self.sharing.select_scope(origin_id, scope)

    def sharing_set_note(
        self,
        origin_id: str,
        checkpoint_id: str,
        *,
        collaborator_name: str,
        label: str | None = None,
        message: str | None = None,
    ) -> dict[str, Any]:
        """Edit a checkpoint's note, which only the daemon can write because no
        agent tool edits it."""
        return self.sharing.set_note(
            origin_id,
            checkpoint_id,
            collaborator_name=collaborator_name,
            label=label,
            message=message,
        )

    def sharing_diff(
        self, left: str, right: str, *, client_request_id: str | None = None
    ) -> dict[str, Any]:
        return self.sharing.diff(left, right, client_request_id=client_request_id)

    def sharing_progress(self, origin_id: str) -> dict[str, Any]:
        """The operation of the origin this daemon is running, as it last
        reported it, for the panels' and the CLI's poll. Lock-free, and
        ``{"active": False}`` before this process
        has run any sharing operation: the snapshot lives on the surface an
        operation builds, so a poll never builds one."""
        surface = self._sharing
        if surface is None:
            return {"active": False}
        return surface.progress(origin_id)

    # The operations are the daemon's. An
    # install takes the roster's write path and its validation without the
    # write, so a roster it brings is refused before anything is staged.

    def sharing_pull_preview(
        self,
        origin_id: str,
        *,
        checkpoint: str,
        revisit: bool = False,
        policy: str = "higher",
        prefer_source: str | None = None,
        client_request_id: str | None = None,
    ) -> dict[str, Any]:
        return self.sharing.pull_preview(
            origin_id,
            checkpoint=checkpoint,
            revisit=revisit,
            policy=policy,
            prefer_source=prefer_source,
            client_request_id=client_request_id,
        )

    def sharing_preview_choice(
        self, origin_id: str, operation: str, *, preview_id: str,
        choice_id: str | None = None, unit: UnitRef | None = None, published: bool = False,
    ) -> dict[str, Any]:
        return self.sharing.preview_choice(
            origin_id, operation, preview_id=preview_id,
            choice_id=choice_id, unit=unit, published=published,
        )

    def sharing_resolve_preview(
        self,
        origin_id: str,
        *,
        operation: str,
        preview_id: str,
        choices: Mapping[str, str],
        client_request_id: str | None = None,
    ) -> dict[str, Any]:
        return self.sharing.resolve(
            origin_id, operation, preview_id=preview_id, choices=choices,
            client_request_id=client_request_id,
        )

    def sharing_discard_preview(
        self, origin_id: str, *, operation: str, preview_id: str
    ) -> dict[str, Any]:
        return self.sharing.discard(origin_id, operation, preview_id=preview_id)

    def sharing_pull(
        self,
        origin_id: str,
        *,
        preview_id: str,
        choices: Mapping[str, str],
        load_modified: bool = False,
        client_request_id: str | None = None,
    ) -> dict[str, Any]:
        return self.sharing.apply(
            origin_id,
            "pull",
            preview_id=preview_id,
            choices=choices,
            set_roster=self.update_staff_setting,
            validate_roster=self.validate_staff_roster,
            load_modified=load_modified,
            client_request_id=client_request_id,
        )

    def sharing_move_base_preview(
        self,
        origin_id: str,
        *,
        checkpoint: str,
        policy: str = "higher",
        prefer_source: str | None = None,
        client_request_id: str | None = None,
    ) -> dict[str, Any]:
        return self.sharing.move_base_preview(
            origin_id,
            checkpoint=checkpoint,
            policy=policy,
            prefer_source=prefer_source,
            client_request_id=client_request_id,
        )

    def sharing_move_base(
        self,
        origin_id: str,
        *,
        preview_id: str,
        choices: Mapping[str, str],
        load_modified: bool = False,
        client_request_id: str | None = None,
    ) -> dict[str, Any]:
        return self.sharing.apply(
            origin_id,
            "move_base",
            preview_id=preview_id,
            choices=choices,
            set_roster=self.update_staff_setting,
            validate_roster=self.validate_staff_roster,
            load_modified=load_modified,
            client_request_id=client_request_id,
        )

    def sharing_push_preview(
        self,
        origin_id: str,
        *,
        collaborator_name: str,
        scope: Sequence[str] | None = None,
        label: str | None = None,
        message: str | None = None,
        client_request_id: str | None = None,
    ) -> dict[str, Any]:
        return self.sharing.push_preview(
            origin_id,
            collaborator_name=collaborator_name,
            scope=scope,
            label=label,
            message=message,
            client_request_id=client_request_id,
        )

    def sharing_push(
        self, origin_id: str, *, attempt_id: str, client_request_id: str | None = None
    ) -> dict[str, Any]:
        return self.sharing.push(
            origin_id, attempt_id=attempt_id, client_request_id=client_request_id
        )

    def sharing_restore_workspace(
        self,
        *,
        folder: str,
        checkpoint: str,
        load_modified: bool = False,
        client_request_id: str | None = None,
    ) -> dict[str, Any]:
        return self.sharing.restore_workspace(
            folder=folder,
            checkpoint=checkpoint,
            set_roster=self.update_staff_setting,
            validate_roster=self.validate_staff_roster,
            load_modified=load_modified,
            client_request_id=client_request_id,
        )

    def sharing_recover(self) -> dict[str, Any]:
        """The daemon-start recovery of an interrupted install and interrupted Pushes."""
        return self.sharing.recover(set_roster=self.update_staff_setting)

    def sharing_retry_install(self) -> dict[str, Any] | None:
        """The watcher's retry of a committed install left unfinished."""
        return self.sharing.retry_unfinished_install(set_roster=self.update_staff_setting)

    def sharing_discovery_pass(self) -> Any:
        """One pass of the discovery watcher."""
        return self.sharing.discovery_pass()

    def sharing_flush_seen(self) -> None:
        """Write the discovery watcher's unwritten folder reads, at a stop."""
        if self._sharing is not None:
            self._sharing.flush_seen()

    def list_session_delegations(self, session_id: str) -> Any:
        self.sync_transcripts()
        if not self._transcript_reading_enabled():
            return []
        if session_id not in self._observed_session_ids():
            return []
        return self.store.list_session_delegations(session_id)

    def list_session_turns(self, session_id: str) -> Any:
        self.sync_transcripts()
        if not self._transcript_reading_enabled():
            return []
        if session_id not in self._observed_session_ids():
            return []
        return self.store.list_session_turns(session_id)

    def get_turn_diff(self, turn_id: str) -> Any:
        self.sync_transcripts()
        return self.store.get_turn_diff(turn_id)

    def get_turn_status(self, session_id: str | None = None) -> dict[str, Any]:
        """Compact current-turn state for one session.

        Draws directly from the transcript watcher's observed-session
        cache (populated by ``sync_transcripts``). When ``session_id``
        is omitted, returns the most recently updated session if any.
        Returns ``{ok: false, errors: [...]}`` only when no transcript
        evidence is available for the requested session.

        ``session_id`` is matched — and echoed back — as the session's
        ``attribution_identity()``, which is the id the session readers serve —
        for a Claude sidechain, its own bare agent id (the parent thread sits
        in ``parent_session_id``).

        While transcript reading is switched off it reads nothing and answers
        ``ok: false``.
        """
        if not self._transcript_reading_enabled():
            return {"ok": False, "errors": [{"message": _TRANSCRIPT_READING_OFF_MESSAGE}]}
        self.sync_transcripts()
        try:
            sessions = list(self.transcripts.observe_sessions())
        except Exception as exc:
            return {
                "ok": False,
                "errors": [
                    {
                        "message": f"Transcript observation failed: {exc}",
                    }
                ],
            }

        session = None
        if session_id is not None:
            session = self._sessions_by_stored_id(
                sessions, wanted={session_id}
            ).get(session_id)
            if session is None:
                return {
                    "ok": False,
                    "errors": [
                        {
                            "field": "session_id",
                            "message": (
                                f"No observed transcript session matches "
                                f"session_id={session_id!r}."
                            ),
                        }
                    ],
                }
        else:
            session = max(
                sessions,
                key=lambda s: (s.updated_at is not None, s.updated_at),
                default=None,
            )
            if session is None:
                return {
                    "ok": False,
                    "errors": [
                        {
                            "message": "No transcript sessions have been observed yet.",
                        }
                    ],
                }

        current_turn = session.turns[-1] if session.turns else None
        return {
            "ok": True,
            "session_id": session.attribution_identity(),
            "provider": session.provider,
            "session_kind": session.session_kind,
            "role_attribution": session.role_attribution,
            "model": session.model,
            "updated_at": (
                session.updated_at.isoformat() if session.updated_at else None
            ),
            "current_turn": (
                None
                if current_turn is None
                else {
                    "turn_id": current_turn.turn_id,
                    "status": current_turn.status,
                    "tool_call_count": len(current_turn.tool_calls),
                    "started_at": (
                        current_turn.started_at.isoformat()
                        if current_turn.started_at
                        else None
                    ),
                    "completed_at": (
                        current_turn.completed_at.isoformat()
                        if current_turn.completed_at
                        else None
                    ),
                }
            ),
            "total_turns": len(session.turns),
        }

    def get_turn_log(
        self,
        session_id: str | None = None,
        turn_id: str | None = None,
    ) -> dict[str, Any]:
        """Transcript-derived turn log.

        With ``turn_id``: returns the single turn's tool-call list +
        role attribution from whichever session owns it.
        With ``session_id`` only: returns every turn in that session.
        With neither: returns the most recently updated session's
        turns.
        Returns ``{ok: false, errors: [...]}`` only when no transcript
        evidence matches.

        ``session_id`` is matched — and echoed back — as the session's
        ``attribution_identity()``, which is the id the session readers serve —
        for a Claude sidechain, its own bare agent id (the parent thread sits
        in ``parent_session_id``).

        While transcript reading is switched off it reads nothing and answers
        ``ok: false``.
        """
        if not self._transcript_reading_enabled():
            return {"ok": False, "errors": [{"message": _TRANSCRIPT_READING_OFF_MESSAGE}]}
        self.sync_transcripts()
        try:
            sessions = list(self.transcripts.observe_sessions())
        except Exception as exc:
            return {
                "ok": False,
                "errors": [
                    {"message": f"Transcript observation failed: {exc}"}
                ],
            }

        def _serialize_turn(turn: Any) -> dict[str, Any]:
            return {
                "turn_id": turn.turn_id,
                "status": turn.status,
                "started_at": (
                    turn.started_at.isoformat() if turn.started_at else None
                ),
                "completed_at": (
                    turn.completed_at.isoformat() if turn.completed_at else None
                ),
                "tool_calls": [
                    {
                        "call_id": call.call_id,
                        "name": call.name,
                        "tool_id": call.tool_id(),
                        "arguments": (
                            call.parsed_arguments
                            if isinstance(call.parsed_arguments, dict)
                            else None
                        ),
                    }
                    for call in turn.tool_calls
                ],
            }

        if turn_id is not None:
            for session in sessions:
                for turn in session.turns:
                    if turn.turn_id == turn_id:
                        return {
                            "ok": True,
                            "session_id": session.attribution_identity(),
                            "provider": session.provider,
                            "session_kind": session.session_kind,
                            "role_attribution": session.role_attribution,
                            "turns": [_serialize_turn(turn)],
                        }
            return {
                "ok": False,
                "errors": [
                    {
                        "field": "turn_id",
                        "message": f"No observed turn matches turn_id={turn_id!r}.",
                    }
                ],
            }

        session = None
        if session_id is not None:
            session = self._sessions_by_stored_id(
                sessions, wanted={session_id}
            ).get(session_id)
            if session is None:
                return {
                    "ok": False,
                    "errors": [
                        {
                            "field": "session_id",
                            "message": (
                                f"No observed transcript session matches "
                                f"session_id={session_id!r}."
                            ),
                        }
                    ],
                }
        else:
            session = max(
                sessions,
                key=lambda s: (s.updated_at is not None, s.updated_at),
                default=None,
            )
            if session is None:
                return {
                    "ok": False,
                    "errors": [
                        {"message": "No transcript sessions have been observed yet."}
                    ],
                }

        return {
            "ok": True,
            "session_id": session.attribution_identity(),
            "provider": session.provider,
            "session_kind": session.session_kind,
            "role_attribution": session.role_attribution,
            "turns": [_serialize_turn(turn) for turn in session.turns],
        }

    def get_diff_since(self, since_time: str) -> Any:
        self.sync_transcripts()
        return self.store.get_diff_since(since_time)

    def get_changes(
        self,
        *,
        limit: int | None = 100,
        operations: Sequence[str] | None = None,
        target_kinds: Sequence[str] | None = None,
        actors: Sequence[str] | None = None,
        since: str | None = None,
        until: str | None = None,
        group_by: str | None = None,
        collapse_cascades: bool = False,
    ) -> dict[str, Any]:
        """Return the filtered change log backing the activity pulse and audit view.

        Without ``collapse_cascades`` this returns the filtered-then-limited
        rows newest-first, one per row as stored.

        With ``collapse_cascades`` (the pulse path) it returns entries, and
        ``limit`` is the most entries answered: the newest ``5 × limit`` rows
        are read under the other filters, folded, and the first ``limit``
        entries answered (a ``limit`` of 0 or below answers none and reads
        nothing; ``None``, in process only, reads everything and cuts nothing).
        Four folds run, in order:

        1. ``_collapse_judgment_runs`` — the judgments one dispatch wrote fold
           into one ``judgment_run`` entry, any other judgment into an entry of
           its own, each taking in the rows its judgments' own transactions
           wrote;
        2. ``_collapse_propagation_cascades`` — each programmatic propagation
           cascade, marked by a per-transaction ``cascade_id``, into one entry
           anchored on its trigger;
        3. ``_collapse_prenode_productions`` — the nodes one draft was curated
           into, two or more, into one ``produce`` entry;
        4. ``_collapse_field_updates`` — the fields one edit of a node changed
           into one ``update`` entry.

        Where the call gives no other filter, each run among the entries
        answered counts all of its dispatch's judgments: those older than the
        rows read are read with their transactions and the folds run again.

        When ``group_by`` is ``target`` / ``session`` / ``time`` the
        result also carries a ``groups`` list — each
        ``{key, label, count, change_ids}`` — for the audit view's grouped
        presentation; ``time`` buckets by the hour. ``groups`` and
        ``counts_by_session`` count what ``changes`` holds. An ``operations``
        value outside the stored vocabulary is named in ``warnings`` alongside
        that vocabulary, so an unmatched filter never reads as an empty window.
        Attribution is *not* force-synced here: the pulse renders coarse rows
        immediately and refines in place on the attribution channel bump.
        """
        filters = dict(
            operations=operations,
            target_kinds=target_kinds,
            actors=actors,
            since=since,
            until=until,
        )
        if not collapse_cascades:
            changes = self.store.get_change_log(limit=limit, **filters)
            rows = [_json_safe(change) for change in changes]
        elif limit is not None and limit <= 0:
            rows = []
        else:
            read_limit = None if limit is None else _PULSE_ROWS_PER_ENTRY * limit
            changes = self.store.get_change_log(limit=read_limit, **filters)
            read = [_json_safe(change) for change in changes]
            rows = self._collapse_pulse_rows(read)
            if limit is not None:
                if all(value is None for value in filters.values()) and len(read) == read_limit:
                    rows = self._make_judgment_runs_whole(read, rows, limit)
                rows = rows[:limit]
        result: dict[str, Any] = {"changes": rows}
        # `operations` is the one filter whose vocabulary the schema leaves open
        # (`target_kind` and `actor` carry CHECK constraints), so an unrecognized
        # value narrows the read to nothing and reads back as "no such changes
        # exist" — it has to be named to the caller with the vocabulary.
        if operations:
            vocabulary = self.store.list_change_operations()
            unmatched = [op for op in operations if op not in vocabulary]
            if unmatched:
                # A falsy entry is one of them: the store drops it from the
                # membership set, and a set that empties out matches nothing.
                named = ", ".join(op or "''" for op in unmatched)
                result["warnings"] = [
                    f"Unmatched `operations` filter value(s): {named}. "
                    f"Stored operations: {', '.join(vocabulary) or 'none'}."
                ]
        # The burst hint: counts per attributed session over the same rows the
        # groups summarize. Unattributed rows carry no session and are not a
        # burst signal, so they contribute no key — and a fully-unattributed
        # window renders no line at all.
        by_session: dict[str, int] = {}
        for row in rows:
            sid = row.get("session_id")
            if sid:
                by_session[sid] = by_session.get(sid, 0) + 1
        result["counts_by_session"] = by_session
        if group_by is not None:
            result["group_by"] = group_by
            result["groups"] = self._group_changes(rows, group_by)
        return result

    def _collapse_pulse_rows(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The pulse's four folds, in order, over rows read newest first."""
        rows = self._collapse_judgment_runs(rows)
        rows = self._collapse_propagation_cascades(rows)
        rows = self._collapse_prenode_productions(rows)
        return self._collapse_field_updates(rows)

    def _make_judgment_runs_whole(
        self,
        read: list[dict[str, Any]],
        entries: list[dict[str, Any]],
        limit: int,
    ) -> list[dict[str, Any]]:
        """Fold into each run among the first ``limit`` entries the judgments
        its dispatch wrote before the oldest row read.

        Their transactions are read with them. A transaction the oldest row
        read cut already stands in the rows read, so the rows are joined by id
        and every fold runs again over them, and no row stands twice.
        """
        sessions = [
            entry["run_session"]
            for entry in entries[:limit]
            if entry.get("operation") == "judgment_run" and entry.get("run_session")
        ]
        if not sessions or not read:
            return entries
        oldest = min(int(row["change_id"]) for row in read)
        older = self.store.judgment_transactions_before(
            session_ids=sessions, before_change_id=oldest
        )
        if not older:
            return entries
        by_id = {int(row["change_id"]): row for row in read}
        for change in older:
            row = _json_safe(change)
            by_id.setdefault(int(row["change_id"]), row)
        joined = [by_id[change_id] for change_id in sorted(by_id, reverse=True)]
        return self._collapse_pulse_rows(joined)

    # What a judgment row judged, by its operation: the kind of a run's item.
    _JUDGMENT_ITEM_KINDS = {
        "judge_node": "node",
        "judge_prenode": "prenode",
        "judge_file": "file",
        "judge_target_completion": "target_completion",
    }

    def _collapse_judgment_runs(
        self, rows: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Fold judgments into ``judgment_run`` entries.

        The judgment rows of a dispatch's session — a session a brief is bound
        to, the binding open or ended — fold into one entry in the slot of the
        session's newest judgment; rows of other sessions between them do not
        split it. Every other judgment row is an entry of its own. The rows of
        each judgment's transaction (:func:`judgment_transaction`) go into its
        entry and stand nowhere else; the session's other rows keep their own.
        """
        judgments = [row for row in rows if row.get("operation") in JUDGMENT_OPERATIONS]
        if not judgments:
            return rows
        by_id = {int(row["change_id"]): row for row in rows}
        dispatched = self.store.sessions_with_bound_brief(
            [row["session_id"] for row in judgments if row.get("session_id")]
        )
        transactions: dict[int, list[Mapping[str, Any]]] = {}
        taken: set[int] = set()
        for judgment in judgments:
            members = judgment_transaction(judgment, by_id)
            transactions[int(judgment["change_id"])] = members
            taken.update(int(member["change_id"]) for member in members)

        def entry_key(judgment: Mapping[str, Any]) -> tuple[str, Any]:
            session = judgment.get("session_id")
            if session and session in dispatched:
                return ("run", session)
            return ("lone", int(judgment["change_id"]))

        groups: dict[tuple[str, Any], list[dict[str, Any]]] = {}
        for judgment in judgments:
            groups.setdefault(entry_key(judgment), []).append(judgment)
        out: list[dict[str, Any]] = []
        placed: set[tuple[str, Any]] = set()
        for row in rows:
            if int(row["change_id"]) in taken:
                continue
            if row.get("operation") not in JUDGMENT_OPERATIONS:
                out.append(row)
                continue
            key = entry_key(row)
            if key in placed:
                continue
            placed.add(key)
            out.append(
                self._judgment_entry(
                    groups[key],
                    transactions,
                    run_session=key[1] if key[0] == "run" else None,
                )
            )
        return out

    def _judgment_entry(
        self,
        judgments: list[dict[str, Any]],
        transactions: Mapping[int, list[Mapping[str, Any]]],
        *,
        run_session: str | None,
    ) -> dict[str, Any]:
        """One ``judgment_run`` entry over ``judgments`` and their transactions.

        One item for each thing judged, in the order first judged: a node or a
        draft is known by its id, which a rename keeps, a target completion by
        its target's, a file by its path. The item's latest judgment gives its
        label and verdict. Its ``effect`` is what all of its judgments in the
        entry left of it, read over their rows in order: ``flagged`` where the
        last flag or clearing among them is a flag; else ``verified`` where a
        promotion of any of the entry's judgments names the node; else
        ``reviewed`` where one of them is a review pass; else ``recorded``.
        ``cleared_flag`` holds where the last flag or clearing is a clearing.
        """
        ordered = sorted(
            judgments, key=lambda row: (str(row.get("created_at") or ""), int(row["change_id"]))
        )
        oldest, newest = ordered[0], ordered[-1]
        deciding: dict[tuple[str, str, Any], dict[str, Any]] = {}
        item_rows: dict[tuple[str, str, Any], list[Mapping[str, Any]]] = {}
        for judgment in ordered:
            kind = self._JUDGMENT_ITEM_KINDS[judgment["operation"]]
            subject = judgment.get("target_id")
            key = (
                (kind, "id", subject)
                if subject is not None
                else (kind, "label", judgment.get("node_label_snapshot"))
            )
            # Assigning a key already present keeps its place, the first
            # judgment's, and takes the later judgment as its value.
            deciding[key] = judgment
            item_rows.setdefault(key, []).extend(
                transactions.get(int(judgment["change_id"]), [])
            )
        verified: set[Any] = set()
        for judgment in ordered:
            for member in transactions.get(int(judgment["change_id"]), []):
                if member.get("operation") == "verify":
                    verified.add(member.get("target_id") or member.get("node_label_snapshot"))
        items: list[dict[str, Any]] = []
        judged_nodes: set[Any] = set()
        for key, judgment in deciding.items():
            kind = key[0]
            operations = [member.get("operation") for member in item_rows[key]]
            flag_moves = [op for op in operations if op in {"flag", "unflag"}]
            last_flag_move = flag_moves[-1] if flag_moves else None
            if kind == "target_completion":
                label = judgment.get("target_label_snapshot")
                ref = judgment.get("target_id")
            else:
                label = judgment.get("node_label_snapshot")
                ref = None if kind == "file" else label
            if kind == "node":
                judged_nodes.add(judgment.get("target_id"))
            if last_flag_move == "flag":
                effect = "flagged"
            elif kind == "node" and judgment.get("target_id") in verified:
                effect = "verified"
            elif "review_pass" in operations:
                effect = "reviewed"
            else:
                effect = "recorded"
            items.append(
                {
                    "kind": kind,
                    "label": label,
                    "ref": ref,
                    "verdict": judgment.get("new_value"),
                    "effect": effect,
                    "cleared_flag": last_flag_move == "unflag",
                }
            )
        entry = {
            **newest,
            "change_id": oldest["change_id"],
            "operation": "judgment_run",
            "cascade_id": None,
            "cascade_anchor_label": None,
            "field": None,
            "old_value": None,
            "new_value": None,
            "reason": None,
            "run_session": run_session,
            "run_items": items,
            "run_verified_downstream": len(verified - judged_nodes),
        }
        if run_session is not None:
            entry.update(
                {
                    "target_kind": "node",
                    "target_id": None,
                    "node_id": None,
                    "node_label_snapshot": None,
                    "target_label_snapshot": None,
                    "turn_id": None,
                }
            )
        return entry

    # A cascade groups rows from one trigger, but a flag-clear mixes ``unflag`` +
    # ``verify`` rows; the triggering kind wins by priority (higher = dominant).
    _CASCADE_KIND_RANK = {
        "delete": 5, "modify": 4, "flag": 3, "unverify": 2, "unflag": 1, "verify": 0,
    }

    @staticmethod
    def _structured_cascade_kind(row: dict[str, Any]) -> str | None:
        if row.get("operation") not in FLAG_CASCADE_OPERATIONS:
            return None
        cause = flag_cascade_payload(row.get("new_value")).get("cause")
        if not isinstance(cause, str):
            return None
        return {"flag": "flag", "clear": "unflag", "sweep": "unflag",
                "dependency": "modify", "delete": "delete"}.get(cause)

    @staticmethod
    def _cascade_kind(row: dict[str, Any]) -> str | None:
        """Classify a row without structured cause from its operation and audit markers."""
        operation = row.get("operation")
        if operation == "verify":
            return "verify"
        if operation in {"unflag", "unflag_cascade"}:
            return "unflag"
        if deleted_dependency_label(row) is not None:
            return "delete"
        marker = ""
        if operation in {"unverify", "clear_review_pass", "flag_cascade"} or (
            operation == "update" and row.get("field") == "dependencies"
        ):
            marker = row.get("reason") or ""
        elif operation in {"flag", "reflag"} and row.get("actor") == "system":
            marker = row.get("new_value") or ""
        for prefix, kind in (
            ("upstream modified:", "modify"), ("upstream deleted:", "delete"),
            ("upstream no longer verified:", "unverify"),
        ):
            if marker.startswith(prefix):
                return kind
        return "flag" if operation in {"flag", "reflag", "flag_cascade"} else None

    def _collapse_propagation_cascades(
        self, rows: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Collapse each programmatic propagation cascade into one entry
        anchored on its triggering node.

        A single origin action fans consequences across a dependency subtree —
        flag / invalidate / delete / promote / unflag — each consequence row
        stamped by the origin with the same per-transaction ``cascade_id`` and the
        trigger's ``cascade_anchor_label``. Those rows fold into a single cascade
        entry (``operation='cascade'``) listing the affected nodes; origin events
        and every other row (no ``cascade_id``) pass through unchanged, so
        genuinely distinct events keep their own row. Order (newest first) is
        preserved — each cascade takes the slot of its newest row.

        The id is minted per triggering operation, so distinct cascades never
        merge (even same-source within one second) and a delete cascade still
        collapses on its snapshotted anchor label though the anchor node is gone.
        A flag-clear cascade mixes ``unflag`` + ``verify`` rows under one id; the
        group's kind is the dominant trigger by ``_CASCADE_KIND_RANK``.
        """
        out: list[dict[str, Any]] = []
        entries: dict[str, dict[str, Any]] = {}
        structured: dict[str, str] = {}
        for row in rows:
            cascade_id = row.get("cascade_id")
            if cascade_id is None:
                out.append(row)
                continue
            entry = entries.get(cascade_id)
            if entry is None:
                entry = {
                    **row,
                    "operation": "cascade",
                    "node_id": None,
                    "node_label_snapshot": row.get("cascade_anchor_label"),
                    "actor": "system",
                    "field": None,
                    "old_value": None,
                    "new_value": None,
                    "reason": None,
                    "attribution_status": "certain",
                    "cascade_kind": None,
                    "cascade_affected": [],
                }
                entries[cascade_id] = entry
                out.append(entry)
            row_kind = self._cascade_kind(row)
            if row_kind is not None:
                current = entry["cascade_kind"]
                if current is None or self._CASCADE_KIND_RANK[row_kind] > self._CASCADE_KIND_RANK[current]:
                    entry["cascade_kind"] = row_kind
            explicit = self._structured_cascade_kind(row)
            if explicit is not None:
                structured[cascade_id] = explicit
            if row.get("operation") in FLAG_CASCADE_OPERATIONS:
                # Anchored on the trigger; the nodes it affected are its members.
                labels = [member.get("label") for member in flag_cascade_members(row.get("new_value"))]
            else:
                labels = [row.get("node_label_snapshot")]
            for label in labels:
                if label is not None and label not in entry["cascade_affected"]:
                    entry["cascade_affected"].append(label)
        for cascade_id, entry in entries.items():
            if cascade_id in structured:
                entry["cascade_kind"] = structured[cascade_id]
            entry["cascade_affected_count"] = len(entry["cascade_affected"])
        return out

    @staticmethod
    def _prenode_display_label(draft_handle: str) -> str:
        """The bare prenode label for display, dropping the ``draft:`` prefix."""
        prefix = "draft:"
        return draft_handle[len(prefix):] if draft_handle.startswith(prefix) else draft_handle

    def _collapse_prenode_productions(
        self, rows: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Collapse a prenode's 1:N node production into one entry anchored
        on the originating prenode.

        Curating one prenode can mint several nodes — each a ``create`` row, and
        (unlike a propagation cascade) possibly across several tool calls, so they
        need not share one transaction. Group the produced-node ``create`` rows by
        their originating prenode (``draft_resolution_targets``) and fold groups of
        ≥2 into one "N nodes produced from prenode «X»" entry; single-node
        productions and non-prenode creates pass through. N is the count present in
        the window, so it accrues as nodes land — the pulse re-derives on each
        fetch. Cascade entries (already-collapsed, ``operation='cascade'``) and all
        non-create rows are untouched.
        """
        create_ids = [
            int(r["node_id"])
            for r in rows
            if r.get("operation") == "create" and r.get("node_id") is not None
        ]
        if not create_ids:
            return rows
        origins = self.store.draft_origins_for_nodes(create_ids)  # node_id -> draft_handle
        counts: dict[str, int] = {}
        for handle in origins.values():
            counts[handle] = counts.get(handle, 0) + 1
        multi = {handle for handle, count in counts.items() if count >= 2}
        if not multi:
            return rows
        out: list[dict[str, Any]] = []
        entries: dict[str, dict[str, Any]] = {}
        for row in rows:
            node_id = row.get("node_id")
            handle = (
                origins.get(int(node_id))
                if row.get("operation") == "create" and node_id is not None
                else None
            )
            if handle is None or handle not in multi:
                out.append(row)
                continue
            entry = entries.get(handle)
            if entry is None:
                entry = {
                    **row,
                    "operation": "cascade",
                    "node_id": None,
                    "node_label_snapshot": self._prenode_display_label(handle),
                    "actor": "system",
                    "field": None,
                    "old_value": None,
                    "new_value": None,
                    "reason": None,
                    "attribution_status": "certain",
                    "cascade_kind": "produce",
                    "cascade_affected": [],
                }
                entries[handle] = entry
                out.append(entry)
            label = row.get("node_label_snapshot")
            if label is not None and label not in entry["cascade_affected"]:
                entry["cascade_affected"].append(label)
        for entry in entries.values():
            entry["cascade_affected_count"] = len(entry["cascade_affected"])
        return out

    def _collapse_field_updates(
        self, rows: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Collapse a single multi-field edit into one row.

        A node/prenode update that changes K fields writes one ``update``
        change_log row per field, all in one transaction, so one edit reads as K
        "updated «X» (field)" rows. Fold rows sharing ``(node_id, created_at)``
        into a single "updated «X» (field, field, …)" entry carrying
        ``updated_fields``; single-field updates and every non-update row pass
        through unchanged. This is same-node, same-transaction — no source marker
        or join, unlike the cascade/production passes.
        """
        counts: dict[tuple[Any, str], int] = {}
        for row in rows:
            if row.get("operation") == "update" and row.get("node_id") is not None:
                key = (row["node_id"], row["created_at"])
                counts[key] = counts.get(key, 0) + 1
        multi = {key for key, count in counts.items() if count >= 2}
        if not multi:
            return rows
        out: list[dict[str, Any]] = []
        entries: dict[tuple[Any, str], dict[str, Any]] = {}
        for row in rows:
            key = (
                (row["node_id"], row["created_at"])
                if row.get("operation") == "update" and row.get("node_id") is not None
                else None
            )
            if key is None or key not in multi:
                out.append(row)
                continue
            entry = entries.get(key)
            if entry is None:
                entry = {
                    **row,
                    "field": None,
                    "old_value": None,
                    "new_value": None,
                    "updated_fields": [],
                }
                entries[key] = entry
                out.append(entry)
            field = row.get("field")
            if field is not None and field not in entry["updated_fields"]:
                entry["updated_fields"].append(field)
        for entry in entries.values():
            entry["updated_fields"].sort()
        return out

    def _group_changes(
        self, rows: list[dict[str, Any]], group_by: str
    ) -> list[dict[str, Any]]:
        if group_by not in {"target", "session", "time"}:
            raise ValidationError(
                f"group_by must be one of target / session / time; got {group_by!r}."
            )
        groups: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for row in rows:
            key, label = self._change_group_key(row, group_by)
            group = groups.get(key)
            if group is None:
                group = {"key": key, "label": label, "count": 0, "change_ids": []}
                groups[key] = group
                order.append(key)
            group["count"] += 1
            group["change_ids"].append(row.get("change_id"))
        return [groups[key] for key in order]

    @staticmethod
    def _change_group_key(row: dict[str, Any], group_by: str) -> tuple[str, str]:
        if group_by == "session":
            session = row.get("session_id") or "unattributed"
            return session, session
        if group_by == "target":
            kind = row.get("target_kind")
            target_id = row.get("target_id")
            label = (
                row.get("target_label_snapshot")
                or row.get("node_label_snapshot")
                or target_id
                or "(unknown)"
            )
            return f"{kind}:{target_id}", str(label)
        # time → hour bucket of the ISO-8601 created_at ("YYYY-MM-DDTHH").
        bucket = (row.get("created_at") or "")[:13]
        return bucket, bucket

    # --- Attention inbox -------------------------------------------------

    # Channels whose bumps can change the derived list: flag tips ride ``graph``
    # (flag/unflag write a change_log row that bumps it), target states ride
    # ``targets``, pending lessons ride ``guidance``, dismissals ride the ack-set.
    _ATTENTION_CONTRIBUTING_REVISIONS = (
        "graph", "targets", "guidance", "attention_ack", "sessions",
        # A verdict and a brief both bump `briefs`, and both move the
        # lapsed-approval slot: a brief written against a completed target lands
        # a report that adds products, and a verdict is what can lapse.
        "briefs",
        # `settings` bumps on every config write, including the staging of an
        # agent config edit — the `config_pending_edit` slot below re-derives
        # from it.
        "settings",
        # `adapter_bundle` bumps on a recompose (provider_manifests) so the
        # stale-main-bundle slot re-derives after the composed bundle
        # changes; not otherwise tracked by the SSE signature loop.
        "adapter_bundle",
        # The arrival notifications: the watcher bumps `sharing_checkpoints`
        # after recording what a pass classified, and a draft write or an
        # attach changes what the workspace has considered.
        "sharing_origins", "sharing_checkpoints", "sharing_draft",
    )

    # The hook-firing configuration blocker's derived id. Both arms of the
    # verdict raise this one item, and the daemon API contract names it.
    _HOOK_FIRING_ITEM_ID = "codex_hook_not_firing"

    # The agent-applied config digest's id prefix. The suffix is the newest
    # ``change_log`` id the card covers, which is what lets a dismissal act as a
    # watermark over the rows rather than an ack of one derived item.
    _CONFIG_AGENT_APPLIED_PREFIX = "config_agent_applied:"

    # How many changed paths the digest body spells out before it summarizes the
    # remainder as a count.
    _CONFIG_AGENT_APPLIED_BODY_LIMIT = 8

    # The compute (CAS) capabilities: the ones that expose a ``license_health()``
    # verdict, in the order their inbox items appear, and the ones the
    # compute-timeout poke reads timeout records for.
    _CAS_LICENSE_CAPABILITIES = ("mathematica", "maple")

    def _cas_license_signals(self) -> list[tuple[Any, dict[str, Any]]]:
        """``(capability, license_health)`` for each CAS capability with a
        standing license verdict.

        The verdict is recorded where compute runs — the MCP process — and read
        here, in the daemon, from the record that process persists to
        ``project_state_values``. ``license_health`` prefers this process's own
        in-memory verdict and falls back to that record, so the answer is the
        same whichever process asks. The registry is built on demand: unlike the
        in-process-only reading this replaced, a daemon that never ran a kernel
        now does have a verdict to report.
        """
        registry = self.capabilities
        if registry is None:
            return []
        signals: list[tuple[Any, dict[str, Any]]] = []
        for capability_id in self._CAS_LICENSE_CAPABILITIES:
            capability = registry.get(capability_id)
            probe = getattr(capability, "license_health", None)
            if not callable(probe):
                continue
            health = probe()
            if isinstance(health, Mapping):
                signals.append((capability, dict(health)))
        return signals

    def _blocking_readiness_checks(self) -> list[dict[str, Any]]:
        """The ``blocking`` rows of the envelope readiness last produced.

        One item per blocking check on any provider, carrying the check's own
        label, message and setup action — the readiness panel and the inbox then
        report the same set from the same source. No envelope yet (the first
        seconds of a process, before the startup prewarm lands) means no rows,
        never a computed one.
        """
        envelope = self.cached_readiness_envelope()
        if not isinstance(envelope, Mapping):
            return []
        checks = envelope.get("checks")
        if not isinstance(checks, (list, tuple)):
            return []
        return [
            dict(check)
            for check in checks
            if isinstance(check, Mapping) and check.get("status") == "blocking"
        ]

    def _attention_cache_key(self) -> tuple[Any, ...]:
        # One snapshot read for the whole revision vector. Per-key
        # ``get_revision`` calls open a SQLite connection each, and this key is
        # read on every SSE tick as well as ahead of every ``get_attention``
        # request; absent keys default to 0 in both readers, so the values are
        # the same ones the per-key reads returned.
        stored = self.store.get_revision_snapshot()
        return (
            *(
                int(stored.get(key, 0))
                for key in self._ATTENTION_CONTRIBUTING_REVISIONS
            ),
            # CAS license verdicts have no revision counter behind them — the
            # persisted record is a plain ``project_state_values`` row — so they
            # ride the cache key directly: a fresh license failure, a settings
            # change, and a verdict aging out of its TTL all re-derive the list.
            # The store read behind this is coalesced into one poll window
            # (``PersistedLicenseVerdict``), so recomputing the key on every SSE
            # tick of every client does not put a connection per tick on the DB.
            tuple(
                (
                    capability.capability_id,
                    str(health.get("status")),
                    str(health.get("checked_at") or ""),
                )
                for capability, health in self._cas_license_signals()
            ),
            # Provider configuration is another input with no revision behind
            # it: the hook-firing item reads a file the harness writes, so that
            # file's identity on disk rides the key the same way.
            self._attention_config_signature(),
            # The blocking-readiness items are derived from the envelope this
            # process last computed, which no revision reports either: a probe
            # result changes without any DB write. Its epoch and recording time
            # ride the key, so a readiness refresh re-derives the list.
            self._readiness_cache_signature(),
            # The lapsed-approval card is about files on disk, and a hand edit
            # to one writes no row, so no revision reports it. The judged paths'
            # own stat signature rides the key instead.
            self._attention_products_signature(stored),
        )

    def _attention_products_signature(
        self, stored: Mapping[str, Any]
    ) -> tuple[Any, ...]:
        """Stat signature of the judged paths behind the lapsed-approval card.

        A researcher editing a completed target's write-up section moves no
        store revision, so without this the card the researcher is supposed to
        find the edit on waits for an unrelated channel to bump. The signature
        reads ``product_hash.stat_signature`` for each product, which includes
        permission changes and skips the same paths as the directory hash.
        """
        briefs_revision = int(stored.get("briefs", 0))
        signature: list[tuple[Any, ...]] = []
        for state in ("completed", "blocked"):
            for target in self.store.list_targets(state=state):
                target_id = str(target["id"])
                for kind, ref in self._cached_product_refs(
                    target_id, state, briefs_revision
                ):
                    signature.append(
                        (
                            ref,
                            *product_hash.stat_signature(
                                kind, self.paths.root / ref
                            ),
                        )
                    )
        return tuple(signature)

    def _cached_product_refs(
        self, target_id: str, state: str, briefs_revision: int
    ) -> list[tuple[str, str]]:
        """The target's product refs, memoized on its state and the briefs revision.

        Both readers of the refs ignore the target's state, and a brief may be
        written against a completed or blocked target (with a warning) whose
        report then lands, so the membership is not frozen by the state — the
        `briefs` revision is what moves when it changes. A target whose ledger
        names no critic has no approval to lapse and contributes nothing.
        """
        key = (state, briefs_revision)
        cached = self._product_refs_cache.get(target_id)
        if cached is not None and cached[0] == key:
            return cached[1]
        revision = self._current_target_revision(target_id)
        refs: list[tuple[str, str]] = []
        if self.store.critic_role_sets_for_target(
            target_id=target_id, revision=revision
        ):
            refs = self.store.product_refs_for_target(
                target_id=target_id, revision=revision
            )
        self._product_refs_cache[target_id] = (key, refs)
        return refs

    def _attention_config_signature(self) -> tuple[Any, ...]:
        """Stat signature of the provider config files behind the config-derived
        attention item.

        Duck-typed on the adapter like the other optional surfaces
        (:meth:`_hook_firing_surface`), so an adapter naming no files contributes
        an empty signature and the item it does not raise costs nothing.

        Identity rather than content: this runs inside the SSE signature batch,
        and the derivation standing behind it is the one that parses the file.
        A path that cannot be stat-ed carries nulls, so a file appearing or
        disappearing moves the key.
        """
        probe = getattr(self.provider, "attention_config_paths", None)
        if not callable(probe):
            return ()
        try:
            paths = probe(self.paths.root)
        except Exception:
            return ()
        signature: list[tuple[str, int | None, int | None]] = []
        for path in paths or ():
            try:
                stat = Path(path).stat()
            except OSError:
                signature.append((str(path), None, None))
            else:
                signature.append((str(path), stat.st_mtime_ns, stat.st_size))
        return tuple(signature)

    def _attention_state(self) -> dict[str, Any]:
        """The cached derived attention summary, recomputed only when a
        contributing channel's revision has advanced since the last build."""
        key = self._attention_cache_key()
        cache = self._attention_cache
        if cache is None or cache["key"] != key:
            items = self._derive_attention_items()
            projection = sorted(
                [item["id"], item["title"], item["tier"], item.get("meta") or {}]
                for item in items
            )
            signature = int(stable_hash(projection)[:12], 16)
            cache = {"key": key, "items": items, "signature": signature}
            self._attention_cache = cache
        return cache

    def get_attention(self) -> dict[str, Any]:
        """Return the full current attention list: a saturated projection over
        on-disk state with stable, derivation-based ids, plus the ack-set for
        dismissed FYI items. Reconstructable on respawn — the only durable state
        is the ack-set. Served behind the RAM cache; ``attention_changed`` signals
        when the list content changes. Daemon-absence (the daemon cannot report
        its own death) is the one item injected frontend-side, not here.
        """
        self._revalidate_hook_firing_item()
        state = self._attention_state()
        items = state["items"]
        counts: dict[str, int] = {}
        for item in items:
            tier = str(item["tier"])
            counts[tier] = counts.get(tier, 0) + 1
        return {
            "items": items,
            "counts_by_tier": counts,
            "total": len(items),
            "top_tier": min((item["tier"] for item in items), default=None),
            # Onboarding guidance served regardless of first-run state so the
            # dashboard's Help button can resurface it on demand.
            "next_steps": self._next_steps_help(),
            "generated_at": utc_now(),
        }

    def _revalidate_hook_firing_item(self) -> None:
        """Re-read the hook-firing verdict while the list is standing on it.

        The behavioral arm reads a window that slides, so its verdict moves with
        the clock alone: no file stat and no store revision can carry it into
        :meth:`_attention_cache_key`, and on a harness with no approval gate it
        is the only arm there is. Fetching the list is someone looking at that
        row, which makes it the right moment to pay one windowed read — only
        while the item stands, and never on the signature tick the SSE loop
        runs, which reads :meth:`_attention_state` directly.
        """
        cache = self._attention_cache
        if cache is None or not any(
            item["id"] == self._HOOK_FIRING_ITEM_ID for item in cache["items"]
        ):
            return
        signal = self._hook_firing_signal()
        self._drop_attention_cache_if_hook_item_stale(
            str(signal["verdict"]) if signal is not None else "unknown"
        )

    def ack_attention_item(self, item_id: str) -> dict[str, Any]:
        """Dismiss a dismissible FYI attention item; the dismissal survives
        respawn (it is the inbox's only durable state)."""
        self.store.ack_attention_item(item_id)
        self._prune_superseded_config_digest_acks(item_id)
        return self.get_attention()

    def _prune_superseded_config_digest_acks(self, item_id: str) -> None:
        """Hold the agent-config digest to one ack row.

        Its ids are watermarks, so dismissing one subsumes every lower-numbered
        sibling — those cover change_ids this mark already spans. Dropping them
        keeps the ack-set from accruing a row per dismissal. Housekeeping only:
        the derivation's max over the set reads the same mark either way."""
        prefix = self._CONFIG_AGENT_APPLIED_PREFIX
        if not item_id.startswith(prefix):
            return
        mark = self._config_digest_watermark({item_id})
        for other in self.store.list_acked_attention_ids():
            if not other.startswith(prefix):
                continue
            suffix = other[len(prefix):]
            if suffix.isascii() and suffix.isdigit() and int(suffix) < mark:
                self.store.unack_attention_item(other)

    def unack_attention_item(self, item_id: str) -> dict[str, Any]:
        """Undo a dismissal so the FYI item can resurface."""
        self.store.unack_attention_item(item_id)
        return self.get_attention()

    def _derive_attention_items(self) -> list[dict[str, Any]]:
        """Derive the full attention list from on-disk state — only the
        unexpected that needs a human response. Pure over the DB + the ack-set,
        so a respawn recomputes the identical queue, with one exception: the CAS
        license slot reads a verdict held in this process's memory, and so is
        rebuilt by the calls that observe it rather than by a respawn.
        """
        items: list[dict[str, Any]] = []

        for target_id in self.store.loop_request_targets():
            with self.store.read_transaction() as conn:
                try:
                    target = self.store.target_get(target_id, conn=conn)
                except NotFoundError:
                    continue
                decision = self._loop_decision(conn, target)
            for pending in decision.requests.values():
                if pending["status"] != "requested":
                    continue
                retired_ids = pending["retires"]
                consequence = (
                    f" If the brief for this dispatch is written, it will retire {', '.join(retired_ids)}."
                    if retired_ids else ""
                )
                items.append(self._attention_item(
                    item_id=f"loop_dispatch:{pending['id']}", tier=1, item_type="loop_dispatch",
                    title=f"Allow a change to the review loop on {target['label']}?",
                    body=(f"Change the review loop on revision {target['revision']} "
                          f"by allowing a dispatch to '{pending['role_set']}'?{consequence}"),
                    deep_link={"kind": "target", "target_id": target_id},
                    meta={"target_id": target_id, "revision": target["revision"],
                          "role_set": pending["role_set"], "core": pending["core"],
                          "refusal_id": pending["id"], "retires": retired_ids}, created_at=pending["created_at"],
                ))

        # Tier 1 — Broken → resolve: blocked targets.
        for target in self.store.list_targets(state="blocked"):
            label = target.get("label") or target["id"]
            items.append(self._attention_item(
                item_id=f"target_blocked:{target['id']}",
                tier=1, item_type="target_blocked",
                title=f"Target blocked: {label}",
                body=(
                    "Resolve the blocker and resume (Resume — the loop continues "
                    "on the same revision), edit the target if the plan itself "
                    "has to change (a substantive edit starts a fresh revision "
                    "and re-readies it), or — if the blocker is non-essential and "
                    "the result is good enough — accept it (Accept blocked) to "
                    "complete the target at its current revision."
                ),
                deep_link={"kind": "target", "target_id": target["id"]},
                created_at=target.get("last_modified_at") or target.get("created_at"),
            ))

        # Tier 1 — Broken → resolve: a dependency cycle standing in the graph.
        # Every node on it is stuck — layout and promotion both need an acyclic
        # cone — and no write path refuses the edge that closed it, so the inbox
        # is where the user finds out. Derived over the dependency edges, whose
        # every rewrite bumps the `graph` revision this list is already keyed on;
        # the id is the path, so a repair that removes one of several cycles
        # retires exactly its own card. Resolves by action, not dismissal.
        for cycle in self._standing_dependency_cycles():
            items.append(self._attention_item(
                item_id=f"dependency_cycle:{' -> '.join(cycle)}",
                tier=1, item_type="dependency_cycle",
                title=f"Dependency cycle: {' → '.join(cycle)}",
                body=(
                    "Nodes on a cycle indicate logical inconsistency. The "
                    "Curator repairs it by re-emitting the node whose "
                    "dependency is wrong."
                ),
                # The loop has no single owner; its opening label is where a
                # reader starts walking it.
                deep_link={"kind": "node", "label": cycle[0]},
                # A graph fact, not an event: the edges carry no time the cycle
                # can be said to have started at.
                created_at=None,
            ))

        # Tier 1 — Broken → resolve: the load-bearing pre_call attribution hook is
        # registered but appears not to be firing. Resolves
        # by action, not dismissal: a firing hook flips the verdict and the item
        # self-clears, so a later recurrence re-raises (no stale ack
        # to suppress it). The get_brief path is never refused on this signal — it
        # only hard-refuses the open-binding collision case. `codex_hook_not_firing`
        # is the stable derived id for the hook-firing configuration blocker; the
        # verdict now covers every harness that declares a hook-firing surface, so
        # the title and body come from that harness's adapter.
        hook_signal = self._hook_firing_signal()
        hook_verdict = hook_signal["verdict"] if hook_signal is not None else None
        if hook_verdict in ("not_firing", "untrusted"):
            # One item for both arms of the same blocker, so the inbox keeps the
            # single derived id the contract names. They differ in evidence: the
            # `untrusted` arm read the harness's approval record directly, so it
            # states the cause rather than the briefs it would otherwise infer it
            # from, and links to the row that verdict actually emits.
            untrusted = hook_verdict == "untrusted"
            surface = hook_signal["surface"]
            items.append(self._attention_item(
                item_id=self._HOOK_FIRING_ITEM_ID,
                item_type=self._HOOK_FIRING_ITEM_ID,
                tier=1,
                title=(
                    surface.untrusted_title if untrusted else surface.not_firing_title
                ),
                deep_link={
                    "kind": "readiness",
                    "check_id": "hook_trust" if untrusted else "hook_approval",
                },
                created_at=hook_signal.get("latest_idless_at"),
                body=(
                    surface.untrusted_body if untrusted else surface.not_firing_body
                ),
            ))

        # Tier 1 — Broken → resolve: a blocking readiness check, on whatever
        # provider raised it. Derived from the envelope the daemon last computed,
        # never by calling `readiness()` — that runs a full compose and this
        # derivation is on the dashboard's refresh path. The startup prewarm fills
        # the cache seconds after boot; until it does there is no envelope and no
        # item, and the cache's `(epoch, at)` rides the attention key so the list
        # re-derives whenever readiness refreshes.
        for signal in self._blocking_readiness_checks():
            check_id = str(signal.get("id") or "readiness")
            label = str(signal.get("label") or "Setup")
            items.append(self._attention_item(
                item_id=f"readiness_blocking:{check_id}",
                tier=1, item_type="readiness_blocking",
                # Title and body come from the check itself. One check reports
                # several distinct blocking causes (routing absent, unreadable, or
                # pointed elsewhere); a hand-written title would fit one and lie
                # about the others — a "writes are going to another project" alarm
                # shown to someone who merely has not run setup.
                title=f"{label} needs attention",
                body=signal.get("message") or None,
                deep_link={"kind": "readiness", "check_id": check_id},
                # Omit rather than carry a null: `meta` feeds the attention
                # signature, so an always-present key with a null value is not
                # inert.
                meta=(
                    {"setup_action_id": signal["setup_action_id"]}
                    if signal.get("setup_action_id")
                    else None
                ),
                # A state fact, not an event: no meaningful occurrence time.
                created_at=None,
            ))

        # Tier 1 — Broken → resolve: a CAS the project computes with cannot be
        # licensed. Both compute capabilities classify a licensing refusal and
        # record a TTL'd verdict, which the compute process persists for this
        # one to read; while it stands, every call to that CAS fails in the same
        # place, and the fix is outside OpenPhysics (renew or activate the
        # install). Resolves by action, not dismissal: a call the kernel actually
        # runs replaces the verdict with ``ok``, a capability settings change
        # retires it, and the TTL expires it — the item clears itself either way,
        # so a later failure re-raises it.
        for capability, health in self._cas_license_signals():
            if health.get("status") != "license_error" or not capability.enabled():
                continue
            display = capability.display_name
            # First line only: the recorded detail is the licensing subsystem's
            # own summary line, and the lines that follow it in that block name
            # the installation rather than the fault.
            detail = next(
                (line.strip() for line in str(health.get("detail") or "").splitlines() if line.strip()),
                "",
            )
            items.append(self._attention_item(
                item_id=f"cas_license:{capability.capability_id}",
                tier=1, item_type="cas_license",
                # User-facing inbox title.
                title=f"{display} is not licensed on this machine",
                # User-facing inbox body. Rendered for
                # every CAS in the loop, Maple included, so it claims nothing
                # about retrying: Maple still refuses calls on a standing
                # verdict and Mathematica no longer does.
                body=(
                    f"{detail} Every {display} call fails until the "
                    "license is fixed."
                ).strip(),
                # Settings hosts this capability's own panel. A `kind:"readiness"`
                # link opens any check_id but the two hook rows in the Settings
                # panel's Readiness group, whose checks have nothing to do with
                # a CAS license.
                deep_link={
                    "kind": "settings",
                    "path": f"capabilities.{capability.capability_id}.enabled",
                },
                created_at=health.get("checked_at"),
            ))

        # Tier 1 — Broken → resolve: more than one id-less (``seq:``) active-brief
        # binding is open at once. On the shared id-less slot a single open
        # binding is the normal in-flight state, so the item fires only at ``> 1``.
        # Two coexisting open id-less bindings can arise only when the assume-parallel
        # refusal was bypassed: a true parallel-hooks-down race (the check and bind
        # are not in one transaction), or serial_dispatch=true on a harness that is
        # actually parallel. The *common* collision — a second id-less get_brief
        # while one is open — is refused before its binding persists (see
        # set_active_brief), so it does NOT reach this item; the orchestrator sees
        # that as the get_brief ValidationError. This item is the durable backstop
        # for the bindings that did slip through. Derivation-based (reconstructable
        # from the open bindings); resolves by action (repair the hook / assert
        # serial dispatch / reap a stale binding), not dismissal. Id-ful open
        # bindings are excluded — they key their own session and never collide.
        idless_open = [b for b in self.store.list_open_bindings() if b["idless"]]
        if len(idless_open) > 1:
            items.append(self._attention_item(
                item_id="idless_brief_overlap",
                tier=1, item_type="idless_brief_overlap",
                title="Subagent work can't be told apart",
                deep_link={"kind": "readiness", "check_id": "hook_approval"},
                created_at=idless_open[0].get("started_at"),
                meta={"open_idless_bindings": len(idless_open)},
                body=(
                    f"{len(idless_open)} subagents were dispatched without "
                    "per-agent identification, so their results could be credited "
                    "to the wrong task. Repair the attribution hook; or, if "
                    "your setup truly runs one subagent at a time, turn on serial "
                    "dispatch; or release a crashed subagent's leftover task claim."
                ),
            ))

        # Tier 2 — Gate → accept/reject: draft awaiting review + confirm-done
        # (completed). The draft title is origin-neutral: state alone does not
        # say whether an agent proposed the target or the user drafted it via
        # + Add target.
        for target in self.store.list_targets(state="draft"):
            label = target.get("label") or target["id"]
            items.append(self._attention_item(
                item_id=f"target_draft:{target['id']}",
                tier=2, item_type="target_draft",
                title=f"Draft target: {label}",
                deep_link={"kind": "target", "target_id": target["id"]},
                created_at=target.get("created_at"),
            ))
        # Staged agent edits gate on the user: accepting restarts the review
        # loop where the revision can still be bumped, and the edit guard
        # refuses it otherwise, so the card carries both outcomes and the target
        # editor hosts the accept/reject.
        for target in self.store.list_targets():
            pending = target.get("pending_edit")
            if not pending:
                continue
            label = target.get("label") or target["id"]
            fields = ", ".join(sorted(pending.get("fields") or {})) or "content"
            items.append(self._attention_item(
                item_id=f"target_pending_edit:{target['id']}",
                tier=2, item_type="target_pending_edit",
                title=f"Proposed edit to target: {label}",
                deep_link={"kind": "target", "target_id": target["id"]},
                created_at=pending.get("proposed_at") or target.get("last_modified_at"),
                body=(
                    f"An agent proposes changes to {fields}. Accepting restarts "
                    "the review loop on a fresh revision when the target's "
                    "revision can still be bumped, superseding prior work rather "
                    "than deleting it; a target with curated nodes refuses — "
                    "Reject clears the proposal."
                ),
            ))
        # A staged agent config write gates on the user the same way: the value
        # is not in effect until they accept it. Each staged setting is an item
        # of its own, and each is accepted or rejected on its own.
        pending_config = self.get_pending_config_edit()
        if pending_config:
            from .formatting._style import head_with_remainder

            fields = pending_config.get("fields") or {}
            for path in sorted(fields):
                value = head_with_remainder(
                    self._render_config_value(fields[path], snapshot=False),
                    80,
                )
                items.append(self._attention_item(
                    item_id=f"config_pending_edit:{path}",
                    tier=2, item_type="config_pending_edit",
                    title=f"Proposed setting change: {path} → {value}",
                    deep_link={"kind": "settings", "path": path},
                    created_at=pending_config.get("proposed_at"),
                    # The staged edit the row shows: its accept and its reject
                    # name it, so an edit staged again since is not settled
                    # in its place.
                    meta={"edit_token": pending_config["edit_token"]},
                    body=(
                        f"An agent proposes changing {path}. It is not in effect "
                        "until you accept it."
                    ),
                ))
        for target in self.store.list_targets(state="completed"):
            label = target.get("label") or target["id"]
            # Uncurated prenodes survive completion by design (the Curator's
            # sweep resolves them); the card carries the count so signing off
            # is an informed act, not a hidden gate.
            awaiting = self.store.count_approved_pending_curation_for_target(
                target_id=target["id"],
                verdict_threshold=self._config_verdict_threshold(),
            )
            body = None
            if awaiting:
                plural = "s" if awaiting != 1 else ""
                verb = "await" if awaiting != 1 else "awaits"
                body = (
                    # The confirm-done card's body
                    f"{awaiting} result{plural} from this target still "
                    f"{verb} curation into the graph."
                )
            items.append(self._attention_item(
                item_id=f"target_completed:{target['id']}",
                tier=2, item_type="target_completed",
                title=f"Completed — confirm done: {label}",
                deep_link={"kind": "target", "target_id": target["id"]},
                created_at=target.get("last_modified_at") or target.get("created_at"),
                body=body,
                # Confirm-done is the human signing off a completion. The 6-state
                # machine has no "signed-off" state (the reject path is a resume
                # or a plan-changing edit), so the ack-set is its durable home:
                # acking dismisses the gate and — being filtered out of the served
                # list — moves the card to the board's collapsed Done section. Any
                # write that moves the target out of ``completed`` clears this ack,
                # so the next completion re-raises the gate.
                ackable=True,
            ))

        # Tier 3 — Judgment → resolve flag: source-flag tips only, each with
        # a downstream-affected count so one flag over a subtree is one item. A
        # repair edit awaiting sign-off is surfaced as "ready for sign-off": the
        # human's flag-clear is the intended checkpoint (never auto-cleared), so this
        # only makes the one-click resolution obvious.
        for tip in self.store.list_flag_tips():
            reason = f": {tip.reason}" if tip.reason else ""
            if tip.repair_pending:
                title = f"Repair ready for sign-off «{tip.label}»"
                body = (
                    "A repair edit to this formerly-verified node has been "
                    "re-reviewed. Clear its flag to re-verify it (the sign-off is "
                    "yours — the flag is the human checkpoint on a rewrite of "
                    "verified content)."
                )
            else:
                title = f"Flagged «{tip.label}»{reason}"
                body = None
            items.append(self._attention_item(
                item_id=f"flag:{tip.label}",
                tier=3, item_type="flag",
                title=title,
                body=body,
                deep_link={"kind": "node", "label": tip.label},
                created_at=tip.flagged_at,
                meta={
                    "downstream_affected": tip.downstream_affected,
                    "repair_pending": tip.repair_pending,
                    "flag_inherited_from": tip.flag_inherited_from,
                },
            ))

        # Tier 3 — Judgment → restart thread: a live main session running a role
        # bundle whose CONTENT has since been recomposed. A main agent invokes
        # its persona skill once at session start; get_status refreshes dynamic
        # state but NOT the persona, so only a /clear picks up the change. Compare
        # each live, attributed main session's bind-time bundle hash to the current
        # composed bundle hash; a mismatch means the running thread is on stale
        # instructions. Non-ackable: it resolves by action (auto-clears when the
        # session ends or a fresh thread re-binds with the current hash).
        # Provider-scoped, matching the bind-time stamp (`current_bundle_hash`):
        # both ends of the comparison must read the same harness's bundle map, or
        # a project that ever composed for a second provider compares a hash
        # against a map its session never ran under.
        from .vocab import PROVIDER

        current_manifests = self.store.list_provider_artifact_manifests(
            limit=1,
            provider=self.store.load_config().get("provider") or PROVIDER.default,
        )
        if current_manifests:
            composition = (current_manifests[0].get("manifest", {}) or {}).get("composition", {}) or {}
            current_hashes = composition.get("bundle_hashes", {}) or {}
            for session in self.store.list_sessions(limit=200):
                if session.get("session_kind") != "main" or session.get("ended_at"):
                    continue
                if session.get("role_attribution_confidence") != "certain":
                    continue
                role_set = session.get("role_attribution")
                stamped = session.get("composed_bundle_hash")
                # No stamp ⇒ the session never bound under a composition (nothing to
                # compare); leave it to self-heal on its next identity bind.
                if not role_set or not stamped:
                    continue
                current = current_hashes.get(f"staff.{role_set}")
                if current == stamped:
                    continue
                # Two stale shapes: the bundle CONTENT changed (current != stamped),
                # or the thread's bundle was REMOVED outright by a staffing/AO change
                # (current is None — its role-set is no longer composed), which is the
                # more severe case. Both need a restart; word them distinctly.
                if current is None:
                    body = (
                        f"This {role_set} thread's staffing shape changed while it was "
                        "running (e.g. an Assistant/Orchestrator split↔joint switch), so "
                        "its persona is no longer part of the current setup. /clear and "
                        "start a fresh thread to pick up the new staffing."
                    )
                else:
                    body = (
                        f"This {role_set} thread started before a change (a settings or "
                        "phase change, or a capability toggle) recomposed its persona. "
                        "A running thread keeps its old instructions until you restart it "
                        "— /clear and start a fresh thread to pick up the change. "
                        "(Checking OpenPhysics updates refreshes project state but not a "
                        "running thread.)"
                    )
                items.append(self._attention_item(
                    item_id=f"stale_main_bundle:{session['session_id']}",
                    tier=3, item_type="stale_main_bundle",
                    title=f"«{role_set}» thread is running an outdated persona",
                    body=body,
                    deep_link={"kind": "none"},
                    created_at=session.get("started_at"),
                ))

        # Tier 4 — FYI → acknowledge: agent-proposed lessons awaiting the user's
        # approval (dismissible). An enabled one needs nothing: either the user
        # approved it, or the effective ``workflow.auto_guidance`` delegated the
        # approval — the delegated step is silent, and the guidance panel is the
        # review surface.
        for entry in self.store.get_project_guidance().get("entries", []):
            if entry.get("author_kind") != "agent":
                continue
            if entry.get("enabled"):
                continue
            items.append(self._attention_item(
                item_id=f"lesson:{entry['id']}",
                tier=4, item_type="lesson",
                title=entry.get("title") or "Harvested lesson",
                deep_link={"kind": "guidance", "entry_id": entry["id"]},
                created_at=entry.get("created_at"),
                ackable=True,
            ))

        # First-run onboarding: a freshly initialized, undispatched project
        # gets one tier-4 "next steps" nudge naming the first dispatch and the
        # help guide. Reconstructable over the graph + targets revisions, so it
        # auto-clears the instant work begins (a node lands, or a target is
        # dispatched); ackable, so an explicit dismissal (via the durable
        # ack-set) clears it too.
        if self._is_first_run():
            help_note = self._next_steps_help()
            items.append(self._attention_item(
                item_id="firstrun:next_steps",
                tier=4, item_type="first_run",
                title=help_note["title"],
                body=help_note["body"],
                deep_link={"kind": "none"},
                created_at=None,
                ackable=True,
            ))

        # Tier 4 — FYI → acknowledge: the project is committing under the
        # OpenPhysics placeholder because the host supplied no identity to
        # inherit. Nothing is broken (every commit succeeds), but the authorship
        # is wrong, so it is FYI rather than a gate. Fixed id, like
        # `firstrun:next_steps`: the placeholder is one constant value, so there
        # is no second identity for the id to distinguish — a dismissal holds
        # while it is in force, and a real identity stops this deriving at all.
        # `created_at=None` for the same reason a wall-clock stamp would be
        # wrong: this recomputes on every settings write, and a fresh timestamp
        # would jump the card to the top of the newest-first FYI sort each time.
        if self._git_committing_as_placeholder():
            # Only a confirmed linked worktree uses the main-worktree remedy.
            # Git reports an unknown scope before workspace setup.
            scope = self._git_identity_report().get("write_scope")
            if scope in ("own", "enclosing"):
                # States what is observably true whenever this raises, rather than
                # diagnosing the machine: the placeholder also lands when the user
                # turns the flag off with both fields blank, on a host that does
                # have an identity.
                body = (
                    "Commits in this project are attributed to the placeholder "
                    "OpenPhysics <openphysics@localhost>. Set your name and email "
                    "under Settings ▸ Capabilities ▸ Git, or switch the project to "
                    "Use global to inherit this machine's identity."
                )
                # Addressed by config leaf, like every other `settings` link: the
                # extension forwards `path` and nothing else, and the panel's
                # focus mechanism is keyed on a dotted path. Names the field the
                # user came here to fill.
                deep_link = {"kind": "settings", "path": "capabilities.git.user_name"}
            elif scope == "shared":
                body = (
                    "Commits in this project are attributed to the placeholder "
                    "OpenPhysics <openphysics@localhost>. This project shares its "
                    "git config with the rest of its repository, so the identity is "
                    "set there rather than here — change it in the main worktree."
                )
                # No link: no field in Settings can resolve this one.
                deep_link = {"kind": "none"}
            else:
                body = (
                    "Git could not determine where to set this project's commit identity. "
                    "If setup is still pending, use Finish Setup to initialize Git. "
                    "Set your name and email under Settings ▸ Capabilities ▸ Git."
                )
                deep_link = {"kind": "settings", "path": "capabilities.git.user_name"}
            items.append(self._attention_item(
                item_id="git_identity:placeholder",
                tier=4, item_type="git_identity",
                title="Set a git identity for this project",
                body=body,
                deep_link=deep_link,
                created_at=None,
                ackable=True,
            ))

        # Tier 4 — FYI → acknowledge: a completed or blocked target holds a
        # product — a prenode, a file, a directory or its target completion —
        # whose standing approval lapsed. Nothing is broken and no loop will
        # re-judge it on its own — a completed target runs no critic — so the
        # researcher finds out here. Derived from state
        # alone, over the graph and targets revisions this list is already keyed
        # on, so the lapses an upgrade creates appear with every later one.
        for target in self._lapsed_approval_targets():
            items.append(self._attention_item(
                item_id=target["item_id"],
                tier=4, item_type="approvals_lapsed",
                title=target["title"],
                body=target["body"],
                deep_link={"kind": "target", "target_id": target["target_id"]},
                created_at=None,
                meta={"refs": target["refs"]},
                ackable=True,
            ))

        acked = self.store.list_acked_attention_ids()

        # Tier 4 — FYI → acknowledge: settings an agent applied outright, batched
        # into one card. The staging gate covers the paths the user has already
        # set and the settings that always stage, so an agent write to anything
        # else lands in effect immediately;
        # this digest is how they find out, rather than by reading Settings for
        # what changed.
        #
        # The filter isolates exactly the applied agent writes: staging logs
        # ``stage_config_edit``, not ``update``, and a user's accept re-applies
        # each staged path as actor ``human``. ``set_config`` is today's only
        # producer of these rows.
        applied = self.store.get_change_log(
            limit=200,
            target_kinds=["config"],
            operations=["update"],
            actors=["agent"],
        )
        # Dismissal is a watermark, not an ack of one card: the id carries the
        # newest change_id it covers, so dismissing suppresses everything listed
        # while a later apply mints a fresh id above the mark listing only the
        # rows that came after. The ack-set stays the inbox's one durable state —
        # the mark is parsed back out of the ids it already holds.
        watermark = self._config_digest_watermark(acked)
        fresh = [row for row in applied if row.change_id > watermark]
        if fresh:
            # Rows are newest-first, so a path's first sighting carries the value
            # it landed on and its last sighting the value it started from: a knob
            # written 4 → 6 → 9 folds into the single line "4 → 9".
            landed: dict[str, str | None] = {}
            started: dict[str, str | None] = {}
            for row in fresh:
                path = row.target_id or "(unknown)"
                landed.setdefault(path, row.new_value)
                started[path] = row.old_value
            shown = list(landed)[: self._CONFIG_AGENT_APPLIED_BODY_LIMIT]
            lines = [
                f"{path}: {self._render_config_value(started[path])} → "
                f"{self._render_config_value(landed[path])}"
                for path in shown
            ]
            if len(landed) > len(shown):
                lines.append(f"+{len(landed) - len(shown)} more")
            count = len(landed)
            items.append(self._attention_item(
                item_id=f"{self._CONFIG_AGENT_APPLIED_PREFIX}{fresh[0].change_id}",
                tier=4, item_type="config_agent_applied",
                title=f"An agent changed {count} setting{'' if count == 1 else 's'}",
                body="\n".join(lines),
                # A lone path deep-links to its own row in Settings; a batch has
                # no single destination, so the key is omitted rather than
                # carried as a null.
                deep_link=(
                    {"kind": "settings", "path": shown[0]}
                    if count == 1
                    else {"kind": "settings"}
                ),
                created_at=fresh[0].created_at,
                meta={"paths": sorted(landed), "change_count": count},
                ackable=True,
            ))

        # Tier 4 — FYI → acknowledge: checkpoints other workspaces published into
        # the attached origins, one card per origin and collaborator name, from
        # what the discovery watcher last classified.
        # Absent until the watcher's first pass of this process. The id carries
        # the checkpoints the card lists, so a dismissal records exactly those
        # and any other checkpoint raises a fresh card.
        surface = self._sharing
        if surface is not None:
            for arrival in surface.arrivals(acked):
                name = arrival["collaborator_name"]
                label = arrival["origin_label"]
                listed = arrival["checkpoints"]
                count = len(listed)
                items.append(self._attention_item(
                    item_id=arrival["item_id"],
                    tier=4, item_type="sharing_arrival",
                    # User-facing inbox title.
                    title=(
                        f"{name} has created a new checkpoint in {label}"
                        if count == 1
                        else f"{name} has created {count} new checkpoints in {label}"
                    ),
                    deep_link={"kind": "sharing", "origin_id": arrival["origin_id"]},
                    created_at=listed[-1]["created_at"],
                    meta={
                        "origin_id": arrival["origin_id"],
                        "collaborator_name": name,
                        "checkpoints": listed,
                    },
                    ackable=True,
                ))

        # Drop dismissed items. Only items the human resolves *by dismissal* are
        # ackable — the completed-target confirm-done gate, FYI lessons
        # (pending and auto-enabled), the first-run nudge, the placeholder git
        # identity, a lapsed approval, the agent-applied settings digest and a
        # checkpoint arrival;
        # the broken/judgment items (blocked, draft, flag) resolve by action and
        # so ignore any ack.
        items = [it for it in items if not (it["ackable"] and it["id"] in acked)]

        # Tier primary; within actionable tiers (1-3) oldest-first
        # (anti-starvation), FYI newest-first.
        actionable = sorted(
            (it for it in items if it["tier"] < 4),
            key=lambda it: (it["tier"], it["created_at"] or ""),
        )
        fyi = sorted(
            (it for it in items if it["tier"] == 4),
            key=lambda it: it["created_at"] or "",
            reverse=True,
        )
        return [*actionable, *fyi]

    def _lapsed_approval_targets(self) -> list[dict[str, Any]]:
        """One derived card per completed or blocked target holding a lapsed
        approval.

        A product of any kind qualifies when its standing closed-round judgment
        in the current revision, whichever Critic cast it, **passed** the
        threshold and no longer counts — the work changed after the verdict. The
        predicate is an approval that lapsed, so a product whose standing
        verdict failed raises no card whose text says it was approved, and an
        approval a later verdict stands over raises none. The card names the
        Critics whose approvals lapsed. Inflight and ready targets get nothing:
        their loop re-presents the product to the Critic and holds the gate. The
        id carries a hash of the sorted lapsed refs, so a later lapse on the same
        target is a new set, a new id, and resurfaces past an acknowledgement of
        the old one.

        File and directory products are hashed through the per-product memo
        (``product_hash.memoized_by_stat``): the set this walks is the same
        completed targets every time, and any of the contributing channels
        re-derives the whole list, so an unchanged code directory would be read
        from disk again on a bump that has nothing to do with it. The memo is
        keyed on the path's stat signature and never on the target, so a lapse
        this derivation is about still moves it.
        """
        cards: list[dict[str, Any]] = []
        with self._product_hash_memo_lock, product_hash.memoized_by_stat(
            self._product_hash_memo
        ):
            return self._lapsed_approval_cards(cards)

    def _lapsed_approval_cards(
        self, cards: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        # While Critic review is off no card is raised: the card's next step is
        # a critic round, which no target then calls for.
        if self._review_off():
            return cards
        for state in ("completed", "blocked"):
            for target in self.store.list_targets(state=state):
                target_id = str(target["id"])
                revision = self._current_target_revision(target_id)
                keys = self.store.critic_role_sets_for_target(
                    target_id=target_id, revision=revision
                )
                if not keys:
                    continue
                refs: list[str] = []
                lapsed_keys: set[str] = set()
                # One read: the key selects no row, so any key the ledger names
                # answers each product's one standing verdict.
                for row in self._open_product_approval_rows(
                    target_id, keys[0], revision=revision
                ):
                    if (
                        row["standing"] is not None
                        and row["standing"]["passes"]
                        and not row["counts"]
                        and row["ref"] not in refs
                    ):
                        refs.append(row["ref"])
                        lapsed_keys.add(str(row["standing"]["critic_role_set"]))
                if not refs:
                    continue
                refs.sort()
                label = target.get("label") or target_id
                critics = ", ".join(sorted(lapsed_keys)) or "the loop's critic"
                plural = "" if len(refs) == 1 else "s"
                if state == "completed":
                    next_step = (
                        "This target is completed, so no critic is running on "
                        "it. Resume… on its card puts it back in the loop, and "
                        "the next critic round judges the work as it stands."
                    )
                else:
                    next_step = (
                        "Resolve the blocker and resume; the next critic round "
                        "judges the work as it stands."
                    )
                body = (
                    f"{len(refs)} part{plural} of this target's work "
                    f"carried approval from {critics}, and the work has changed "
                    f"since. The approval no longer holds, and until a critic "
                    f"looks again these results cannot be curated into the "
                    f"graph.\n"
                    f"{next_step}\n"
                    + "\n".join(f"  - {_card_ref(ref)}" for ref in refs)
                )
                cards.append(
                    {
                        "item_id": f"approvals_lapsed:{target_id}:{stable_hash(refs)}",
                        "target_id": target_id,
                        "title": f"Review re-opened: {label}",
                        "body": body,
                        "refs": refs,
                    }
                )
        return cards

    def _next_steps_help(self) -> dict[str, str]:
        """The onboarding "next steps" guidance (title + body), single-sourced
        for both the first-run inbox item and the dashboard's Help button.

        Renders the active harness's skill prefix and product name, and mirrors
        the main staffing shape: split-AO names the Assistant and Orchestrator
        threads separately; joint-AO points at the single merged agent (either
        skill opens it).
        """
        sp = getattr(self.provider, "skill_command_prefix", "")
        display = getattr(self.provider, "provider_display_name", "")
        chat = f"your {display} chat" if display else "your chat"
        tail = (
            f"Need help, or want to learn how OpenPhysics works? Use {sp}openphysics-help.\n"
            f"First time with OpenPhysics? {sp}openphysics-new-user starts a guided "
            "walkthrough of the workflow and surfaces.\n"
            "This note clears itself the moment work begins, but you can always see it "
            "again using the Help button in the top right of the dashboard."
        )
        if self.assistant_orchestrator_shape() == "joint":
            body = (
                f"Turn {chat} into an OpenPhysics agent: include the "
                f"{sp}openphysics-assistant command anywhere in your next message and the "
                "agent learns how to work with OpenPhysics automatically.\n\n"
                f"{tail}"
            )
        else:
            body = (
                f"Turn {chat} into an OpenPhysics agent: include the right {sp} command "
                "anywhere in your next message and the agent learns how to work with "
                "OpenPhysics automatically.\n"
                f"• {sp}openphysics-assistant — your chat becomes the Assistant: discuss "
                "where the project stands and decide what to work towards next.\n"
                f"• {sp}openphysics-orchestrator — your chat becomes the Orchestrator: actively "
                "work on your targets.\n\n"
                f"{tail}"
            )
        title = (
            f"Next steps — start a thread with {sp}openphysics-assistant or "
            f"{sp}openphysics-orchestrator"
        )
        return {"title": title, "body": body}

    def _is_first_run(self) -> bool:
        """Return whether the project is initialized but has no work yet.

        nothing has happened yet — no node exists (not even a prenode candidate)
        and no target has been dispatched (none past ``ready``). The node check
        short-circuits first, so an established graph costs a single count; keyed
        on the ``graph`` + ``targets`` contributing revisions, it flips false the
        moment real work lands."""
        if self.store.count_nodes() > 0:
            return False
        for state in ("queued", "inflight", "blocked", "completed"):
            if self.store.list_targets(state=state):
                return False
        return True

    @classmethod
    def _config_digest_watermark(cls, acked_ids: set[str]) -> int:
        """The highest ``change_log`` id any dismissed agent-config digest covers,
        or 0 when none has been dismissed.

        Reads the mark back out of the ack-set rather than storing it separately.
        The max is what makes the parse robust to whatever the set holds: several
        digests may have been dismissed across a project's life, and only the
        newest bound matters."""
        watermark = 0
        for item_id in acked_ids:
            if not item_id.startswith(cls._CONFIG_AGENT_APPLIED_PREFIX):
                continue
            suffix = item_id[len(cls._CONFIG_AGENT_APPLIED_PREFIX):]
            # ASCII-only: str.isdigit admits non-ASCII digits int() rejects,
            # and the ack endpoint accepts arbitrary ids — a hostile suffix
            # must read as no watermark, not kill every later derivation.
            if suffix.isascii() and suffix.isdigit():
                watermark = max(watermark, int(suffix))
        return watermark

    @staticmethod
    def _render_config_value(value: Any, *, snapshot: bool = True) -> str:
        """Render a typed proposal or a ``change_log`` snapshot for attention.

        Snapshots store scalars as text and containers as JSON. A staged value
        already has its type, so text keeps its original spelling.
        """
        if value is None:
            return "unset"
        if snapshot:
            if value in ("True", "False"):
                value = value == "True"
            else:
                try:
                    value = json.loads(value)
                except json.JSONDecodeError:
                    return value
        elif isinstance(value, (str, float)):
            return str(value)
        sort_keys = not snapshot
        if isinstance(value, list) and value:
            from .formatting._style import one_line

            return one_line(" · ".join(
                item if isinstance(item, str) else json.dumps(item, sort_keys=sort_keys)
                for item in value
            ))
        return json.dumps(value, sort_keys=sort_keys)

    @staticmethod
    def _attention_item(
        *,
        item_id: str,
        tier: int,
        item_type: str,
        title: str,
        deep_link: dict[str, Any],
        created_at: str | None,
        meta: dict[str, Any] | None = None,
        ackable: bool = False,
        body: str | None = None,
    ) -> dict[str, Any]:
        return {
            "id": item_id,
            "tier": tier,
            "type": item_type,
            "title": title,
            # Optional expandable detail: the collapsed row shows the title, the
            # inbox reveals this prose on demand. None for items that say all
            # they need to in one line.
            "body": body,
            "deep_link": deep_link,
            "created_at": created_at,
            "meta": meta or {},
            "ackable": ackable,
        }

    def search_communications(
        self,
        *,
        target_id: str | None = None,
        role_set: str | None = None,
        kind: str | None = None,
        since: str | None = None,
        until: str | None = None,
        substring: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        return self.store.search_communications(
            target_id=target_id,
            role_set=role_set,
            kind=kind,
            since=since,
            until=until,
            substring=substring,
            limit=limit,
        )

    def get_blame(self, label: str) -> Any:
        self.sync_transcripts()
        return self.store.get_blame(label)

    def get_shadowing_report(self) -> Any:
        # Both reports ask a per-node context question of the whole graph;
        # one load and one index answer the whole sweep.
        nodes = self.store.list_nodes()
        contexts = self.navigation.build_context_index(nodes)
        rows = []
        for node in nodes:
            if node.status == "prenode":
                continue
            context = contexts.get_context(node.label)
            for warning in context.shadowing_warnings:
                rows.append(
                    {
                        "shadowing_node": warning.introduced_here,
                        "original_definition_nodes": warning.upstream_sources,
                        "variable": warning.variable,
                    }
                )
        return rows

    def get_assumption_report(self) -> Any:
        report: dict[str, dict[str, Any]] = {}
        nodes = self.store.list_nodes()
        contexts = self.navigation.build_context_index(nodes)
        stable_nodes = [node for node in nodes if node.status != "prenode"]
        for node in stable_nodes:
            for assumption in node.assumptions:
                report.setdefault(assumption, {"introduced_by": [], "used_by": []})
                report[assumption]["introduced_by"].append(node.label)
            context = contexts.get_context(node.label)
            for assumption in context.cumulative_assumptions:
                report.setdefault(assumption, {"introduced_by": [], "used_by": []})
                report[assumption]["used_by"].append(node.label)
        return [
            {
                "assumption": assumption,
                "introduced_by": sorted(set(values["introduced_by"])),
                "used_by": sorted(set(values["used_by"])),
            }
            for assumption, values in sorted(report.items())
        ]

    def flag_node(
        self,
        *,
        label: str,
        action: str = "flag",
        reason: str | None = None,
        actor: str = "agent",
        flag_token: str | None = None,
    ) -> Any:
        if action not in {"flag", "unflag"}:
            raise ValidationError("action must be 'flag' or 'unflag'.")
        if action == "unflag":
            # A clearing's ``reason`` is why the flag was cleared; the store
            # records it on the clearing's change-log row.
            return self.store.flag_node(
                label=label, flagged=False, reason=reason, actor=actor, flag_token=flag_token
            )
        return self.store.flag_node(label=label, flagged=True, reason=reason, actor=actor)

    def _write_provider_setting(
        self, provider: str, *, update_fields: Callable[[dict[str, Any]], None] | None = None,
    ) -> tuple[dict[str, Any], bool]:
        switching = False
        project_mode = self.paths.exists() and not self.paths.authoring_mode

        def prepare(config: dict[str, Any]) -> None:
            nonlocal switching
            previous = str(config.get("provider") or "")
            switching = project_mode and provider != previous
            outgoing = self._staff_roster_snapshot(config.get("staff") or []) if switching else {}
            if update_fields is not None:
                update_fields(config)
            if switching:
                self._apply_provider_staffing(config, provider)
                memory = dict(config.get("staff_memory") or {})
                memory[previous] = outgoing
                config["staff_memory"] = memory

        config = self.store.update_provider_setting(provider, prepare=prepare)
        self.invalidate_runtime_state("provider", "transcripts", "search", "staffing")
        return config, switching

    def update_provider_setting(
        self, provider: str, *, setup_lock_wait: float | None = None
    ) -> dict[str, Any]:
        """Set the provider; a switch runs the incoming provider's initial
        setup, each action waiting ``setup_lock_wait`` in all for the compose
        mutex where it is given, and requests a compose."""
        config, switching = self._write_provider_setting(provider)
        # A provider switch wires the incoming harness the way initialization
        # does: its own initial setup actions, in its order (the configure
        # step of every provider retires the previous harness's OpenPhysics
        # artifacts before it writes), and then a compose, which is what fills
        # the discovery directories that step prepared. Retiring the outgoing
        # harness's artifacts without rendering the incoming one's would leave
        # the workspace with neither. The provider has changed whether or not
        # that wiring succeeds, so a failure is logged and left to the
        # readiness rows — which name the repair — rather than reported as a
        # failure to set the provider.
        #
        # A switch answers what its setup did beside the config: the result of
        # each action that completed, and the failure's message where one
        # raised. The config is read again last, so it
        # is the one ``GET /settings`` answers after the call.
        if switching:
            results: list[Any] = []
            error: str | None = None
            try:
                self.run_initial_provider_setup(results, lock_wait=setup_lock_wait)
            except Exception as exc:
                self.logger.warning(
                    "provider",
                    "provider_switch_setup_failed",
                    "The provider changed, but its initial setup did not complete; "
                    "readiness names the repair.",
                    context={
                        "provider": provider,
                        "exception_type": type(exc).__name__,
                        "exception": str(exc),
                    },
                )
                error = str(exc) if str(exc).strip() else type(exc).__name__
            self.request_compose(trigger=f"provider_switch:{provider}")
            return {
                **self.get_settings(),
                "provider_setup": {"results": results, "error": error},
            }
        return config

    def _staff_roster_snapshot(
        self, roster: Sequence[Any] | None = None,
    ) -> dict[str, dict[str, Any]]:
        """The subagent roster's ``model`` / ``effort``, keyed by role-set key —
        the shape ``staff_memory`` holds and a member patch takes."""
        from .skills.compositor import role_set_key

        snapshot: dict[str, dict[str, Any]] = {}
        if roster is None:
            roster = self.get_settings().get("staff") or []
        for member in roster:
            if not isinstance(member, Mapping) or member.get("slot") != "subagent":
                continue
            roles = staff_member_roles(member)
            snapshot[role_set_key(roles)] = {
                "model": member.get("model"),
                "effort": member.get("effort"),
            }
        return snapshot

    def _apply_provider_staffing(self, config: dict[str, Any], provider: str) -> None:
        from .providers.model_catalog import CATALOGS
        from .store.project_state import apply_staff_patch

        roster = list(config.get("staff") or [])
        current = self._staff_roster_snapshot(roster)
        remembered = (config.get("staff_memory") or {}).get(provider)
        patch: dict[str, Any] = {
            key: {"model": None, "effort": None} for key in current
        }
        seeded = None
        if isinstance(remembered, Mapping):
            for key in current:
                fields = remembered.get(key)
                if isinstance(fields, Mapping):
                    patch[key] = {"model": fields.get("model"), "effort": fields.get("effort")}
        else:
            preset = (CATALOGS.get(provider) or {}).get("default_preset")
            if preset:
                assignments = self._staffing_preset_patch(
                    str(preset), roster=roster, provider_name=provider,
                )
                patch.update(assignments)
                if assignments:
                    seeded = preset
        if patch:
            refusals = [
                message for key, fields in patch.items()
                for message in self._staff_model_effort_refusals(key, fields)
            ]
            if refusals:
                raise ValidationError(" ".join(refusals))
            config["staff"] = apply_staff_patch(roster, patch, subagents_only=True)
            config.pop("staffing", None)
        if seeded is not None:
            config["staff_seeded_preset"] = seeded

    def run_initial_provider_setup(
        self, results: list[Any] | None = None, *, lock_wait: float | None = None
    ) -> list[Any]:
        """Run the setup actions the active provider names for initialization
        and for a provider switch, in the order it names them.

        Each action's result is appended to ``results`` as the action
        completes, so a caller holding the list keeps the results of the
        actions that ran before one that raised; the raise still leaves this
        method. Answers the list. Each action takes the compose mutex in
        :meth:`run_provider_setup_action`, with ``lock_wait`` where it is given
        and the mutex's own wait otherwise.

        Nothing here is gated on a person: an adapter names only the steps that
        take marker-verified OpenPhysics artifacts and write provider-owned
        files. Every other action runs when a person asks for it.
        """
        answered = results if results is not None else []
        bounded = {} if lock_wait is None else {"lock_wait": lock_wait}
        for action_id in self.provider.initial_setup_action_ids():
            answered.append(self.run_provider_setup_action(action_id=action_id, **bounded))
        return answered

    def _git_enabled(self) -> bool:
        """Effective ``capabilities.git.enabled`` (cascade-merged)."""
        return self._capability_enabled(self.get_settings().get("capabilities") or {}, "git")

    def _git_committing_as_placeholder(self) -> bool:
        """Whether the repo's committer identity needs the user's attention — the
        inbox item's raise condition. Two states qualify:

        - it commits under the OpenPhysics placeholder (the ordinary case: the
          host supplied nothing to inherit);
        - it resolves no usable identity at all, which breaks every commit. Git
          demands both halves, so a lone name or a lone email is unusable too.

        Reading the identity the repo actually resolves — rather than the config
        that was meant to produce it — means the item is true however the state
        arose, and self-clears the moment a real identity is set. Cheap on this
        path: `current_committer_identity` bails filesystem-only when git is
        unusable or the root is not a repo."""
        if not self._git_enabled():
            return False
        from .capabilities.git import (
            _PLACEHOLDER_COMMITTER_EMAIL,
            _PLACEHOLDER_COMMITTER_NAME,
            current_committer_identity,
            inheritable_identity_present,
        )

        name, email = current_committer_identity(self.paths)
        if (name, email) == (_PLACEHOLDER_COMMITTER_NAME, _PLACEHOLDER_COMMITTER_EMAIL):
            return True
        if name and email:
            return False
        # Partially or wholly unset locally. Only a problem when the host cannot
        # supply the missing half either — `current_committer_identity` already
        # reflects the global fallback, so reaching here with a gap means there is
        # none, unless git could not be asked at all.
        return inheritable_identity_present(self.paths) is False

    #: The project's Python-minor pin. Committed, so the environment rebuilds
    #: to the same minor on another machine.
    PYTHON_VERSION_FILENAME = ".python-version"

    def ensure_project_venv(self, *, trigger: str) -> dict[str, Any]:
        """Create ``<project>/.venv`` from the backend's managed CPython.

        The project environment is built the way the backend's own is: the
        pinned uv, under the bootstrap's containment environment
        (:func:`oscompat.apphome.containment_env`), from an interpreter named by
        explicit hardware architecture. Left to uv's ordinary discovery the venv
        would take whatever Python the host happens to offer, at whatever
        architecture — which is what the capability then advertises to agents.

        Called at initialization, from the daemon's startup derivations, on a
        capability-enable transition, and by the Install action. Idempotent: a
        working ``.venv`` is left exactly as it is, and never ``--clear``ed,
        which would wipe every installed package.

        Best-effort throughout — a project must initialize, and a daemon must
        boot, on a machine where this cannot run. A failure is logged
        (``project_venv_create_failed``) and recorded for the
        ``capability_python_venv`` readiness row; it never raises.

        Returns a status dict: ``{"status": skipped|created|failed, ...}``.
        """
        from .capabilities.python import PythonConfig, record_venv_create_failure
        from .oscompat import resolve_project_venv_interpreter

        if self.paths.authoring_mode:
            return {"status": "skipped", "reason": "authoring_mode"}
        if not self.initialized():
            return {"status": "skipped", "reason": "uninitialized"}
        try:
            config = PythonConfig.from_capabilities(
                self.get_settings().get("capabilities") or {}
            )
        except Exception:
            return {"status": "skipped", "reason": "unreadable_config"}
        if not config.enabled:
            return {"status": "skipped", "reason": "disabled"}
        if resolve_project_venv_interpreter(self.paths.root) is not None:
            # The environment already exists; whatever a previous attempt said
            # about it no longer stands.
            record_venv_create_failure(self.paths.root, None)
            return {"status": "skipped", "reason": "exists"}
        if not self._project_venv_lock.acquire(blocking=False):
            return {"status": "skipped", "reason": "in_flight"}
        try:
            with self._project_venv_write():
                return self._create_project_venv(trigger, config)
        finally:
            self._project_venv_lock.release()

    def _create_project_venv(self, trigger: str, config: Any) -> dict[str, Any]:
        """The creation itself, under :attr:`_project_venv_lock`.

        Reached only with no working environment in place, so anything already
        at the target is either a directory a killed or timed-out ``uv venv``
        left behind — uv refuses a non-empty target for good, so every later
        attempt including the Install button the readiness row names would fail
        identically — or an environment whose base build was removed.
        """
        from .capabilities.python import record_venv_create_failure, venv_access_failure
        from .oscompat import (
            project_venv_dir,
            project_venv_interpreter_path,
            resolve_project_venv_interpreter,
        )

        try:
            if resolve_project_venv_interpreter(self.paths.root, raise_on_error=True):
                record_venv_create_failure(self.paths.root, None)
                return {"status": "skipped", "reason": "exists"}
        except OSError as exc:
            return self._record_venv_failure(
                trigger, request=None, detail=venv_access_failure(exc)
            )

        request = self._project_venv_request(config)
        if request is None:
            return self._record_venv_failure(
                trigger,
                request=None,
                detail=(
                    "No CPython build is pinned for this platform and CPU "
                    "family, so no interpreter can be requested."
                ),
            )
        uv_path = resolve_uv(explicit_path=self._configured_uv_path())
        if not uv_path:
            return self._record_venv_failure(
                trigger,
                request=request,
                detail=(
                    "uv not found (checked the integration.uv_path override, "
                    "the backend install's recorded uv, and PATH)."
                ),
            )

        venv_dir = project_venv_dir(self.paths.root)
        interpreter_path = project_venv_interpreter_path(self.paths.root)
        try:
            entry_mode = interpreter_path.lstat().st_mode
        except (FileNotFoundError, NotADirectoryError):
            entry_mode = 0
        except OSError as exc:
            return self._record_venv_failure(
                trigger, request=request, detail=venv_access_failure(exc)
            )
        # A dangling link points to a removed base build. Reinstalling the
        # same minor restores it with its packages. Windows writes a real
        # launcher, which the resolver above already preserves.
        if stat.S_ISLNK(entry_mode):
            return {"status": "skipped", "reason": "unresolved_interpreter"}
        if stat.S_ISREG(entry_mode):
            record_venv_create_failure(self.paths.root, None)
            return {"status": "skipped", "reason": "exists"}
        if os.path.exists(venv_dir):
            shutil.rmtree(venv_dir, ignore_errors=True)

        venv_dir = str(venv_dir)
        try:
            completed = subprocess.run(
                [uv_path, "venv", venv_dir, "--python", request],
                cwd=str(self.paths.root),
                env={**os.environ, **containment_env()},
                capture_output=True,
                text=True,
                timeout=INSTALL_COMMAND_TIMEOUT_S,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return self._record_venv_failure(
                trigger, request=request, detail=f"{type(exc).__name__}: {exc}"
            )
        if completed.returncode != 0:
            tail = (completed.stderr or completed.stdout or "").strip()[-500:]
            return self._record_venv_failure(
                trigger,
                request=request,
                detail=f"uv venv failed (exit {completed.returncode}): {tail}",
            )

        try:
            interpreter = resolve_project_venv_interpreter(self.paths.root, raise_on_error=True)
        except OSError as exc:
            return self._record_venv_failure(
                trigger, request=request, detail=venv_access_failure(exc)
            )
        if interpreter is None:
            # uv answered zero without leaving an interpreter behind. Reporting
            # "created" here would tell readiness the environment is there.
            return self._record_venv_failure(
                trigger,
                request=request,
                detail=f"uv venv reported success but left no interpreter at {venv_dir}.",
            )

        record_venv_create_failure(self.paths.root, None)
        self.logger.info(
            "capabilities",
            "project_venv_created",
            "Created the project's Python environment.",
            context={"trigger": trigger, "request": request, "venv": venv_dir},
        )
        # The interpreter the Python capability reports, the environment its
        # package probes run under, and its two readiness rows all just changed.
        self.invalidate_host_topology()
        return {"status": "created", "request": request}

    #: Where a rebuild parks the package list it froze. Under the project's
    #: `.openphysics/` working area — never beside `.venv` and never inside it,
    #: so a user cannot accidentally commit it and step three cannot delete it.
    PROJECT_VENV_SNAPSHOT_FILENAME = "venv-rebuild-packages.txt"

    def project_venv_snapshot_path(self) -> Path:
        """The package snapshot a project-environment rebuild writes."""
        return self.paths.openphysics_dir / self.PROJECT_VENV_SNAPSHOT_FILENAME

    @contextmanager
    def _project_venv_write(self) -> Iterator[None]:
        """Count the caller as writing one of the project's package environments.

        **Named for ``.venv``, but wider than it.** The block covers whatever
        writes the project tree on behalf of a capability: the Python
        environment under ``<project>/.venv``, and equally Julia's
        ``Project.toml``/``Manifest.toml``, which ``Pkg.add --project=<root>``
        records in the project root. A reader asking "what makes this true"
        should go by the list in :meth:`project_venv_write_in_flight`, not by
        the name.

        Entering here is what makes a writer visible to that reader, and so to a
        shutdown wait. Every acquisition of :attr:`_project_venv_lock` is paired
        with an entry, and a writer that takes no lock — any install's command
        loop, which runs against an environment that already exists — enters on
        its own.

        Re-entrant by construction: a count under its own mutex, so a writer
        nested inside another leaves it at the outer writer's level rather than
        at zero.
        """
        with self._venv_writers_lock:
            self._venv_writers += 1
        try:
            yield
        finally:
            with self._venv_writers_lock:
                self._venv_writers -= 1

    def project_venv_rebuild_in_flight(self) -> bool:
        """Whether a project-environment rebuild is running on this daemon."""
        with self._venv_rebuild_lock:
            return self._venv_rebuild_job.get("state") == "running"

    def project_venv_write_in_flight(self) -> bool:
        """Whether anything in this process is writing a package environment
        of the project.

        What a shutdown wait asks, and the answer has to hold whichever path
        started the write — the daemon's startup derivations, the
        capability-enable transition, either family's Install action, or a
        rebuild. The method keeps ``venv`` in its name for the environment it
        was built around; the enumeration below is what it actually covers.

        Two contributions, and both are load-bearing:

        * the write counter (:meth:`_project_venv_write`) covers the writers
          themselves: a creation through :meth:`ensure_project_venv` for as long
          as it runs, whether the startup derivations or a capability-enable
          started it; **any** Install action's command loop — ``uv pip install``
          unpacking into ``.venv/lib/.../site-packages``, and equally
          ``Pkg.add --project=<root>`` rewriting the project's own
          ``Project.toml``/``Manifest.toml`` — for as long as it runs, which
          ``INSTALL_COMMAND_TIMEOUT_S`` allows to be half an hour; and a rebuild
          for its whole sequence. The counter is the contract here, not the lock
          — an Install into an environment that already exists takes no lock at
          all, because :meth:`ensure_project_venv` returns at its ``"exists"``
          early-out above the acquisition, and that is the ordinary case for
          every project initialization built an environment for;
        * the rebuild job record additionally covers the hand-off window
          between :meth:`rebuild_project_venv` recording the job and its worker
          thread reaching that lock, which the counter cannot see.

        Bounded to this process by construction. A config write through the MCP
        tool surface runs the same creation inside the MCP server's own process,
        against that process's own lock, which no reader here can observe.
        """
        with self._venv_writers_lock:
            if self._venv_writers > 0:
                return True
        return self.project_venv_rebuild_in_flight()

    def project_venv_rebuild_status(self) -> dict[str, str]:
        """``{rebuild_state, rebuild_message}`` for the capabilities report.

        Parallel to Install's ``install_state`` / ``install_message`` rather
        than sharing them, so the extension can tell a package install from an
        environment rebuild and render each in its own control.
        """
        with self._venv_rebuild_lock:
            job = dict(self._venv_rebuild_job)
        return {
            "rebuild_state": job.get("state") or "",
            "rebuild_message": job.get("message", ""),
        }

    def rebuild_project_venv(self) -> dict[str, Any]:
        """Rebuild ``<project>/.venv`` on its intended base build, keeping the
        packages installed into it.

        Install cannot do this: :meth:`ensure_project_venv` returns early for an
        environment that resolves, and that early return is what protects a
        working environment's packages. So this is its own affordance, and it
        must never become a branch of Install.

        Fire-and-notify, in Install's shape: pre-flight runs synchronously and
        returns ``{ok: false, message}``; a validated rebuild returns
        ``{ok: true, started: true, message}`` and runs on a daemon worker that
        bumps the ``settings`` revision when it finishes, so the extension
        refreshes over the existing ``settings_changed`` channel.

        The sequence, and why it needs no staging directory: ``uv venv`` bakes
        the creation path into ``bin/activate``, so building beside the real
        path and renaming breaks activation silently. The safe order avoids a
        rename entirely — freeze the package list to a file outside ``.venv``,
        abort if that fails (nothing has been touched), remove and recreate at
        the real path, reinstall from the file.
        """
        from .capabilities.python import PythonConfig, venv_access_failure
        from .oscompat import resolve_project_venv_interpreter

        if self.paths.authoring_mode:
            return {
                "ok": False,
                "message": "The OpenPhysics source checkout has no project environment.",
            }
        if not self.initialized():
            return {"ok": False, "message": "This folder is not an OpenPhysics project."}
        try:
            config = PythonConfig.from_capabilities(
                self.get_settings().get("capabilities") or {}
            )
        except Exception as exc:
            return {"ok": False, "message": f"Could not read the Python settings: {exc}"}
        if not config.enabled:
            return {
                "ok": False,
                "message": "The Python capability is off for this project.",
            }
        try:
            interpreter = resolve_project_venv_interpreter(self.paths.root, raise_on_error=True)
        except OSError as exc:
            return {"ok": False, "message": venv_access_failure(exc)}
        if interpreter is None:
            return {
                "ok": False,
                "message": (
                    "There is no project Python environment to rebuild; press "
                    "Install under Settings \u2192 Capabilities to create one."
                ),
            }
        uv_path = resolve_uv(explicit_path=self._configured_uv_path())
        if not uv_path:
            return {
                "ok": False,
                "message": "uv not found (checked the integration.uv_path "
                "override, the backend install's recorded uv, and PATH). "
                "Repair the OpenPhysics backend installation or set "
                "integration.uv_path.",
            }
        with self._venv_rebuild_lock:
            if self._venv_rebuild_job.get("state") == "running":
                return {
                    "ok": False,
                    "message": "A rebuild of the project's Python environment is "
                    "already running.",
                }
            self._venv_rebuild_job = {"state": "running", "message": ""}
        from .capabilities.python import set_venv_rebuild_in_flight

        set_venv_rebuild_in_flight(self.paths.root, True)
        self.invalidate_reports()
        try:
            worker = threading.Thread(
                target=self._run_project_venv_rebuild,
                args=(uv_path, config),
                name="openphysics-venv-rebuild",
                daemon=True,
            )
            worker.start()
        except Exception as exc:
            message = f"Could not start the environment rebuild worker: {exc}"
            # The worker never ran, so `.venv` is untouched. This arm is also
            # the only one on the request thread rather than the worker, and so
            # the only one holding neither the lock nor the write counter — a
            # pass here would compose outside the window the shutdown wait
            # watches, for an environment that did not change.
            self._finish_project_venv_rebuild(message, ok=False, recompose=False)
            return {"ok": False, "started": False, "message": message}
        return {
            "ok": True,
            "started": True,
            "message": "Rebuilding the project's Python environment\u2026",
        }

    def _run_project_venv_rebuild(self, uv_path: str, config: Any) -> None:
        """Worker body for one environment rebuild. Never raises.

        Holds :attr:`_project_venv_lock` for the whole sequence, not merely
        through the recreation's own narrow acquisition inside
        :meth:`ensure_project_venv`: without that, another caller could
        recreate the directory while this one installs into it.
        """
        from .capabilities.python import venv_access_failure
        from .oscompat import project_venv_dir, resolve_project_venv_interpreter

        with self._project_venv_lock, self._project_venv_write():
            try:
                try:
                    source = self._project_venv_rebuild_source(uv_path)
                    if source is not None:
                        # Record the list before deletion so an interrupted
                        # rebuild can recover its package set.
                        self._record_venv_rebuild_snapshot(str(source[0]))
                        resolve_project_venv_interpreter(self.paths.root, raise_on_error=True)
                except OSError as exc:
                    self._finish_project_venv_rebuild(
                        venv_access_failure(exc), ok=False, recompose=False
                    )
                    return
                if source is None:
                    # Step two: nothing has been touched.
                    self._finish_project_venv_rebuild(
                        "Could not read the current package list, so the "
                        "environment was left as it is.",
                        ok=False,
                        # The one arm that returns before the snapshot record
                        # and before the tree is removed: `.venv` is
                        # byte-for-byte what it was, so there is nothing for a
                        # pass to recompose over.
                        recompose=False,
                    )
                    return
                snapshot, pins = source
                shutil.rmtree(project_venv_dir(self.paths.root), ignore_errors=True)
                created = self.ensure_project_venv(trigger="venv_rebuild")
                if created.get("status") != "created":
                    self._finish_project_venv_rebuild(
                        "The project's Python environment could not be recreated. "
                        f"The recorded list is at {snapshot}.",
                        ok=False,
                    )
                    return
                failed = self._reinstall_project_venv(uv_path, pins, snapshot)
                if failed:
                    self._finish_project_venv_rebuild(
                        "Rebuilt the project's Python environment. "
                        f"{len(failed)} package(s) could not be reinstalled: "
                        f"{', '.join(failed)}. The recorded list is at {snapshot}.",
                        ok=False,
                    )
                    return
                self._record_venv_rebuild_snapshot(None)
                self._finish_project_venv_rebuild(
                    "Rebuilt the project's Python environment; "
                    f"{len(pins)} package(s) reinstalled.",
                    ok=True,
                )
            except Exception as exc:  # a worker must never die silently
                self._finish_project_venv_rebuild(
                    f"The environment rebuild failed: {exc}", ok=False
                )

    def _project_venv_rebuild_source(
        self, uv_path: str
    ) -> tuple[Path, list[str]] | None:
        """The package list this rebuild restores, and the file holding it.

        ``None`` when there is no list to be had, which is the one state that
        aborts before anything is touched.

        **A record left by an unfinished rebuild wins over the live
        environment.** That rebuild may have already emptied it: the window this
        whole mechanism exists for leaves a venv that resolves, runs and holds
        nothing, and the ``capability_python_venv`` row then tells the user that
        rebuilding again reinstalls from the recorded list. Freezing the live
        environment at that point would overwrite the only copy of the set with
        nothing and report a clean rebuild of zero packages — the remedy
        destroying the thing it promised to restore.

        The cost of that rule, stated: a package installed into the degraded
        environment between the failed rebuild and the retry is not in the
        recorded list and is dropped. The live environment is the degraded one
        by construction, so the recorded set is the better of the two, and
        Install records its pins in ``requirements.txt`` either way.

        An empty or unreadable recorded file is not a list, so it falls through
        to the freeze: a genuinely empty environment freezes to the same
        nothing, and a record that outlived its file stops being honoured.
        """
        from .oscompat import resolve_project_venv_interpreter

        recorded = self._recorded_venv_rebuild_pins()
        if recorded is not None:
            return recorded
        interpreter = resolve_project_venv_interpreter(self.paths.root, raise_on_error=True)
        if interpreter is None:
            return None
        pins = self._freeze_project_venv(uv_path, interpreter)
        if pins is None:
            return None
        snapshot = self.project_venv_snapshot_path()
        try:
            snapshot.parent.mkdir(parents=True, exist_ok=True)
            snapshot.write_text("".join(f"{pin}\n" for pin in pins), encoding="utf-8")
        except OSError as exc:
            self.logger.warning(
                "capabilities",
                "project_venv_rebuild_failed",
                "Could not write the package snapshot for the rebuild.",
                context={"snapshot": str(snapshot), "detail": str(exc)},
            )
            return None
        return snapshot, pins

    def _recorded_venv_rebuild_pins(self) -> tuple[Path, list[str]] | None:
        """The unfinished rebuild's own list, when one is recorded and readable."""
        try:
            recorded = self.store.venv_rebuild_snapshot()
        except Exception:
            return None
        if not recorded:
            return None
        path = Path(recorded)
        try:
            pins = [
                line.strip()
                for line in path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
        except OSError:
            return None
        if not pins:
            return None
        self.logger.info(
            "capabilities",
            "project_venv_rebuild_resumed",
            "Rebuilding from the package list an unfinished rebuild recorded.",
            context={"snapshot": str(path), "packages": len(pins)},
        )
        return path, pins

    def _freeze_project_venv(self, uv_path: str, interpreter: str) -> list[str] | None:
        """The environment's package pins, or ``None`` when the freeze failed."""
        try:
            completed = subprocess.run(
                [uv_path, "pip", "freeze", "--python", interpreter],
                cwd=str(self.paths.root),
                env={**os.environ, **containment_env()},
                capture_output=True,
                text=True,
                timeout=INSTALL_COMMAND_TIMEOUT_S,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if completed.returncode != 0:
            return None
        return [line.strip() for line in (completed.stdout or "").splitlines() if line.strip()]

    def _reinstall_project_venv(
        self, uv_path: str, pins: list[str], snapshot: Path
    ) -> list[str]:
        """Reinstall ``pins`` into the recreated environment; return the failures.

        The whole file in one call first, because that is the correct one when
        it works: it resolves the set together, and the snapshot came from an
        environment where the set was consistent by construction.

        The per-package loop is the salvage path, and it is not optional.
        ``uv pip install -r`` resolves the entire file as one dependency graph
        *before* installing anything, so a single unresolvable pin aborts the
        whole operation and leaves **zero** packages — not most of them. Without
        the loop, the modal case this affordance exists for (a package with no
        native wheel) would leave the rebuilt environment exactly as empty as
        the deletion it replaces.
        """
        from .oscompat import project_venv_dir

        if not pins:
            return []
        venv_dir = str(project_venv_dir(self.paths.root))
        if self._run_uv_install(uv_path, ["--python", venv_dir, "-r", str(snapshot)]):
            return []
        failed: list[str] = []
        for pin in pins:
            if not self._run_uv_install(uv_path, ["--python", venv_dir, pin]):
                failed.append(pin)
        return failed

    def _run_uv_install(self, uv_path: str, args: list[str]) -> bool:
        try:
            completed = subprocess.run(
                [uv_path, "pip", "install", *args],
                cwd=str(self.paths.root),
                env={**os.environ, **containment_env()},
                capture_output=True,
                text=True,
                timeout=INSTALL_COMMAND_TIMEOUT_S,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return completed.returncode == 0

    def _record_venv_rebuild_snapshot(self, path: str | None) -> None:
        """Park — or clear — the unfinished-rebuild record. Best-effort."""
        try:
            self.store.record_venv_rebuild_snapshot(path)
        except Exception as exc:
            self.logger.warning(
                "capabilities",
                "project_venv_rebuild_record_failed",
                "Could not record the environment rebuild's package snapshot.",
                context={"snapshot": path, "detail": str(exc)},
            )

    def _finish_project_venv_rebuild(
        self, message: str, *, ok: bool, recompose: bool = True
    ) -> None:
        """Record one rebuild outcome and signal the UI. Never raises.

        The two in-flight markers flip **last**, after the cache invalidation,
        the recompose and the revision bump: they are what a waiter — the
        shutdown gate, a second request, the readiness row — reads as "this
        worker is done", and a marker cleared ahead of the work it covers would
        be a lie about a thread still running.

        **The recompose runs here, inline, and that placement is the point.**
        The caller is still inside ``_run_project_venv_rebuild``'s
        ``_project_venv_write()`` block, so the pass completes before the write
        counter drops and therefore inside the window
        :meth:`project_venv_write_in_flight` reports — which is what the
        daemon's shutdown wait reads. Leaving it to the reconcile loop instead
        would schedule it a tick (2 s) later, after that counter dropped and
        after the wait had returned, and the pass would write the harness's
        agent files past the point the engine reported itself stopped. Nothing
        pokes that loop for this, so the delay is the full interval.

        ``recompose`` is false only for an arm that changed nothing on disk.
        It defaults true so a new arm is covered by writing it, not by
        remembering to opt in.
        """
        from .capabilities.python import (
            clear_venv_architecture_cache,
            set_venv_rebuild_in_flight,
        )

        try:
            from .capabilities.base import clear_package_presence_cache

            # The interpreter, its architecture reading and every package probe
            # against it are all about a build that no longer exists.
            clear_venv_architecture_cache()
            clear_package_presence_cache()
            self.invalidate_host_topology()
            if recompose:
                # ``wait`` left true deliberately: an owning demand runs its
                # pass on this thread, which is the thread holding the write
                # counter open. Safe against the lock this worker also holds —
                # no compose path acquires ``_project_venv_lock``, and the one
                # call that could re-enter it would be carried by its
                # reentrancy anyway.
                self.request_compose(trigger="venv_rebuild")
            self.store.bump_settings_revision()
            self.logger.info(
                "capabilities",
                "project_venv_rebuilt" if ok else "project_venv_rebuild_failed",
                message,
            )
        except Exception:
            pass  # signal-only; the outcome is recorded in the job map below
        set_venv_rebuild_in_flight(self.paths.root, False)
        with self._venv_rebuild_lock:
            self._venv_rebuild_job = {
                "state": "done" if ok else "failed",
                "message": message,
            }

    def _project_venv_request(self, config: Any) -> str | None:
        """What to hand ``uv venv --python``.

        The ``capabilities.python.interpreter`` path or selector, or the uv key naming one managed CPython
        build for this machine, at the project's pinned minor.
        """
        if config.interpreter:
            return project_executable_path(str(config.interpreter), self.paths.root)
        return python_request(self._project_python_minor())

    def _project_python_minor(self) -> str:
        """The project's ``.python-version`` minor, written from the daemon's own
        when the file is absent.

        Minor only, so the pin stays portable across machines and patch
        upgrades repoint the venv transparently. A project pinned to a minor the
        backend does not carry gets it downloaded into the same containment
        directory, so the pin keeps working across a backend that moved on.
        """
        pin_file = self.paths.root / self.PYTHON_VERSION_FILENAME
        try:
            recorded = pin_file.read_text(encoding="utf-8").strip().splitlines()
        except OSError:
            recorded = []
        if recorded:
            parts = recorded[0].strip().split(".")
            if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
                return f"{parts[0]}.{parts[1]}"
        minor = f"{sys.version_info.major}.{sys.version_info.minor}"
        try:
            pin_file.write_text(f"{minor}\n", encoding="utf-8")
        except OSError:
            pass
        return minor

    def _record_venv_failure(
        self, trigger: str, *, request: str | None, detail: str
    ) -> dict[str, Any]:
        """Log one venv-creation failure and park it for the readiness row."""
        from .capabilities.python import record_venv_create_failure

        record_venv_create_failure(self.paths.root, detail)
        self.logger.warning(
            "capabilities",
            "project_venv_create_failed",
            "Could not create the project's Python environment.",
            context={"trigger": trigger, "request": request, "detail": detail},
        )
        self.invalidate_capabilities_report()
        return {"status": "failed", "request": request, "detail": detail}

    def _reconcile_python_venv_on_enable(self, was_enabled: bool) -> None:
        """Create the project environment when the Python capability just
        flipped off→on through a settings write. A no-op otherwise, and
        idempotent when it fires."""
        if was_enabled:
            return
        if not self._capability_enabled(
            self.get_settings().get("capabilities") or {}, "python"
        ):
            return
        self.ensure_project_venv(trigger="capability_enabled")

    def _python_capability_enabled(self) -> bool:
        """Effective ``capabilities.python.enabled`` (cascade-merged)."""
        try:
            return self._capability_enabled(
                self.get_settings().get("capabilities") or {}, "python"
            )
        except Exception:
            return False

    def _ensure_git_workspace(self) -> None:
        """Workspace setup + initial commit, with immediate report freshness.

        The three setup call sites (wizard finish, CLI init, the later-enable
        flip) all write the project's *first* identity, which is the moment the
        panel most needs to read it correctly — so the invalidation lives here
        rather than at each of them, where a fourth caller could forget it."""
        from .capabilities.git import ensure_git_workspace_and_initial_commit

        ensure_git_workspace_and_initial_commit(self.paths, logger=self.logger)
        self._invalidate_git_identity_cache()
        # Workspace setup and its identity write are represented only by the Git
        # identity capability overlay. They do not alter executable discovery or
        # readiness rows, so invalidate that outer report alone.
        self.invalidate_capabilities_report()

    def reconcile_git_identity(self) -> dict[str, Any]:
        """Bring the repo's committer identity in line with config at daemon start.

        The write-through covers a live settings edit and workspace setup covers
        project creation, but neither reaches a project that already existed when
        the identity mechanism landed, or one whose host identity has since
        disappeared. Both leave a repo git will not commit under, with nothing to
        repair it — so the daemon re-applies on every boot.

        Cheap and idempotent: skips unless git is enabled and usable, and a repo
        already carrying the right identity is rewritten with the same values.
        Never raises — a git problem must not stop the daemon booting."""
        try:
            if not self._git_enabled():
                return {"status": "skipped", "reason": "disabled"}
            from .capabilities.git import apply_committer_identity

            result = apply_committer_identity(self.paths, logger=self.logger)
            self._invalidate_git_identity_cache()
            # Reconcile is an in-process write-through path at daemon startup.
            # Even an idempotent write can repair external drift, so do not leave
            # a just-read identity block resident for its short TTL.
            self.invalidate_capabilities_report()
            return result
        except Exception:  # pragma: no cover - defensive; boot must not fail
            self.logger.warning(
                "daemon",
                "git_identity_reconcile_failed",
                "Could not reconcile the committer identity at startup.",
                context={"project_root": str(self.paths.root)},
            )
            return {"status": "failed", "reason": "exception"}

    def _reconcile_git_on_enable(self, was_enabled: bool) -> None:
        """Set up the git workspace + initial commit when git just flipped
        off→on via a settings write (the later-enable path), then snapshot the
        config change. Idempotent and best-effort: a no-op when git did not
        transition on, or when the workspace already exists. Called from the two
        setters through which ``capabilities.git.enabled`` can flip —
        ``patch_config_setting`` and ``reset_config_setting`` (a reset that
        inherits the default-on) — so a git-enable through either triggers setup.
        The config snapshot below rides the same two; staff/provider/AO edits keep
        their own paths and are not snapshotted."""
        from .capabilities.git import git_commit_paths

        if not was_enabled and self._git_enabled():
            self._ensure_git_workspace()
            # The initial commit captured config.json, unless the setup failed
            # (it then made no commit, and the next setup that succeeds does).
            return
        if self._git_enabled():
            # A config write on an already-set-up workspace: snapshot the one tracked
            # file under the ignored .openphysics/ (the daemon owns config.json, so it
            # is the right process to commit it — the agent never sees the bytes).
            git_commit_paths(
                self.paths,
                message="chore(openphysics): update project config",
                add_paths=[],
                force_paths=(".openphysics/config.json",),
                logger=self.logger,
            )

    def patch_config_setting(
        self,
        *,
        path: str,
        value: Any,
        scope: str = "project",
        actor: Actor = "human",
        daemon_owned_write: bool = False,
    ) -> dict[str, Any]:
        """Write scoped config for the Settings webview.
        Delegates validation + cascade-layer routing to the store, invalidates any
        runtime caches the touched section feeds (compose re-runs reactively off
        the ``settings`` revision), and returns the resolved settings read.

        A mapping written to a group of settings is the writing of its settings
        (``store.project_state._config_write_settings``): each is validated and
        gated as if it had been written alone, one refusal refuses the write with
        every failing setting named a line each (the validator's refusals and the
        gates' together, as the accept's dry-run names them), and the store makes
        one write of all of them. What follows a write runs once for the whole
        of it: the git and environment reconciliation, the identity write-through
        where an identity setting is among the settings, the invalidation over
        their paths, and the flag sweep. A single setting fails as it does alone.

        The agent-write staging gate is in :meth:`set_config`, which calls this
        only once it has decided to apply. The refusals that live *here* are the
        two gates, :meth:`_serial_dispatch_gate_refusal` and
        :meth:`_git_identity_gate_refusal`, because they must bind every actor:
        this method is the sole caller of ``store.patch_config``, so the human
        route, the agent batch and the staged-accept all funnel through it, and
        :meth:`reset_config_setting` asks the same two of the value a reset
        falls back to. ``actor`` attributes the ``change_log`` rows.

        ``staff`` is the one path that does not reach ``store.patch_config``: it
        takes the member patch and applies it through the staffing setter, whose
        semantic validation the generic write has no equivalent for. The store's
        refusal of a whole-roster `staff` write stands behind this branch.

        ``daemon_owned_write`` carries the daemon's own write of a leaf it owns
        (``store.project_state._DAEMON_OWNED_PATHS``) past the store's refusal of
        that leaf, so the write still gets this route's cache invalidation and
        audit row. Neither the agent's ``set_config`` nor
        ``POST /settings/patch`` passes it."""
        from .store.project_state import _config_write_settings, _split_config_path

        try:
            normalized = ".".join(_split_config_path(str(path)))
        except ValidationError:
            normalized = str(path)
        if normalized == "staff":
            if scope != "project":
                raise ValidationError("staffing is project-scoped.")
            self.patch_staff_setting(value)
            return self.get_settings_resolved()
        try:
            settings = _config_write_settings(path, value)
        except ValidationError:
            # The store refuses the path itself, with the same message.
            settings = []
        if len(settings) > 1 or (settings and settings[0].path != normalized):
            refusals = self._invalid_config_paths({normalized: value})
            if refusals:
                raise ValidationError("\n".join(refusals))
        else:
            refusal = self._serial_dispatch_gate_refusal(path, value)
            if refusal is None:
                refusal = self._git_identity_gate_refusal(path, value)
            if refusal is not None:
                raise ValidationError(refusal)
        was_git = self._git_enabled()
        was_python = self._python_capability_enabled()
        was_flag_clearing = self._agent_flag_clearing_on()
        self.store.patch_config(
            path, value, scope, actor=actor, daemon_owned_write=daemon_owned_write
        )
        written = [setting.path for setting in settings]
        self._reconcile_git_on_enable(was_git)
        self._reconcile_python_venv_on_enable(was_python)
        identity = next(
            (dotted for dotted in written if dotted in self._GIT_IDENTITY_PATHS), None
        )
        if identity is not None:
            self._apply_git_identity_if_touched(identity)
        # Settings persistence succeeded above.  All side-effecting git paths
        # finish before this central path-aware invalidation, so no report can
        # remain current across a config/identity write-through.
        self._invalidate_for_config_paths(written)
        result = self.get_settings_resolved()
        # Keyed on the effective value, not on the path: ``workflow.full_auto``
        # raises agent flag clearing without naming the leaf, and it has no
        # dedicated setter: this patch route writes it, and a reset can uncover it.
        return self._sweep_flags_on_effective_rise(was_flag_clearing, result)

    def _serial_dispatch_gate_refusal(self, path: str, value: Any) -> str | None:
        """The refusal for turning ``integration.serial_dispatch`` off unapproved.

        Sequential dispatch is what keeps attribution correct without the hooks:
        one subagent at a time, so an unattributed write can only belong to the
        one that is running. Turning it off asserts the opposite — that parallel
        subagents will each be identified — and on Codex only the ``pre_call``
        hook supplies that identity.

        ``"trusted"`` is the only verdict that opens the switch. ``"unknown"``
        covers the registered-but-never-approved config, which is exactly the
        state that would break; and a partly-approved set reads ``untrusted``
        with no way to tell whether ``pre_call`` was the handler the user
        skipped.

        Returns ``None`` for every other path, for turning the setting *on*, for
        a write that leaves it off where it already was, and on every non-Codex
        provider.
        """
        from .store.project_state import _split_config_path

        if value is not False:
            return None
        try:
            dotted = ".".join(_split_config_path(str(path)))
        except ValidationError:
            return None
        if dotted != "integration.serial_dispatch":
            return None
        if getattr(self.provider, "provider_name", None) != "codex":
            return None
        if not self._serial_dispatch_enabled():
            return None
        breakdown = self.provider.hooks_trust_breakdown()
        if breakdown["verdict"] == "trusted":
            return None

        total = int(breakdown["total"])
        if total:
            standing = (
                "Codex has approved only "
                f"{int(breakdown['approved'])} of {total} of the registered "
                "OpenPhysics hooks"
            )
            remedy = "Approve the OpenPhysics hooks in Codex's hooks settings"
        else:
            standing = (
                "the OpenPhysics hooks are not registered in ~/.codex/config.toml"
            )
            remedy = (
                "Register them with the Codex setup action and approve them in "
                "Codex's hooks settings"
            )
        return (
            f"integration.serial_dispatch cannot be turned off: {standing}. "
            "Parallel dispatch identifies each subagent through the pre_call "
            "hook; without it the shared active-brief slot admits one id-less "
            "subagent at a time, and a second parallel subagent's get_brief "
            "is refused. "
            f"{remedy}, then retry."
        )

    def _git_identity_gate_refusal(self, path: str, value: Any) -> str | None:
        """The refusal for turning ``capabilities.git.use_global_identity`` on when
        the host has no identity to inherit.

        The flag means "commit as this machine's configured user". With nothing
        configured there is nothing to inherit, and honoring it would leave the
        repo with no resolvable identity at all — every commit failing with git's
        own "Please tell me who you are". The Settings panel greys the toggle in
        that state; this binds the CLI and the agent's ``setting.set_config`` to
        the same rule, since ``patch_config_setting`` is the sole caller of
        ``store.patch_config``, and binds a reset, since
        ``reset_config_setting`` asks it of the value the reset falls back to.

        Refuses only on a confident ``False`` from the probe. ``None`` — no usable
        git, no repo-free directory to probe from — is unknown, and an unprovable
        absence is not grounds to refuse.

        Returns ``None`` for every other path, for turning the flag *off*, and
        for a write that leaves it on where it already was: the gate judges a
        change, as the sequential-dispatch gate does, so a group's mapping that
        restates the flag is no refusal.
        """
        from .store.project_state import _split_config_path

        if value is not True:
            return None
        try:
            dotted = ".".join(_split_config_path(str(path)))
        except ValidationError:
            return None
        if dotted != "capabilities.git.use_global_identity":
            return None
        git = (self.get_settings().get("capabilities") or {}).get("git") or {}
        if isinstance(git, Mapping) and git.get("use_global_identity") is True:
            return None
        from .capabilities.git import inheritable_identity_present

        if inheritable_identity_present(self.paths) is not False:
            return None
        return (
            "capabilities.git.use_global_identity cannot be turned on: this "
            "machine has no git identity for the project to inherit. Set "
            "capabilities.git.user_name and capabilities.git.user_email instead."
        )

    # The settings that decide the committer identity.
    _GIT_IDENTITY_PATHS: frozenset[str] = frozenset(
        {
            "capabilities.git.use_global_identity",
            "capabilities.git.user_name",
            "capabilities.git.user_email",
        }
    )

    def _apply_git_identity_if_touched(self, path: str) -> None:
        """Write the committer identity through to ``.git/config`` when a config
        write touched one of the three identity leaves, so the repo and the
        setting never disagree. Best-effort, like every other git call."""
        from .store.project_state import _split_config_path

        try:
            dotted = ".".join(_split_config_path(str(path)))
        except ValidationError:
            return
        if dotted not in self._GIT_IDENTITY_PATHS:
            return
        from .capabilities.git import apply_committer_identity

        apply_committer_identity(self.paths, logger=self.logger)
        # The panel reads the identity back through `capabilities_report`; without
        # this the TTL would show the pre-write value for a few seconds, exactly
        # when the user is looking at the row they just edited.
        self._invalidate_git_identity_cache()

    # The settings an agent's write always stages for the user's accept,
    # whatever the gate says and whatever value is in force, a write that lowers
    # one included: a path named here, or a setting under a group named here.
    # The five autonomy settings hand the agents a decision that is otherwise the
    # user's, `flag_repair_mode` opens flagged verified nodes to them,
    # `max_rounds` and `verdict_threshold` set how much review the work gets,
    # and `integration` holds what the user lets OpenPhysics do with their
    # harness and on their machine. A person's surfaces apply them at once.
    _AGENT_ALWAYS_STAGES: frozenset[str] = frozenset(
        {
            "workflow.auto_target",
            "workflow.auto_guidance",
            "workflow.auto_node_edits",
            "workflow.auto_flag_clearing",
            "workflow.full_auto",
            "workflow.flag_repair_mode",
            "workflow.max_rounds",
            "workflow.verdict_threshold",
            "integration",
        }
    )

    @classmethod
    def _agent_write_always_stages(cls, dotted: str) -> bool:
        """Whether an agent write to the normalized ``dotted`` always stages."""
        parts = dotted.split(".")
        return any(
            ".".join(parts[:depth]) in cls._AGENT_ALWAYS_STAGES
            for depth in range(1, len(parts) + 1)
        )

    # The capability knobs an agent may apply directly: search/citation budgets,
    # feature toggles, and `enabled`. An allowlist rather than a list of
    # known-bad names, because the dangerous set is open-ended — a leaf added
    # later needs the user's eyes until someone decides otherwise.
    _AGENT_APPLIES_CAPABILITY_LEAVES: frozenset[str] = frozenset(
        {
            "arxiv_concurrency",
            "arxiv_min_interval_s",
            "citation_inter_page_delay_s",
            "citation_max_pages",
            "citation_page_size",
            "citation_result_limit",
            "citation_window",
            "default_build_policy",
            "default_max_authors",
            "enabled",
            "include_abstracts",
            "inspire_concurrency",
            "inspire_rate_tokens",
            "max_pdf_pages",
            "reachability_failure_ttl_s",
            "reachability_timeout_s",
            "reachability_ttl_s",
            "request_deadline_s",
            "scholar_enabled",
            "search_default_limit",
            "suggest_when_unclustered_count_exceeds",
        }
    )

    @classmethod
    def _agent_capability_leaf_needs_review(cls, dotted: str) -> bool:
        """Whether an agent write to this setting under ``capabilities`` must
        be staged.

        Every one must but ``capabilities.<id>.<leaf>`` with ``<leaf>`` on the
        list an agent may apply, so the kernel pool's settings stage one by one.
        Such a setting stages even at its shipped default, where the staging
        gate reads "apply". Selecting an executable is equivalent to running
        one, so a setting outside the directly-appliable set goes to the user as
        a proposal rather than being refused: the user can still ask an agent
        to set Maple up, and still decides whether that command runs on their
        machine.
        """

        parts = dotted.split(".")
        if parts[0] != "capabilities":
            return False
        return not (
            len(parts) == 3 and parts[2] in cls._AGENT_APPLIES_CAPABILITY_LEAVES
        )

    def _staff_members_by_role_set(self) -> dict[frozenset, dict[str, Any]]:
        """Current roster members keyed by their role set (order-insensitive)."""
        members: dict[frozenset, dict[str, Any]] = {}
        for entry in (self.get_settings() or {}).get("staff") or []:
            if isinstance(entry, Mapping):
                members[frozenset(staff_member_roles(entry))] = dict(entry)
        return members

    @staticmethod
    def _staff_model_effort_refusals(key: Any, fields: Mapping[str, Any]) -> list[str]:
        return [
            f"'{key}': {name} must be a string or null."
            for name in ("model", "effort")
            if fields.get(name) is not None and not isinstance(fields[name], str)
        ]

    def _staff_patch_refusal(self, patch: Any) -> str | None:
        """Why this staffing patch cannot stage, or ``None`` when it can.

        A patch is a mapping keyed by subagent member role-set key ("--"-joined
        roles), each value a mapping over ``model`` / ``effort`` (string or
        null, harness-validated like the panel's free-text promise). Judged
        whole — it stages as one pending edit, so one bad entry refuses the
        batch with every problem named. Main members are not addressable: a
        main's model and effort are the harness session's own. No member is
        switched off here — ``enabled`` is not a patch field — so the
        main-staffing invariants cannot be disturbed by a patch.
        """
        from .skills.compositor import role_set_key
        from .store.project_state import STAFF_PATCH_FIELDS

        if not isinstance(patch, Mapping) or not patch:
            return (
                "staff takes a non-empty mapping keyed by subagent member "
                'role-set key, e.g. {"calculator": {"model": "claude-opus-5"}}. '
                "workflow.get_staff_roster lists the keys."
            )
        members = self._staff_members_by_role_set()
        subagents = {
            role_set: m for role_set, m in members.items() if m.get("slot") == "subagent"
        }
        problems: list[str] = []
        for key, fields in patch.items():
            selector = frozenset(str(key).split("--"))
            if selector in members and selector not in subagents:
                problems.append(
                    f"'{key}' is a main agent — its model and effort are the "
                    "harness session's own; the patch addresses subagent members."
                )
                continue
            if selector not in subagents:
                housing = [
                    role_set_key(staff_member_roles(m))
                    for role_set, m in subagents.items()
                    if len(selector) == 1 and selector & role_set
                ]
                if housing:
                    problems.append(
                        f"'{key}' is a role inside member '{housing[0]}' — "
                        "address the member by its full role-set key."
                    )
                else:
                    problems.append(f"'{key}' matches no staffed subagent member.")
                continue
            if not isinstance(fields, Mapping) or not fields:
                problems.append(f"'{key}' needs a non-empty field mapping.")
                continue
            unknown = sorted(set(map(str, fields)) - STAFF_PATCH_FIELDS)
            if unknown:
                # The member patch's refusal of an
                # unknown field.
                problems.append(
                    f"'{key}': unknown field(s) {', '.join(unknown)} — only "
                    "model and effort are patchable; no member is switched off "
                    "here, and roster surgery stays with the user."
                )
            problems.extend(self._staff_model_effort_refusals(key, fields))
        if problems:
            return " ".join(problems)
        return None

    def set_config(
        self, *, values: Mapping[str, Any], actor: Actor = "agent"
    ) -> dict[str, Any]:
        """Write a ``{dotted_path: value}`` batch, gating each setting on its own.

        Each entry is taken apart first (``store.project_state.
        _config_write_settings``): a mapping written to a group of settings is the
        writing of its settings, and each has its own outcome, in the mapping's
        order, as the same path written alone would have. A setting still at its
        inherited value applies; one already carrying a project-scope override —
        set by the user or by an earlier write — stages as a pending edit for them
        to accept. An agent's write to a setting of :data:`_AGENT_ALWAYS_STAGES`,
        or to one under ``capabilities`` outside the knobs it may apply, stages
        whatever the gate says. Each setting is decided independently and the
        outcomes are reported per setting — config leaves do not depend on each
        other, so a rejected setting never blocks the rest and there is no
        rollback; a batch that names a setting twice treats each in turn, so the
        second meets the gate as the first left it. Each applied setting is its
        own write. The caller reads `outcomes`, never assuming the call
        succeeded or failed as a whole.

        The gate lives here rather than in ``store.patch_config`` for the reason the
        target precedent encodes: the store stays policy-free (its one existing
        caller is the human path, which must never stage), and the service holds the
        actor.
        """
        if not isinstance(values, Mapping) or not values:
            raise ValidationError("values must be a non-empty {path: value} mapping.")
        outcomes: list[dict[str, Any]] = []
        to_stage: dict[str, Any] = {}
        from .store.project_state import _config_write_settings

        for path, value in values.items():
            raw = str(path)
            # Taken apart and normalized BEFORE the staffing match. Normalizing
            # drops empty segments, so `.staff` and `staff.` both resolve to
            # `staff` downstream — matching against the raw string would let a
            # leading or trailing dot walk straight past it into an unvalidated
            # whole-map write.
            try:
                settings = _config_write_settings(raw, value)
            except ValidationError as exc:
                outcomes.append({"path": raw, "status": "rejected", "message": str(exc)})
                continue
            for setting in settings:
                dotted = setting.path
                path_invalid = contains_lone_surrogate(dotted)
                if path_invalid or contains_lone_surrogate(setting.value):
                    outcomes.append({
                        "path": dotted.encode("utf-8", "backslashreplace").decode("utf-8")
                        if path_invalid else dotted,
                        "status": "rejected",
                        "message": INVALID_UNICODE_TEXT,
                    })
                    continue
                # Staffing: an always-staged member patch, never a direct apply —
                # roster changes are the incident class the review gate exists for.
                if dotted == "staff":
                    if actor != "agent":
                        outcomes.append({
                            "path": dotted, "status": "rejected",
                            "message": "Staffing changes go through the Settings staffing panel.",
                        })
                        continue
                    # The store accumulates a staged staffing patch member-wise;
                    # each increment is judged on its own (no field a patch can
                    # carry disturbs the main-staffing invariants).
                    message = self._staff_patch_refusal(setting.value)
                    if message is not None:
                        outcomes.append({"path": dotted, "status": "rejected", "message": message})
                        continue
                    to_stage[dotted] = setting.value
                    outcomes.append({"path": dotted, "status": "staged"})
                    continue
                if dotted.startswith("staff."):
                    outcomes.append({
                        "path": dotted, "status": "rejected",
                        "message": (
                            "Staffing is patched as one `staff` value: a mapping keyed "
                            "by member role-set key. Sub-paths are not addressable."
                        ),
                    })
                    continue
                if not setting.exists:
                    outcomes.append({
                        "path": dotted, "status": "rejected",
                        "message": self._config_setting_refusal(setting, gates=False),
                    })
                    continue
                try:
                    gate = self.store.config_update_gate(dotted)
                except ValidationError as exc:
                    outcomes.append({"path": dotted, "status": "rejected", "message": str(exc)})
                    continue
                if actor == "agent" and (
                    gate == "stage"
                    or self._agent_write_always_stages(dotted)
                    or self._agent_capability_leaf_needs_review(dotted)
                ):
                    # Validate now what accept would validate later: a value that
                    # is invalid today must be refused here, not parked as a
                    # proposal the user cannot accept.
                    refusal = self._config_setting_refusal(setting, gates=False)
                    if refusal is not None:
                        outcomes.append({"path": dotted, "status": "rejected", "message": refusal})
                        continue
                    to_stage[dotted] = setting.value
                    outcomes.append({"path": dotted, "status": "staged"})
                    continue
                try:
                    self.patch_config_setting(path=dotted, value=setting.value, actor=actor)
                except ValidationError as exc:
                    outcomes.append({"path": dotted, "status": "rejected", "message": str(exc)})
                    continue
                outcomes.append({"path": dotted, "status": "applied"})
        if to_stage:
            self.store.stage_config_edit(to_stage, actor=actor)
        return {"ok": True, "outcomes": outcomes}

    def get_config(self, *, paths: list[str] | None = None) -> dict[str, Any]:
        """Read effective config: the named dotted paths, or everything.

        Values are the resolved cascade result — no provenance, so a reader cannot
        tell a user-set value from an inherited default (that distinction lives in
        ``settings_with_provenance``, the Settings-panel read).
        """
        config = self.get_settings()
        if not paths or "all" in paths:
            return {"config": config}
        from .project import DEFAULT_CONFIG
        from .store.project_state import (
            _config_default_at,
            _nested_get_or_none,
            _split_config_path,
        )

        selected: dict[str, Any] = {}
        unknown: list[str] = []
        for path in paths:
            dotted = str(path)
            try:
                parts = _split_config_path(dotted)
            except ValidationError:
                unknown.append(dotted)
                continue
            # Existence is decided against DEFAULT_CONFIG (the schema), not against
            # the effective config: a legitimately-null leaf must read as present,
            # and an unknown path must not read as null.
            exists, _ = _config_default_at(DEFAULT_CONFIG, parts)
            if not exists:
                unknown.append(dotted)
                continue
            selected[dotted] = _nested_get_or_none(config, parts)
        return {"config": selected, "unknown": unknown}

    def get_pending_config_edit(self) -> dict[str, Any] | None:
        """The staged agent config patch awaiting the user, with its
        ``edit_token``, or ``None``."""
        pending = self.store.get_pending_config_edit()
        if pending and contains_lone_surrogate(pending["fields"]):
            return {**pending, "fields": _pending_config_display(pending["fields"])}
        return pending

    def resolve_pending_config_edit(
        self,
        *,
        accept: bool,
        edit_token: Any = None,
        require_token: bool = False,
        paths: Any = None,
    ) -> dict[str, Any]:
        """Apply or discard the staged config patch, whole or in part (the
        user's call).

        **The call names the edit it resolves.** ``edit_token`` is the token
        the staged edit was served with; ``None`` is none. It is the whole
        edit's token, whichever settings the call settles. The call is judged
        before anything is applied, in this order: nothing staged; a token that
        is no string; an accept that carries none where ``require_token`` says
        it must (the route says so); a token that is not the staged edit's; a
        ``paths`` that is no non-empty list of non-empty strings; a path in
        ``paths`` that names no staged setting. Each is answered
        ``{ok: False, errors: [sentence]}``. An accept with no
        token takes the staged edit's own, read here. The clear compares again
        inside its own transaction (:meth:`clear_pending_config_edit`): an
        accept leaves staged what was staged again while it applied, and a
        reject that names an edit staged again since is refused there, so
        nothing is discarded the person was not shown. A reject with no token
        discards whatever it settles that is staged when it clears.

        **The call settles the settings ``paths`` names.** ``None`` names
        every staged setting. A path names a staged setting by its stored
        key; where a key of the edit holds a lone surrogate, every key is
        served quoted (:meth:`get_pending_config_edit`), and a path names a
        setting by that served form too. A setting named twice is settled
        once. Every other staged setting stays staged with the edit's
        ``proposed_at`` and ``actor``. A reject that names settings, none of
        which is staged when its clear runs (another engine has taken them),
        is answered that they have no pending edit.

        **One resolve at a time.** The call runs whole under a lock of its own,
        its apply included, so of an Accept and a Reject sent at one moment the
        second reads what the first left: where the first cleared the edit, it
        is answered that nothing is staged. A clear that finds nothing staged,
        as another engine of the project can leave it, is read: a reject is then
        answered that nothing is staged, and an accept, whose values are
        applied, as accepted.

        **Accept validates every path it settles before writing any of them.**
        A patch may hold several paths (an agent batches what it has), and a value that
        was valid when staged can be invalid by the time the user accepts, so this
        call validates again. Applying
        in a bare loop would write the paths ahead of the bad one and then raise,
        leaving config half-changed with the pending row still listing everything:
        the user would see a proposal whose first half had already landed, and a
        subsequent Reject would not undo it, breaking reject's "config unchanged"
        contract.

        Pre-validating makes accept all-or-nothing on the config side. Config is a
        file and the pending row is SQLite, so the write and the clear still cannot
        share a transaction; the residual failure is a crash *between* them, which
        leaves every value applied and the row surviving — a duplicated prompt
        whose re-accept is a no-op re-apply plus a successful clear. That is the
        safe direction; the reverse order would lose the write.

        Accept applies every path it settles, as ``resolve_target_pending_edit``
        does for a target. A value that changed between staging and accept does
        not withhold the path: the click is the decision, and inferring
        otherwise from a value diff cannot tell a deliberate override from any
        other write. A staged mapping for a group is judged and written setting
        by setting, as :meth:`patch_config_setting` writes one. The settled
        fields are applied in the order the pending edit stores them, which is
        the order of their keys. Where an accepted field raises the effective
        ``workflow.auto_flag_clearing``, its write runs the flag sweep, and the
        answer carries the sweep's result as ``agent_flag_clearing_sweep``, as
        :meth:`patch_config_setting`'s does.
        """
        with self._pending_config_edit_lock:
            return self._resolve_pending_config_edit(
                accept=accept, edit_token=edit_token, require_token=require_token, paths=paths
            )

    def _resolve_pending_config_edit(
        self, *, accept: bool, edit_token: Any, require_token: bool, paths: Any
    ) -> dict[str, Any]:
        """:meth:`resolve_pending_config_edit`'s work, run under its lock."""
        from .errors import StagedEditRefused
        from .store._internal import (
            EDIT_TOKEN_NOT_TEXT,
            STAGED_PATHS_NOT_A_LIST,
            STAGED_PATHS_NOT_STAGED,
            STAGED_SETTINGS_ACCEPT_UNNAMED,
            STAGED_SETTINGS_CHANGED,
        )

        nothing_staged = {"ok": False, "errors": ["No pending config edit to resolve."]}
        pending = self.store.get_pending_config_edit()
        if pending is None:
            return nothing_staged
        if edit_token is not None and not isinstance(edit_token, str):
            return {"ok": False, "errors": [EDIT_TOKEN_NOT_TEXT]}
        if accept and require_token and edit_token is None:
            return {"ok": False, "errors": [STAGED_SETTINGS_ACCEPT_UNNAMED]}
        if edit_token is not None and edit_token != pending["edit_token"]:
            return {"ok": False, "errors": [STAGED_SETTINGS_CHANGED]}
        fields = dict(pending.get("fields") or {})
        named: dict[str, str] | None = None
        if paths is not None:
            if not (
                isinstance(paths, list)
                and paths
                and all(isinstance(path, str) and path for path in paths)
            ):
                return {"ok": False, "errors": [STAGED_PATHS_NOT_A_LIST]}
            named, missing = _staged_keys_named(fields, paths)
            if missing:
                return {
                    "ok": False,
                    "errors": [STAGED_PATHS_NOT_STAGED.format(paths=", ".join(missing))],
                }
        # What this call settles, in the order the edit stores it.
        selected = (
            fields if named is None
            else {key: value for key, value in fields.items() if key in named}
        )
        sweep: Any = None
        if accept:
            if contains_lone_surrogate(selected):
                return {
                    "ok": False,
                    "errors": [
                        "This proposed change contains invalid Unicode. Reject it to discard it."
                    ],
                }
            invalid = self._invalid_config_paths(selected)
            if invalid:
                # Nothing written, and the patch stands with every path intact —
                # so the user can reject it, or the agent restage a corrected
                # one, rather than being left with a partial application.
                return {"ok": False, "errors": invalid}
            for path, value in selected.items():
                if str(path) == "staff":
                    # The click is the decision: the patch applies onto the
                    # roster as it stands now, through the staffing setter (its
                    # validator + staffing-revision bump + runtime invalidation).
                    self.patch_staff_setting(value)
                    continue
                applied = self.patch_config_setting(path=path, value=value, actor="human")
                # The write that raised the effective flag clearing ran the
                # sweep; the answer carries what it cleared.
                if sweep is None:
                    sweep = applied.get("agent_flag_clearing_sweep")
        try:
            if accept:
                self.store.clear_pending_config_edit(
                    accepted=True, actor="human", applied=selected
                )
            else:
                cleared = self.store.clear_pending_config_edit(
                    accepted=False,
                    actor="human",
                    edit_token=edit_token,
                    paths=None if named is None else list(selected),
                )
                if cleared is None:
                    # Taken since it was read, by a resolve outside this
                    # engine: this reject discarded nothing.
                    return nothing_staged
                if named is not None and not any(key in cleared["fields"] for key in selected):
                    # Every setting it names was taken since it was read, by
                    # a resolve outside this engine: this reject discarded
                    # nothing.
                    return {
                        "ok": False,
                        "errors": [
                            STAGED_PATHS_NOT_STAGED.format(paths=", ".join(named.values()))
                        ],
                    }
        except StagedEditRefused as exc:
            return {"ok": False, "errors": [str(exc)]}
        answer: dict[str, Any] = {
            "ok": True,
            "accepted": accept,
            "settings": self.get_settings_resolved(),
        }
        if sweep is not None:
            answer["agent_flag_clearing_sweep"] = sweep
        return answer

    def _invalid_config_paths(self, fields: Mapping[str, Any]) -> list[str]:
        """Dry-run every setting's validation; return one message per failure.

        Each field is taken apart as the write takes it apart, so a mapping for
        a group is judged setting by setting. Reuses the store's own validator,
        plus the two refusals :meth:`patch_config_setting` raises on its own
        account, so this cannot drift from what the write will accept a moment
        later. Both have to be dry-run here: accept is all-or-nothing on the
        config side, and a refusal discovered mid-loop would have already
        written the paths ahead of it. Each message names its setting once.
        """
        from .store.project_state import _config_write_settings, _name_config_refusal

        errors: list[str] = []
        for path, value in fields.items():
            dotted = str(path)
            if dotted == "staff":
                # A staged staffing patch re-validates against the roster as it
                # stands at accept (a member it names may have been removed);
                # the generic leaf validation below would misjudge it (the
                # default is a list, the staged value a patch mapping).
                message = self._staff_patch_refusal(value)
                if message is not None:
                    errors.append(f"staff: {message}")
                continue
            try:
                settings = _config_write_settings(dotted, value)
            except ValidationError as exc:
                errors.append(_name_config_refusal(dotted, str(exc)))
                continue
            for setting in settings:
                refusal = self._config_setting_refusal(setting)
                if refusal is not None:
                    errors.append(_name_config_refusal(setting.path, refusal))
        return errors

    def _config_setting_refusal(self, setting: Any, *, gates: bool = True) -> str | None:
        """Why one setting of a write would be refused, in the words it is
        refused with when written alone, or ``None`` where it would be written.

        ``setting`` is a ``store.project_state.ConfigSetting``. ``gates=False``
        runs the value validation alone — the stage-time check in
        :meth:`set_config`. The sequential-dispatch and git-identity gates are
        the user's accept-time decision (an agent write that stages is gated
        when it is accepted), so they are not applied there.
        """
        from .store.project_state import _validate_config_value

        if not setting.exists:
            return f"unknown config path: {setting.path!r}."
        try:
            _validate_config_value(setting.path, setting.default, setting.value)
        except ValidationError as exc:
            return str(exc)
        if not gates:
            return None
        refusal = self._serial_dispatch_gate_refusal(setting.path, setting.value)
        if refusal is None:
            refusal = self._git_identity_gate_refusal(setting.path, setting.value)
        return refusal

    def reset_config_setting(self, *, path: str, scope: str = "project") -> dict[str, Any]:
        """Clear a path's override at ``scope`` so it inherits from below, a group
        with every key under it (``store.project_state._config_reset_settings``).

        The two gates :meth:`patch_config_setting` runs judge, for each setting
        whose value in force the reset changes, the value in force after it, as
        they judge a written one; one refusal refuses the reset, a group's naming
        each refused setting a line each. A reset validates nothing: the value it
        falls back to is a default or a lower layer's. What follows runs once
        over the settings it cleared: the git and environment reconciliation, the
        identity write-through where an identity setting is among them, the
        invalidation over their paths, and the flag sweep where the reset raises
        the effective ``workflow.auto_flag_clearing``, whose result the answer
        carries as ``agent_flag_clearing_sweep``, as :meth:`patch_config_setting`'s
        does."""
        from .store.project_state import _config_reset_settings, _name_config_refusal

        settings = _config_reset_settings(self.paths, path, scope)
        refusals: list[str] = []
        for setting in settings:
            if setting.after == setting.before:
                continue
            refusal = self._serial_dispatch_gate_refusal(setting.path, setting.after)
            if refusal is None:
                refusal = self._git_identity_gate_refusal(setting.path, setting.after)
            if refusal is not None:
                refusals.append(_name_config_refusal(setting.path, refusal))
        if refusals:
            raise ValidationError("\n".join(refusals))
        was_git = self._git_enabled()
        was_python = self._python_capability_enabled()
        was_flag_clearing = self._agent_flag_clearing_on()
        self.store.reset_config(path, scope)
        self._reconcile_git_on_enable(was_git)
        self._reconcile_python_venv_on_enable(was_python)
        cleared = [setting.path for setting in settings]
        # Clearing an identity override changes what the project should commit as
        # just like setting one does; without this the setting and the repo
        # disagree, and the reset button sits on those very rows.
        identity = next(
            (dotted for dotted in cleared if dotted in self._GIT_IDENTITY_PATHS), None
        )
        if identity is not None:
            self._apply_git_identity_if_touched(identity)
        self._invalidate_for_config_paths(cleared)
        return self._sweep_flags_on_effective_rise(
            was_flag_clearing, self.get_settings_resolved()
        )

    def validate_executable(self, *, path: str) -> dict[str, Any]:
        """UI-level executability gate for a user-picked binary or routing command.

        POSIX keys on the execute bit; Windows on PATHEXT membership (see
        ``oscompat.is_executable``). A first-gate check, not a guarantee the file
        runs — a shebang may point at a missing interpreter; the real proof is a
        test invocation. Returns ``{ok, path, reason}`` with ``path`` normalized
        (expanduser) on success so the caller patches a stable value."""
        from .capabilities.base import inspection_reason
        from .oscompat import detect_platform_profile, is_executable

        raw = (path or "").strip()
        if not raw:
            return {"ok": False, "path": path, "reason": "No file selected."}
        candidate = expand_user(raw)
        found = path_kind(candidate)
        if found.error is not None:
            reason = f"{candidate} could not be accessed ({inspection_reason(found.error)})."
            return {"ok": False, "path": raw, "reason": reason}
        if not found.exists:
            return {"ok": False, "path": raw, "reason": f"File does not exist: {candidate}"}
        if not found.is_file:
            return {"ok": False, "path": raw, "reason": f"Not a file: {candidate}"}
        if not is_executable(candidate):
            if detect_platform_profile().os_name == "windows":
                reason = f"File type is not executable (extension not in PATHEXT): {candidate}"
            else:
                reason = f"File is not executable (no execute permission): {candidate}"
            return {"ok": False, "path": raw, "reason": reason}
        return {"ok": True, "path": str(candidate), "reason": None}

    def record_integration_consent(
        self,
        *,
        transcript_reading: bool,
        auto_whitelist_tools: bool,
        dont_ask_again: bool = False,
    ) -> None:
        """Persist the wizard's page-1 integration consent at user-global scope.

        Before the project has its database the global config is written
        directly, which is safe BEFORE the project is initialized: the wizard
        records consent during init, ahead of the provider setup action, so the
        auto-whitelist choice is honored. On a project that has its database (a
        second initialization) the write is the store's user-global write,
        which moves ``settings`` where it changed the layer, as a user-scope
        patch does. No audit row is written: the consent is part of creating
        the project.
        """
        from . import global_config
        from .config_cascade import deep_diff, deep_merge_layers
        from .project import DEFAULT_CONFIG

        def consent(overrides: dict[str, Any]) -> dict[str, Any]:
            integration = dict(overrides.get("integration") or {})
            integration["transcript_reading"] = bool(transcript_reading)
            integration["auto_whitelist_tools"] = bool(auto_whitelist_tools)
            if dont_ask_again:
                integration["suppress_consent_prompt"] = True
            merged = {**overrides, "integration": integration}
            # Keep the user layer sparse (same discipline as store.patch_config's
            # user-scope write): drop anything equal to the install default.
            return deep_diff(deep_merge_layers(DEFAULT_CONFIG, merged), DEFAULT_CONFIG)

        if self.paths.db_path.exists() and not self.paths.authoring_mode:
            self.store.update_user_config(consent)
            return
        global_config.save_global_config(consent(global_config.load_global_config()))

    # Report mutation matrix.  Keep these paths in one place so future setters
    # cannot silently bypass the service's cache boundary:
    #
    # * provider / capabilities / wizard completion -> shared host + both outer
    #   reports (provider selection/credentials and capability executable/config
    #   change what is probed or represented);
    # * staff, compose-state workflow toggles, integration and digester settings
    #   -> readiness only;
    # * Git workspace/reconcile/write-through -> capabilities only (handled at
    #   their dedicated post-write seams above);
    # * flag-repair-mode, ordinary workflow knobs, search/logging/graph/state
    #   traffic
    #   -> no host-report invalidation.
    #
    # Install start/success/failure, initialization, composition, provider setup,
    # and MCP handshake are non-config writers and invalidate at their own method
    # completion boundaries. Global source-library revision observation belongs to
    # the daemon process, not an ambient authoring service instance.
    _READINESS_CONFIG_PATHS: frozenset[str] = frozenset(
        {
            "workflow.auto_flag_clearing",
            "workflow.full_auto",
            "workflow.labels_locked",
            "workflow.knowledge_source_strictness",
        }
    )

    def _host_report_invalidation_scope_for_config_path(self, path: str) -> str | None:
        """Return the narrowest report-cache scope affected by ``path``.

        A capability's ``enabled`` flag decides what to display, never what the
        host has installed, so it reaches the reports alone — the probes are
        unconditional and the retained snapshot already answers for it. Every
        other ``capabilities.*`` leaf may name an executable, a library root or a
        probe knob, so it re-asks the host. ``provider`` and ``wizard_active``
        change what the reports derive, not what is on the machine.

        The store has already normalized/validated a successful write by the time
        this policy runs.  Re-normalizing here still keeps direct callers and
        reset paths from creating an accidental dotted-path escape hatch.
        """
        from .store.project_state import _split_config_path

        try:
            dotted = ".".join(_split_config_path(str(path)))
        except ValidationError:
            return None
        top = dotted.split(".", 1)[0]
        if top == "capabilities":
            return "reports" if dotted.endswith(".enabled") else "topology"
        if top == "provider" or dotted == "wizard_active":
            return "reports"
        if (
            top in {"staff", "integration", "digester"}
            or dotted in self._READINESS_CONFIG_PATHS
        ):
            return "readiness"
        return None

    def _invalidate_host_reports_for_config_paths(
        self, paths: Iterable[str]
    ) -> None:
        """Advance at most one appropriate epoch group for related config writes."""
        scopes = {
            scope
            for path in paths
            if (scope := self._host_report_invalidation_scope_for_config_path(path))
            is not None
        }
        if "topology" in scopes:
            self.invalidate_host_topology()
        elif "reports" in scopes:
            self.invalidate_reports()
        elif "readiness" in scopes:
            self.invalidate_readiness_report()

    def _invalidate_for_config_paths(self, paths: Iterable[str]) -> None:
        """Invalidate runtime components plus the matching report-cache scope,
        once for the settings one write wrote: each component is rebuilt once,
        and one setting that repoints what gets probed re-asks the host once."""
        components: dict[str, None] = {}
        rebuilding: list[str] = []
        others: list[str] = []
        for path in paths:
            top = str(path).split(".", 1)[0]
            keys = {
                "provider": ("provider", "transcripts", "search"),
                "capabilities": ("capabilities", "transcripts", "search"),
                "staff": ("staffing",),
                "search_weights": ("search",),
            }.get(top)
            if keys:
                components.update(dict.fromkeys(keys))
                rebuilding.append(path)
            else:
                others.append(path)
        if components:
            # ``invalidate_runtime_state`` owns the provider/capabilities/staff
            # report policy, so the rebuilt components and the report refresh
            # stay one decision. A leaf that repoints what gets probed adds the
            # host re-ask on top of it.
            self.invalidate_runtime_state(*components)
            if any(
                self._host_report_invalidation_scope_for_config_path(path)
                == "topology"
                for path in rebuilding
            ):
                self.invalidate_host_topology()
        if others:
            self._invalidate_host_reports_for_config_paths(others)

    def update_workflow_settings(self, **fields: Any) -> dict[str, Any]:
        """Service boundary for the daemon's store-owned workflow endpoint."""
        config = self.store.update_workflow_settings(**fields)
        self._invalidate_host_reports_for_config_paths(
            f"workflow.{field}" for field in fields
        )
        return config

    def update_workflow_feature_settings(self, **fields: Any) -> dict[str, Any]:
        """Service boundary for workflow-feature writes which formerly bypassed caches."""
        config = self.store.update_workflow_feature_settings(**fields)
        # The endpoint's short ``cartography.*`` spelling persists under
        # ``capabilities.cartography.*``; classify it by its durable path.
        paths = [
            f"capabilities.{field}" if field.startswith("cartography.") else field
            for field in fields
        ]
        if any(field.startswith("cartography.") for field in fields):
            # Rebuild the capability registry as the settings write does for a
            # capability path (`_invalidate_for_config_paths`); advancing epochs
            # alone would let a report reassemble against a plugin carrying the
            # old config.
            self.invalidate_runtime_state("capabilities")
            if any(
                self._host_report_invalidation_scope_for_config_path(path)
                == "topology"
                for path in paths
            ):
                self.invalidate_host_topology()
            return config
        self._invalidate_host_reports_for_config_paths(paths)
        return config


    def run_provider_setup_action(
        self, *, action_id: str, lock_wait: float | None = None
    ) -> Any:
        """Run the setup action ``action_id`` of the active provider, under
        the compose mutex, so that two actions of the project, or an action
        and a compose or an upgrade, never write its harness files at once.

        ``lock_wait`` bounds the whole wait, counted from this method's entry
        (the harness version's probe comes before the lock): the route a
        person asks an action through passes one below its clients' own
        deadlines. Without it the mutex waits as long as for a compose. A
        wait that expires raises :class:`ComposeLockTimeout`, the action not
        run: it is logged as a warning and drops no cache."""
        deadline = None if lock_wait is None else time.monotonic() + lock_wait
        provider_name = getattr(self.provider, "provider_name", "unknown")
        if self.paths.authoring_mode:
            raise ValueError(
                "Provider setup is unavailable in the OpenPhysics authoring "
                "checkout; it applies only to initialized research projects."
            )
        # Accept either the qualified id (`codex.fix_mcp_routing` per the
        # daemon-api-contract setup-action shape) or the bare provider-key
        # form. The adapter's ``run_setup_action`` takes the bare key so
        # we strip the matching provider prefix before dispatching.
        bare_action_id = action_id
        prefix = f"{provider_name}."
        if action_id.startswith(prefix):
            bare_action_id = action_id[len(prefix):]
        # Only the actions the adapter offers are runnable: a step an adapter
        # keeps internal to one of them (the retire pass) has no id of
        # its own to reach here with.
        declared = {action.id for action in self.provider.setup_actions()}
        if f"{prefix}{bare_action_id}" not in declared:
            raise ValueError(
                f"Unknown {provider_name} setup action: {action_id}. Offered: "
                f"{', '.join(sorted(declared)) or 'none'}."
            )
        self.logger.info(
            f"provider.{provider_name}",
            "provider_setup_action_started",
            "Running a provider setup action.",
            context={
                "provider": provider_name,
                "action_id": action_id,
            },
            profile="verbose",
        )
        # The configure action renders its instance's own major and does not
        # resolve the version itself, so it is resolved here first; the
        # accessor rebuilds the provider when the major moved.
        self._resolve_harness_version()
        entered = False
        try:
            with self._compose_mutex(deadline=deadline, bound=lock_wait):
                entered = True
                result = self.provider.run_setup_action(bare_action_id, self.paths.root)
        except Exception as exc:
            if isinstance(exc, ComposeLockTimeout) and not entered:
                # The wait for the mutex expired and the action did not run:
                # nothing it reports on has changed, so no cache is dropped.
                self.logger.warning(
                    f"provider.{provider_name}",
                    "provider_setup_action_lock_wait_expired",
                    "A provider setup action did not run: the wait for the compose "
                    "lock expired.",
                    context={
                        "provider": provider_name,
                        "action_id": action_id,
                        "exception": str(exc),
                    },
                )
                raise
            self.logger.error(
                f"provider.{provider_name}",
                "provider_setup_action_failed",
                "Provider setup action failed.",
                context={
                    "provider": provider_name,
                    "action_id": action_id,
                    "exception_type": type(exc).__name__,
                    "exception": str(exc),
                },
            )
            # An action that wrote some of its files and then raised is an
            # ordinary outcome, so the readiness report and the attention cache
            # are dropped here too: the next read answers from the files as
            # they now stand.
            self.invalidate_readiness_report()
            self._attention_cache = None
            raise
        # Setup actions repair provider-owned files/configuration. Their result
        # changes provider-readiness rows, not capability host topology or the
        # capabilities report. Advance the report epoch before the completion log
        # (and before the daemon can publish the successful action response).
        self.invalidate_readiness_report()
        self.logger.info(
            f"provider.{provider_name}",
            "provider_setup_action_completed",
            "Provider setup action completed.",
            context={
                "provider": provider_name,
                "action_id": action_id,
                "changed_files": list(getattr(result, "changed_files", [])),
                "metadata": getattr(result, "metadata", {}),
            },
            profile="verbose",
        )
        # A setup action is the remedy for a blocking-readiness inbox item, and it
        # changes provider config — which bumps no `_ATTENTION_CONTRIBUTING_REVISIONS`
        # channel, so the cache would keep serving the tier-1 item after the fix
        # landed. Drop it here: the next read re-derives against the new config.
        self._attention_cache = None
        return _json_safe(result)

    _ATTRIBUTION_DRIFT_WATERMARK_KEY = "transcripts.attribution_drift_watermark"
    _ATTRIBUTION_DRIFT_RETRIES_KEY = "transcripts.attribution_drift_retries"
    _ATTRIBUTION_DRIFT_SYNC_CAP = 500
    # Three following ticks allow several reads after a short outage and bound
    # the work caused by a provider whose discovery stays incomplete.
    _ATTRIBUTION_DRIFT_READ_RETRIES = 3

    def _select_attribution_drift_batch(self) -> _AttributionDriftBatch | None:
        """Select retries and new reports together before asking for evidence."""
        try:
            with self.store.read_transaction() as conn:
                watermark = self.store.get_state_value(
                    self._ATTRIBUTION_DRIFT_WATERMARK_KEY, conn=conn,
                )
                stored_retries = self.store.get_state_value(
                    self._ATTRIBUTION_DRIFT_RETRIES_KEY, conn=conn,
                )
                try:
                    through = int(watermark) if watermark is not None else None
                except (TypeError, ValueError):
                    through = None
                attempts: dict[str, int] = {}
                if isinstance(stored_retries, dict):
                    retry_through = stored_retries.get("through")
                    retry_attempts = stored_retries.get("attempts")
                    if (
                        isinstance(retry_through, int)
                        and retry_through >= (through or 0)
                        and isinstance(retry_attempts, dict)
                        and 0 < len(retry_attempts) <= self._ATTRIBUTION_DRIFT_SYNC_CAP
                        and all(isinstance(count, int) and count >= 0 for count in retry_attempts.values())
                    ):
                        through = retry_through
                        attempts = retry_attempts
                reports = self.store.list_communications(
                    kind="report", ids=list(attempts), limit=self._ATTRIBUTION_DRIFT_SYNC_CAP,
                    conn=conn,
                ) if attempts else []
                available = self._ATTRIBUTION_DRIFT_SYNC_CAP - len(reports)
                if available:
                    new = self.store.list_communications(
                        kind="report", limit=available, after_rowid=through,
                        include_rowid=True, conn=conn,
                    )
                    if new:
                        through = new[-1]["_rowid"]
                        reports.extend(new)
        except Exception as exc:
            self.logger.degraded(
                "warning",
                "transcripts",
                "attribution_drift_check_failed",
                "Could not list recent report rows for the attribution-assumption watcher.",
                context={
                    "exception_type": type(exc).__name__,
                    "exception": str(exc),
                },
                dedupe_key={"event": "attribution_drift_list_reports"},
            )
            return None
        return _AttributionDriftBatch(
            reports, watermark, stored_retries, through, attempts,
            capped=len(reports) == self._ATTRIBUTION_DRIFT_SYNC_CAP,
        )

    def _run_attribution_assumption_checks(
        self,
        *,
        batch: _AttributionDriftBatch,
        watcher: TranscriptWatcher,
        observed_sessions: list[Any],
        read_complete: bool,
    ) -> tuple[dict[str, int], bool]:
        """Record settled findings and return whether another tick is needed."""
        rows: list[dict[str, Any]] = []
        for report in batch.reports:
            payload = report.get("payload") or {}
            if not isinstance(payload, dict):
                continue
            rows.append(
                {
                    "id": report.get("id"),
                    "payload": payload,
                    "subagent_session_id": payload.get("_subagent_session_id"),
                    "brief_id": payload.get("brief_id"),
                    "tool_id": "comm.write_report",
                }
            )
        try:
            findings = watcher.check_attribution_assumptions(
                rows, observed_sessions=observed_sessions
            ) if rows else []
        except Exception as exc:
            self.logger.degraded(
                "warning",
                "transcripts",
                "attribution_drift_check_failed",
                "Transcript-watcher assumption checks raised.",
                context={
                    "exception_type": type(exc).__name__,
                    "exception": str(exc),
                },
                dedupe_key={"event": "attribution_drift_run"},
            )
            return {"checked": 0, "drift": 0, "unobserved": 0}, True

        checked = 0
        drift = 0
        unobserved = 0
        retries: dict[str, int] = {}
        provider_name = getattr(watcher.adapter, "provider_name", "unknown")
        for finding in findings:
            missing = finding.status == "unobserved" or (
                finding.status == "ok" and not finding.subagent_session_id_from_transcript
                and (not read_complete or finding.report_id in batch.attempts)
            )
            if missing:
                attempts = batch.attempts.get(finding.report_id, 0)
                if not read_complete and attempts < self._ATTRIBUTION_DRIFT_READ_RETRIES:
                    retries[finding.report_id] = attempts + 1
                    continue
                checked += 1
                unobserved += 1
                continue

            if finding.status == "drift":
                self.logger.degraded(
                    "warning",
                    f"provider.{provider_name}",
                    "attribution_assumption_drift",
                    finding.diagnostic or "Transcript watcher observed attribution drift.",
                    context={
                        "report_id": finding.report_id,
                        "attribution_layer": finding.attribution_layer,
                        "subagent_session_id_stamped": finding.subagent_session_id_stamped,
                        "subagent_session_id_from_transcript": (
                            finding.subagent_session_id_from_transcript
                        ),
                    },
                    dedupe_key={
                        "report_id": finding.report_id,
                        "event": "attribution_drift",
                    },
                )
            if finding.subagent_session_id_stamped and finding.subagent_session_id_from_transcript:
                drift_diag = (
                    finding.diagnostic if finding.status == "drift" else None
                )
                try:
                    self.store.record_session_transcript_observation(
                        finding.subagent_session_id_stamped,
                        session_id_from_transcript=finding.subagent_session_id_from_transcript,
                        attribution_drift_diagnostic=drift_diag,
                    )
                except Exception as exc:
                    self.logger.degraded(
                        "warning",
                        "transcripts",
                        "attribution_drift_persist_failed",
                        "Could not persist the transcript-observed session id for this report.",
                        context={
                            "exception_type": type(exc).__name__,
                            "exception": str(exc),
                            "report_id": finding.report_id,
                        },
                        dedupe_key={"event": "attribution_drift_persist"},
                    )
                    retries[finding.report_id] = 0
                    continue

                # Back-link the finding onto the delegation_event row(s)
                # that spawned the stamped subagent (if any). The watcher
                # writes ``child_session_id_from_transcript`` so the
                # delegation audit trail captures the transcript-observed
                # firing subagent alongside the stamped child id.
                try:
                    delegation_ids = self.store.find_delegation_events_by_child(
                        finding.subagent_session_id_stamped
                    )
                    for delegation_id in delegation_ids:
                        self.store.record_delegation_transcript_observation(
                            delegation_id,
                            child_session_id_from_transcript=(
                                finding.subagent_session_id_from_transcript
                            ),
                            attribution_drift_diagnostic=drift_diag,
                        )
                except Exception as exc:
                    self.logger.degraded(
                        "warning",
                        "transcripts",
                        "attribution_drift_persist_failed",
                        "Could not back-link the transcript-observed child session id onto its delegation events.",
                        context={
                            "exception_type": type(exc).__name__,
                            "exception": str(exc),
                            "report_id": finding.report_id,
                        },
                        dedupe_key={"event": "delegation_drift_persist"},
                    )
            checked += 1
            drift += finding.status == "drift"
        saved = self._persist_attribution_drift_progress(batch, retries)
        return (
            {"checked": checked, "drift": drift, "unobserved": unobserved},
            batch.capped or bool(retries) or not saved,
        )

    def _persist_attribution_drift_progress(
        self, batch: _AttributionDriftBatch, retries: dict[str, int],
    ) -> bool:
        watermark = batch.stored_watermark if retries else batch.through
        state = {"through": batch.through, "attempts": retries} if retries else None
        if watermark == batch.stored_watermark and state == batch.stored_retries:
            return True
        try:
            with self.store.atomic_write_batch():
                # Another engine may have completed a batch during our read.
                if (
                    self.store.get_state_value(self._ATTRIBUTION_DRIFT_WATERMARK_KEY)
                    != batch.stored_watermark
                    or self.store.get_state_value(self._ATTRIBUTION_DRIFT_RETRIES_KEY)
                    != batch.stored_retries
                ):
                    return False
                if watermark != batch.stored_watermark:
                    self.store.set_state_value(self._ATTRIBUTION_DRIFT_WATERMARK_KEY, watermark)
                if state != batch.stored_retries:
                    self.store.set_state_value(self._ATTRIBUTION_DRIFT_RETRIES_KEY, state)
        except Exception as exc:
            self.logger.degraded(
                "warning",
                "transcripts",
                "attribution_drift_watermark_persist_failed",
                "Could not persist attribution drift progress. The next sync will retry the scan.",
                context={
                    "exception_type": type(exc).__name__,
                    "exception": str(exc),
                },
                dedupe_key={"event": "attribution_drift_watermark_persist"},
            )
            return False
        return True

    def _backfill_session_kind(self, maintained_sessions: list[Any]) -> int:
        """Fill unknown session kinds from the tick's maintained sessions."""
        unknown_ids = set(self.store.list_unknown_kind_session_ids())
        if not unknown_ids:
            return 0
        by_id = self._sessions_by_stored_id(maintained_sessions, wanted=unknown_ids)
        updated = 0
        for sid in unknown_ids:
            session = by_id.get(sid)
            if session is None or session.session_kind == "unknown":
                continue
            if self.store.update_session_kind(sid, session.session_kind):
                updated += 1
        return updated

    def _store_session_records(self, sessions: Sequence[Any]) -> None:
        """Store the session, turn and delegation records of ``sessions``."""
        if not sessions:
            return
        staffing_snapshot = self.get_settings().get("staff", [])
        for session in sessions:
            record = self._session_record_payload(session, staffing_snapshot)
            self.store.upsert_session_record(record)
            self.store.upsert_turn_records(record["session_id"], self._turn_record_payloads(session))
            self.store.upsert_delegation_events(self._delegation_event_payloads(session))

    def _session_record_payload(self, session: Any, staffing_snapshot: Any) -> dict[str, Any]:
        role_attribution = session.role_attribution
        role_attribution_confidence = session.role_attribution_confidence or "unattributed"
        if role_attribution is None:
            role_attribution, role_attribution_confidence = (
                _derive_role_attribution_from_staffing(staffing_snapshot)
            )
        return {
            # Keyed by the id a Layer-1 attribution stamp is checked against:
            # the harness's per-subagent id where the transcript carries one (a
            # Claude Code sidechain's ``agentId``, which its parse also reports
            # as ``session_id``), the session's own id otherwise — Codex gives
            # each subagent its own session.
            "session_id": session.attribution_identity(),
            "display_name": session.display_name,
            "session_kind": session.session_kind,
            "role_attribution": role_attribution,
            "role_attribution_confidence": role_attribution_confidence,
            "provider": session.provider,
            "model": session.model,
            "transcript_path": str(session.transcript_path),
            "started_at": session.started_at.isoformat().replace("+00:00", "Z") if session.started_at else None,
            "updated_at": session.updated_at.isoformat().replace("+00:00", "Z") if session.updated_at else None,
            "ended_at": None,
            "staffing_snapshot": staffing_snapshot,
        }

    def _turn_record_payloads(self, session: Any) -> list[dict[str, Any]]:
        payloads = []
        for index, turn in enumerate(session.turns):
            payloads.append(
                {
                    "turn_id": turn.turn_id,
                    "turn_index": index,
                    "started_at": turn.started_at.isoformat().replace("+00:00", "Z") if turn.started_at else None,
                    "ended_at": turn.completed_at.isoformat().replace("+00:00", "Z") if turn.completed_at else None,
                    "tool_calls": len(turn.tool_calls),
                    "openphysics_writes": sum(
                        1
                        for call in turn.tool_calls
                        if getattr(call, "name", "").startswith("mcp__openphysics__")
                        # Tool ids are dotted (`graph.store_node`); the
                        # terminal segment is the tool's own name in every
                        # provider and tool mode.
                        and call.tool_id().rsplit(".", 1)[-1]
                        in {
                            "store_prenode",
                            "store_node",
                            "store_nodes_batch",
                            "mark_draft_resolved",
                            "judge_node",
                            "delete_node",
                            "flag_node",
                        }
                    ),
                }
            )
        return payloads

    def _delegation_event_payloads(self, session: Any) -> list[dict[str, Any]]:
        payloads = []
        for event in getattr(session, "delegation_events", []):
            payloads.append(
                {
                    "delegation_event_id": event.delegation_event_id,
                    "provider": event.provider,
                    "parent_session_id": event.parent_session_id,
                    "child_session_id": event.child_session_id,
                    "spawn_at": event.spawn_at.isoformat().replace("+00:00", "Z") if event.spawn_at else None,
                    "observed_at": event.observed_at.isoformat().replace("+00:00", "Z") if event.observed_at else None,
                    "provider_action": event.provider_action,
                    "prompt_hash": event.prompt_hash,
                    "requested_model": event.requested_model,
                    "requested_effort": event.requested_effort,
                    "requested_context_policy": event.requested_context_policy,
                    "inferred_roles": list(event.inferred_roles),
                    "inferred_targets": list(event.inferred_targets),
                    "inferred_deliverables": list(event.inferred_deliverables),
                    "confidence": event.confidence,
                    "evidence_note": event.evidence_note,
                }
            )
        return payloads

    def _persist_transcript_cursor_state(self, cursor_state: dict[str, Any] | None) -> None:
        """Write the cursor state a stored poll reported up to
        (``TranscriptPollResult.cursor_state``); ``None`` writes nothing."""
        if cursor_state is not None:
            self.paths.save_transcript_cursors(cursor_state)

    def _record_passive_provenance(self, observed_sessions: list[Any]) -> int:
        inserted = 0
        for session in observed_sessions:
            # Both provenance queries below select on ``change_log.session_id``,
            # which the attribution matcher stamps with the writing session's
            # ``attribution_identity()`` — a sidechain's own bare agent id, the
            # key its rows are stamped under.
            session_identity = session.attribution_identity()
            for turn in session.turns:
                for call in turn.tool_calls:
                    is_evaluate = matches_tool_ids(call, WOLFRAM_EVALUATE_IDS)
                    if not (
                        is_evaluate
                        or matches_tool_ids(call, WOLFRAM_RUN_SCRIPT_IDS)
                    ):
                        continue
                    parsed_arguments = call.parsed_arguments if isinstance(call.parsed_arguments, dict) else {}
                    output_payload = self._decode_tool_output(call.output)
                    output_text = self._extract_tool_output_text(output_payload)
                    if not output_text:
                        continue
                    if is_evaluate:
                        input_text = str(parsed_arguments.get("expression") or "")
                    else:
                        input_text = str(parsed_arguments.get("script_path") or "")
                    libraries = [
                        str(item).strip()
                        for item in (parsed_arguments.get("libraries") or [])
                        if isinstance(item, str) and str(item).strip()
                    ]
                    if not input_text or not call.turn_id:
                        continue
                    targets = self.store.get_passive_provenance_targets(session_id=session_identity, turn_id=call.turn_id)
                    dedupe_key = {
                        "session_id": session_identity,
                        "turn_id": call.turn_id,
                        "backend": "mathematica",
                        "input_text": input_text,
                    }
                    if targets["stable_count"] == 0:
                        if targets["prenode_count"] > 0:
                            self.logger.degraded(
                                "info",
                                "transcripts",
                                "passive_provenance_prenode_only",
                                "Observed compute call but only prenode writes existed in the same turn.",
                                context={
                                    "provider": session.provider,
                                    "session_id": session_identity,
                                    "turn_id": call.turn_id,
                                    "backend": "mathematica",
                                    "prenode_count": targets["prenode_count"],
                                },
                                dedupe_key=dedupe_key,
                            )
                        else:
                            self.logger.degraded(
                                "info",
                                "transcripts",
                                "passive_provenance_no_matching_write",
                                "Observed compute call but found no stable write in the same turn.",
                                context={
                                    "provider": session.provider,
                                    "session_id": session_identity,
                                    "turn_id": call.turn_id,
                                    "backend": "mathematica",
                                },
                                dedupe_key=dedupe_key,
                            )
                        continue
                    self.logger.recovered(
                        "transcripts",
                        "passive_provenance_recovered",
                        "A transcript-observed compute call now has stable write targets for provenance linking.",
                        context={
                            "provider": session.provider,
                            "session_id": session_identity,
                            "turn_id": call.turn_id,
                            "backend": "mathematica",
                        },
                        dedupe_key=dedupe_key,
                    )
                    try:
                        inserted_count = self.store.record_passive_provenance(
                            session_id=session_identity,
                            turn_id=call.turn_id,
                            backend="mathematica",
                            input_text=input_text,
                            output_text=output_text,
                            libraries=libraries,
                        )
                    except Exception as exc:
                        self.logger.error(
                            "transcripts",
                            "passive_provenance_insert_failed",
                            "Failed to persist passive provenance from a transcript-observed compute call.",
                            context={
                                "provider": session.provider,
                                "session_id": session_identity,
                                "turn_id": call.turn_id,
                                "backend": "mathematica",
                                "exception_type": type(exc).__name__,
                                "exception": str(exc),
                            },
                        )
                        continue
                    inserted += inserted_count
        return inserted

    def _normalize_targets(self, targets: list[str] | tuple[str, ...] | str | None) -> list[str]:
        if targets is None:
            return []
        raw = [item.strip() for item in targets.split(",")] if isinstance(targets, str) else [str(item).strip() for item in targets]
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in raw:
            if not item or item in seen:
                continue
            seen.add(item)
            cleaned.append(item)
        return cleaned

    def _safe_brief(self, brief_id: str | None, warnings: list[str]) -> dict[str, Any] | None:
        """Resolve a real brief row (``comm.write_brief``) by id, or warn and return None.

        Subagent startup passes the brief_id its orchestrator authored; the
        brief's ``target_id`` scopes the operational view when the caller did
        not pass explicit targets.
        """
        if not brief_id:
            return None
        try:
            row = self.store.get_communication(brief_id)
        except Exception as exc:
            warnings.append(f"Brief '{brief_id}' is unavailable: {exc}")
            return None
        if row.get("kind") != "brief":
            warnings.append(f"Communication '{brief_id}' is not a brief.")
            return None
        return row

    def _subscription_result(
        self,
        subscription_id: str,
        *,
        status: str,
        summary: str,
        data: Any = None,
        warnings: list[str] | None = None,
    ) -> dict[str, Any]:
        return {
            "subscription_id": subscription_id,
            "status": status,
            "summary": summary,
            "data": data if data is not None else {},
            "warnings": warnings or [],
        }

    def _produce_subscription(
        self,
        subscription_id: str,
        *,
        role: str,
        targets: list[str],
        scope: str | None,
        capability_scope: tuple[frozenset[str], bool] | None = None,
        baseline_token: dict[str, Any] | str | None = None,
        session_id: str | None = None,
        config: dict[str, Any] | None = None,
        role_set_key: str | None = None,
        serve_first_serve: bool = False,
        serve_last_served_at: str | None = None,
        serve_prev_settings: dict[str, Any] | None = None,
        serve_prev_counters: dict[str, Any] | None = None,
        serve_system_use: Mapping[str, Any] | None = None,
        serve_prev_guidance: list[Any] | None = None,
    ) -> dict[str, Any]:
        producers = {
            "project_guidance": self._subscription_project_guidance,
            "target_state": self._subscription_target_state,
            "prenode_queue_summary": self._subscription_prenode_queue_summary,
            "prenode_queue": self._subscription_prenode_queue_summary,
            "verification_frontier_summary": self._subscription_verification_frontier,
            "review_blockers_summary": self._subscription_review_blockers,
            "flagged_summary": self._subscription_flagged,
            "flagged": self._subscription_flagged,
            "readiness_summary": self._subscription_readiness_summary,
            "readiness": self._subscription_readiness_summary,
            "recent_changes_summary": self._subscription_recent_changes_summary,
            "cluster_graph_summary": self._subscription_cluster_graph_summary,
            "staff_roster": self._subscription_staff_roster,
            # Smart-stat curated blocks.
            "project_description": self._subscription_project_description,
            "conventions": self._subscription_conventions,
            "pokes": self._subscription_pokes,
            "recent_blockers": self._subscription_recent_blockers,
            "recent_incomplete_warnings": self._subscription_recent_incomplete_warnings,
            "dependency_cycles": self._subscription_dependency_cycles,
            "dispatch_state": self._subscription_dispatch_state,
            "prenode_state": self._subscription_prenode_state,
            "recent_sessions": self._subscription_recent_sessions,
            "recent_delegation_events": self._subscription_recent_delegation_events,
            "state_revision_snapshot": self._subscription_state_revision_snapshot,
            "delta_since_baseline": self._subscription_delta_since_baseline,
            "caller_needs_full_snapshot": self._subscription_caller_needs_full_snapshot,
            # Serve-cursor blocks.
            "relay_handoff": self._subscription_relay_handoff,
            "workflow_knobs": self._subscription_workflow_knobs,
            "settings_delta": self._subscription_settings_delta,
            "composition_state": self._subscription_composition_state,
            "system_use": self._subscription_system_use,
        }
        producer = producers.get(subscription_id)
        if producer is None:
            warning = f"No producer is implemented for subscription '{subscription_id}'."
            return self._subscription_result(subscription_id, status="unavailable", summary=warning, warnings=[warning])
        # ``capability_scope`` (a ``(capability_ids, is_main)`` pair) is consumed
        # only by ``_subscription_readiness_summary``; ``baseline_token`` /
        # ``session_id`` only by the delta / full-snapshot producers; ``config`` by
        # the curated producers that need workflow knobs (passed once by the caller
        # so a single status call loads config once, not per producer). Every other
        # producer absorbs the unused inputs through its ``**_``. ``None``
        # capability_scope means unscoped — the full readiness envelope.
        return producer(
            subscription_id=subscription_id,
            role=role,
            targets=targets,
            scope=scope,
            capability_scope=capability_scope,
            baseline_token=baseline_token,
            session_id=session_id,
            config=config,
            role_set_key=role_set_key,
            serve_first_serve=serve_first_serve,
            serve_last_served_at=serve_last_served_at,
            serve_prev_settings=serve_prev_settings,
            serve_prev_counters=serve_prev_counters,
            serve_system_use=serve_system_use,
            serve_prev_guidance=serve_prev_guidance,
        )

    def _subscription_system_use(
        self, *, serve_system_use: Mapping[str, Any] | None = None, **_: Any
    ) -> dict[str, Any]:
        """The install-level last-use stamp as this serve read it.

        The signal line the refresher and staffing instructions ride: a first
        use of OpenPhysics on this machine, or the days since the user's
        previous sitting once that gap reaches ``REFRESH_GAP_SECONDS``. Empty
        while the user is current, so a quiet serve carries nothing.
        """
        from .system_use import REFRESH_GAP_SECONDS

        use = serve_system_use or {}
        gap = use.get("gap_seconds")
        if use.get("first_use"):
            return self._subscription_result(
                "system_use",
                status="available",
                summary="First use of OpenPhysics on this machine.",
            )
        if isinstance(gap, int) and gap >= REFRESH_GAP_SECONDS:
            return self._subscription_result(
                "system_use",
                status="available",
                summary=f"OpenPhysics last used {gap // 86400} days ago.",
            )
        return self._subscription_result(
            "system_use", status="empty", summary="OpenPhysics in current use."
        )

    def _subscription_project_guidance(
        self,
        *,
        role_set_key: str | None = None,
        serve_prev_guidance: list[Any] | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        """The enabled project-guidance entries addressed to the caller.

        ``role_set_key`` is the caller's staff-member key; an entry is served
        to it where no tag names an audience, or where one names an audience
        the caller belongs to (:meth:`_guidance_caller_audiences`). With no
        key, or one that does not resolve, only the entries with no audience
        tag are served.

        ``data`` carries the served entries three ways: ``content``, their
        markdown, which a brief's startup renders; ``entries``, each one's
        title and content, which the status block renders; and
        ``served_set``, each one's id with a hash of its title and content,
        in order, which the serve cursor's digest keeps.

        ``serve_prev_guidance`` is the set the status serve's digest holds for
        the session, ``None`` where there is none (a brief, a full serve, a
        cursor that predates the set). Handed one, the block is ``empty``
        where the set served now equals it; where it differs, the block is
        ``available`` with ``replaces_earlier`` set when the earlier set held
        entries, or ``withdrawn`` when none is served now.
        """
        from .formatting import format_project_guidance

        guidance = self.store.get_project_guidance()
        entries = guidance.get("entries") if isinstance(guidance, dict) else None
        served = self._guidance_entries_addressed_to(
            entries if isinstance(entries, list) else [], role_set_key
        )
        data: dict[str, Any] = {
            "content": format_project_guidance({"entries": served}) if served else "",
            "entry_count": len(served),
            "entries": [
                {"title": entry.get("title"), "content": entry.get("content")}
                for entry in served
            ],
            "served_set": [
                [
                    str(entry.get("id") or ""),
                    stable_hash([entry.get("title") or "", entry.get("content") or ""]),
                ]
                for entry in served
            ],
        }
        earlier = self._guidance_served_set(serve_prev_guidance)
        if earlier is not None:
            if earlier == data["served_set"]:
                # What the session was shown is what it would be shown.
                return self._subscription_result(
                    "project_guidance",
                    status="empty",
                    summary=(
                        "Inlined project guidance."
                        if served
                        else "No enabled project guidance entries."
                    ),
                    data=data,
                )
            if not served:
                # Every entry the session was shown is withdrawn; one line
                # says so.
                return self._subscription_result(
                    "project_guidance",
                    status="available",
                    summary="No enabled project guidance entries.",
                    data={**data, "withdrawn": True},
                )
            data["replaces_earlier"] = bool(earlier)
        # No entry served: the block is empty and renders nothing — a
        # placeholder line would be one more thing for every dispatched agent
        # to read past.
        if not served:
            return self._subscription_result(
                "project_guidance",
                status="empty",
                summary="No enabled project guidance entries.",
                data=data,
            )
        return self._subscription_result(
            "project_guidance",
            status="available",
            summary="Inlined project guidance.",
            data=data,
        )

    @staticmethod
    def _guidance_served_set(value: Any) -> list[list[str]] | None:
        """A digest's guidance set as ``[[id, hash], ...]``; ``None`` for no
        set and for one of another shape."""
        if not isinstance(value, list):
            return None
        pairs: list[list[str]] = []
        for item in value:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                return None
            pairs.append([str(item[0]), str(item[1])])
        return pairs

    def _guidance_entries_addressed_to(
        self, entries: list[Any], role_set_key: str | None
    ) -> list[Mapping[str, Any]]:
        """The enabled entries of ``entries``, in order, served to the caller.

        An entry with no audience tag reaches every caller. One with audience
        tags reaches a caller in the union of the audiences they name
        (``read_tag_audiences``): a caller's audiences are ``main`` and role
        ids, so an audience that is neither holds no one.
        """
        enabled = [
            entry for entry in entries if isinstance(entry, Mapping) and entry.get("enabled")
        ]
        audiences: frozenset[str] | None = None
        served: list[Mapping[str, Any]] = []
        for entry in enabled:
            names = read_tag_audiences(entry.get("tags") or [], ()).names
            if not names:
                served.append(entry)
                continue
            if audiences is None:
                audiences = self._guidance_caller_audiences(role_set_key)
            if names & audiences:
                served.append(entry)
        return served

    def _guidance_caller_audiences(self, role_set_key: str | None) -> frozenset[str]:
        """The audiences a caller belongs to: each role of its role-set key,
        and ``main`` where one of them is ``must_be_main``. Empty for no key
        and for one that does not resolve."""
        key = str(role_set_key or "").strip()
        if not key:
            return frozenset()
        try:
            roles = self._roles_for_role_set_key(key)
        except UnresolvedRoleSetKey:
            return frozenset()
        names = {str(role).strip().lower() for role in roles if str(role).strip()}
        if set(roles) & self._must_be_main_roles():
            names.add(MAIN_AUDIENCE)
        return frozenset(names)

    def _subscription_target_state(self, *, targets: list[str], **_: Any) -> dict[str, Any]:
        if not targets:
            return self._subscription_result("target_state", status="empty", summary="No explicit targets were supplied.")
        rows: list[dict[str, Any]] = []
        warnings: list[str] = []
        for target in targets:
            # A brief's own target arrives here by label; it is a target row,
            # not a node, and resolves as one. Node labels (the target's
            # suggested nodes, explicit node targets) fall through to the graph.
            target_row = None
            try:
                target_row = self.store.target_get_by_label(target)
            except Exception:
                target_row = None
            if target_row is not None:
                rows.append(
                    {
                        "target": target,
                        "exists": True,
                        "kind": "target",
                        "label": target_row.get("label"),
                        "state": target_row.get("state"),
                        "revision": target_row.get("revision"),
                        "active": bool(target_row.get("active")),
                        "deliverable_count": len(target_row.get("deliverables") or []),
                        "retrieval_tool": "target.get_target",
                        "inspection_tools": ["get_prenode_queue", "get_my_prenodes"],
                    }
                )
                continue
            try:
                record = self.store.get_node(target)
            except Exception as exc:
                warnings.append(f"Target '{target}' could not be resolved: {exc}")
                rows.append({"target": target, "exists": False, "error": str(exc), "retrieval_tool": "get_node"})
                continue
            if hasattr(record, "node"):
                node = record.node
                rows.append(
                    {
                        "target": target,
                        "exists": True,
                        "kind": "stable_node",
                        "label": node.label,
                        "status": node.status,
                        "review_state": node.review_state,
                        "flagged": node.flagged,
                        "flag_reason": node.flag_reason,
                        "dependencies": list(node.dependencies),
                        "retrieval_tool": "get_node",
                        "inspection_tools": ["get_context", "get_subgraph", "search_graph"],
                    }
                )
            else:
                rows.append(
                    {
                        "target": target,
                        "exists": True,
                        "kind": "draft_handle",
                        "draft_handle": record.draft_handle,
                        "resolution_state": record.resolution_state,
                        "origin_label": record.origin_label,
                        "target_labels": list(record.target_labels),
                        "dependencies": list(record.dependencies),
                        "retrieval_tool": "get_node",
                        "inspection_tools": ["get_prenode_queue", "get_node"],
                    }
                )
        return self._subscription_result(
            "target_state",
            status="available" if not warnings else "degraded",
            summary=f"Resolved {sum(1 for row in rows if row.get('exists'))}/{len(targets)} target(s).",
            data={"targets": rows},
            warnings=warnings,
        )

    def _summary_caps(self) -> dict[str, Any]:
        """Display caps for subscription / status summary payloads.

        See ``DEFAULT_CONFIG['summaries']``. Each summary payload carries the
        full count alongside the truncated list, so a renderer can surface
        overflow (e.g. ``+ N more``) above these caps.
        """
        return self.get_settings().get("summaries") or {}

    def _subscription_prenode_queue_summary(
        self, *, subscription_id: str = "prenode_queue_summary", **_: Any
    ) -> dict[str, Any]:
        """The whole prenode queue. Serves two ids by the render contract:

        ``prenode_queue_summary`` (summary form) caps the ready/blocked lists for
        the Orchestrator's dispatch-gate glance; ``prenode_queue`` (full form)
        ships the uncapped lists for the Curator, which works the whole queue and
        needs every ready/blocked draft. Whole-queue (not target-scoped) on both
        ids; a critic scopes its prenodes via the brief's graph references.
        """
        queue = self.navigation.get_prenode_queue(include_resolved=True)
        counts = {"open": 0, "ready": 0, "blocked": 0, "resolved": 0, "abandoned": 0}
        ready: list[dict[str, Any]] = []
        blocked: list[dict[str, Any]] = []
        for item in queue:
            counts[item.resolution_state] = counts.get(item.resolution_state, 0) + 1
            if item.resolution_state == "open" and item.dependency_state == "ready":
                counts["ready"] += 1
                ready.append({"draft_handle": item.draft_handle, "description": item.description})
            elif item.resolution_state == "open":
                counts["blocked"] += 1
                blocked.append({"draft_handle": item.draft_handle, "blocking_draft_dependencies": list(item.blocking_draft_dependencies)})
        full = subscription_id == "prenode_queue"
        cap = None if full else self._summary_caps().get("prenode_queue_display_cap", 25)
        shown_ready = ready if cap is None else ready[:cap]
        shown_blocked = blocked if cap is None else blocked[:cap]
        return self._subscription_result(
            subscription_id,
            status="available",
            # ready/blocked partition *open*, so the superset renders as the
            # container — a flat list would naively total double.
            summary=(
                f"Prenode queue: {counts['open']} open "
                f"({counts['ready']} ready, {counts['blocked']} blocked)."
            ),
            data={"counts": counts, "ready": shown_ready, "blocked": shown_blocked},
        )

    def _subscription_verification_frontier(self, **_: Any) -> dict[str, Any]:
        entries = self.navigation.get_frontier(kind="verification")
        cap = self._summary_caps().get("verification_frontier_display_cap", 10)
        return self._subscription_result(
            "verification_frontier_summary",
            status="available",
            summary=f"{len(entries)} verification-frontier node(s).",
            data={"count": len(entries), "top_labels": [entry.label for entry in entries[:cap]]},
        )

    def _subscription_review_blockers(self, **_: Any) -> dict[str, Any]:
        """Review blockers plus the pending-closure set.

        Both lists come from ``navigation.get_frontier`` so the dashboard count
        and ``graph.get_frontier(kind='pending_closure')`` are one definition:
        locally reviewed provisional nodes still waiting on upstream trust
        closure.
        """
        entries = self.navigation.get_frontier(kind="review_blockers")
        pending_closure = [
            entry.label for entry in self.navigation.get_frontier(kind="pending_closure")
        ]
        caps = self._summary_caps()
        return self._subscription_result(
            "review_blockers_summary",
            status="available",
            summary=f"{len(entries)} review blocker(s); {len(pending_closure)} pending-closure node(s).",
            data={
                "review_blocker_count": len(entries),
                "review_blockers": [entry.label for entry in entries[: caps.get("review_blockers_display_cap", 10)]],
                "pending_closure_count": len(pending_closure),
                "pending_closure": sorted(pending_closure)[: caps.get("pending_closure_display_cap", 10)],
            },
        )

    def _subscription_flagged(
        self, *, subscription_id: str = "flagged_summary", targets: list[str], **_: Any
    ) -> dict[str, Any]:
        """Scoped flagged stable-node list. Serves two ids by the render contract:

        ``flagged_summary`` (summary form) caps the ``data`` list at the display
        cap; ``flagged`` (full form) returns every scoped flagged node uncapped —
        a role with no graph-read tool (the Orchestrator dispatch gate) cannot
        drill down, so its full form must carry the whole list.
        """
        flagged_nodes = [node for node in self.store.list_nodes() if node.status != "prenode" and node.flagged]
        target_set = set(targets)
        scoped = sorted(
            (node for node in flagged_nodes if not target_set or node.label in target_set),
            key=lambda item: item.label,
        )
        full = subscription_id == "flagged"
        cap = None if full else self._summary_caps().get("flagged_display_cap", 10)
        shown = scoped if cap is None else scoped[:cap]
        return self._subscription_result(
            subscription_id,
            status="available",
            summary=f"{len(scoped)} flagged node(s) in scope; {len(flagged_nodes)} flagged stable node(s) total.",
            data={
                "scoped_flagged": [
                    {"label": node.label, "status": node.status, "flag_reason": node.flag_reason}
                    for node in shown
                ],
                "total_flagged": len(flagged_nodes),
            },
        )

    def _subscription_readiness_summary(
        self,
        *,
        subscription_id: str = "readiness_summary",
        capability_scope: tuple[frozenset[str], bool] | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        """Provider/capability readiness. Serves two ids by the render contract:

        ``readiness_summary`` (summary form) ships the issue count + issue rows;
        ``readiness`` (full form) ships every check. A role with no drill-down
        once held only the summary; ``workflow.get_readiness`` now provides it,
        but the Orchestrator (dispatch gate) still reads the full envelope at
        startup so it gates dispatch without a second call.

        Reads the cached envelope: this producer sits under ``comm.get_brief``
        and ``workflow.get_status``, which must not block on readiness probes.
        An envelope served past the cache's lifetime passes its
        ``checked_seconds_ago`` on in ``data`` and its age, with the re-check it
        started, in the ``summary`` sentence, which both forms print.
        """
        envelope = self.readiness_for_agent()
        age = (
            envelope.get("checked_seconds_ago") if isinstance(envelope, dict) else None
        )
        checks = envelope.get("checks", []) if isinstance(envelope, dict) else []
        # Capability-scope a *subagent* caller to the readiness checks for the
        # tools its role-set actually wields: the per-project, skills,
        # provider-settings, and mcp-routing rows are user/daemon-owned and drive
        # no subagent decision, so a dispatched role reads only its own
        # capabilities' checks. A main-agent bundle (``is_main``) and the
        # role-agnostic extension path (``capability_scope is None``) read the
        # unscoped whole-project envelope — the Orchestrator is the dispatch gate
        # and needs every check (including the literature reachability probe it
        # gates Scout dispatch on). ``prenode_queue_summary`` likewise ignores
        # scope; both behaviors are resolved at their producer boundaries.
        if capability_scope is not None:
            capability_ids, is_main = capability_scope
            if not is_main:
                checks = [
                    check
                    for check in checks
                    if any(
                        str(check.get("id", "")).startswith(f"capability_{cap_id}_")
                        for cap_id in capability_ids
                    )
                ]
        # Contract enum: status ∈ {ready, warning, blocking, unknown};
        # `ready` rows are
        # passing; `blocking` rows are the only ones that demote the
        # fragment to "degraded".
        issues = [check for check in checks if check.get("status") != "ready"]
        has_blocker = any(check.get("status") == "blocking" for check in issues)
        status = "degraded" if has_blocker else "available"
        full = subscription_id == "readiness"
        # Full form carries every check (the drill-down render); summary carries
        # the issue rows only. Both keep the issue count in the summary line.
        data = (
            {"checks": checks, "check_count": len(checks), "issue_count": len(issues)}
            if full
            else {"issues": issues, "check_count": len(checks)}
        )
        stale = isinstance(age, int)
        if stale:
            data["checked_seconds_ago"] = age
        clause = f" ({readiness_age_clause(age)})" if stale else ""
        # The summary form is the one line a dispatched agent reads; a bare
        # count leaves it unable to tell whether the issue touches the tool it
        # is about to rely on, so the line names each failing check.
        named = "; ".join(
            f"{check.get('label') or check.get('id') or 'check'} [{check.get('status')}]"
            for check in issues
        )
        summary = (
            f"{len(issues)} provider/capability readiness issue(s): {named}{clause}."
            if issues
            else f"0 provider/capability readiness issue(s){clause}."
        )
        return self._subscription_result(
            subscription_id,
            status=status,
            summary=summary,
            data=data,
            warnings=[check.get("message", "") for check in issues if check.get("message")],
        )

    def _subscription_recent_changes_summary(self, **_: Any) -> dict[str, Any]:
        changes = self.store.get_change_log(limit=12)
        rows = [_json_safe(change) for change in changes]
        by_session: dict[str, int] = {}
        for change in rows:
            session = change.get("session_id") or "unattributed"
            by_session[session] = by_session.get(session, 0) + 1
        return self._subscription_result(
            "recent_changes_summary",
            status="available",
            summary=f"{len(rows)} recent change-log entry(s).",
            data={"recent_changes": rows, "counts_by_session": by_session},
        )

    def _subscription_cluster_graph_summary(self, **_: Any) -> dict[str, Any]:
        """The cluster-graph overview: per-cluster summary/warning state plus
        the unclustered stable-node worklist.

        Serves two audiences: the Cartographer's per-dispatch worklist (which
        clusters carry warnings, which stable nodes are still unindexed) and
        main agents' low-context "where things are" overview. Snapshots read
        through the revision cache.
        """
        if not cartography_enabled(self.get_settings()):
            return self._subscription_result(
                "cluster_graph_summary",
                status="unavailable",
                summary="Cartography is disabled for this project.",
            )
        from .capabilities.cartography import cluster_graph_snapshot

        clusters: list[dict[str, Any]] = []
        for graph_id in self.store.list_cluster_graph_ids():
            snapshot = cluster_graph_snapshot(self.store, graph_id)
            for cluster in snapshot["clusters"]:
                clusters.append(
                    {
                        "cluster_id": cluster["cluster_id"],
                        "label": cluster["label"],
                        "has_summary": bool(str(cluster.get("summary") or "").strip()),
                        "member_count": len(cluster.get("member_ids") or []),
                        "computed_quality_warnings": cluster.get(
                            "computed_quality_warnings"
                        )
                        or [],
                        "recently_changed_members": cluster.get(
                            "recently_changed_members"
                        )
                        or [],
                    }
                )
        unclustered = self._unclustered_stable_node_labels()
        cap = self._summary_caps().get("unclustered_display_cap", 25)
        return self._subscription_result(
            "cluster_graph_summary",
            status="available",
            summary=(
                f"{len(clusters)} cluster(s); "
                f"{len(unclustered)} unclustered stable node(s)."
            ),
            data={
                "clusters": clusters,
                "cluster_count": len(clusters),
                "unclustered_stable_nodes": unclustered[:cap],
                "unclustered_count": len(unclustered),
            },
        )

    def get_staff_roster(self) -> dict[str, Any]:
        """The dispatchable staffed members — the dispatch surface for role-set briefs.

        For each composed **subagent** staff bundle on the latest manifest: its
        canonical role-set ``key`` (what `comm.write_brief` validates against and
        the orchestrator passes as `role_set`), model/effort, an author/critic marker
        (a member is a Critic when any of its roles declares `reviews`), and
        per-role delegation summaries. Main-thread bundles (the dispatcher itself)
        are excluded — they are not dispatch targets. Project-wide (not
        role-scoped).

        Returns ``{status, summary, staff}``: the same roster the
        ``staff_roster`` subscription wraps and the ``workflow.get_staff_roster``
        read tool renders, so the startup-delivered roster and the
        mid-task drill-down share one builder.
        """
        from .skills import load_builtin_source_library

        entries = self._bundle_subscription_entries()
        if not entries:
            warning = "No provider artifact manifest exists; run skill composition before dispatching."
            return {"status": "degraded", "summary": warning, "staff": [], "warning": warning}
        # Same provider scoping as `_bundle_subscription_entries` above, which
        # produced `entries`: the model/effort snapshot must come from the same
        # manifest row as the keys it is joined onto, or a foreign harness's
        # newest manifest supplies settings for staff it never composed.
        from .vocab import PROVIDER

        manifests = self.store.list_provider_artifact_manifests(
            limit=1,
            provider=self.store.load_config().get("provider") or PROVIDER.default,
        )
        snapshot_list = (manifests[0].get("staffing_snapshot") or []) if manifests else []
        library = load_builtin_source_library()

        def _staff_settings(roles: list[str]) -> dict[str, Any]:
            # A subagent bundle's roles equal its config staff member's roles
            # exactly (only multi-role MAIN slots split into per-role bundles, and
            # main bundles are excluded before this join). Induced critics are
            # absent from the config snapshot, so they get no model/effort. Match
            # exactly — a subset match would attach a superset member's settings.
            want = set(roles)
            for member in snapshot_list:
                if want == set(staff_member_roles(member)):
                    return member
            return {}

        roster: list[dict[str, Any]] = []
        for entry in entries:
            roles = [r.strip() for r in staff_member_roles(entry)]
            meta = {rid: library.get_role_metadata(rid) for rid in roles}
            if roles and all(meta[r] and meta[r].must_be_main for r in roles):
                continue  # main-thread bundle: not a dispatch target
            settings = _staff_settings(roles)
            roster.append(
                {
                    "key": str(entry.get("key") or ""),
                    "model": settings.get("model"),
                    "effort": settings.get("effort"),
                    "kind": "critic" if any(meta[r] and meta[r].reviews for r in roles) else "author",
                    "roles": [
                        {"role": r, "delegation_summary": meta[r].delegation_summary if meta[r] else ""}
                        for r in roles
                    ],
                    "tools": list(entry.get("composed_tool_ids") or []),
                }
            )
        # The keys are the actionable content the dispatcher acts on, so they ride
        # the summary line (the surface the agent reads); per-role delegation
        # detail stays in `staff`.
        keyed = ", ".join(f"{m['key']} ({m['kind']})" for m in roster) or "(none)"
        return {
            "status": "available",
            "summary": f"{len(roster)} dispatchable staff member(s): {keyed}.",
            "staff": roster,
        }

    def _subscription_staff_roster(self, **_: Any) -> dict[str, Any]:
        """Wrap :meth:`get_staff_roster` in the subscription-result envelope.

        Only roles that declare the ``staff_roster`` subscription receive it at
        startup; the same roster is available mid-task through
        ``workflow.get_staff_roster``.
        """
        roster = self.get_staff_roster()
        warning = roster.get("warning")
        # Degraded (no manifest yet) carries no roster data — keep `data` empty so a
        # consumer reads "couldn't compute", not "zero staff" from a bare list.
        data = {"staff": roster["staff"]} if not warning else None
        return self._subscription_result(
            "staff_roster",
            status=roster["status"],
            summary=roster["summary"],
            data=data,
            warnings=[warning] if warning else None,
        )

    # --- Smart-stat curated-block producers ------------------------------------
    # These produce the data that used to be hand-assembled as unconditional
    # top-level get_status fields. Each wraps the same underlying computation in
    # the subscription-result envelope; warnings now ride inside the result rather
    # than a top-level union (the flat get_status `warnings` field is dropped).

    def _config_verdict_threshold(self, config: dict[str, Any] | None = None) -> str:
        cfg = config if config is not None else self.store.load_config()
        return (cfg.get("workflow") or {}).get("verdict_threshold") or "WARNING"

    def _subscription_project_description(self, *, config: dict[str, Any] | None = None, **_: Any) -> dict[str, Any]:
        config = config if config is not None else self.store.load_config()
        project: dict[str, Any] = {}
        research_question = config.get("research_question")
        if research_question:
            project["research_question"] = research_question
        conventions = config.get("conventions")
        if conventions:
            project["conventions"] = conventions
        return self._subscription_result(
            "project_description",
            # ``empty`` is a display signal: the agent-facing renderer drops an
            # empty curated block (no default-zero noise); the ``data`` stays in the
            # payload for the daemon/programmatic consumer.
            status="available" if project else "empty",
            summary="Project description." if project else "No project description set.",
            data=project,
        )

    def _subscription_conventions(self, *, config: dict[str, Any] | None = None, **_: Any) -> dict[str, Any]:
        """The project's ``conventions`` setting alone, where it is set.

        A subagent's brief carries this block; the research question stays with
        the mains' ``project_description``.
        """
        config = config if config is not None else self.store.load_config()
        conventions = config.get("conventions")
        if conventions:
            # The summary of the conventions block where the conventions are set.
            summary = "Project conventions."
        else:
            # The summary of the conventions block where none is set.
            summary = "No conventions set."
        return self._subscription_result(
            "conventions",
            status="available" if conventions else "empty",
            summary=summary,
            data={"conventions": conventions} if conventions else {},
        )

    def _subscription_pokes(
        self,
        *,
        config: dict[str, Any] | None = None,
        serve_prev_counters: dict[str, Any] | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        config = config if config is not None else self.store.load_config()
        prenode_state = self._prenode_state_counts(
            verdict_threshold=self._config_verdict_threshold(config)
        )
        pokes = self._smart_stat_pokes(config=config, prenode_state=prenode_state)
        curator = pokes.get("curator")
        if curator is not None:
            delta = self._counter_delta(
                serve_prev_counters, "approved_pending_curation", curator["count"]
            )
            if delta is not None:
                curator["delta_since_last_serve"] = delta
        return self._subscription_result(
            "pokes",
            status="available" if pokes else "empty",
            summary=f"{len(pokes)} poke(s) active." if pokes else "No pokes active.",
            data={"pokes": pokes},
        )

    @staticmethod
    def _counter_delta(
        prev_counters: dict[str, Any] | None, key: str, current: int
    ) -> int | None:
        """Return the cursor-derived motion annotation for a total.

        ``None`` (no annotation) without a prior counter — after a reset or
        on a first serve a delta is meaningless — or when the value is
        unchanged.
        """
        if not prev_counters or key not in prev_counters:
            return None
        try:
            previous = int(prev_counters[key])
        except (TypeError, ValueError):
            return None
        delta = current - previous
        return delta if delta != 0 else None

    def _annotate_target_labels(self, rows: list[dict[str, Any]]) -> None:
        """Stamp ``target_label`` onto communication headers, in place.

        Labels are the retrieval keys (labels-verbatim convention); the
        headers carry only ``target_id``.
        """
        for row in rows:
            target_id = row.get("target_id")
            if not target_id:
                continue
            try:
                row["target_label"] = self.store.target_get(str(target_id)).get(
                    "label"
                )
            except Exception:
                row["target_label"] = None

    def _target_loop_continues(self, target_id: str) -> bool:
        """True while the target's loop still has a dispatch to make: the
        target is ``queued``/``inflight`` and its report history names a next
        role-set and round. An incomplete report inside such a loop is the next
        round's to answer — the loop proceeds to its next round, a loop whose
        author has no Critic included; only the round cap (a blocker) or a
        genuine obstruction reaches the user. The act-now rows and the
        ``state.blocked_or_incomplete_target_active`` serve key read it."""
        try:
            target = self.store.target_get(target_id)
        except Exception:
            return False
        if target.get("state") not in {"queued", "inflight"}:
            return False
        return not self._nothing_left_to_dispatch(target_id)

    def _act_now_row_is_listed(
        self, row: Mapping[str, Any], closing_ids: dict[str, str | None]
    ) -> bool:
        """Whether a candidate of the two act-now lists is listed.

        A row that names no target is listed. A row that names a target is
        listed only where it is that target's closing report
        (:meth:`_closing_report`, no brief singled out): an Analyst's report,
        a report of a role with no Critic on a target a reviewed loop worked,
        a report a later report of the loop followed, and a report with no
        revision stamp, which is in no loop's reports, are not.
        ``closing_ids`` holds each target's closing report id for the call,
        so a target's closing report is read once however many of its rows
        are candidates (``None`` where the loop has none).
        """
        target_id = row.get("target_id")
        if not target_id:
            return True
        key = str(target_id)
        if key not in closing_ids:
            closing = self._closing_report(key, None)
            closing_ids[key] = str(closing.get("id")) if closing is not None else None
        closing_id = closing_ids[key]
        return closing_id is not None and closing_id == str(row.get("id"))

    def _subscription_recent_blockers(self, **_: Any) -> dict[str, Any]:
        # Blocked reports newest first: a target's row only where it is the
        # closing report of the target's loop, so a blocked report a later
        # report of the loop followed has left, and an Analyst's or a
        # bystander's blocked report is no row. The store scopes the candidates
        # (current revision, not resumed, not settled, not dismissed) and
        # applies the closing-report test in its one scan, counting its limit
        # in the rows the test keeps.
        closing_ids: dict[str, str | None] = {}
        blockers = self.store.list_recent_blockers(
            limit=5, keep=lambda row: self._act_now_row_is_listed(row, closing_ids)
        )
        self._annotate_target_labels(blockers)
        return self._subscription_result(
            "recent_blockers",
            status="available" if blockers else "empty",
            summary=f"{len(blockers)} recent blocker(s)." if blockers else "No recent blockers.",
            data={"recent_blockers": blockers},
        )

    def _subscription_recent_incomplete_warnings(self, **_: Any) -> dict[str, Any]:
        # A report marked incomplete is the user's decision only once it
        # closes the loop: a target's row is listed only where it is the
        # closing report of the target's loop, so a mid-loop incomplete a later
        # report of the loop answered has left, and an Analyst's or a
        # bystander's incomplete report is no row. The store applies the
        # test in its one scan of each slice and counts its limit in the rows
        # the test keeps, so no volume of rows that are not listed can starve
        # a standing one out of the window.
        # On a settled target the closing incomplete is the user's outright.
        # On a loop-active target it is the user's only when the history can
        # name no next dispatch — that check needs the round split, so the
        # active slice's test carries it beside the closing-report test.
        closing_ids: dict[str, str | None] = {}
        settled = self.store.list_recent_incomplete_warnings(
            limit=5,
            active_targets=False,
            keep=lambda row: self._act_now_row_is_listed(row, closing_ids),
        )
        limbo = self.store.list_recent_incomplete_warnings(
            limit=5,
            active_targets=True,
            keep=lambda row: self._act_now_row_is_listed(row, closing_ids)
            and not self._target_loop_continues(str(row.get("target_id"))),
        )
        # Both slices come from one table, so rowid is the shared recency
        # tie-break; created_at alone is per-second and the row id is random.
        items = sorted(
            settled + limbo,
            key=lambda row: (
                str(row.get("created_at") or ""),
                int(row.get("_rowid") or 0),
            ),
            reverse=True,
        )[:5]
        for row in items:
            row.pop("_rowid", None)
        self._annotate_target_labels(items)
        return self._subscription_result(
            "recent_incomplete_warnings",
            status="available" if items else "empty",
            summary=f"{len(items)} recent incomplete-warning(s)." if items else "No recent incomplete warnings.",
            data={"recent_incomplete_warnings": items},
        )

    def _subscription_dependency_cycles(self, **_: Any) -> dict[str, Any]:
        cycles = self._standing_dependency_cycles()
        return self._subscription_result(
            "dependency_cycles",
            status="available" if cycles else "empty",
            summary=(
                f"{len(cycles)} standing dependency cycle(s)."
                if cycles
                else "No standing dependency cycles."
            ),
            data={"cycles": [{"path": list(cycle)} for cycle in cycles]},
        )

    def _subscription_dispatch_state(self, *, config: dict[str, Any] | None = None, **_: Any) -> dict[str, Any]:
        warnings: list[str] = []
        config = config if config is not None else self.store.load_config()
        dispatch_state = self._dispatch_state_per_target(
            warnings,
            verdict_threshold=self._config_verdict_threshold(config),
            config=config,
        )
        return self._subscription_result(
            "dispatch_state",
            status="available" if dispatch_state else "empty",
            summary=f"Dispatch state for {len(dispatch_state)} active target(s).",
            data={"dispatch_state": dispatch_state},
            warnings=warnings,
        )

    def _subscription_prenode_state(
        self,
        *,
        config: dict[str, Any] | None = None,
        serve_prev_counters: dict[str, Any] | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        counts = self._prenode_state_counts(
            verdict_threshold=self._config_verdict_threshold(config)
        )
        delta = self._counter_delta(
            serve_prev_counters,
            "approved_pending_curation",
            counts["approved_pending_curation"],
        )
        if delta is not None:
            counts["delta_since_last_serve"] = delta
        return self._subscription_result(
            "prenode_state",
            status="available",
            summary=(
                f"{counts['total_prenodes']} prenode(s); "
                # The prenode_state block's summary
                f"{counts['approved_pending_curation']} pending curation."
            ),
            data=counts,
        )

    def _subscription_recent_sessions(self, **_: Any) -> dict[str, Any]:
        sessions = self._owned_session_rows(limit=10)
        return self._subscription_result(
            "recent_sessions",
            status="available" if sessions else "empty",
            summary=f"{len(sessions)} recent session(s).",
            data={"recent_sessions": sessions},
        )

    def _subscription_recent_delegation_events(self, *, config: dict[str, Any] | None = None, **_: Any) -> dict[str, Any]:
        eligible_ids = set()
        if self._transcript_reading_enabled():
            eligible_ids = self._observed_session_ids()
        sessions = [
            row
            for row in self._owned_session_rows(limit=10)
            if row["session_id"] in eligible_ids
        ]
        delegation_events: list[dict[str, Any]] = []
        for session in sessions[:5]:
            delegation_events.extend(
                self.store.list_session_delegations(session["session_id"])[:5]
            )
        config = config if config is not None else self.store.load_config()
        cap = (config.get("summaries") or {}).get(
            "recent_delegation_events_display_cap", 10
        )
        capped = delegation_events[:cap]
        return self._subscription_result(
            "recent_delegation_events",
            status="available" if capped else "empty",
            summary=f"{len(capped)} recent delegation event(s).",
            data={"recent_delegation_events": capped},
        )

    def _subscription_state_revision_snapshot(self, **_: Any) -> dict[str, Any]:
        snapshot = self._state_revision_snapshot()
        return self._subscription_result(
            "state_revision_snapshot",
            status="available",
            summary="Current per-domain revision snapshot.",
            data=snapshot,
        )

    def _subscription_delta_since_baseline(
        self, *, baseline_token: dict[str, Any] | str | None = None, **_: Any
    ) -> dict[str, Any]:
        warnings: list[str] = []
        delta = self._smart_stat_delta_since_baseline(
            baseline_token=baseline_token,
            current=self._state_revision_snapshot(),
            warnings=warnings,
        )
        return self._subscription_result(
            "delta_since_baseline",
            status="available" if delta is not None else "empty",
            summary="Delta since the supplied baseline." if delta is not None else "No recognizable baseline token.",
            data={"delta": delta},
            warnings=warnings,
        )

    def _subscription_caller_needs_full_snapshot(
        self, *, session_id: str | None = None, **_: Any
    ) -> dict[str, Any]:
        needs_full = self._caller_needs_full_snapshot(
            session_id=session_id, brief_id=None
        )
        # A baseline-protocol block, exempt from drop-when-empty along with
        # ``state_revision_snapshot``: ``empty`` is the renderer's drop signal,
        # and a dropped
        # block is indistinguishable from an explicit ``false``.
        return self._subscription_result(
            "caller_needs_full_snapshot",
            status="available",
            summary=f"caller_needs_full_snapshot={needs_full}.",
            data={"caller_needs_full_snapshot": needs_full},
        )

    def _subscription_relay_handoff(
        self,
        *,
        role_set_key: str | None = None,
        serve_first_serve: bool = False,
        serve_last_served_at: str | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        """The latest lineage-matching relay, inlined on a session's first serve.

        There is no consumed marking: the latest relay of a lineage serves
        every new main session of that lineage until a newer one supersedes
        it, so an abandoned successor thread costs nothing. ``serve_first_serve``
        is also true on a ``full=true`` serve, which loads no cursor — the
        mid-session re-read of the handoff. A relay written after this
        session's last serve surfaces as a one-line notice instead of a
        re-inline — the reader mid-thread has context; the retrieval call is
        enough.
        """
        empty = self._subscription_result(
            "relay_handoff", status="empty", summary="No relay handoff.", data={}
        )
        if not role_set_key:
            return empty
        relay = self.store.get_latest_relay(role_set_key)
        if relay is None:
            return empty
        payload = relay.get("payload") or {}
        age = self._age_label(relay.get("created_at"))
        source = str(relay.get("role_set") or "main")
        if serve_first_serve:
            return self._subscription_result(
                "relay_handoff",
                status="available",
                summary=f"Handoff from the previous {source} thread ({age} ago).",
                data={
                    "mode": "handoff",
                    "role_set": source,
                    "age": age,
                    "summary": payload.get("summary"),
                    "next_actions": payload.get("next_actions") or [],
                    "unresolved_blockers": payload.get("unresolved_blockers") or [],
                },
            )
        # ``>=``: timestamps are second-granularity, so a relay written
        # in the same second as the last serve must still surface. The cost is
        # a rare duplicate one-line notice when another briefs write lands in
        # the serve's own second.
        created_at = str(relay.get("created_at") or "")
        if serve_last_served_at and created_at >= serve_last_served_at:
            return self._subscription_result(
                "relay_handoff",
                status="available",
                summary=(
                    f"A relay landed mid-session ({source}, {age} ago): "
                    "comm.get_latest_relay."
                ),
                data={"mode": "notice", "role_set": source, "age": age},
            )
        return empty

    def _subscription_composition_state(
        self,
        *,
        role_set_key: str | None = None,
        session_id: str | None = None,
        **_: Any,
    ) -> dict[str, Any]:
        """Return composition staleness for the calling thread.

        Compares the session's bind-time ``composed_bundle_hash`` (its origin
        composition) against the current manifest's hash for the caller's
        role-set key. Two stale shapes: the persona was recomposed
        (``persona`` — the skill is re-invokable mid-thread), or the role set
        is no longer composed at all after a staffing/AO change
        (``thread_pinned`` — only a fresh thread recovers). Empty while
        current, and before an identity bind (no stamp ⇒ nothing to compare).
        """
        empty = self._subscription_result(
            "composition_state", status="empty", summary="Composition current.", data={}
        )
        staleness = self._composition_staleness(
            role_set_key=role_set_key, session_id=session_id
        )
        if staleness is None:
            return empty
        if staleness["stale_surfaces"] == "thread_pinned":
            return self._subscription_result(
                "composition_state",
                status="available",
                summary=(
                    f"Composition: this thread's role set ({role_set_key}) is "
                    f"no longer part of the current staffing (recomposed "
                    f"{staleness['age']} ago)."
                ),
                data={"stale_surfaces": "thread_pinned", "age": staleness["age"]},
            )
        # The subscription renders summary-only, so the summary carries the
        # skill name with the active harness's invocation character. It stays a
        # statement: the imperative is the `stale_composition_persona` status
        # instruction, shown once, while this block persists until the thread
        # ends.
        prefix = getattr(self.provider, "skill_command_prefix", "")
        return self._subscription_result(
            "composition_state",
            status="available",
            summary=(
                f"Composition: your persona skill "
                f"`{prefix}{staleness['persona_skill']}` was recomposed after "
                f"this thread started ({staleness['age']} ago)."
            ),
            data={
                "stale_surfaces": "persona",
                "persona_skill": staleness["persona_skill"],
                "age": staleness["age"],
            },
        )

    def _composition_staleness(
        self,
        *,
        role_set_key: str | None,
        session_id: str | None,
    ) -> dict[str, Any] | None:
        """The calling thread's composition staleness, or ``None`` while current.

        The single derivation behind both the ``composition_state`` block and
        the ``state.stale_surfaces`` serve key: the session's bind-time
        ``composed_bundle_hash`` against the current manifest's hash for its
        role-set key. ``None`` before an identity bind (no stamp ⇒ nothing to
        compare).
        """
        if not (role_set_key and session_id):
            return None
        stamp = self.store.get_session_bundle_stamp(session_id)
        if not stamp or not stamp.get("composed_bundle_hash"):
            return None
        current = self.store.current_bundle_hash(role_set_key)
        if current == stamp["composed_bundle_hash"]:
            return None
        age = self._age_label(self._latest_manifest_generated_at())
        if current is None:
            return {"stale_surfaces": "thread_pinned", "age": age}
        from .common import standalone_skill_stem

        # The persona skill the thread invoked: named for its one main role
        # under split-AO, the bare `openphysics` entry point for a merged
        # role-set key.
        persona_skill = standalone_skill_stem(
            "openphysics" if "--" in role_set_key else role_set_key
        )
        return {
            "stale_surfaces": "persona",
            "persona_skill": persona_skill,
            "age": age,
        }

    def _latest_manifest_generated_at(self) -> str | None:
        from .vocab import PROVIDER

        provider = self.store.load_config().get("provider") or PROVIDER.default
        manifests = self.store.list_provider_artifact_manifests(
            limit=1, provider=provider
        )
        if not manifests:
            return None
        return manifests[0].get("generated_at")

    def _subscription_workflow_knobs(
        self, *, config: dict[str, Any] | None = None, **_: Any
    ) -> dict[str, Any]:
        """The ``workflow.*`` knob values mains plan dispatches against.

        Always produced; the serve cursor collapses it while the settings
        domain is unchanged, so it costs one render per session plus one per
        knob change.
        """
        workflow = (config or self.store.load_config()).get("workflow") or {}
        knob_order = (
            "max_rounds",
            "verdict_threshold",
            "review_threshold",
            "auto_target",
            "auto_flag_clearing",
            "auto_guidance",
            "full_auto",
            "labels_locked",
            "flag_repair_mode",
            "auto_node_edits",
            "make_plan_if_none_present",
            "knowledge_source_strictness",
        )
        knobs = {key: workflow.get(key) for key in knob_order if key in workflow}
        return self._subscription_result(
            "workflow_knobs",
            status="available" if knobs else "empty",
            summary="Workflow knobs.",
            data={"knobs": knobs},
        )

    def _subscription_settings_delta(
        self, *, serve_prev_settings: dict[str, Any] | None = None, **_: Any
    ) -> dict[str, Any]:
        """Changed effective-settings leaves since this session's last serve.

        Data only — old → new per leaf (the self-identifying delta form). A
        first serve has no baseline, so the block is empty there by
        construction.
        """
        if not serve_prev_settings:
            return self._subscription_result(
                "settings_delta",
                status="empty",
                summary="No settings baseline for this session yet.",
                data={},
            )
        current = self._flatten_settings_leaves(self.get_settings())
        changes = [
            {
                "path": key,
                "old": serve_prev_settings.get(key),
                "new": current.get(key),
            }
            for key in sorted(set(serve_prev_settings) | set(current))
            if serve_prev_settings.get(key) != current.get(key)
        ]
        return self._subscription_result(
            "settings_delta",
            status="available" if changes else "empty",
            summary=f"{len(changes)} setting(s) changed since your last workflow.get_status.",
            data={"changes": changes},
        )

    @staticmethod
    def _age_label(created_at: Any) -> str:
        """Compact age of an ISO-8601 UTC timestamp: ``5m`` / ``2h`` / ``3d``."""
        from datetime import UTC, datetime

        try:
            then = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return "?"
        seconds = max(0, int((datetime.now(tz=UTC) - then).total_seconds()))
        if seconds < 3600:
            return f"{max(1, seconds // 60)}m"
        if seconds < 86400:
            return f"{seconds // 3600}h"
        return f"{seconds // 86400}d"

    def _state_revision_snapshot(self) -> dict[str, Any]:
        base = {
            "revisions": self.store.get_project_state_revision_snapshot(),
        }
        base["snapshot_hash"] = stable_hash(base)
        return base

    def _parse_snapshot_argument(self, value: dict[str, Any] | str | None) -> dict[str, Any] | None:
        if value is None:
            return None
        if isinstance(value, dict):
            return value
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) else None

    def _normalize_state_snapshot(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        if "revisions" in snapshot:
            revisions = snapshot.get("revisions") or {}
        else:
            revisions = {key: value for key, value in snapshot.items() if isinstance(value, dict) and "revision" in value}
        return {
            "revisions": revisions,
            "snapshot_hash": snapshot.get("snapshot_hash"),
        }

    def _compare_state_snapshots(self, baseline: dict[str, Any], current: dict[str, Any]) -> list[dict[str, Any]]:
        changes: list[dict[str, Any]] = []
        baseline_revisions = baseline.get("revisions") or {}
        current_revisions = current.get("revisions") or {}
        for key in sorted(set(baseline_revisions) | set(current_revisions)):
            before = baseline_revisions.get(key, {})
            after = current_revisions.get(key, {})
            if before.get("revision") != after.get("revision"):
                changes.append({"key": key, "kind": "revision", "previous": before, "current": after})
        return changes

    def _decode_tool_output(self, value: str | None) -> Any:
        if value is None:
            return None
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value

    def _extract_tool_output_text(self, output_payload: Any) -> str:
        if isinstance(output_payload, dict):
            if isinstance(output_payload.get("compute_result"), dict):
                compute_result = output_payload["compute_result"]
                return str(compute_result.get("output") or "")
            return str(output_payload.get("output") or "")
        if isinstance(output_payload, str):
            return output_payload
        return ""

    def _node_summary(self, node: Any) -> dict[str, Any]:
        return {
            "label": node.label,
            "status": node.status,
            "flagged": node.flagged,
            "flag_reason": node.flag_reason,
            "flag_source": node.flag_source,
            "flag_inherited_from": node.flag_inherited_from,
            "description": node.description,
            "tags": list(node.tags),
            "created_at": node.created_at,
            "updated_at": node.updated_at,
        }

    def _log_attribution_events(self, change_rows: list[dict[str, Any]], attributions: list[Any]) -> None:
        change_map = {
            str(row.get("change_id")): row
            for row in change_rows
            if row.get("change_id") is not None
        }
        for attribution in attributions:
            change_id = str(getattr(attribution, "change_id", "") or "")
            row = change_map.get(change_id, {})
            context = {
                "change_id": row.get("change_id"),
                "operation": row.get("operation"),
                "node_label": row.get("node_label_snapshot"),
                "target_kind": row.get("target_kind"),
                "target_label": row.get("target_label_snapshot"),
                "provider": getattr(self.provider, "provider_name", None),
                "explanation": getattr(attribution, "explanation", None),
                "session_id": getattr(attribution, "session_id", None),
                "turn_id": getattr(attribution, "turn_id", None),
            }
            dedupe_key = {"change_id": row.get("change_id"), "status": getattr(attribution, "status", None)}
            status = getattr(attribution, "status", None)
            # The degraded-state dedup is per process, and one MCP server
            # process spawns per session — every fresh process would re-warn
            # the whole stale backlog, so the long-lived daemon sweep is the
            # one emitter. System-actor rows have the inheritance lane and
            # never match a transcript call; only agent rows are warnable.
            warnable = self.process == "daemon" and row.get("actor") == "agent"
            if status == "unattributed" and warnable:
                self.logger.degraded(
                    "warning",
                    "transcripts",
                    "change_unattributed",
                    "No visible transcript call matched a change-log row.",
                    context=context,
                    dedupe_key=dedupe_key,
                )
            elif status in {"certain", "probable"}:
                self.logger.recovered(
                    "transcripts",
                    "change_attribution_recovered",
                    "A previously unresolved change-log row was attributed successfully.",
                    context=context,
                    dedupe_key={"change_id": row.get("change_id"), "status": "unattributed"},
                )
                self.logger.recovered(
                    "transcripts",
                    "change_attribution_recovered",
                    "A previously unresolved change-log row was attributed successfully.",
                    context=context,
                    dedupe_key={"change_id": row.get("change_id"), "status": "ambiguous"},
                )
            elif status == "ambiguous" and warnable:
                self.logger.degraded(
                    "warning",
                    "transcripts",
                    "change_attribution_ambiguous",
                    (
                        "Multiple transcript calls remained plausible for a change-log row."
                        if getattr(attribution, "ambiguity", None) == "runner_up"
                        else "A single transcript call matched a change-log row too weakly to attribute."
                    ),
                    context=context,
                    dedupe_key=dedupe_key,
                )

    def _log_readiness_checks(self, checks: list[Any]) -> None:
        provider_name = getattr(self.provider, "provider_name", "unknown")
        for check in checks:
            status = getattr(check, "status", None)
            check_id = str(getattr(check, "id", ""))
            dedupe_key = {
                "component": "readiness",
                "id": check_id,
                "status": status,
            }
            component = "provider." + provider_name if check_id.startswith(("mcp_", "provider_")) else "capability"
            context = {
                "provider": provider_name,
                "id": check_id,
                "label": getattr(check, "label", None),
                "status": status,
                "severity": getattr(check, "severity", None),
                "message": getattr(check, "message", None),
                "setup_action_id": getattr(check, "setup_action_id", None),
            }
            if status in {"blocking", "warning"}:
                self.logger.degraded(
                    "warning" if status == "warning" else "error",
                    component,
                    "provider_readiness_check_failed",
                    "Provider or capability readiness is degraded.",
                    context=context,
                    dedupe_key=dedupe_key,
                )
            elif status == "ready":
                self.logger.recovered(
                    component,
                    "provider_readiness_recovered",
                    "Provider or capability readiness recovered.",
                    context=context,
                    dedupe_key={**dedupe_key, "status": "warning"},
                )
                self.logger.recovered(
                    component,
                    "provider_readiness_recovered",
                    "Provider or capability readiness recovered.",
                    context=context,
                    dedupe_key={**dedupe_key, "status": "blocking"},
                )

    def _project_readiness_checks(self) -> list[ReadyCheck]:
        """``project`` readiness row.

        Verifies ``.openphysics/`` exists, ``graph.db`` is initialized, the
        schema version matches the running code, and the database's actual
        table/column shape matches ``SCHEMA_SQL``. The shape check is
        independent of ``user_version``: a schema change that lands without
        a version bump — the failure mode it exists to catch — leaves both
        sides reading the same version while an older database is still
        missing what the change added.
        """
        from contextlib import closing
        from .store.migration import SCHEMA_SQL, SCHEMA_VERSION

        if not self.paths.db_path.exists():
            return [
                ReadyCheck(
                    id="project",
                    label="Project",
                    status="blocking",
                    message=(
                        f"graph.db not found at {self.paths.db_path}; "
                        "run `openphysics init`."
                    ),
                )
            ]
        try:
            import sqlite3

            with closing(sqlite3.connect(self.paths.db_path)) as conn:
                row = conn.execute("PRAGMA user_version").fetchone()
            version = int(row[0]) if row else 0
        except Exception as exc:
            return [
                ReadyCheck(
                    id="project",
                    label="Project",
                    status="blocking",
                    message=f"graph.db schema version unreadable: {exc}",
                )
            ]
        if version != SCHEMA_VERSION:
            return [
                ReadyCheck(
                    id="project",
                    label="Project",
                    status="blocking",
                    message=(
                        f"graph.db schema version {version} does not match "
                        f"running code (expected {SCHEMA_VERSION})."
                    ),
                )
            ]
        try:
            with closing(sqlite3.connect(self.paths.db_path)) as conn:
                shape_gaps = _schema_shape_gaps(conn, SCHEMA_SQL)
        except Exception as exc:
            return [
                ReadyCheck(
                    id="project",
                    label="Project",
                    status="blocking",
                    message=f"graph.db schema shape unreadable: {exc}",
                )
            ]
        if shape_gaps:
            return [
                ReadyCheck(
                    id="project",
                    label="Project",
                    status="blocking",
                    message=(
                        "graph.db is missing tables or columns the current "
                        f"schema defines: {', '.join(shape_gaps)}."
                    ),
                    remedy=(
                        "This database predates the current schema; it "
                        "needs the release's migration path or a project "
                        "reinitialization."
                    ),
                )
            ]
        return [
            ReadyCheck(
                id="project",
                label="Project",
                status="ready",
                message=(
                    f".openphysics/ initialized at schema version {version}."
                ),
            )
        ]

    def _readiness_compose_signals(
        self, *, _host_snapshot: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        """Compute the once-per-readiness skill-compose signals.

        Loads + composes the source library against current settings and
        provider, then derives:

        - ``current_hash``: the composition stale-check hash for the
          inputs in front of us right now.
        - ``latest_manifest_hash``: the stale-check hash on the most
          recently persisted manifest (``None`` if no compose has been
          persisted).
        - ``visibility_resolutions``: one
          :meth:`ProviderAdapter.resolve_instruction_visibility` result
          per current bundle, so ``provider_settings`` readiness can
          flag provider-incompatible visibility requests.
        - ``error``: populated when the compose itself failed; both
          readiness consumers degrade to a ``warning`` row.

        Best-effort: any exception is captured and reported via the
        ``error`` field rather than propagated, so readiness keeps
        rendering the other rows.

        The compose is read-only and idempotent, and the two signals it
        yields are memoized against a digest of the inputs it is handed
        (:meth:`_compose_input_digest`) and bounded by
        ``_COMPOSE_SIGNALS_MAX_AGE_SECONDS``, so an unchanged project
        derives the current hash without re-rendering the bundles while a
        change the digest cannot see surfaces within one window.
        ``latest_manifest_hash`` is always re-read — a persisted compose
        moves it while the inputs sit still.
        """
        signals: dict[str, Any] = {
            "current_hash": None,
            "latest_manifest_hash": None,
            "latest_manifest_composition": None,
            "visibility_resolutions": [],
            "error": None,
        }
        try:
            inputs = self._compose_inputs(_host_snapshot=_host_snapshot)
            digest = self._compose_input_digest(
                staff=inputs.staff,
                capabilities_config=inputs.capabilities,
                provider_capabilities=inputs.provider_capabilities,
                compose_state=inputs.compose_state,
                running_server_tool_ids=inputs.running_server_tool_ids,
            )
            memo = self._compose_signals_memo
            if (
                memo is not None
                and memo[0] == digest
                and time.monotonic() - memo[3] < _COMPOSE_SIGNALS_MAX_AGE_SECONDS
            ):
                signals["current_hash"] = memo[1]
                signals["visibility_resolutions"] = copy.deepcopy(memo[2])
            else:
                current = inputs.compose()
                signals["current_hash"] = (
                    current.manifest.stale_check_hash
                    if current.manifest is not None
                    else None
                )
                try:
                    signals["visibility_resolutions"] = [
                        self.provider.resolve_instruction_visibility(bundle.visibility_request)
                        for bundle in current.bundles
                    ]
                except Exception as exc:
                    signals["visibility_resolutions"] = []
                    signals["error"] = f"visibility resolution failed: {exc}"
                else:
                    self._compose_signals_memo = (
                        digest,
                        signals["current_hash"],
                        copy.deepcopy(signals["visibility_resolutions"]),
                        time.monotonic(),
                    )

            try:
                # Full row: the signals carry the recorded composition, which
                # the metadata listing does not hold.
                manifests = self.store.list_provider_artifact_manifests(limit=1)
                if manifests:
                    composition = (
                        manifests[0].get("manifest", {}).get("composition", {})
                    )
                    signals["latest_manifest_composition"] = composition
                    signals["latest_manifest_hash"] = composition.get(
                        "stale_check_hash"
                    )
            except Exception as exc:
                # Missing manifest table or read failure is a separate
                # surface from a compose failure; record it as a warning
                # without clobbering an existing compose error.
                if signals["error"] is None:
                    signals["error"] = f"manifest lookup failed: {exc}"
        except Exception as exc:
            signals["error"] = f"compose failed: {exc}"
        return signals

    def _compose_input_digest(
        self,
        *,
        staff: Any,
        capabilities_config: Any,
        provider_capabilities: Any,
        compose_state: Any,
        running_server_tool_ids: frozenset[str] | None,
    ) -> str:
        """A stable digest of the inputs the readiness compose is handed.

        One entry per argument ``compose_instruction_bundles`` is given, plus the
        skill-source signature standing in for the three source-derived registries
        (library, fragments, sections) it loads from cache. ``compose_state``
        carries the live project-state values and the derived per-capability
        ``active`` flags.

        The Wolfram kernel's version the process holds for the capabilities'
        configuration (:func:`~openphysics.capabilities.mathematica.held_kernel_version`),
        which ``{{mathematica:version}}`` renders, is an entry too: the version
        alone, read from the store the token reads without starting a kernel.
        The other values a capability's ``provides_substitutions`` callables
        read from the environment — Maple's version, an installed library list —
        are not arguments and so are not here; the memo's max-age is what bounds
        them.
        """
        from .skills._source_cache import current_source_signature

        try:
            from .capabilities.mathematica import held_kernel_version
            return stable_hash(
                {
                    "source": list(current_source_signature()),
                    "staff": _json_safe(staff),
                    "capabilities": _json_safe(capabilities_config),
                    "mathematica_kernel_version": held_kernel_version(
                        capabilities_config, project_root=self.paths.root
                    ),
                    "provider": getattr(self.provider, "provider_name", None),
                    "provider_capabilities": _json_safe(provider_capabilities),
                    "compose_state": {
                        # Spelled out per namespace: ``startup_brief_has`` is a
                        # frozenset, which has no canonical serialization of its
                        # own, and the digest has to be order-independent.
                        "state": _json_safe(getattr(compose_state, "state", None) or {}),
                        "staffing": _json_safe(
                            getattr(compose_state, "staffing", None) or {}
                        ),
                        "brief": _json_safe(getattr(compose_state, "brief", None) or {}),
                        "startup_brief_has": sorted(
                            str(item)
                            for item in (
                                getattr(compose_state, "startup_brief_has", None) or ()
                            )
                        ),
                    },
                    "project_root": str(self.paths.root),
                    "running_server_tool_ids": (
                        None
                        if running_server_tool_ids is None
                        else sorted(running_server_tool_ids)
                    ),
                }
            )
        except Exception:
            # An input that will not serialize cannot be compared against the
            # memo. Return a value that matches nothing so this call composes
            # for real; the memo is an optimization, never a correctness input.
            return uuid4().hex

    def _reconcile_stale_composition(
        self,
        compose_signals: dict[str, Any],
        *,
        _host_snapshot: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Ask the compose seam for a pass when the persisted manifest reads
        stale, and report the signals unchanged.

        A stale manifest means the rendered bundles no longer match current
        inputs, and running the compose that fixes it is the backend's own
        job — not something to advise the agent to do. But a readiness *read*
        is not a writer: it enqueues the demand and returns, and
        :meth:`_skills_readiness_checks` reports the ``skills`` row as
        recomposing while the seam has that pass pending or running. The seam
        coalesces this demand with the reconcile loop's and memoizes a pass
        that failed, so one unreconcilable manifest costs one pass rather than
        one per readiness call.
        """
        if compose_signals.get("error"):
            return compose_signals
        latest_hash = compose_signals.get("latest_manifest_hash")
        # Mirror the staleness predicate ``_skills_readiness_checks`` applies, so
        # every stale row it emits has had a pass demanded for it.
        if not latest_hash or compose_signals.get("current_hash") == latest_hash:
            return compose_signals
        self.request_compose(
            trigger="readiness_stale_manifest",
            wait=False,
            _host_snapshot=_host_snapshot,
        )
        return compose_signals

    def _log_stale_composition_divergence(
        self,
        compose_signals: dict[str, Any],
        *,
        trigger: str,
        _host_snapshot: Mapping[str, Any] | None = None,
    ) -> None:
        """Name the input that survived the recompose.

        Two hash prefixes do not say *what* moved, and an input that flips
        between two forms it should not distinguish reads exactly like a real
        change from the outside. Diffing the stamped manifest's stale-check
        inputs against the current ones names the leaf.
        """
        from .skills import first_differing_input, stale_check_inputs

        composition = compose_signals.get("latest_manifest_composition") or {}
        current = self._compose_inputs(_host_snapshot=_host_snapshot).compose()
        difference = (
            first_differing_input(
                stale_check_inputs(composition), stale_check_inputs(current.manifest)
            )
            if current.manifest is not None
            else None
        )
        self.logger.warning(
            "daemon",
            "skill_manifest_stale_after_recompose",
            "Persisted skill manifest is still stale after an automatic recompose.",
            context={
                "trigger": trigger,
                "latest_manifest_hash": compose_signals.get("latest_manifest_hash"),
                "current_hash": compose_signals.get("current_hash"),
                "differing_input": difference,
            },
        )

    def _compose_seam_last_result(
        self, *, _host_snapshot: Mapping[str, Any] | None = None
    ) -> dict[str, Any] | None:
        """The seam's recorded result for the inputs as they stand, or ``None``.

        Never builds the seam: a service that has composed nothing has nothing
        recorded.
        """
        coordinator = self._compose_coordinator
        if coordinator is None:
            return None
        try:
            current_hash, _latest = self._compose_seam_signals(
                {"host_snapshot": _host_snapshot}
            )
            result = coordinator.last_result(current_hash)
        except Exception:  # noqa: BLE001 — a miss composes in memory instead
            return None
        # Only a pass that completed answers a diagnostics read: a failed pass
        # stamps no manifest, so its result carries no stale-check hash to
        # report against, and the in-memory compose is the honest fallback.
        if not isinstance(result, dict) or result.get("ok") is not True:
            return None
        return result

    def _compose_seam_busy(self) -> bool:
        """Whether the compose seam has a pass pending or running.

        Read without building the seam: a service that has never demanded a
        composition has none in flight, and constructing one to ask would pay
        the skills import for the answer.
        """
        coordinator = self._compose_coordinator
        if coordinator is None:
            return False
        try:
            return coordinator.state() in {"pending", "running"}
        except Exception:  # noqa: BLE001 — a readiness row never fails on this
            return False

    def _skills_readiness_checks(
        self, compose_signals: dict[str, Any]
    ) -> list[ReadyCheck]:
        """``skills`` readiness row.

        Verifies the rendered bundles/manifests match the current
        source, staff, provider, settings, and capability hashes
        (the stale-check inputs). Recomputes the
        composition stale-check hash on every readiness call and
        compares against the latest persisted manifest:
        - first-run setup pending → ``warning`` with the way to resume it
        - a pass pending or running on the compose seam → ``warning``
          (recomposing), whatever the hashes currently say
        - no persisted manifest → ``warning`` (composition pending)
        - hash mismatch → ``warning`` (stale, and a pass has been demanded for
          it — see :meth:`_reconcile_stale_composition`)
        - hash match → ``ready``.
        """
        if self.first_initialization_phase() == "stages":
            return [ReadyCheck(
                id="skills",
                label="Skills",
                status="warning",
                message=(
                    "First-time setup is unfinished. "
                    "Choose Finish Setup in the wizard or run openphysics init."
                ),
            )]
        provider_name = getattr(self.provider, "provider_name", None) or "unknown"
        if self._compose_seam_busy():
            return [
                ReadyCheck(
                    id="skills",
                    label="Skills",
                    status="warning",
                    message=(
                        "Skills are being recomposed for this project; agent "
                        "files refresh in a moment."
                    ),
                )
            ]
        if compose_signals.get("error"):
            return [
                ReadyCheck(
                    id="skills",
                    label="Skills",
                    status="warning",
                    message=(
                        f"Skill composition could not be evaluated: "
                        f"{compose_signals['error']}"
                    ),
                )
            ]
        current_hash = compose_signals.get("current_hash")
        latest_hash = compose_signals.get("latest_manifest_hash")
        if not latest_hash:
            return [
                ReadyCheck(
                    id="skills",
                    label="Skills",
                    status="warning",
                    message=(
                        "No persisted skill manifest for provider "
                        f"{provider_name!r}; run skill composition."
                    ),
                )
            ]
        if not current_hash or current_hash != latest_hash:
            return [
                ReadyCheck(
                    id="skills",
                    label="Skills",
                    status="warning",
                    message=(
                        "Skills/role files have been modified after automatic "
                        "recompose: agents keep the bundle they started with; new "
                        "subagents receive the new skills/role files automatically."
                    ),
                    remedy=(
                        "Check the daemon log for the most recent skill "
                        "composition attempt and its error."
                    ),
                )
            ]
        return [
            ReadyCheck(
                id="skills",
                label="Skills",
                status="ready",
                message=(
                    f"Rendered bundles match current inputs for provider "
                    f"{provider_name!r}."
                ),
            )
        ]

    def _provider_settings_readiness_checks(
        self, compose_signals: dict[str, Any]
    ) -> list[ReadyCheck]:
        """``provider_settings`` readiness row: active roles have valid
        model/effort preferences
        **and** provider-compatible visibility requests.
        """
        try:
            settings = self.get_settings() or {}
            staff = settings.get("staff", []) if isinstance(settings, dict) else []
            resolution = self.provider.resolve_model_effort(staff)
        except Exception as exc:
            return [
                ReadyCheck(
                    id="provider_settings",
                    label="Provider settings",
                    status="warning",
                    message=f"Could not resolve model/effort for active roles: {exc}",
                )
            ]
        # A grade of `invalid` is the one the user can act on: the harness
        # cannot read the value at all, and a different value fixes it. It is
        # read off the two dimensions the adapter grades — no adapter has ever
        # set an `error` key, which is what left this half of the row dead.
        #
        # `unsupported` and `advisory_only` are deliberately not raised here,
        # though the visibility half below counts `unsupported` as actionable.
        # OpenCode grades effort `unsupported` for every role unconditionally,
        # even where no effort was requested, so the rule the other half uses
        # would put a permanent row on every OpenCode project naming every role
        # — noise, and not actionable, because the harness has no effort control
        # to fix. Those two are standing properties of the harness; the staffing
        # grid chips them beside a value a row requests. The rule is therefore
        # coupled to today's adapter set: `unsupported` is produced only by
        # OpenCode's effort field, unconditionally. The day an adapter grades `unsupported`
        # *conditionally*, per role, this filter starts hiding something
        # actionable.
        unusable: list[str] = []
        if isinstance(resolution, dict):
            for uid, entry in resolution.items():
                if not isinstance(entry, dict):
                    continue
                for dimension in ("model", "effort"):
                    graded = entry.get(dimension)
                    if not isinstance(graded, Mapping):
                        continue
                    if str(graded.get("status") or "") != "invalid":
                        continue
                    unusable.append(
                        f"{self._staffing_row_name(uid, entry)}="
                        f"{graded.get('requested')}"
                    )

        # Per-bundle visibility resolution: only `unsupported` /
        # `invalid` count as provider-incompatible. `exact` is the
        # ideal, `approximate` and `advisory_only` are documented
        # baseline degradations of the v0.1 capability matrix, not
        # actionable issues per-readiness.
        # `unsupported` means the provider rejects the request;
        # `invalid` means the request itself is malformed — both are
        # configuration problems the user can fix.
        incompatible_bundles: list[tuple[str, str]] = []
        for entry in compose_signals.get("visibility_resolutions", []):
            status = str(entry.get("status") or "").strip()
            if status in ("unsupported", "invalid"):
                bundle_id = entry.get("bundle_id") or "<unknown>"
                incompatible_bundles.append((str(bundle_id), status))

        harness = (
            getattr(self.provider, "provider_display_name", "")
            or getattr(self.provider, "provider_name", "the harness")
        )
        messages: list[str] = []
        if unusable:
            messages.append(
                f"{len(unusable)} staffing row(s) carry a value {harness} cannot "
                f"use: {', '.join(sorted(unusable))}. Set a value it accepts "
                "under Settings \u2192 Staffing."
            )
        if incompatible_bundles:
            preview = ", ".join(
                f"{bid}={status}"
                for bid, status in sorted(incompatible_bundles)[:5]
            )
            extra = (
                f" (+{len(incompatible_bundles) - 5} more)"
                if len(incompatible_bundles) > 5
                else ""
            )
            messages.append(
                f"Provider-incompatible visibility for {len(incompatible_bundles)} "
                f"bundle(s): {preview}{extra}"
            )

        if messages:
            return [
                ReadyCheck(
                    id="provider_settings",
                    label="Provider settings",
                    status="warning",
                    message="; ".join(messages),
                )
            ]
        return [
            ReadyCheck(
                id="provider_settings",
                label="Provider settings",
                status="ready",
                message=(
                    "Active roles have valid model/effort preferences and "
                    "provider-compatible visibility requests."
                ),
            )
        ]

    @staticmethod
    def _staffing_row_name(uid: str, entry: Mapping[str, Any]) -> str:
        """How a graded staffing row is named to the user.

        The role-set key, the same name the staffing grid and the member patch
        address a row by. An adapter that has not overridden
        ``resolve_model_effort`` emits entries carrying only ``model`` and
        ``effort`` — no ``slot``, no ``roles`` — so the uid stands in there.
        """
        from .skills.compositor import role_set_key

        roles = staff_member_roles(entry)
        return role_set_key(roles) if roles else str(uid)

    def _provider_readiness_checks(self) -> list[ReadyCheck]:
        provider_name = getattr(self.provider, "provider_name", "unknown")
        try:
            return list(self.provider.readiness_checks(self.paths.root))
        except Exception as exc:
            context = {
                "provider": provider_name,
                "exception_type": type(exc).__name__,
                "exception": str(exc),
            }
            self.logger.error(
                f"provider.{provider_name}",
                "provider_readiness_check_failed",
                "Provider readiness evaluation raised an exception.",
                context=context,
            )
            return [
                ReadyCheck(
                    id="provider_runtime",
                    label=f"{provider_name} readiness",
                    status="blocking",
                    message=f"{provider_name} readiness evaluation failed: {exc}",
                )
            ]

    def _hook_firing_surface(self) -> Any | None:
        """The active adapter's hook-firing declaration, or ``None``.

        Duck-typed like the other optional adapter surfaces, so an adapter that
        predates the method (or fails reading its own config) contributes
        nothing rather than raising."""
        probe = getattr(self.provider, "hook_firing_surface", None)
        if not callable(probe):
            return None
        try:
            return probe(self.paths.root)
        except Exception:
            return None

    def _hook_firing_signal(self) -> dict[str, Any] | None:
        """Behavioral firing assessment for the ``pre_call`` attribution hook.

        A config read tells whether the hook is *registered*; it cannot tell
        whether the harness actually *fires* it. The store's binding telemetry
        answers behaviorally, and identically on every Layer-1 harness because
        they all inject through the same ``openphysics.hooks.pre_call`` module: a
        brief dispatch whose ``comm.get_brief`` carried an injected per-subagent
        id (id-ful) proves the hook fired; one that fell back to the ``seq:``
        slot (id-less) proves it did not. That behavioral half is what no
        registration read supplies, and it is why the verdict is not scoped to
        one harness — a hook that reports ready and never fires is a property of
        the hook path, not of Codex.

        The harness-specific half stays with the adapter
        (:meth:`ProviderAdapter.hook_firing_surface`): where registration lives,
        whether the harness gates a registered hook behind a separate approval
        record, and the copy naming the fix. Returns ``None`` when the adapter
        declares no such surface — an unobservable hook path is reported as
        unknown rather than guessed at. Otherwise a dict with the registration
        state, the windowed id-ful/id-less binding counts, the declaring surface,
        and a derived verdict:

        - ``firing``     — id-ful bindings observed (the hook injected ids).
        - ``untrusted``  — registered, but the harness's approval record does not
          cover our handlers (registered-but-never-approved; only a harness with
          an approval gate ever reports it).
        - ``not_firing`` — registered + approved-or-unknown + parallel-dispatch +
          id-less brief activity with zero id-ful over the window (corroborated
          registered-but-not-running).
        - ``unknown``    — no brief activity, not registered (the registration row
          owns that), or a non-parallel harness.
        """
        surface = self._hook_firing_surface()
        if surface is None:
            return None
        if not self.paths.db_path.exists():
            # No store, so no brief has ever been dispatched and there is no
            # behavior to read. The `project` readiness row owns an uninitialized
            # project; this diagnostic stays silent rather than raising through
            # the readiness envelope.
            return None
        registered = bool(surface.registered)
        trust = str(surface.trust)
        parallel = self._harness_is_parallel_dispatch()
        window = self.store.brief_binding_firing_window(
            seconds=_HOOK_FIRING_WINDOW_SECONDS
        )
        idless = int(window["idless"])
        idful = int(window["idful"])
        if idful > 0:
            verdict = "firing"
        elif registered and trust == "untrusted":
            # The harness's own approval record, so this needs no brief activity
            # to corroborate it and names the cause the behavioral arm can only
            # infer. Ranked above ``not_firing`` for both reasons.
            verdict = "untrusted"
        elif registered and parallel and idless > 0:
            verdict = "not_firing"
        else:
            verdict = "unknown"
        return {
            "registered": registered,
            "trust": trust,
            "parallel": parallel,
            "idless": idless,
            "idful": idful,
            "latest_idless_at": window["latest_idless_at"],
            "verdict": verdict,
            "surface": surface,
        }

    def _hook_firing_readiness_checks(self) -> list[ReadyCheck]:
        """Store-aware hook-firing row: registered versus actually firing.

        Distinct from the provider's config-only registration row — this is the
        behavioral half a registration read cannot see. Emitted for any harness
        whose adapter declares a hook-firing surface, and only when there is a
        verdict to report; a bare ``unknown`` stays silent so a fresh project
        shows no spurious row.

        Two rows, by which gate is open: ``hook_trust`` when the harness holds no
        approval for the registered hooks (only a harness with an approval gate
        reaches it), ``hook_approval`` for the behavioral firing verdict. The
        consequence is shared, so the row ids and labels are; the cause and the
        fix are not, so that prose is the adapter's."""
        signal = self._hook_firing_signal()
        if signal is None:
            return []
        verdict = signal["verdict"]
        surface = signal["surface"]
        if verdict == "untrusted":
            return [
                ReadyCheck(
                    id="hook_trust",
                    label="Attribution hook approval",
                    status="warning",
                    message=surface.untrusted_message,
                    remedy=surface.untrusted_remedy,
                )
            ]
        if verdict == "firing":
            return [
                ReadyCheck(
                    id="hook_approval",
                    label="Attribution hook firing",
                    status="ready",
                    message=(
                        "The OpenPhysics pre_call attribution hook is firing — recent "
                        "subagent briefs carried injected per-subagent ids."
                    ),
                )
            ]
        if verdict == "not_firing":
            return [
                ReadyCheck(
                    id="hook_approval",
                    label="Attribution hook firing",
                    status="warning",
                    message=surface.not_firing_message,
                    remedy=surface.not_firing_remedy,
                )
            ]
        return []

    def _hook_firing_cadence_check(self) -> dict[str, Any] | None:
        """Hourly proactive attribution-hook watch, UI-independent.

        A binary-free behavioral signal: the pre_call hook's firing over the
        active window (the same signal the readiness row and the tier-1 inbox
        item read). Logs a warning when the hook appears not to be firing, so a
        silently-dead hook is caught even with no dashboard attached; returns a
        summary for the daemon/tests. Returns ``None`` on a harness whose adapter
        declares no hook-firing surface.

        The two event ids are the operator's log-grep handles; the remedy prose
        is the adapter's, since the fix differs by harness."""
        signal = self._hook_firing_signal()
        if signal is None:
            return None
        verdict = signal["verdict"]
        surface = signal["surface"]
        if verdict == "not_firing":
            self.logger.warning(
                "service.attribution",
                "hook_not_firing_cadence",
                "Hourly check: the registered pre_call attribution hook appears not "
                "to be firing (recent subagent briefs carried no per-subagent id). "
                + surface.not_firing_remedy,
                context={"idless": signal["idless"], "idful": signal["idful"]},
            )
        elif verdict == "untrusted":
            # Same blocker, read from the harness's approval record instead of
            # inferred from brief evidence, so it is caught before the first
            # dispatch that would collide. Distinct event id: the two carry
            # different evidence.
            self.logger.warning(
                "service.attribution",
                "hook_untrusted_cadence",
                "Hourly check: the registered OpenPhysics hooks have no approval on "
                "record, so the harness skips them. " + surface.untrusted_remedy,
                context={"idless": signal["idless"], "idful": signal["idful"]},
            )
        self._drop_attention_cache_if_hook_item_stale(verdict)
        return {"verdict": verdict}

    def _drop_attention_cache_if_hook_item_stale(self, verdict: str) -> None:
        """Re-derive the inbox when the cached hook item and a fresh verdict
        disagree.

        The ``not_firing`` arm reads a sliding window over binding telemetry, so
        its verdict moves with the clock alone — nothing a file stat or a store
        revision can carry into :meth:`_attention_cache_key`. The hourly cadence
        check already holds a fresh verdict, and comparing it against the cached
        list is what lets that arm retire, and re-raise, without a contributing
        channel bumping.
        """
        cache = self._attention_cache
        if cache is None:
            return
        raised = any(
            item["id"] == self._HOOK_FIRING_ITEM_ID for item in cache["items"]
        )
        if raised != (verdict in ("not_firing", "untrusted")):
            self._attention_cache = None

    def _mcp_tool_list_readiness_checks(
        self, host_snapshot: Mapping[str, Any] | None = None
    ) -> list[ReadyCheck]:
        """Return MCP tool-list staleness: config-enabled versus running set.

        When a running MCP server has announced its tool set (a startup
        handshake was received) and the current config-enabled toolset differs,
        surface the added/removed tools with a restart instruction — the live
        server registers tools once at startup and cannot refresh mid-session.
        No handshake → no row (absence of evidence is not staleness)."""
        running = self._running_server_tool_ids()
        if running is None:
            return []
        try:
            configured = self._config_enabled_tool_ids(host_snapshot)
        except Exception:
            return []
        added = sorted(configured - running)
        removed = sorted(running - configured)
        if not added and not removed:
            return []
        return [
            ReadyCheck(
                id="mcp_tool_list_stale",
                label="MCP tool list out of date",
                status="warning",
                message=(
                    "The set of enabled capability tools has changed since the "
                    "OpenPhysics MCP server started — a capability was toggled, "
                    "or one became available or unavailable — so its tool list "
                    "is out of date. Restart your session to refresh the "
                    f"OpenPhysics tool list — current session sees: added "
                    f"{added}, removed {removed}."
                ),
            )
        ]

    def _capability_readiness_checks(
        self, host_snapshot: Mapping[str, Any] | None = None
    ) -> list[ReadyCheck]:
        if host_snapshot is None:
            host_snapshot = self._capability_host_snapshot_for_ui()
        host_capabilities = host_snapshot.get("capabilities") or {}
        try:
            plugins = {
                plugin.capability_id: plugin for plugin in self.capabilities.list()
            }
        except Exception:
            plugins = {}
        checks: list[ReadyCheck] = []
        for cap_id, capability in host_capabilities.items():
            plugin = plugins.get(str(cap_id))
            if plugin is not None and not plugin.enabled():
                # A switched-off capability contributes its placeholder. Its
                # probe rows are stale display material, and a probe failure
                # recorded while it was still on says nothing the user needs.
                checks.extend(plugin.disabled_readiness_checks())
                continue
            error = capability.get("error")
            if error:
                # Each errored capability answers for itself. Every other
                # capability's checks are real answers and are served beside it.
                self.logger.error(
                    "capability",
                    "provider_readiness_check_failed",
                    "Capability readiness evaluation raised an exception.",
                    context={
                        "capability_id": str(cap_id),
                        "exception_type": str(
                            error.get("exception_type") or "Exception"
                        ),
                        "exception": str(error.get("exception") or ""),
                    },
                )
                label = (
                    plugin.display_name if plugin is not None else str(cap_id)
                )
                checks.append(
                    _capability_probe_error_check(str(cap_id), label, error)
                )
                continue
            checks.extend(copy.deepcopy(capability.get("readiness_checks") or []))
        return checks

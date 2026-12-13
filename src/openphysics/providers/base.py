"""Provider adapter contract and transcript observation models."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Literal

from openphysics.common import (
    AttributionStatus,
    ReadyCheck,
    SessionKind,
    SetupAction,
)
# The MCP server name OpenPhysics registers under, and therefore the namespace
# every surfaced tool name carries. ``_attribution`` is the leaf that owns it
# (it imports nothing, so this cannot cycle); the alternative source,
# ``providers/opencode/config.py:MCP_SERVER_KEY``, sits behind a package whose
# ``__init__`` imports this module.
from openphysics.providers._attribution import _MCP_SERVER_NAME, _wire_name
from openphysics.providers._transcript_content import keeps_output


CompatibilityStatus = Literal["exact", "approximate", "advisory_only", "unsupported", "invalid"]
WritePolicy = Literal["overwrite", "merge", "manual", "unavailable"]
TurnStatus = Literal["completed", "aborted", "in_progress", "unknown"]
TranscriptMembershipStatus = Literal[
    "member",
    "foreign",
    "deferred",
    "conflicting",
    "malformed",
]
AttributionAmbiguity = Literal["runner_up", "low_score"]


def parse_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    normalized = value.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(normalized).astimezone(UTC)
    except ValueError:
        return None


def json_loads_maybe(value: str | None) -> Any:
    if value is None:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


# The inherit family, ordered by how much context it carries, richest first.
# A policy the harness cannot express
# degrades rightwards to the nearest one it can, with ``fresh`` as the floor:
# every harness can start a thread on ambient instructions alone.
#
# ``resume_existing`` is deliberately absent: it is advisory-terminal. The
# contract resolves it to the continuation update-check protocol rather than to
# a provider-side thread, so it neither degrades into this family nor is ever a
# degradation target of it.
_CONTEXT_POLICY_LADDER: tuple[str, ...] = (
    "inherit_full",
    "inherit_minimal",
    "fresh",
)

_ADVISORY_TERMINAL_POLICY = "resume_existing"


def _degrade_context_policy(
    policy: str, declared: dict[str, CompatibilityStatus]
) -> str | None:
    """The nearest inherit-family policy below ``policy`` the harness expresses.

    Falls back to the floor of the ladder: starting a thread on ambient
    instructions alone needs nothing from the harness, so an advisory-only
    ``fresh`` still runs as ``fresh`` — OpenPhysics simply cannot enforce that
    nothing else was inherited.
    """
    if policy not in _CONTEXT_POLICY_LADDER:
        return None
    start = _CONTEXT_POLICY_LADDER.index(policy)
    for candidate in _CONTEXT_POLICY_LADDER[start + 1 :]:
        if declared.get(candidate) in {"exact", "approximate"}:
            return candidate
    return _CONTEXT_POLICY_LADDER[-1]


@dataclass(slots=True)
class ParseContinuation:
    """The row-to-row state one parse of a transcript's tail leaves for the
    parse of the next, so that the two read the file as one pass would: the
    turn new rows attach to. ``offset`` names the tail it belongs to; a parse
    continuing from any other offset starts without it.
    """

    offset: int
    current_turn_id: str | None = None


def read_transcript_lines(path: Path, offset: int, *, encoding: str) -> tuple[list[str], int]:
    """The complete lines of ``path`` from ``offset`` on, and the offset just
    past the last of them.

    A partial last line is left for the read that finds its end, so a record
    is never decoded in pieces or parsed twice; the offset returned is what was
    read, not what a stat said, so bytes landing between the two are read next
    time rather than skipped.
    """
    with path.open("rb") as handle:
        handle.seek(offset)
        appended = handle.read()
    cut = appended.rfind(b"\n") + 1
    # Only physical LF bytes delimit JSONL records; Unicode line separators
    # inside JSON strings must survive an incremental read as content.
    return appended[:cut].decode(encoding).split("\n")[:-1], offset + cut


@dataclass(slots=True)
class TranscriptSource:
    """One transcript the watcher stats and parses.

    A ``file`` source is the transcript file at ``path``. A ``database`` source
    is one session inside a provider's session database: ``path`` is still the
    source's own logical path — what the watcher keys its cursor on, what
    persistence records — while
    ``database`` names the file the session is read from, and the adapter
    answers its stat (:meth:`ProviderAdapter.transcript_source_stat`).
    """

    provider: str
    source_id: str
    path: Path
    kind: Literal["file", "database"] = "file"
    session_id: str | None = None
    parent_session_id: str | None = None
    initial_cwd: str | None = None
    project_root: Path | None = None
    membership_status: TranscriptMembershipStatus = "deferred"
    membership_reason: str = "unclassified"
    database: Path | None = None


@dataclass(frozen=True, slots=True)
class TranscriptStat:
    """What the watcher reads of a source's stat, under ``os.stat`` names.

    For a file source it is the file's own stat. For a database source the
    adapter fills it from the session: its event sequence as ``st_size``, its
    last update as ``st_mtime_ns``, and the database file's device and inode
    as its identity.
    """

    st_size: int
    st_mtime_ns: int
    st_dev: int | None = None
    st_ino: int | None = None

    @classmethod
    def of(cls, stat: Any) -> "TranscriptStat":
        return cls(
            st_size=stat.st_size,
            st_mtime_ns=stat.st_mtime_ns,
            st_dev=getattr(stat, "st_dev", None),
            st_ino=getattr(stat, "st_ino", None),
        )


@dataclass(slots=True)
class TranscriptDiscovery:
    """One provider's project-scoped transcript classification pass.

    ``sources`` contains only positively admitted sources. ``classifications``
    contains every non-member candidate, so callers can reconsider deferred
    evidence. A false ``complete`` flag makes the pass non-authoritative for
    dropping what the watcher holds for sources it did not see.
    """

    sources: list[TranscriptSource] = field(default_factory=list)
    classifications: list[TranscriptSource] = field(default_factory=list)
    complete: bool = True


@dataclass(slots=True)
class TranscriptMessage:
    role: str
    text: str
    timestamp: datetime | None = None
    phase: str | None = None
    message_id: str | None = None


@dataclass(slots=True)
class ToolCallObservation:
    call_id: str
    name: str
    arguments: str | None
    timestamp: datetime | None = None
    turn_id: str | None = None
    output: str | None = None
    parsed_arguments: Any = None
    is_error: bool = False
    #: Structured result metadata beside the textual ``output``, where the
    #: transcript carries it and a parser kept it. Provider-shaped: OpenCode's
    #: file tools report the paths they touched only here (``metadata.files[]``
    #: for ``apply_patch``, ``metadata.filepath`` for ``write``/``edit``), and
    #: its ``task`` tool reports the child session it spawned.
    result_metadata: Any = None

    def tool_id(self) -> str:
        if "__" in self.name:
            return self.name.rsplit("__", 1)[-1]
        return self.name

    def matches_tool_id(self, canonical_tool_id: str) -> bool:
        """True if this call is the given canonical MCP tool id.

        Claude Code and Codex surface MCP tools as ``mcp__<server>__<safe_tool>``
        with ``.`` rendered as ``_`` (Anthropic's tool-name regex bans dots; see
        ``providers/claude_code/adapter.py:_claude_mcp_tool_name``). OpenCode
        uses a single separator and no ``mcp`` prefix —
        ``openphysics_comm_get_brief`` (``providers/_attribution.py``, whose
        ``_MCP_SERVER_NAME`` names both forms' server segment) — so the
        double-underscore suffix never appears there. A call is the canonical id
        when ``name`` already equals it, or when ``name`` is either wire form.

        Both wire arms test the whole name rather than its suffix, because a
        suffix test carries no namespace. A foreign server's
        ``extra__comm_get_brief`` ends in ``__comm_get_brief``; a second MCP
        server sanitized to ``extra_comm`` and carrying a ``get_brief`` tool
        surfaces on OpenCode as ``extra_comm_get_brief``, which ends in
        ``_comm_get_brief``. Neither is this project's call.
        Contract-pinned against the live registry in
        ``tests/contract/provider-readiness/``.
        """
        flattened = canonical_tool_id.replace(".", "_")
        if self.tool_id() == canonical_tool_id:
            return True
        if self.name == _wire_name(canonical_tool_id):
            return True
        return self.name == f"{_MCP_SERVER_NAME}_{flattened}"


@dataclass(slots=True)
class ObservedTurn:
    turn_id: str
    started_at: datetime | None = None
    completed_at: datetime | None = None
    status: TurnStatus = "unknown"
    messages: list[TranscriptMessage] = field(default_factory=list)
    tool_calls: list[ToolCallObservation] = field(default_factory=list)


@dataclass(slots=True)
class ObservedDelegationEvent:
    delegation_event_id: str
    provider: str
    parent_session_id: str
    child_session_id: str | None = None
    spawn_at: datetime | None = None
    observed_at: datetime | None = None
    provider_action: str | None = None
    prompt_hash: str | None = None
    requested_model: str | None = None
    requested_effort: str | None = None
    requested_context_policy: str | None = None
    inferred_roles: list[str] = field(default_factory=list)
    inferred_targets: list[str] = field(default_factory=list)
    inferred_deliverables: list[str] = field(default_factory=list)
    confidence: AttributionStatus = "probable"
    evidence_note: str | None = None


@dataclass(slots=True)
class ObservedSession:
    session_id: str
    provider: str
    transcript_path: Path
    transcript_source_id: str
    started_at: datetime | None = None
    updated_at: datetime | None = None
    model: str | None = None
    cwd: str | None = None
    initial_cwd: str | None = None
    parent_session_id: str | None = None
    observed_cwds: list[str] = field(default_factory=list)
    initial_metadata_seen: bool = False
    project_root: Path | None = None
    membership_status: TranscriptMembershipStatus = "deferred"
    membership_reason: str = "unclassified"
    session_kind: SessionKind = "unknown"
    role_attribution: str | None = None
    # ``None`` when the parser makes no confidence claim (the service derives
    # one); a transcript-declared role (e.g. a Codex thread_spawn header) is
    # "certain" and must survive later staffing-fallback upserts.
    role_attribution_confidence: str | None = None
    display_name: str | None = None
    # The harness-assigned per-subagent identifier, when the transcript carries
    # one. On Claude Code a subagent transcript records the *parent* thread in
    # its envelope ``sessionId`` and the subagent's own id in ``agentId``; the
    # latter is what the PreToolUse hook injects, so the parser reports it as
    # this session's ``session_id`` and puts the envelope's thread in
    # ``parent_session_id``. ``None`` where the harness gives the subagent its
    # own session (Codex spawns a process per subagent).
    subagent_id: str | None = None
    turns: list[ObservedTurn] = field(default_factory=list)
    delegation_events: list[ObservedDelegationEvent] = field(default_factory=list)

    def attribution_identity(self) -> str:
        """The id a Layer-1 attribution stamp is checked against.

        Prefers the harness's per-subagent identifier and falls back to the
        session id, so a harness whose subagent owns its own session compares
        correctly without carrying a redundant field.
        """
        return self.subagent_id or self.session_id

    def all_tool_calls(self) -> list[ToolCallObservation]:
        tool_calls: list[ToolCallObservation] = []
        for turn in self.turns:
            tool_calls.extend(turn.tool_calls)
        return tool_calls


def trim_held_session(session: ObservedSession) -> ObservedSession:
    """Blank, in place, what no reader of a held session reads, and return it.

    Each message's ``text`` becomes ``""`` and each call's raw ``arguments``
    ``None``; the parsed arguments stay. A call's ``output`` becomes ``None``
    unless its tool keeps its output (``_transcript_content.keeps_output``).
    On every call whose ``result_metadata`` is a mapping with a ``result``
    key, a second copy of the result, that value becomes ``None``, also where
    the output is kept; the mapping and its other keys stay. ``is_error``,
    which a parser decides while it holds the output, and every timestamp and
    identity are left as parsed. Blanking a field already blank changes
    nothing, so a session extended by a later parse is trimmed again whole.
    """
    for turn in session.turns:
        for message in turn.messages:
            message.text = ""
        for call in turn.tool_calls:
            call.arguments = None
            metadata = call.result_metadata
            if isinstance(metadata, MutableMapping) and "result" in metadata:
                metadata["result"] = None
            if not keeps_output(call):
                call.output = None
    return session


@dataclass(slots=True)
class ChangeAttribution:
    change_id: str
    status: AttributionStatus
    explanation: str
    session_id: str | None = None
    turn_id: str | None = None
    tool_call_id: str | None = None
    matched_labels: list[str] = field(default_factory=list)
    time_delta_seconds: float | None = None
    #: Which shape of ambiguity an ``ambiguous`` status carries:
    #: ``runner_up`` when a competing call also stayed plausible, ``low_score``
    #: when the one candidate in range was too weak to attribute. The two ask
    #: different things of a maintainer reading the log.
    ambiguity: AttributionAmbiguity | None = None


@dataclass(slots=True)
class SetupActionResult:
    action_id: str
    message: str
    changed_files: list[Path] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ProviderCapabilities:
    skills: CompatibilityStatus
    native_delegation: CompatibilityStatus
    transcript_observation: CompatibilityStatus
    context_policies: dict[str, CompatibilityStatus] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    # Whether the harness dispatches subagents in parallel within one session
    # (the "Parallel in-session subagent dispatch" row of the portability
    # hook-surface matrix). True for Claude Code (Task tool), Codex, and
    # OpenCode (on OpenCode 1, task calls issued in one step run concurrently
    # and its experimental flag gates only the detached `background` parameter;
    # on OpenCode 2 the dispatch tool is `subagent`, whose concurrency is
    # inferred rather than observed); default False otherwise — no supported
    # harness dispatches serially today.
    #
    # Read by the attribution-hook firing diagnostic
    # (``service._hook_firing_signal``): only on a parallel harness does a
    # window of purely id-less brief activity mean the per-subagent attribution
    # hook stopped firing. It does NOT gate the id-less active-brief bind — that
    # is ``integration.serial_dispatch`` (default false, "assume parallel"),
    # read in ``service.set_active_brief``.
    parallel_dispatch: bool = False
    # Candidate model / effort ids the staffing UI offers as a dropdown for a
    # subagent row on this provider. An empty model list means the provider
    # keeps no model catalog, so the row offers a free-text model input whose
    # value reaches the rendered agent file verbatim. An empty effort list means
    # the provider's role renderer omits effort, so the row offers no effort
    # control unless a value is stored. With a model list present the panel
    # still accepts a free-typed model via its "Other" affordance; the values
    # are advisory (resolve_model_effort) and are validated by the harness, not
    # here.
    model_candidates: list[str] = field(default_factory=list)
    effort_candidates: list[str] = field(default_factory=list)
    # Effort levels keyed by model id, for a provider whose accepted levels
    # vary by model (Codex refuses a spawn whose effort its model does not
    # take). The staffing panel offers the row's model's list when the model
    # is a key here and ``effort_candidates`` otherwise (model inherited or
    # off-list). Empty when the provider's levels do not vary by model.
    effort_candidates_by_model: dict[str, list[str]] = field(default_factory=dict)
    # Staffing presets the panel offers on this provider, cheapest first: each
    # ``{id, label, description, assignments: {role: {model, effort}}}``. A
    # preset is applied through ``POST /settings/staff/preset``, which turns
    # it into a member patch over the roster as it stands
    # (``providers/staffing_presets.py``). Empty when the provider offers none.
    staffing_presets: list[dict[str, Any]] = field(default_factory=list)
    # The character a human types before a skill name in this harness — the
    # adapter's own ``skill_command_prefix`` — so a surface that renders the
    # invocation for the active provider reads the rendering class's value.
    skill_command_prefix: str = ""
    # The installed harness version where the adapter resolves one (OpenCode),
    # ``""`` while it is unknown and for harnesses that probe nothing;
    # ``harness_version_verified`` says a parsed version banner backs it.
    harness_version: str = ""
    # The major the adapter renders for: its class's implementation major, 0
    # for a harness with one implementation.
    harness_major: int = 0
    harness_version_verified: bool = False


@dataclass(slots=True)
class HookFiringSurface:
    """What a harness can say about its own ``pre_call`` attribution hook.

    The behavioral half of the firing verdict is harness-independent: the
    store's binding telemetry shows whether ``comm.get_brief`` calls arrived
    carrying an injected per-subagent id, and every Layer-1 harness injects
    through the same ``openphysics.hooks.pre_call`` module. What only an adapter
    knows is where the registration lives, whether the harness gates a
    registered hook behind a separate approval step, and what the user does
    about a hook that is not firing. An adapter that cannot answer those returns
    ``None`` from :meth:`ProviderAdapter.hook_firing_surface`, and no firing
    verdict is derived for that harness — an unobservable hook path is reported
    as unknown rather than guessed at.

    ``trust`` is ``"trusted"`` / ``"untrusted"`` / ``"unknown"``. A harness with
    no approval gate reports ``"trusted"``: once its hook is registered there is
    nothing further to approve.
    """

    registered: bool
    trust: str = "unknown"
    # Readiness-row copy for the two failure arms. Authored per adapter because
    # the cause and the repair are harness-specific even though the consequence
    # (id-less bindings collide on the shared slot) is shared.
    not_firing_message: str = ""
    not_firing_remedy: str = ""
    untrusted_message: str = ""
    untrusted_remedy: str = ""
    # Attention-inbox copy for the same two arms.
    not_firing_title: str = ""
    not_firing_body: str = ""
    untrusted_title: str = ""
    untrusted_body: str = ""


@dataclass(slots=True)
class RenderTarget:
    """Provider-owned rendered artifact target metadata."""

    target_id: str
    artifact_kind: str
    bundle_id: str | None
    role_target: str | None
    destination: str
    format: str
    write_policy: WritePolicy
    content_hash: str | None
    visibility_status: CompatibilityStatus
    setup_required: bool = False
    readiness_impact: str | None = None
    compatibility_notes: list[str] = field(default_factory=list)


class ProviderAdapter(ABC):
    """Thin provider-specific boundary used by the daemon and transcript watcher."""

    provider_name: str
    # Character a human types before a skill name to invoke it in this harness
    # (Claude Code ``/``, Codex ``$``). Empty = no prefix. Authored agent-facing
    # content names skills bare (the agent localizes); only human-facing surfaces
    # that know the provider render this prefix.
    skill_command_prefix: str = ""
    # Human-facing product name for this harness ("Claude Code", "Codex"), used
    # by surfaces that address the user directly (e.g. the first-run guidance).
    # Empty = unknown harness; callers fall back to generic phrasing.
    provider_display_name: str = ""
    # Per-surface mid-thread reload semantics.
    # ``persona``: the composed main persona file — an ordinary file the thread
    # re-reads, so a recomposed persona never needs a new thread. ``tool_set``:
    # the thread-pinned surfaces (MCP tool list, root includes, agents dir) —
    # False means a running thread cannot pick changes up without a fresh
    # thread. Claude Code's tool-list refresh on /clear is undocumented; only
    # new-session-id minting and hooks hot-reload are confirmed, so both
    # harnesses declare the tool set
    # pinned; the stale-composition remedy is provider-neutral.
    reloads_mid_thread: dict[str, bool] = {"persona": True, "tool_set": False}
    # The installed harness major this class renders for, on a harness whose
    # majors have separate implementations behind one provider (OpenCode: 1 or
    # 2). 0 means the harness has one implementation, and the service never
    # revalidates such an instance against an installed version.
    harness_major: int = 0

    @abstractmethod
    def capabilities(self) -> ProviderCapabilities:
        """Report the provider's current compatibility surface."""

    def resolve_harness_version(self, project_root: Path | None = None) -> int:
        """Resolve and remember the installed harness version, and return the
        major this adapter renders for.

        A no-op returning 0 for a harness that has no version to resolve. The
        service calls it before it snapshots :meth:`capabilities` for a
        compose, so the stale-check hash carries the resolved major.
        """
        return 0

    def render_skill_artifacts(
        self,
        bundle_set: Any,
        paths: Any,
        *,
        staffing: Any = None,
        role_summaries: dict[str, Any] | None = None,
        canon_body: str = "",
    ) -> list[RenderTarget]:
        """Write or return provider-discoverable skill artifacts for composed bundles.

        ``paths`` is a :class:`openphysics.project.ProjectPaths` exposing the
        canonical output locations (``agents_dir``, ``generated_dir``,
        ``provider_native_root``). Adapters must not derive these paths from
        the raw workspace root: in authoring mode they redirect to
        ``.tmp/`` so the install repo never accrues runtime artifacts.
        """
        raise NotImplementedError(f"{self.provider_name} does not implement skill artifact rendering.")

    def format_standalone_skill_content(
        self,
        bundle: Any,
        *,
        pointer_paths: Mapping[str, Path] | None = None,
    ) -> str | None:
        """The final bytes this adapter would write for a standalone bundle.

        The same function :meth:`render_skill_artifacts` formats a
        ``capability_standalone`` / ``guide_standalone`` bundle with, exposed so
        a caller can render a bundle without writing it — the upgrade guard
        formats a sentinel composition this way to locate the byte spans that
        substitution tokens produce. Returns ``None`` for any other bundle kind
        and for an adapter that emits no standalone skill file, which the guard
        reads as "no template, compare exactly".

        ``pointer_paths`` is the write pass's skill-stem → path index
        (``providers/_pointers.py``), where the adapter's body substitution
        needs it. Omitting it is safe: a body that turns out to depend on it
        renders differently from the write path, the template then fails to
        match, and the caller falls back to the exact comparison.
        """
        return None

    def resolve_context_policy(self, policy: str) -> dict[str, Any]:
        """Map a provider-independent context policy to this harness's behavior.

        Resolves against the adapter's declarative
        ``capabilities().context_policies`` map, so a harness declares its
        support in one place. A policy the adapter does not declare is
        ``invalid`` — the harness cannot express the request at all, as opposed
        to ``unsupported``, which it declares and degrades.

        Returns the requested policy, its compatibility status, and the policy
        actually in effect. ``exact`` and ``approximate`` both run as requested;
        a status below ``approximate`` degrades to the nearest
        policy the harness does support (``inherit_full`` on a harness with no
        fork primitive degrades
        to ``inherit_minimal`` or advisory prompt text).

        ``resume_existing`` is the exception: it is advisory-terminal. Declared
        at any status it resolves to itself, because the contract resolves it to
        the continuation update-check protocol rather than to a provider-side
        thread — ``advisory_only`` is its fully-honored state, not a status to
        degrade from.
        """
        declared = self.capabilities().context_policies
        status = declared.get(policy)
        if status is None:
            return {
                "requested": policy,
                "status": "invalid",
                "effective": None,
                "notes": [
                    f"{self.provider_name} declares no support for context "
                    f"policy {policy!r}."
                ],
            }
        notes: list[str] = []
        if policy == _ADVISORY_TERMINAL_POLICY:
            if status not in {"exact", "approximate"}:
                notes = [
                    f"{self.provider_name} reports {policy!r} as {status}, "
                    "which is its fully-honored state: the request resolves to "
                    "the continuation update-check protocol, not to a "
                    "provider-side thread."
                ]
            return {
                "requested": policy,
                "status": status,
                "effective": policy,
                "notes": notes,
            }
        if status in {"exact", "approximate"}:
            effective = policy
        else:
            effective = _degrade_context_policy(policy, declared)
            notes = [
                f"{self.provider_name} reports {policy!r} as {status}; "
                f"the run proceeds under {effective!r}."
            ]
        return {
            "requested": policy,
            "status": status,
            "effective": effective,
            "notes": notes,
        }

    def resolve_instruction_visibility(self, visibility_request: Any) -> dict[str, Any]:
        """Resolve desired role-scoped instruction visibility into provider compatibility notes."""
        capabilities = self.capabilities()
        return {
            "status": capabilities.skills,
            "bundle_id": getattr(visibility_request, "bundle_id", None),
            "notes": list(capabilities.notes),
        }

    def resolve_model_effort(self, staff: Any) -> dict[str, Any]:
        """Resolve requested staff-member model/effort preferences.

        External provider sessions are advisory in the current backend, so the
        base behavior records the request as advisory-only unless an adapter
        overrides it with stricter support. Tolerates both the v2 staff-list
        shape and the legacy role-keyed dict shape.
        """
        result: dict[str, Any] = {}
        if isinstance(staff, list):
            entries = [(str(e.get("uid") or ""), e) for e in staff if isinstance(e, dict)]
        elif isinstance(staff, dict):
            entries = list(sorted(staff.items()))
        else:
            entries = []
        for key, config in entries:
            if not key:
                continue
            cfg = config if isinstance(config, dict) else {}
            result[key] = {
                "model": {
                    "requested": cfg.get("model"),
                    "status": "advisory_only",
                    "note": "Model selection is advisory for externally launched provider sessions.",
                },
                "effort": {
                    "requested": cfg.get("effort"),
                    "status": "advisory_only",
                    "note": "Effort selection is advisory for externally launched provider sessions.",
                },
            }
        return result

    @abstractmethod
    def discover_transcripts(
        self, project_root: Path | None = None
    ) -> TranscriptDiscovery:
        """Classify provider transcripts and return project-member sources."""

    def transcript_sources(self, project_root: Path | None = None) -> list[TranscriptSource]:
        """Compatibility view containing only positively admitted sources."""
        return self.discover_transcripts(project_root).sources

    @abstractmethod
    def parse_transcript(self, path_or_source_id: str | Path) -> ObservedSession:
        """Parse a provider transcript into a structured observed session."""

    def parse_transcript_incrementally(
        self,
        path_or_source_id: str | Path,
        *,
        previous_session: ObservedSession | None = None,
        offset: int = 0,
        pending_text: str = "",
        source: TranscriptSource | None = None,
        upto: int | None = None,
    ) -> tuple[ObservedSession, int, str]:
        """Incrementally parse a transcript when the provider can support it.

        The default implementation falls back to a full parse. Providers with
        append-only transcript formats should override this and reuse the prior
        session state when `offset > 0`. The watcher passes ``source`` and
        ``upto`` (the stat's size the read is bounded by) for database sources
        only, so an override that reads files alone need not accept them.
        """
        path = Path(path_or_source_id)
        session = self.parse_transcript(path)
        size = path.stat().st_size if path.exists() else 0
        return session, size, ""

    def transcript_source_stat(self, source: TranscriptSource) -> TranscriptStat:
        """The stat the watcher compares for one source.

        Defaults to the file's own stat; an adapter whose sources are sessions
        in a database answers from the database. Raises ``FileNotFoundError``
        for a source that is gone and ``OSError`` for one that cannot be read.
        """
        return TranscriptStat.of(source.path.stat())

    def transcript_source_stats(
        self, sources: list[TranscriptSource]
    ) -> dict[str, TranscriptStat | OSError]:
        """Every source's stat, keyed by ``str(source.path)``, each entry the
        stat or that source's own error, so one missing transcript never costs
        the others their refresh."""
        stats: dict[str, TranscriptStat | OSError] = {}
        for source in sources:
            try:
                stats[str(source.path)] = self.transcript_source_stat(source)
            except OSError as exc:
                stats[str(source.path)] = exc
            except Exception as exc:
                error = OSError(f"{type(exc).__name__}: {exc}")
                error.__cause__ = exc
                stats[str(source.path)] = error
        return stats

    def observe_sessions(self, project_root: Path | None = None) -> list[ObservedSession]:
        return [self.parse_transcript(source.path) for source in self.transcript_sources(project_root)]

    def hook_firing_surface(self, project_root: Path) -> "HookFiringSurface | None":
        """Describe this harness's ``pre_call`` attribution hook for the firing
        diagnostic, or ``None`` when the harness exposes no such surface.

        Overridden by adapters whose hooks run the shared ``openphysics.hooks``
        modules. The service pairs what this returns with the store's binding
        telemetry; see :class:`HookFiringSurface`.
        """

        return None

    def attention_config_paths(self, project_root: Path) -> tuple[Path, ...]:
        """The harness config files whose contents decide this provider's
        config-derived attention item.

        The inbox derives the attribution-hook firing verdict from provider
        configuration rather than the database, and it parses a file whose
        location only the adapter knows. The service stats what this returns
        into the attention cache key, so a hook the harness itself approves
        re-derives the list.

        Name the files the *cheap* derivation reads, not everything the adapter
        owns: each path is stat-ed inside the SSE signature batch. A path that
        does not exist is a signature of its own, so a file the harness has yet
        to write belongs in the list.
        """

        return ()

    @abstractmethod
    def readiness_checks(self, project_root: Path) -> list[ReadyCheck]:
        """Return provider-defined readiness checks."""

    @abstractmethod
    def setup_actions(self) -> list[SetupAction]:
        """Return explicit human-triggered provider setup actions."""

    def initial_setup_action_ids(self) -> tuple[str, ...]:
        """The setup actions project initialization and a provider switch run
        without confirmation.

        Everything else this provider declares runs only on request. The ids are
        the provider-qualified form :meth:`setup_actions` returns — a step an
        adapter keeps internal to one of them (retiring a previous harness's
        OpenPhysics artifacts before it configures the workspace) is not an
        action of its own — and they run in the order given.
        """

        return ()

    @abstractmethod
    def run_setup_action(self, action_id: str, project_root: Path) -> SetupActionResult:
        """Perform a provider setup action."""

    @abstractmethod
    def match_change_attribution(
        self,
        change_rows: list[dict[str, Any]],
        observed_sessions: list[ObservedSession],
        *,
        should_stop: Callable[[], bool] | None = None,
    ) -> list[ChangeAttribution]:
        """Best-effort post hoc attribution from change rows to observed sessions/turns.

        Returns what it has scored so far once ``should_stop()`` turns true, so
        a daemon told to shut down is not held for the rest of the pass; the
        caller does not apply a partial result.
        """

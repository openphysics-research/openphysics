"""Operational state-subscription catalog.

State subscriptions name live data producers in the daemon. A role
declares which subscriptions to populate at session start in its
``startup_state_subscription:`` field; ``get_startup_brief`` runs each
named producer and hands the formatted output to the agent. Subscriptions
are NOT composed into the role bundle — they're a separate data channel.

The catalog itself (``_OPERATIONAL_STATE_SUBSCRIPTIONS``) is defined below;
this module wraps each entry in an author-facing :class:`StateSubscriptionDoc`
record and exposes a :class:`StateSubscriptionRegistry` parallel to the
:class:`FragmentRegistry`.
The two registries are intentionally distinct: state subscriptions are not
fragments, they have no source file, and they never reach the composed
bundle.

Subscription ids carry a ``state_subscription.`` prefix so the role-schema
validator can use the same kind-prefix machinery it uses for fragments.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterator

_PREFIX = "state_subscription."


@dataclass(frozen=True, slots=True)
class OperationalStateSubscription:
    """Catalog metadata for deterministic workflow/startup state subscriptions."""

    subscription_id: str
    purpose: str
    producer: str
    scope_inputs: tuple[str, ...]
    availability: str
    output_budget: int
    formatter: str
    # Revision domains this producer reads (`project_state_revisions` keys).
    # The serve cursor collapses a subscription whose domains are all
    # unchanged since the session's last serve; an empty tuple opts out of
    # collapse (protocol blocks) unless `collapse` names another rule.
    domains: tuple[str, ...] = ()
    # The delta-collapse rule when revision domains cannot express one.
    # `"revision"` (the default) is the domains rule above. `"readiness_edge"`
    # collapses on the serve digest's readiness diff instead: host-probe state
    # has no revision backing, so nothing bumps for it, and a standing failure
    # must not re-render every turn either. Such a block renders on a delta
    # serve exactly when the failing check set changed since this session's
    # last serve (`BackendService._readiness_change_edge`). `"guidance_set"`
    # collapses on the entries the session was shown: the digest keeps the
    # set last served, the block is produced on every serve, and it renders
    # where the set it would serve now differs from the digest's.
    collapse: str = "revision"
    # Render tier: the agent render orders blocks
    # act_now → workload → context → reference, then declaration order. A
    # block carrying an attached instruction renders act_now regardless.
    tier: str = "workload"


_OPERATIONAL_STATE_SUBSCRIPTIONS: tuple[OperationalStateSubscription, ...] = (
    OperationalStateSubscription(
        subscription_id="project_guidance",
        purpose="Inline the enabled project-guidance entries addressed to the caller's roles so the agent does not need a separate file read.",
        producer="serve.project_guidance",
        scope_inputs=("role_set", "session_id"),
        availability="Available when an enabled entry is addressed to the caller; renders fresh from the project_guidance_entries table on each call. On workflow.get_status it renders again only where the entries it would serve differ from those the session was last shown.",
        output_budget=3000,
        formatter="agent_markdown",
        domains=("guidance",),
        collapse="guidance_set",
        tier="context",
    ),
    OperationalStateSubscription(
        subscription_id="target_state",
        purpose="Resolve explicit stable labels or draft handles and summarize status, existence, flags, and retrieval tools.",
        producer="serve.target_state",
        scope_inputs=("role", "targets"),
        availability="Available when target labels or draft handles are supplied; otherwise return empty target state.",
        output_budget=500,
        formatter="agent_markdown",
        domains=("targets", "graph"),
    ),
    OperationalStateSubscription(
        subscription_id="prenode_queue_summary",
        purpose="Return ready/blocked/open prenode counts and compact ready-target list.",
        producer="serve.prenode_queue_summary",
        scope_inputs=("role", "targets", "scope"),
        availability="Available when the artifact store is initialized.",
        output_budget=450,
        formatter="agent_markdown",
        domains=("graph", "targets"),
    ),
    OperationalStateSubscription(
        subscription_id="prenode_queue",
        purpose="Return the whole prenode queue in full form (uncapped ready/blocked lists) for the Curator, which works the entire queue.",
        producer="serve.prenode_queue_summary",
        scope_inputs=("role", "targets", "scope"),
        availability="Available when the artifact store is initialized.",
        output_budget=900,
        formatter="agent_markdown",
        domains=("graph",),
    ),
    OperationalStateSubscription(
        subscription_id="verification_frontier_summary",
        purpose="Return compact verification-frontier counts and top labels.",
        producer="serve.verification_frontier_summary",
        scope_inputs=("role", "targets", "scope"),
        availability="Available when the navigation engine is initialized.",
        output_budget=350,
        formatter="agent_markdown",
        domains=("graph",),
    ),
    OperationalStateSubscription(
        subscription_id="review_blockers_summary",
        purpose="Return compact pending-closure and review-blocker counts plus top labels.",
        producer="serve.review_blockers_summary",
        scope_inputs=("role", "targets", "scope"),
        availability="Available when the navigation engine is initialized.",
        output_budget=350,
        formatter="agent_markdown",
        domains=("graph",),
    ),
    OperationalStateSubscription(
        subscription_id="flagged_summary",
        purpose="Return scoped flag warnings and top actionable labels.",
        producer="serve.flagged_summary",
        scope_inputs=("role", "targets", "scope"),
        availability="Available when the artifact store is initialized.",
        output_budget=350,
        formatter="agent_markdown",
        domains=("graph",),
    ),
    OperationalStateSubscription(
        subscription_id="flagged",
        purpose="Return the full scoped flagged-node list (full form, uncapped) for a role with no graph-read tool to drill down.",
        producer="serve.flagged",
        scope_inputs=("role", "targets", "scope"),
        availability="Available when the artifact store is initialized.",
        output_budget=800,
        formatter="agent_markdown",
        domains=("graph",),
    ),
    OperationalStateSubscription(
        subscription_id="readiness_summary",
        purpose="Return provider and capability readiness warnings relevant to the role or workflow phase.",
        producer="serve.readiness_summary",
        scope_inputs=("role", "brief_id", "provider", "capabilities"),
        availability="Available when provider/capability registries are initialized; otherwise warn as degraded.",
        output_budget=350,
        formatter="agent_markdown",
        collapse="readiness_edge",
    ),
    OperationalStateSubscription(
        subscription_id="readiness",
        purpose="Return the full provider/capability readiness envelope (every check) for a dispatch-gate role; drill down on demand via workflow.get_readiness.",
        producer="serve.readiness_summary",
        scope_inputs=("role", "brief_id", "provider", "capabilities"),
        availability="Available when provider/capability registries are initialized; otherwise warn as degraded.",
        output_budget=900,
        formatter="agent_markdown",
        collapse="readiness_edge",
    ),
    OperationalStateSubscription(
        subscription_id="recent_changes_summary",
        purpose="Return compact recent change and session summary for orchestrator refresh.",
        producer="serve.recent_changes_summary",
        scope_inputs=("role", "brief_id", "scope"),
        availability="Available when change_log exists; attribution details may be degraded.",
        output_budget=500,
        formatter="agent_markdown",
        domains=("changes",),
    ),
    OperationalStateSubscription(
        subscription_id="cluster_graph_summary",
        purpose="Return the cluster-graph overview — per-cluster summary/warning state plus the unclustered stable-node worklist.",
        producer="serve.cluster_graph_summary",
        scope_inputs=(),
        availability="Available when cartography is enabled; otherwise reports unavailable.",
        output_budget=600,
        formatter="agent_markdown",
        domains=("cluster_graph", "graph"),
        tier="reference",
    ),
    OperationalStateSubscription(
        subscription_id="staff_roster",
        purpose="List the dispatchable composed staff members (their role-set keys, author/critic kind, model/effort, per-role delegation summaries) so the dispatcher knows which keys it can brief.",
        producer="serve.staff_roster",
        scope_inputs=(),
        availability="Available after skill composition metadata exists; otherwise warn as degraded.",
        output_budget=800,
        formatter="agent_markdown",
        domains=("staffing",),
        tier="context",
    ),
    # --- Smart-stat curated blocks. --------------------------------------------
    # These workflow.get_status blocks are ordinary subscriptions produced by
    # the same machinery. The daemon's role-agnostic dashboard path resolves the
    # "dashboard" default profile containing every id below.
    OperationalStateSubscription(
        subscription_id="project_description",
        purpose="Project research_question and conventions (each present only when set in config), so a main thread has the project description without a second call.",
        producer="serve.project_description",
        scope_inputs=(),
        availability="Always available; renders from config.",
        output_budget=400,
        formatter="agent_markdown",
        domains=("settings",),
        tier="context",
    ),
    OperationalStateSubscription(
        subscription_id="conventions",
        purpose="The project's conventions (present only when set in config), for every subagent's brief.",
        producer="serve.conventions",
        scope_inputs=(),
        availability="Always available; renders from config.",
        output_budget=400,
        formatter="agent_markdown",
        domains=("settings",),
        tier="context",
    ),
    OperationalStateSubscription(
        subscription_id="pokes",
        purpose="Threshold-crossed daemon pokes (e.g. pokes.curator when the prenodes the Curator may curate exceed the configured threshold). Omitted entries when not triggered.",
        producer="serve.pokes",
        scope_inputs=(),
        availability="Available when the artifact store is initialized.",
        output_budget=300,
        formatter="agent_markdown",
        domains=("graph", "cluster_graph", "settings", "targets"),
        tier="act_now",
    ),
    OperationalStateSubscription(
        subscription_id="recent_blockers",
        purpose="Top-N report rows marked blocked (newest first), including mechanically-marked loop-exhaustion blockers.",
        producer="serve.recent_blockers",
        scope_inputs=(),
        availability="Available when the communications store is initialized.",
        # Five rows served whole — the report-field heads are held open — so
        # the figure is a sizing note for authors, not a bound the serve
        # enforces.
        output_budget=15000,
        formatter="agent_markdown",
        domains=("briefs",),
        tier="act_now",
    ),
    OperationalStateSubscription(
        subscription_id="recent_incomplete_warnings",
        purpose="Top-N report rows marked incomplete and not blocked (newest first): partial work the agent judged non-blocking.",
        producer="serve.recent_incomplete_warnings",
        scope_inputs=(),
        availability="Available when the communications store is initialized.",
        # Five rows served whole, like recent_blockers, less blocked_on: these
        # rows are not blocked, so the store sets no obstruction on them.
        output_budget=9000,
        formatter="agent_markdown",
        domains=("briefs",),
        tier="act_now",
    ),
    OperationalStateSubscription(
        subscription_id="dependency_cycles",
        purpose="Standing dependency cycles in the graph, each as its path; empty when the graph is acyclic.",
        producer="serve.dependency_cycles",
        scope_inputs=(),
        availability="Available when the artifact store is initialized.",
        # One path per cycle, and a path is a handful of labels; the figure is a
        # sizing note for authors, not a bound the serve enforces.
        output_budget=600,
        formatter="agent_markdown",
        domains=("graph",),
        tier="act_now",
    ),
    OperationalStateSubscription(
        subscription_id="dispatch_state",
        purpose="Per active target: latest Author and Critic round numbers, an awaiting hint, and the derived per-target dispatch status. One read serves the dashboard and a resuming Orchestrator.",
        producer="serve.dispatch_state",
        scope_inputs=("targets",),
        availability="Available when the communications store is initialized.",
        output_budget=600,
        formatter="agent_markdown",
        domains=("targets", "briefs", "settings"),
    ),
    OperationalStateSubscription(
        subscription_id="prenode_state",
        purpose="Prenode counts: total_prenodes, approved_pending_curation, unapproved.",
        producer="serve.prenode_state",
        scope_inputs=(),
        availability="Available when the artifact store is initialized.",
        output_budget=200,
        formatter="agent_markdown",
        domains=("graph", "settings", "targets"),
    ),
    OperationalStateSubscription(
        subscription_id="recent_sessions",
        purpose="Recent observed provider sessions (compact), for the dashboard's session list.",
        producer="serve.recent_sessions",
        scope_inputs=(),
        availability="Available when the sessions store is initialized.",
        output_budget=600,
        formatter="agent_markdown",
        domains=("sessions", "liveness"),
        tier="reference",
    ),
    OperationalStateSubscription(
        subscription_id="recent_delegation_events",
        purpose="Recent observed provider-native delegation events (compact, display-capped).",
        producer="serve.recent_delegation_events",
        scope_inputs=(),
        availability="Available when the sessions store is initialized.",
        output_budget=600,
        formatter="agent_markdown",
        domains=("sessions",),
        tier="reference",
    ),
    OperationalStateSubscription(
        subscription_id="state_revision_snapshot",
        purpose="The monotonic per-domain revision-counter vector; the caller stores it to pass back as next call's baseline_token.",
        producer="serve.state_revision_snapshot",
        scope_inputs=(),
        availability="Always available.",
        # The per-domain revision vector is an opaque baseline cursor, not agent
        # reading material; budgeted to fit the whole vector without a spurious
        # over-budget note.
        output_budget=2000,
        formatter="agent_markdown",
        tier="reference",
    ),
    OperationalStateSubscription(
        subscription_id="delta_since_baseline",
        purpose="Compact change-list versus a supplied baseline_token; absent (null data) when no recognizable token is passed.",
        producer="serve.delta_since_baseline",
        scope_inputs=("baseline_token",),
        availability="Available when a recognizable baseline_token is supplied.",
        output_budget=600,
        formatter="agent_markdown",
        tier="reference",
    ),
    OperationalStateSubscription(
        subscription_id="caller_needs_full_snapshot",
        purpose="True the first time a given session_id is served a curated status snapshot, False thereafter (a fresh thread / clear yields a new session_id -> a full snapshot).",
        producer="serve.caller_needs_full_snapshot",
        scope_inputs=("session_id",),
        availability="Available when a session_id is supplied; False otherwise.",
        output_budget=100,
        formatter="agent_markdown",
        tier="reference",
    ),
    OperationalStateSubscription(
        subscription_id="relay_handoff",
        purpose="Inline the latest main-thread relay handoff on a session's first serve; a relay landing mid-session surfaces as a one-line notice with its retrieval call.",
        producer="serve.relay_handoff",
        scope_inputs=("session_id", "role_set"),
        availability="First serve of a main session, and any `full=true` serve, when a lineage-matching relay exists; notice form when one lands mid-session; empty otherwise.",
        output_budget=1500,
        formatter="agent_markdown",
        domains=("briefs",),
        tier="act_now",
    ),
    OperationalStateSubscription(
        subscription_id="workflow_knobs",
        purpose="The workflow.* knob values mains plan dispatches against (round cap, thresholds, auto-target, auto-guidance, flag repair mode, agent node edits, flag clearing, full auto, labels lock, plan default, strictness).",
        producer="serve.workflow_knobs",
        scope_inputs=(),
        availability="Always available; the serve cursor collapses it while settings are unchanged.",
        output_budget=400,
        formatter="agent_markdown",
        domains=("settings",),
        tier="context",
    ),
    OperationalStateSubscription(
        subscription_id="composition_state",
        purpose="Composition staleness for the calling thread: whether its bind-time role bundle has been recomposed (persona changed) or removed outright (staffing shape changed) since the thread started.",
        producer="serve.composition_state",
        scope_inputs=("session_id", "role_set"),
        availability="Available when the calling session's origin bundle no longer matches the current composition; empty while current or before an identity bind.",
        output_budget=400,
        formatter="agent_markdown",
        domains=("adapter_bundle",),
        tier="act_now",
    ),
    OperationalStateSubscription(
        subscription_id="system_use",
        purpose="The install-level last-use stamp as this serve read it: a first use of OpenPhysics on this machine, or the days since the user's previous sitting when that gap is long. Empty while the user is current; the refresher and staffing instructions attach to it.",
        producer="serve.system_use",
        scope_inputs=(),
        availability="Available on a first use or a long gap; empty otherwise.",
        output_budget=600,
        formatter="agent_markdown",
        tier="act_now",
    ),
    OperationalStateSubscription(
        subscription_id="settings_delta",
        purpose="Changed effective-settings leaves since this session's last serve, rendered old -> new; data only.",
        producer="serve.settings_delta",
        scope_inputs=("session_id",),
        availability="Delta serves where the settings domain moved; empty otherwise.",
        output_budget=400,
        formatter="agent_markdown",
        domains=("settings",),
    ),
)


# The role-agnostic dashboard subscription profile: the daemon's GET
# /workflow-status path (no role_set) resolves to this set so its payload carries
# every former unconditional level-A block, unchanged. Order is the get_status
# display order.
DASHBOARD_SUBSCRIPTION_PROFILE: tuple[str, ...] = (
    "project_description",
    "pokes",
    "recent_blockers",
    "recent_incomplete_warnings",
    "dispatch_state",
    "prenode_state",
    "recent_sessions",
    "recent_delegation_events",
    "state_revision_snapshot",
    "delta_since_baseline",
    "caller_needs_full_snapshot",
)


def get_operational_state_subscription_catalog() -> dict[str, OperationalStateSubscription]:
    """Return the accepted operational-state subscription catalog."""
    return {subscription.subscription_id: subscription for subscription in _OPERATIONAL_STATE_SUBSCRIPTIONS}


def subscription_domains() -> dict[str, tuple[str, ...]]:
    """``subscription_id -> revision domains`` for the serve cursor's collapse."""
    return {
        subscription.subscription_id: subscription.domains
        for subscription in _OPERATIONAL_STATE_SUBSCRIPTIONS
    }


def subscription_collapse_rules() -> dict[str, str]:
    """``subscription_id -> delta-collapse rule`` for the serve cursor."""
    return {
        subscription.subscription_id: subscription.collapse
        for subscription in _OPERATIONAL_STATE_SUBSCRIPTIONS
    }


def subscription_tiers() -> dict[str, str]:
    """``subscription_id -> render tier`` for the agent render's block order."""
    return {
        subscription.subscription_id: subscription.tier
        for subscription in _OPERATIONAL_STATE_SUBSCRIPTIONS
    }


@dataclass(frozen=True, slots=True)
class StateSubscriptionDoc:
    """Author-facing documentation for one state-subscription producer."""

    fragment_id: str
    bare_name: str
    display_name: str
    purpose: str
    producer: str
    scope_inputs: tuple[str, ...]
    availability: str
    output_budget: int
    formatter: str
    # Revision domains this producer reads (`project_state_revisions` keys).
    # The serve cursor collapses a subscription whose domains are all
    # unchanged since the session's last serve; an empty tuple opts out of
    # collapse (protocol blocks) unless `collapse` names another rule.
    domains: tuple[str, ...] = ()
    # The delta-collapse rule when revision domains cannot express one.
    # `"revision"` (the default) is the domains rule above. `"readiness_edge"`
    # collapses on the serve digest's readiness diff instead: host-probe state
    # has no revision backing, so nothing bumps for it, and a standing failure
    # must not re-render every turn either. Such a block renders on a delta
    # serve exactly when the failing check set changed since this session's
    # last serve (`BackendService._readiness_change_edge`). `"guidance_set"`
    # collapses on the entries the session was shown (see
    # `OperationalStateSubscription.collapse`).
    collapse: str = "revision"
    # Render tier: the agent render orders blocks
    # act_now → workload → context → reference, then declaration order. A
    # block carrying an attached instruction renders act_now regardless.
    tier: str = "workload"

    def to_payload(self) -> dict[str, Any]:
        return {
            "fragment_id": self.fragment_id,
            "bare_name": self.bare_name,
            "display_name": self.display_name,
            "purpose": self.purpose,
            "producer": self.producer,
            "scope_inputs": list(self.scope_inputs),
            "availability": self.availability,
            "output_budget": self.output_budget,
            "formatter": self.formatter,
        }


@dataclass(frozen=True, slots=True)
class StateSubscriptionRegistry:
    """Indexed collection of every known state-subscription producer."""

    entries: tuple[StateSubscriptionDoc, ...]

    def get(self, fragment_id: str) -> StateSubscriptionDoc | None:
        for entry in self.entries:
            if entry.fragment_id == fragment_id:
                return entry
        return None

    def has(self, fragment_id: str) -> bool:
        return self.get(fragment_id) is not None

    def ids(self) -> tuple[str, ...]:
        return tuple(entry.fragment_id for entry in self.entries)

    def __iter__(self) -> Iterator[StateSubscriptionDoc]:
        return iter(self.entries)


def iter_state_subscriptions() -> Iterator[StateSubscriptionDoc]:
    """Yield documentation entries for every state-subscription producer."""
    catalog = get_operational_state_subscription_catalog()
    for bare_name, op_subscription in sorted(catalog.items()):
        yield _to_doc(bare_name, op_subscription)


def load_state_subscription_registry() -> StateSubscriptionRegistry:
    """Build a :class:`StateSubscriptionRegistry` from the live operational catalog."""
    return StateSubscriptionRegistry(entries=tuple(iter_state_subscriptions()))


def get_state_subscription(fragment_id: str) -> StateSubscriptionDoc | None:
    """Look up a state-subscription doc by its kind-prefixed ``fragment_id``."""
    bare = _strip_prefix(fragment_id)
    if bare is None:
        return None
    catalog = get_operational_state_subscription_catalog()
    op_subscription = catalog.get(bare)
    if op_subscription is None:
        return None
    return _to_doc(bare, op_subscription)


def known_state_subscription_ids() -> tuple[str, ...]:
    """Return the set of valid kind-prefixed state-subscription ids."""
    catalog = get_operational_state_subscription_catalog()
    return tuple(sorted(_PREFIX + bare for bare in catalog))


def _to_doc(bare_name: str, op_subscription: OperationalStateSubscription) -> StateSubscriptionDoc:
    return StateSubscriptionDoc(
        fragment_id=_PREFIX + bare_name,
        bare_name=bare_name,
        # display_name intentionally mirrors bare_name verbatim: it makes
        # autocomplete UX cleaner and lines up with the field name the role
        # later sees in the startup brief.
        display_name=bare_name,
        purpose=op_subscription.purpose,
        producer=op_subscription.producer,
        scope_inputs=op_subscription.scope_inputs,
        availability=op_subscription.availability,
        output_budget=op_subscription.output_budget,
        formatter=op_subscription.formatter,
    )


def _strip_prefix(fragment_id: str) -> str | None:
    if not fragment_id.startswith(_PREFIX):
        return None
    return fragment_id[len(_PREFIX) :]

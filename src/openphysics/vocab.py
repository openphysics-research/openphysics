"""Single source for the project's controlled vocabularies.

Each ``Vocab`` is the sole definition of one controlled value set: its members,
whether their order carries meaning (a rank or a lifecycle), its default, and a
description. Consumers import the ``Vocab`` rather than restating its members;
the SQL ``CHECK`` clauses, the TypeScript unions, and the tool-description enum
strings are generated from these definitions so the downstream representations
cannot drift from the source.

This module imports nothing else from the package so any layer can depend on it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence

_MemberSource = Sequence[str] | Callable[[], Sequence[str]]


class Vocab:
    """A controlled vocabulary and the projections generated from it."""

    __slots__ = ("name", "_source", "ordered", "default", "doc")

    def __init__(
        self,
        *,
        name: str,
        members: _MemberSource,
        ordered: bool,
        default: str | None,
        doc: str,
    ) -> None:
        self.name = name
        self._source = members
        self.ordered = ordered
        self.default = default
        self.doc = doc

    @property
    def members(self) -> tuple[str, ...]:
        raw = self._source() if callable(self._source) else self._source
        return tuple(raw)

    def __iter__(self) -> Iterator[str]:
        return iter(self.members)

    def __contains__(self, value: object) -> bool:
        return value in self.members

    def rank(self, member: str) -> int:
        """Index of ``member`` in declaration order; meaningful when ``ordered``."""
        members = self.members
        try:
            return members.index(member)
        except ValueError:
            raise ValueError(
                f"{member!r} is not a {self.name} member; expected one of {list(members)}."
            ) from None

    def choices(self, sep: str = "|") -> str:
        """Members joined for inclusion in a tool-description enum string."""
        return sep.join(self.members)

    def sql_check(self, column: str) -> str:
        """A SQL ``CHECK`` constraint clause restricting ``column`` to the members."""
        literals = ", ".join(f"'{m}'" for m in self.members)
        return f"CHECK ({column} IN ({literals}))"

    def ts_union(self, type_name: str) -> str:
        """A TypeScript string-union type alias over the members."""
        union = " | ".join(f'"{m}"' for m in self.members)
        return f"export type {type_name} = {union};"


# --- Review --------------------------------------------------------------

VERDICT = Vocab(
    name="verdict",
    members=["FATAL", "SERIOUS", "WARNING", "MINOR", "NOISSUE"],
    ordered=True,
    default="WARNING",
    doc="Critic verdict severity ladder, ordered most-severe to least. A verdict "
    "clears the bar when it ranks strictly milder than the active verdict threshold.",
)

# --- Node & draft lifecycle ----------------------------------------------

NODE_STATUS = Vocab(
    name="node_status",
    members=["prenode", "provisional", "verified", "locked"],
    ordered=True,
    default=None,
    doc="Graph node lifecycle, ordered by promotion: prenode (candidate), provisional "
    "(admitted but unconfirmed), verified (confirmed), locked (frozen against edits).",
)

REVIEW_STATE = Vocab(
    name="review_state",
    members=["unreviewed", "local_verified"],
    ordered=True,
    default="unreviewed",
    doc="Local review state of a provisional node: not yet reviewed, or locally "
    "verified by a reviewer.",
)

DRAFT_RESOLUTION = Vocab(
    name="draft_resolution",
    members=["open", "resolved", "abandoned"],
    ordered=False,
    default="open",
    doc="Resolution state of a draft handle: open, resolved into canonical node(s), "
    "or abandoned.",
)

NODE_VARIABLE_ROLE = Vocab(
    name="node_variable_role",
    members=["introduced", "used"],
    ordered=False,
    default=None,
    doc="Role a variable plays on a node: introduced by the node, or used by it.",
)

FLAG_SOURCE = Vocab(
    name="flag_source",
    members=["direct", "inherited"],
    ordered=False,
    default=None,
    doc="Live flag marker: direct for an own concern, inherited for inheritance "
    "alone. The nearest inherited source is recorded separately on the read.",
)

# --- Actor & attribution -------------------------------------------------

ACTOR = Vocab(
    name="actor",
    members=["agent", "human", "system"],
    ordered=False,
    default=None,
    doc="Originator of a mutation: an agent, a human, or the system.",
)

ATTRIBUTION_CONFIDENCE = Vocab(
    name="attribution_confidence",
    members=["certain", "probable", "ambiguous", "unattributed"],
    ordered=True,
    default="unattributed",
    doc="Confidence that a change is attributed to the correct session, ordered "
    "most- to least-confident: certain, probable, ambiguous, or unattributed "
    "(no attribution determined).",
)

TARGET_KIND = Vocab(
    name="target_kind",
    members=["node", "target", "paper", "config"],
    ordered=False,
    default="node",
    doc="Subject a change_log row attributes a mutation to: a graph node, a "
    "workflow target, a literature paper, or a project config setting.",
)

# --- Workflow phases & target lifecycle ----------------------------------

TARGET_STATE = Vocab(
    name="target_state",
    members=["draft", "ready", "queued", "inflight", "blocked", "completed"],
    ordered=True,
    default=None,
    doc="Per-target lifecycle, ordered: draft, ready, queued (active and picked up "
    "for dispatch), inflight (a brief names it), then the terminal pair blocked or "
    "completed (decided from the closing report).",
)

TARGET_TYPE = Vocab(
    name="target_type",
    members=["essential", "stretch"],
    ordered=False,
    default="essential",
    doc="Classification of a target: essential (required for the project) or stretch "
    "(optional).",
)

# --- Project config ------------------------------------------------------

def _provider_members() -> tuple[str, ...]:
    from .providers.registry import provider_names

    return provider_names()


PROVIDER = Vocab(
    name="provider",
    members=_provider_members,
    ordered=False,
    # The fallback when nothing chose a harness: headless `openphysics init`
    # without --provider, and configs missing the key. The wizard always
    # collects an explicit Step-1 choice; `DEFAULT_CONFIG["provider"]` and the
    # CLI Step-1 defaults both read this member, so the three surfaces cannot
    # disagree.
    default="claude_code",
    doc="Supported agent-harness provider identifier.",
)


KNOWLEDGE_SOURCE_STRICTNESS = Vocab(
    name="knowledge_source_strictness",
    members=["graph-only", "graph-or-papers", "graph-papers-or-llm"],
    ordered=True,
    default="graph-or-papers",
    doc="Permitted knowledge sources, ordered strictest to loosest: the verified "
    "graph only; the graph or registered papers; the graph, papers, or LLM "
    "knowledge.",
)

# --- Communications & provenance -----------------------------------------

COMMUNICATIONS_KIND = Vocab(
    name="communications_kind",
    members=["brief", "report", "relay"],
    ordered=False,
    default=None,
    doc=(
        "Kind of communication row: a brief (task framing), a report (round "
        "result), or a relay (orchestrator session-to-session handoff of "
        "in-flight work)."
    ),
)

SESSION_KIND = Vocab(
    name="session_kind",
    members=["main", "subagent", "unknown"],
    ordered=False,
    default="unknown",
    doc="Kind of agent session: the main thread, a subagent, or unknown.",
)

ARTIFACT_KIND = Vocab(
    name="artifact_kind",
    members=["file", "prenode", "judgment"],
    ordered=False,
    default=None,
    doc="Kind of artifact a subagent session produced: a file, a prenode, or a judgment.",
)

PRODUCT_KIND = Vocab(
    name="product_kind",
    members=["prenode", "file", "directory", "target_completion"],
    ordered=False,
    default="prenode",
    doc="Kind of product a Critic judgment is cast against: an open prenode, a "
    "single file, a directory hashed as one unit, or a target's completion — the "
    "whole work judged against the deliverables.",
)

PROJECT_STATE_SOURCE = Vocab(
    name="project_state_source",
    members=["config", "wizard", "dashboard", "system", "importer", "extension"],
    ordered=False,
    default=None,
    doc="Origin of a project-state value write: the config file, the wizard, the "
    "dashboard, the system, the importer, or the VS Code extension.",
)

# --- Readiness -----------------------------------------------------------

READINESS_STATUS = Vocab(
    name="readiness_status",
    members=["ready", "warning", "unknown", "blocking"],
    ordered=True,
    default=None,
    doc="Outcome of a readiness check, ordered least- to most-severe: ready, "
    "warning, unknown, blocking.",
)

READINESS_SEVERITY = Vocab(
    name="readiness_severity",
    members=["info", "warning", "error"],
    ordered=True,
    default=None,
    doc="Severity of a readiness or diagnostic signal, ordered least- to most-severe: "
    "info, warning, error.",
)


ALL_VOCABS: tuple[Vocab, ...] = (
    VERDICT,
    NODE_STATUS,
    REVIEW_STATE,
    DRAFT_RESOLUTION,
    NODE_VARIABLE_ROLE,
    FLAG_SOURCE,
    ACTOR,
    ATTRIBUTION_CONFIDENCE,
    TARGET_KIND,
    TARGET_STATE,
    TARGET_TYPE,
    PROVIDER,
    KNOWLEDGE_SOURCE_STRICTNESS,
    COMMUNICATIONS_KIND,
    SESSION_KIND,
    ARTIFACT_KIND,
    PRODUCT_KIND,
    PROJECT_STATE_SOURCE,
    READINESS_STATUS,
    READINESS_SEVERITY,
)

REGISTRY: dict[str, Vocab] = {vocab.name: vocab for vocab in ALL_VOCABS}

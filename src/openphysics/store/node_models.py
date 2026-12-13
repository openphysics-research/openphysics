"""Store-local node result and detail dataclasses."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..common import Actor, DraftResolutionState, FlagSource, NodeRecord, Status
from ._internal import WriteResult
from .changelog import ChangeLogEntry


@dataclass(slots=True)
class ProvenanceRecord:
    provenance_id: int
    backend: str
    input: str
    output: str
    libraries: list[str]
    session_id: str | None
    created_at: str


@dataclass(slots=True)
class FlagHistoryRecord:
    # A ``flag_history`` row id for a tip event; ``None`` for an overlay event
    # derived from the cascade's ``flag_cascade`` / ``unflag_cascade`` row.
    flag_event_id: int | None
    action: str
    reason: str | None
    source_label: str | None
    actor: Actor
    created_at: str


@dataclass(slots=True)
class NodeReviewJudgmentRecord:
    """A `node_review_judgments` row surfaced on node reads — the judgment
    behind a node's live flag (loaded only when the most recent flag event
    links one). ``origin`` separates a Reviewer's pass (`review`) from a defect
    noticed outside one (`incidental`), so a surface rendering the judgment can
    say which it is looking at."""

    judgment_id: str
    verdict: str
    feedback: str
    suggested_diff: str | None
    role_set: str | None
    actor: Actor
    origin: str
    created_at: str


@dataclass(slots=True)
class FlagTipRecord:
    """A source-flagged tip (direct flag) with its downstream-affected count.

    Inherited flags never surface as their own tip, so one flag over a subtree is
    one item. ``downstream_affected`` counts stable descendants, including
    those with an own flag or another source. The clear receipt counts releases
    from inheritance separately.

    ``repair_pending`` marks the tip as a repair edit awaiting the human's sign-off:
    a formerly-verified/locked node demoted by editing itself (it carries its own
    ``unverify`` change_log event, distinct from a cascade-demoted dependent's), now
    re-reviewed (``review_state='local_verified'``) so clearing the flag re-verifies
    it. Keyed on the demotion event, not the flag reason — an edit to an already
    flagged node preserves the pre-existing (often human) flag reason. The flag-clear is the
    intended human checkpoint — this only surfaces it as "ready for sign-off," it
    never auto-clears.
    """

    label: str
    reason: str | None
    downstream_affected: int
    flagged_at: str
    repair_pending: bool = False
    flag_inherited_from: str | None = None


@dataclass(slots=True)
class FlagClearResult:
    outcome: str
    flag_inherited_from: str | None = None
    released: list[str] = field(default_factory=list)
    unflagged: list[str] = field(default_factory=list)
    reopened: list[str] = field(default_factory=list)


@dataclass(slots=True)
class NodeWriteResult(WriteResult):
    node: NodeRecord | None = None
    operation: str = "create"
    direct_downstream: list[str] = field(default_factory=list)
    clear: FlagClearResult | None = None


@dataclass(slots=True)
class BatchItemOutcome:
    """One batch item that did not store, addressed by its input-list position.

    ``index`` is the caller's own ordering, not the server's storage order, so
    the caller can find the item it sent. ``reason`` is the failure text, or the
    dependency chain that made the item unreachable."""

    index: int
    label: str
    reason: str


@dataclass(slots=True)
class BatchWriteResult(WriteResult):
    nodes: list[NodeRecord] = field(default_factory=list)
    per_node_warnings: dict[str, list[str]] = field(default_factory=dict)
    per_node_operation: dict[str, str] = field(default_factory=dict)
    failed: list[BatchItemOutcome] = field(default_factory=list)
    skipped: list[BatchItemOutcome] = field(default_factory=list)


@dataclass(slots=True)
class DeleteResult(WriteResult):
    deleted_label: str = ""
    affected_dependents: list[str] = field(default_factory=list)
    affected_drafts: list[str] = field(default_factory=list)


@dataclass(slots=True)
class DeleteInventory:
    """What ``delete_node(dry_run=True)`` reports, having written nothing.

    ``label`` is the node's stored label. ``dependents`` is the set that blocks
    a plain delete — every node declaring the node as a dependency, the origin
    prenode of a closed draft apart — as ``{label, status}`` in label order.
    ``downstream`` is the number of stable nodes strictly below the stable
    dependents, neither the dependents nor the node itself counted.
    """

    dry_run: bool = True
    label: str = ""
    dependents: list[dict[str, str]] = field(default_factory=list)
    downstream: int = 0


@dataclass(slots=True)
class AnnotationRecord:
    annotation_id: int
    content: str
    actor: Actor
    created_at: str
    updated_at: str


@dataclass(slots=True)
class NodeLinkRecord:
    label: str
    status: Status
    flagged: bool
    flag_reason: str | None
    flag_source: FlagSource | None = None
    flag_inherited_from: str | None = None


@dataclass(slots=True)
class NodeDetail:
    node: NodeRecord
    draft_handle: str | None = None
    draft_resolution_state: DraftResolutionState | None = None
    draft_target_labels: list[str] = field(default_factory=list)
    provenance_summary: dict[str, int] = field(default_factory=dict)
    annotations: list[AnnotationRecord] = field(default_factory=list)
    # The review judgment behind the node's live flag (None when unflagged or
    # when the active flag came from a non-judgment path).
    active_flag_judgment: NodeReviewJudgmentRecord | None = None
    flag_token: str | None = None


@dataclass(slots=True)
class HumanNodeDetail:
    node: NodeRecord
    draft_handle: str | None = None
    draft_resolution_state: DraftResolutionState | None = None
    draft_target_labels: list[str] = field(default_factory=list)
    annotations: list[AnnotationRecord] = field(default_factory=list)
    active_flag_judgment: NodeReviewJudgmentRecord | None = None
    # The below-threshold judgment standing against the live flag while agent
    # flag clearing is disabled — drives the GUI's unflag suggestion.
    clear_suggestion_judgment: NodeReviewJudgmentRecord | None = None
    provenance: list[ProvenanceRecord] = field(default_factory=list)
    flag_history: list[FlagHistoryRecord] = field(default_factory=list)
    change_history: list[ChangeLogEntry] = field(default_factory=list)
    dependency_details: list[NodeLinkRecord] = field(default_factory=list)
    dependent_details: list[NodeLinkRecord] = field(default_factory=list)
    # Stable descendants of an own flag tip, including those with an own flag.
    downstream_affected: int = 0
    flag_token: str | None = None
    # At most one standing Critic verdict for an open draft's own prenode.
    # The list is empty on every other detail.
    critic_verdicts: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class GraphIndex:
    nodes: list[NodeRecord]
    summary: dict[str, int]

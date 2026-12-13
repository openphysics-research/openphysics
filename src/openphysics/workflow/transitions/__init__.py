"""Per-transition target-state modules.

One module per allowed target-state transition. Each module exports an
``apply(store, target_id, *, actor, reason=None)`` function that:

  1. Opens a write transaction.
   2. Reads the current target row (raises :class:`NotFoundError` if missing).
   3. Validates the transition via
      :func:`.state_machine.validate_target_transition`.
   4. Updates ``targets.state`` + ``targets.last_modified_at`` atomically.
   5. Appends a ``change_log`` row (``target_kind='target'``,
      ``operation=<transition_name>``, ``field='state'``).
   6. Bumps the ``targets`` revision counter inside the same transaction.

The transition module name is the canonical ``operation`` value written
to ``change_log``, so the audit spine is greppable.

:func:`apply_target_transition` is the single dispatch surface: it resolves
the ``(current_state, to_state)`` edge to its module over the validated
graph, so a caller names the destination state and the right module is
selected. The dispatch-flow reconciliations and the report-gated terminal
verdicts are daemon-owned (driven by get_status / brief creation / subagent
stop) and excluded from the requestable set (:data:`SYSTEM_OWNED_EDGES`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...common import Actor
from ..state_machine import InvalidTransition
from . import (
    blocked_to_completed,
    draft_to_ready,
    hand_complete,
    inflight_to_blocked,
    inflight_to_completed,
    inflight_to_ready,
    queued_to_completed,
    queued_to_inflight,
    queued_to_ready,
    ready_to_completed,
    ready_to_draft,
    ready_to_queued,
    resume,
)

if TYPE_CHECKING:
    from ...store import OpenPhysicsStore
    from ...store.targets import RoleSetFilter


# `hand_complete` and `resume` are deliberately absent: both are parameterized
# by the source state (one operation over several edges), which this tuple and
# the edge→module dict below cannot express. `BackendService.complete_target`,
# `BackendService.agent_complete_target` and `BackendService.resume_target` call
# them directly.
#
# The edit-driven operations — `reready_on_edit` (`blocked/completed → ready`)
# and `demote_on_edit` (`ready/queued/blocked/completed → draft`) — have no
# module at all: the store's edit path writes them inside the edit's own
# transaction, so the bump and the state move are never separable.
_TRANSITION_MODULES = (
    blocked_to_completed,
    draft_to_ready,
    inflight_to_blocked,
    inflight_to_completed,
    inflight_to_ready,
    queued_to_completed,
    queued_to_inflight,
    queued_to_ready,
    ready_to_completed,
    ready_to_draft,
    ready_to_queued,
)

# Edge → module, derived from each module's declared (FROM_STATE, TO_STATE).
# One source of truth: the modules already encode the graph; the dispatcher
# reads it rather than re-listing the edges.
_MODULE_BY_EDGE = {
    (module.FROM_STATE, module.TO_STATE): module for module in _TRANSITION_MODULES
}

# Daemon-derived edges, not requestable through the agent/client surface: the
# dispatch-flow reconciliations (``ready → queued`` / ``queued → inflight`` /
# ``queued → ready``, driven by get_status + brief creation) and the report-gated
# terminal verdicts on subagent stop (``inflight → completed`` / ``inflight →
# blocked``). Each has a direct daemon caller; the requestable set is the
# human/orchestrator lifecycle moves (draft↔ready and the failed-dispatch
# revert).
SYSTEM_OWNED_EDGES = frozenset(
    {
        ("ready", "queued"),
        ("queued", "inflight"),
        ("queued", "ready"),
        ("inflight", "completed"),
        ("inflight", "blocked"),
        # Completion reached only through the recorded acceptance tools
        # (accept_incomplete_report / accept_blocked), which call the module's
        # apply() directly, and the mark-completed action; kept off the generic
        # target.transition surface.
        ("ready", "completed"),
        ("queued", "completed"),
        ("blocked", "completed"),
        # Hand-complete's own edge (the other four source states reuse the
        # completion edges above), reached only through the mark-completed
        # action: the human's `BackendService.complete_target`, and an agent's
        # `agent_complete_target` under the effective `workflow.auto_target`.
        ("draft", "completed"),
    }
)

# Edges an agent or dashboard may request via :func:`apply_target_transition`.
# Derived from the **dispatch registry**, not from the state graph: an edge the
# graph allows but no registered module serves is not requestable, and deriving
# the advertised set from `TARGET_TRANSITIONS` would advertise exactly those
# edges while every call on them failed. The edges reached only by a
# state-parameterized module (`resume`, `hand_complete`) or written directly by
# the store's edit machinery (`reready_on_edit`, `demote_on_edit`) are outside
# the registry and so outside this set.
AGENT_TRANSITION_EDGES = frozenset(_MODULE_BY_EDGE) - SYSTEM_OWNED_EDGES


def apply_target_transition(
    store: "OpenPhysicsStore",
    target_id: str,
    to_state: str,
    *,
    actor: Actor = "human",
    reason: str | None = None,
    ignore_role_sets: RoleSetFilter = frozenset(),
) -> dict[str, object]:
    """Apply the requested ``current → to_state`` target transition.

    Reads the target's current state, resolves the edge to its transition
    module over the validated graph, and applies it. Daemon-owned edges
    (:data:`SYSTEM_OWNED_EDGES`) and edges the registry does not serve raise
    :class:`InvalidTransition`. The module's ``apply`` re-validates the edge
    inside the write transaction.

    ``ignore_role_sets`` is the caller's Analyst exemption, forwarded only to a
    module that declares it wants one (``WANTS_IGNORE_ROLE_SETS``): the
    failed-dispatch revert consults the role-aware produced-work predicate, and
    the role machinery lives above the store.
    """
    current = store.target_get(target_id)["state"]
    edge = (current, to_state)
    if edge in SYSTEM_OWNED_EDGES:
        raise InvalidTransition(
            f"target transition {current!r} → {to_state!r} is daemon-owned "
            f"(decided on subagent stop) and not requestable here."
        )
    module = _MODULE_BY_EDGE.get(edge)
    if module is None:
        allowed = sorted(to for (frm, to) in AGENT_TRANSITION_EDGES if frm == current)
        raise InvalidTransition(
            f"target transition {current!r} → {to_state!r} is not an available edge; "
            f"allowed from {current!r}: {allowed}"
        )
    extra: dict[str, object] = {}
    if getattr(module, "WANTS_IGNORE_ROLE_SETS", False):
        extra["ignore_role_sets"] = ignore_role_sets
    return module.apply(store, target_id, actor=actor, reason=reason, **extra)


__all__ = [
    "draft_to_ready",
    "hand_complete",
    "inflight_to_blocked",
    "inflight_to_completed",
    "inflight_to_ready",
    "queued_to_inflight",
    "queued_to_ready",
    "ready_to_draft",
    "ready_to_queued",
    "resume",
    "apply_target_transition",
    "AGENT_TRANSITION_EDGES",
    "SYSTEM_OWNED_EDGES",
]

"""Transition ``<any non-completed state> → completed`` — the mark-completed action.

The dashboard's "Mark completed" action: the user declares the target finished
from wherever it sits. It deliberately bypasses the completion gates — C46's
review gate for an ``inflight`` target, the acceptance tools' closing-report
requirements for the others — because the click *is* the sign-off. An agent's
``target.complete`` takes the same edge under the effective
``workflow.auto_target`` (``BackendService.agent_complete_target``).

``operation="hand_complete"`` keeps it distinguishable in the audit trail from
``inflight_to_completed`` / ``blocked_to_completed`` and the other
``*_to_completed`` operations, whose names mean "report-gated completion".

Unlike the one-module-per-edge transitions, this module is parameterized by the
source state (five legal source states, one operation), so it is registered in
neither ``_TRANSITION_MODULES`` nor ``_MODULE_BY_EDGE``; ``complete_target``
and ``agent_complete_target`` call :func:`apply` directly.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...common import Actor
from ...errors import ValidationError
from ._apply import apply_transition

if TYPE_CHECKING:
    from ...store import OpenPhysicsStore


FROM_STATES = frozenset({"draft", "ready", "queued", "inflight", "blocked"})
TO_STATE = "completed"
OPERATION = "hand_complete"


def apply(
    store: "OpenPhysicsStore",
    target_id: str,
    *,
    from_state: str,
    actor: Actor = "human",
    reason: str | None = None,
) -> dict[str, object]:
    if from_state not in FROM_STATES:
        raise ValidationError(
            f"hand_complete accepts {sorted(FROM_STATES)} as source states, "
            f"got {from_state!r}."
        )
    return apply_transition(
        store,
        target_id,
        from_state=from_state,
        to_state=TO_STATE,
        operation=OPERATION,
        actor=actor,
        reason=reason,
        deactivate=True,
    )

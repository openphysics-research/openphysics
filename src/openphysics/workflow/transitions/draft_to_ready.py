"""Transition ``draft → ready``.

User marks a drafted target ready for dispatch (or wizard commit promotes
a fresh row). The orchestrator's brief-dispatch loop picks targets in
``ready`` and advances them to ``inflight``.

This edge carries two policies the generic applier offers opt-in: it
refuses a target with no deliverables (nothing to produce is not
dispatchable) and it focuses the target (sets ``active``) in the same
press, so readying a target adds it to the dispatch set without a second
step.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...common import Actor
from ._apply import apply_transition

if TYPE_CHECKING:
    from ...store import OpenPhysicsStore


FROM_STATE = "draft"
TO_STATE = "ready"
OPERATION = "draft_to_ready"


def apply(
    store: "OpenPhysicsStore",
    target_id: str,
    *,
    actor: Actor = "human",
    reason: str | None = None,
) -> dict[str, object]:
    return apply_transition(
        store,
        target_id,
        from_state=FROM_STATE,
        to_state=TO_STATE,
        operation=OPERATION,
        actor=actor,
        reason=reason,
        activate=True,
        require_deliverables=True,
    )

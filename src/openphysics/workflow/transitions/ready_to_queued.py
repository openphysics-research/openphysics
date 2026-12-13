"""Transition ``ready → queued``.

Daemon-side reconciliation when an *active* target is picked up at the
orchestrator's ``workflow.get_status`` (the dispatch queue snapshot). ``queued``
is a derived signal, so ``actor='system'`` — the human sets ``active``, the
daemon derives ``queued`` from it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...common import Actor
from ._apply import apply_transition

if TYPE_CHECKING:
    from ...store import OpenPhysicsStore


FROM_STATE = "ready"
TO_STATE = "queued"
OPERATION = "ready_to_queued"


def apply(
    store: "OpenPhysicsStore",
    target_id: str,
    *,
    actor: Actor = "system",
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
    )

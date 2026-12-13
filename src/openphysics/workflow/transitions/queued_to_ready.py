"""Transition ``queued → ready`` (un-queue).

Daemon-side reconciliation when a target that was queued is no longer active at
the orchestrator's ``workflow.get_status`` (the human deactivated it before a
brief dispatched). Keeps the ``queued`` pill truthful; ``actor='system'``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...common import Actor
from ._apply import apply_transition

if TYPE_CHECKING:
    from ...store import OpenPhysicsStore


FROM_STATE = "queued"
TO_STATE = "ready"
OPERATION = "queued_to_ready"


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

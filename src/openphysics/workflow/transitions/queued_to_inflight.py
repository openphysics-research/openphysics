"""Transition ``queued → inflight``.

Daemon-side reconciliation when a brief naming the target is created
(``comm.write_brief``). The dispatch producer that drives the lifecycle into
``inflight``; ``actor='system'`` because the daemon derives it from the
brief-creation event rather than the agent requesting it explicitly.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...common import Actor
from ._apply import apply_transition

if TYPE_CHECKING:
    from ...store import OpenPhysicsStore


FROM_STATE = "queued"
TO_STATE = "inflight"
OPERATION = "queued_to_inflight"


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

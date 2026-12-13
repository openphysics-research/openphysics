"""Transition ``blocked → completed``.

Not a daemon verdict and not agent-requestable: a completion reached only through
the recorded acceptance tools (``accept_incomplete_report`` for a
non-blocking incomplete report from a non-inflight state; ``accept_blocked`` — the
human/dashboard confirm action — for a ``blocked`` target). Those callers invoke
this module's ``apply`` directly, so ``SYSTEM_OWNED_EDGES`` membership only keeps the
edge off the generic ``target.transition`` surface. ``deactivate=True`` clears the
dashboard-focus flag, matching ``inflight → completed``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...common import Actor
from ._apply import apply_transition

if TYPE_CHECKING:
    from ...store import OpenPhysicsStore


FROM_STATE = "blocked"
TO_STATE = "completed"
OPERATION = "blocked_to_completed"


def apply(
    store: "OpenPhysicsStore",
    target_id: str,
    *,
    actor: Actor = "agent",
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
        deactivate=True,
    )

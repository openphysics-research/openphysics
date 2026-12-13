"""Transition ``inflight → blocked``.

Daemon-side decision after a SubagentStop observation when the brief's closing
``comm.write_report`` row is marked ``blocked`` (a hard blocker, or the
mechanical round-cap-exhaustion marker) and no further open briefs remain.
``actor='system'`` because the daemon owns the verdict; the resulting target
raises an attention-inbox item to resolve or re-dispatch.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...common import Actor
from ._apply import apply_transition

if TYPE_CHECKING:
    from ...store import OpenPhysicsStore


FROM_STATE = "inflight"
TO_STATE = "blocked"
OPERATION = "inflight_to_blocked"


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

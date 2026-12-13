"""Transition ``inflight → completed``.

Daemon-side decision after a SubagentStop observation when the brief's
closing ``comm.write_report`` row has landed (a *complete* report), no
further open briefs remain for the target, and the review gate passes
(``service._completion_conditions``): the closing report is the loop's
**critic's** — grounded in the role's ``reviews`` declaration, so a subagent
never self-certifies — and every product the current revision produced
carries a counting judgment that clears ``verdict_threshold``, the target
completion among them. ``actor='system'`` because the daemon owns the verdict
(harness hook notifies, daemon validates and decides). A *blocked* closing
report routes to ``inflight → blocked`` instead.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...common import Actor
from ._apply import apply_transition

if TYPE_CHECKING:
    from ...store import OpenPhysicsStore


FROM_STATE = "inflight"
TO_STATE = "completed"
OPERATION = "inflight_to_completed"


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
        deactivate=True,
    )

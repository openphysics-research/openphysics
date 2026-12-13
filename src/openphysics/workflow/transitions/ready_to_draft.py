"""Transition ``ready → draft`` (user edit).

User opens a ready target for editing in the dashboard target form. The
target falls back to ``draft`` until the user re-marks it ready.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...common import Actor
from ._apply import apply_transition

if TYPE_CHECKING:
    from ...store import OpenPhysicsStore


FROM_STATE = "ready"
TO_STATE = "draft"
OPERATION = "ready_to_draft"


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
    )

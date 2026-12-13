"""Transition ``blocked | completed → ready`` continuing the same target-revision.

The continuation of a target that has stopped. Out of ``blocked``: the blocker
was an answer the loop was waiting on — a planning question, a round budget, an
environment failure — rather than a defect in the target. Out of ``completed``:
the plan stands and the user wants more of it — a review pass, another round.
Either way the target's definition is untouched, so the revision the loop is
already running continues: every brief, report, and judgment stays linked and
``dispatch_state`` derives the next dispatch from them.

``operation="resume"`` names it in the audit trail, distinct from the
``reready_on_edit`` row a bumping content edit writes over the same edges.
Like ``hand_complete``, this module is parameterized by the source state (two
legal sources, one operation), so it is registered in neither
``_TRANSITION_MODULES`` nor ``_MODULE_BY_EDGE``; ``BackendService.resume_target``
calls :func:`apply` directly.

Resume rejoins the target to the active set (the ``draft → ready`` symmetry) and,
from ``completed``, retires the target's confirm-done ack. It also records the
report it answered, ``answered_report_id``, as a companion audit row inside its
own transaction: that report stays the loop's closing report, and the
surfaces that read it as standing need to know it has been routed. The caller
names the report — ``BackendService.resume_target`` passes the loop's closing
report, the read every other reader of the loop takes — and ``None`` records
nothing. The dashboard's ``POST /target/{id}/resume`` commits it, and an
agent's ``target.resume`` under the effective ``workflow.auto_target``, with
the ``reason`` recorded. Nothing is superseded, so no revision bump and no bump
guard.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...common import Actor
from ...errors import ValidationError
from ._apply import apply_transition

if TYPE_CHECKING:
    from ...store import OpenPhysicsStore


FROM_STATES = frozenset({"blocked", "completed"})
TO_STATE = "ready"
OPERATION = "resume"


def apply(
    store: "OpenPhysicsStore",
    target_id: str,
    *,
    from_state: str,
    actor: Actor = "human",
    reason: str | None = None,
    answered_report_id: str | None,
) -> dict[str, object]:
    if from_state not in FROM_STATES:
        raise ValidationError(
            f"resume accepts {sorted(FROM_STATES)} as source states, "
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
        activate=True,
        answered_report_id=answered_report_id,
    )

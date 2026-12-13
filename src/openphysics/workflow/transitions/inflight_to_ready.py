"""Transition ``inflight → ready`` (the failed-dispatch declaration).

Committed when the user or the orchestrator concludes the dispatch is dead — a
lost session, a killed subagent, an envelope that never arrived — and the target
needs re-dispatching. It resets the dispatch and leaves the revision alone: a
failed dispatch re-uses its brief, since ``comm.get_brief`` is built for repeat
reads and the active-brief binding keys on the subagent session, so a fresh
subagent spawned against the same ``brief_id`` binds cleanly.

When the current revision produced **no work**, the same write marks the
revision's open brief **abandoned**: the row survives verbatim as the record of
what the failed dispatch was told, the slot accepts a corrected brief as a fresh
row, and every loop derivation skips the abandoned lineage. With produced work
standing, nothing is abandoned — the brief stays frozen and the loop continues
by re-use or the next round.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...common import Actor
from ._apply import apply_transition

if TYPE_CHECKING:
    from ...store import OpenPhysicsStore
    from ...store.targets import RoleSetFilter


FROM_STATE = "inflight"
TO_STATE = "ready"
OPERATION = "inflight_to_ready"
# The dispatcher forwards the Analyst exemption to this module only: it is the
# one edge whose write consults the produced-work predicate, and that predicate
# is role-aware (an Analyst's own rows are not the target's deliverables).
WANTS_IGNORE_ROLE_SETS = True


def apply(
    store: "OpenPhysicsStore",
    target_id: str,
    *,
    actor: Actor = "system",
    reason: str | None = None,
    ignore_role_sets: RoleSetFilter = frozenset(),
) -> dict[str, object]:
    return apply_transition(
        store,
        target_id,
        from_state=FROM_STATE,
        to_state=TO_STATE,
        operation=OPERATION,
        actor=actor,
        reason=reason,
        abandon_workless_brief=True,
        ignore_role_sets=ignore_role_sets,
    )

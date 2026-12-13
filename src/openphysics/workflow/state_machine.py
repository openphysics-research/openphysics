"""Target-lifecycle transition graph + invariants.

Single source of truth for the six target states and their transition
graph, consumed by the store's transition surfaces, the dashboard, and
the startup audit. Validates transitions against the frozen registry;
raises :class:`InvalidTransition` (a :class:`ValidationError` subclass so
existing error-handling paths catch it) on disallowed transitions and
returns ``None`` on success.

The per-target lifecycle has six states with a fixed 17-edge
transition graph: forward dispatch (draft → ready → queued → inflight),
the terminal verdict pair (inflight → blocked | completed) decided from
the closing report, the revert and un-queue edges, the two continuation
edges into ``ready`` out of ``blocked``/``completed`` (reached through
``resume`` or the re-ready a bumping content edit applies), the
re-approval demotion edges (ready/queued/blocked/completed → draft,
written only by the edit machinery), the acceptance-completion
edges (ready/queued/blocked → completed) reached only through the recorded
acceptance tools (accept_incomplete_report / accept_blocked) and the
mark-completed action, plus draft → completed, which the mark-completed action
needs (the other four source states already have a completion edge).

Daemon startup audits the targets table for stuck/unreachable state via
:func:`audit_startup`, per the failure-mode entry
("State machine deadlock (target stuck in `awaiting` with no path forward)
→ transition graph audited at startup; daemon refuses unreachable states").
"""

from __future__ import annotations

import sqlite3
from typing import Final, Iterable

from .._vocab_literals import TargetState
from ..errors import ValidationError
from ..vocab import TARGET_STATE


TARGET_STATES: Final[tuple[TargetState, ...]] = TARGET_STATE.members


TARGET_TRANSITIONS: Final[frozenset[tuple[TargetState, TargetState]]] = frozenset(
    {
        # Forward dispatch: a drafted target is readied, queued when active and
        # picked up at the orchestrator's get_status, then inflight when a brief
        # names it.
        ("draft", "ready"),
        ("ready", "queued"),
        ("queued", "inflight"),
        # Terminal verdicts, decided from the closing report on subagent stop.
        ("inflight", "completed"),
        ("inflight", "blocked"),
        # Reverts: un-queue a deactivated target, reset a failed dispatch.
        ("queued", "ready"),
        ("inflight", "ready"),
        # Continuation into `ready` out of a settled state. Not requestable:
        # reached through `resume` (the same-revision continuation) or as the
        # re-ready a bumping content edit applies (`reready_on_edit`).
        ("blocked", "ready"),
        ("completed", "ready"),
        # Re-approval demotion. `ready → draft` is the dashboard's demote; the
        # other three are written only by a workless agent content edit made
        # while the effective workflow.auto_target is off (`demote_on_edit`).
        # None of the three is requestable.
        ("ready", "draft"),
        ("queued", "draft"),
        ("blocked", "draft"),
        ("completed", "draft"),
        # Acceptance-completion: a recorded completion of a non-inflight
        # target's result (accept_incomplete_report from ready/queued;
        # accept_blocked from blocked). SYSTEM_OWNED (not bare
        # target.transition-requestable); the tools call apply() directly.
        ("ready", "completed"),
        ("queued", "completed"),
        ("blocked", "completed"),
        # Hand-complete: the mark-completed action declares a target finished
        # from any state — the human's, and an agent's target.complete under
        # the effective workflow.auto_target. The other four source states
        # reach `completed` through the edges above; `draft` had none.
        ("draft", "completed"),
    }
)


class InvalidTransition(ValidationError):
    """Raised when a requested state transition is not in the transition graph."""


def validate_target_transition(current: TargetState, candidate: TargetState) -> None:
    """Raise :class:`InvalidTransition` if ``current → candidate`` is not allowed."""
    if current not in TARGET_STATES:
        raise InvalidTransition(f"unknown target state: {current!r}")
    if candidate not in TARGET_STATES:
        raise InvalidTransition(f"unknown target state: {candidate!r}")
    if (current, candidate) not in TARGET_TRANSITIONS:
        raise InvalidTransition(
            f"target transition {current!r} → {candidate!r} is not in the transition graph; "
            f"allowed transitions: {sorted(TARGET_TRANSITIONS)}"
        )


def audit_startup(conn: sqlite3.Connection) -> None:
    """Walk every target row; raise on stuck/unreachable state.

    Asserts every ``targets.state`` value belongs to :data:`TARGET_STATES`.
    Lone non-membership signals schema drift or a state value the
    transition graph cannot reach; the daemon refuses to start.
    """
    rows: Iterable[sqlite3.Row] = conn.execute(
        "SELECT id, state FROM targets"
    ).fetchall()
    bad = [(row["id"], row["state"]) for row in rows if row["state"] not in TARGET_STATES]
    if bad:
        raise InvalidTransition(
            f"targets table contains state values outside the transition graph: {bad}; "
            f"allowed states: {TARGET_STATES}"
        )

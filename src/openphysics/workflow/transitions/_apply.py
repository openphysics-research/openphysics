"""Shared transition-apply helper.

Per-transition modules delegate the atomic write here so each module file
contains only its declarative ``from_state`` / ``to_state`` / ``operation``
constants plus a one-line ``apply`` shim. Keeps the per-module surface to
the one-module-per-transition split without duplicating
the SQL.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...common import Actor, utc_now
from ...errors import NotFoundError, ValidationError
from ...store.changelog import RESUME_ANSWERED_FIELD
from ..state_machine import InvalidTransition, validate_target_transition
from ..state_machine import TargetState

if TYPE_CHECKING:
    from ...store import OpenPhysicsStore
    from ...store.targets import RoleSetFilter


def missing_deliverables_message(label: str) -> str:
    """The refusal a target with nothing to produce earns on its way to
    ``ready``.

    One definition, because two surfaces enforce the same rule: the
    ``draft → ready`` edge below, and ``POST /target/create`` when its payload
    asks for a ``ready`` target outright.
    """
    return (
        f"Cannot ready target {label!r}: it has no deliverables. "
        "Add at least one deliverable before readying it for dispatch."
    )


def apply_transition(
    store: "OpenPhysicsStore",
    target_id: str,
    *,
    from_state: TargetState,
    to_state: TargetState,
    operation: str,
    actor: Actor,
    reason: str | None = None,
    activate: bool = False,
    deactivate: bool = False,
    require_deliverables: bool = False,
    abandon_workless_brief: bool = False,
    answered_report_id: str | None = None,
    ignore_role_sets: RoleSetFilter = frozenset(),
) -> dict[str, object]:
    """Atomically transition ``target_id`` from ``from_state`` to ``to_state``.

    The module's declared ``from_state`` must equal the row's current
    state. Two distinct legal edges can share a ``to_state`` (for
    example ``draft → ready`` and ``inflight → ready``), so if a caller
    selects the wrong transition module the helper would otherwise
    silently write the wrong ``operation`` value to ``change_log``.
    Requiring ``current_state == from_state`` makes one module per
    transition load-bearing rather than advisory.

    Two opt-in edge policies (both default off, so only the edge that
    asks for them pays):

    * ``require_deliverables`` — refuse the edge when the target has no
      deliverables. A target with nothing to produce is not dispatchable,
      so ``draft → ready`` gates on it.
    * ``activate`` — also set the dashboard ``active`` flag in the same
      transaction, so readying a target adds it to the focus/dispatch set
      without a second step. ``draft → ready`` and ``resume`` opt in.
    * ``deactivate`` — clear the ``active`` flag in the same transaction.
      ``active`` gates dispatch, so a target reaching ``completed`` leaves
      the active set with no manual toggle.

    * ``abandon_workless_brief`` — when the current revision has produced no
      work, mark its open brief abandoned in this same transaction. Only the
      failed-dispatch revert opts in; ``ignore_role_sets`` carries the
      Analyst exemption the produced-work predicate takes.
    * ``answered_report_id`` — write a companion audit row naming this report
      as the one the transition answered. Only ``resume`` passes one: the
      surfaces that read a closing report as standing need to know which
      report the resume settled, and identity is the only thing that
      separates it from one written in the same second. Which report that is
      — the loop's closing report — is the caller's to decide; ``None``
      records nothing.

    No transition bumps the target-revision epoch. A bump rides exactly one
    event — a substantive content edit landing on a revision that has
    produced work — and the store's edit path writes it
    (the data-model contract's target ``revision`` column). A target leaving
    ``completed`` clears its ``target_completed`` confirm-done ack here, in
    the same write, so the next completion re-raises the gate.
    """
    store._require_initialized()
    store._validate_actor(actor)
    validate_target_transition(from_state, to_state)
    now = utc_now()
    # The edge is re-checked below against the row read inside this
    # transaction, which is what makes the check race-proof — and what makes
    # ``InvalidTransition`` here the ordinary "the row moved" outcome rather
    # than a storage failure. Dispatch-flow callers fire as side effects of a
    # read or an unrelated write and race each other across processes, so the
    # refusal is declared expected: it still propagates, and the caller still
    # decides what it means.
    with store._write_transaction(expected=(InvalidTransition,)) as conn:
        row = conn.execute(
            "SELECT id, label, state, active, revision, deliverables "
            "FROM targets WHERE id = ?",
            (target_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"Target not found: {target_id}")
        current_state = row["state"]
        if current_state != from_state:
            raise InvalidTransition(
                f"Transition {operation!r} requires current_state="
                f"{from_state!r}, got {current_state!r}."
            )
        if require_deliverables and not store._load_json_string_list(row["deliverables"]):
            raise ValidationError(missing_deliverables_message(row["label"]))
        conn.execute(
            "UPDATE targets SET state = ?, last_modified_at = ? WHERE id = ?",
            (to_state, now, target_id),
        )
        store._log_target_change(
            conn,
            target_kind="target",
            target_id=target_id,
            target_label_snapshot=row["label"],
            operation=operation,
            actor=actor,
            field="state",
            old_value=current_state,
            new_value=to_state,
            reason=reason,
            created_at=now,
        )
        # The dispatch is declared dead. When the revision produced nothing, the
        # brief it was dispatched on describes a run that never happened — the
        # slot must be free for a corrected brief. Decided and written inside
        # this transaction, so a report landing concurrently cannot race the
        # decision: it either commits first (work exists, nothing is abandoned)
        # or arrives on lineage already marked absent.
        if abandon_workless_brief and not store._target_has_current_revision_work(
            conn, target_id, int(row["revision"]), ignore_role_sets
        ):
            store.abandon_open_briefs_in_conn(
                conn,
                target_id,
                actor=actor,
                reason=reason or f"dispatch declared failed ({operation})",
                now=now,
            )
        # What this resume answers. Recorded rather than inferred: the resume's
        # audit row and the report live in different tables and both stamp
        # ``created_at`` to the second, so no comparison of the two can tell a
        # report the resume settled from one the loop wrote a moment after it —
        # and reading the second case as answered drops a live blocker.
        if answered_report_id is not None:
            store._log_target_change(
                conn,
                target_kind="target",
                target_id=target_id,
                target_label_snapshot=row["label"],
                operation=operation,
                actor=actor,
                field=RESUME_ANSWERED_FIELD,
                old_value=None,
                new_value=str(answered_report_id),
                reason=reason,
                created_at=now,
            )
        # A confirm-done ack is keyed to the target, not to one completion
        # instance, so leaving ``completed`` retires it: the next completion
        # must re-raise the gate rather than inherit the old sign-off. Same
        # write as the state row — the ack and the state it describes never
        # disagree.
        if from_state == "completed":
            store._unack_attention_item_in_conn(conn, f"target_completed:{target_id}")
        # Readying a target is the signal that you want it worked, so the same
        # edge focuses it (adds it to the active dispatch set) — no second step.
        # Skipped when already active; the single revision bump below covers both
        # writes, so one ``targets_changed`` fires for the combined action.
        if activate and not row["active"]:
            conn.execute(
                "UPDATE targets SET active = 1, last_modified_at = ? WHERE id = ?",
                (now, target_id),
            )
            store._log_target_change(
                conn,
                target_kind="target",
                target_id=target_id,
                target_label_snapshot=row["label"],
                operation="update",
                actor=actor,
                field="active",
                old_value=str(row["active"]),
                new_value="1",
                reason=reason,
                created_at=now,
            )
        if deactivate and row["active"]:
            conn.execute(
                "UPDATE targets SET active = 0, last_modified_at = ? WHERE id = ?",
                (now, target_id),
            )
            store._log_target_change(
                conn,
                target_kind="target",
                target_id=target_id,
                target_label_snapshot=row["label"],
                operation="update",
                actor=actor,
                field="active",
                old_value=str(row["active"]),
                new_value="0",
                reason=reason,
                created_at=now,
            )
        store._bump_revision_in_conn(conn, "targets", actor=actor)
    return store.target_get(target_id)

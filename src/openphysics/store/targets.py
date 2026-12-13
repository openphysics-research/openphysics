"""Workflow targets table operations.

Adds the `targets` table surface (`target_create`, `target_propose`,
`target_update`, `target_get`, `list_targets`).  Target-lifecycle
events fold into `change_log` via `_log_target_change`.

`target_create` is the user-vetted creation path behind the dashboard,
the wizard and the CLI (writes `state=draft` by default; a caller wanting
a dispatchable target passes `state='ready'`).  `target_propose` is the
mid-project Assistant-driven path (writes `state=draft`, `active=false`).

A new target's `make_plan_if_none_present` follows the project's
`workflow.make_plan_if_none_present` unless the caller names it.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any, Callable, Mapping, Sequence

from ..common import Actor, utc_now
from ..errors import ConflictError, NotFoundError, StagedEditRefused, ValidationError
from ..vocab import TARGET_STATE, TARGET_TYPE
from ..workflow.state_machine import validate_target_transition
from ._internal import (
    EDIT_TOKEN_NOT_TEXT,
    STAGED_TARGET_ACCEPT_UNNAMED,
    STAGED_TARGET_EDIT_CHANGED,
    staged_edit_token,
)
from .communications import abandoned_lineage_exclusion


RoleSetFilter = frozenset[str] | Callable[[sqlite3.Connection, str], bool]


_TARGET_TYPES = frozenset(TARGET_TYPE.members)
_TARGET_STATES = frozenset(TARGET_STATE.members)
_TARGET_UPDATABLE_FIELDS = frozenset(
    {
        "label",
        "type",
        "deliverables",
        "suggested_stages",
        "suggested_nodes",
        "suggested_artifacts",
        "one_off_instructions",
        "make_plan_if_none_present",
        "active",
        "dependencies",
    }
)
_TARGET_JSON_LIST_FIELDS = frozenset(
    {
        "deliverables",
        "suggested_stages",
        "suggested_nodes",
        "suggested_artifacts",
        "one_off_instructions",
        "dependencies",
    }
)
# Editing any of these is a substantive redefinition of the target and bumps
# the target-revision (starting a fresh loop / round-counting / working dir)
# when the current revision has work to supersede. In the set:
# `label` is cosmetic (the working dirs
# ride the rename-stable `<hexid>` segment), `active` is dashboard-only, and
# `type` / `suggested_nodes` / `suggested_artifacts` / `dependencies` /
# `make_plan_if_none_present` adjust priority, hints, or ordering rather than
# the produced work.
_TARGET_CONTENT_FIELDS = frozenset(
    {
        "deliverables",
        "suggested_stages",
        "one_off_instructions",
    }
)
# States a settled target sits in. A bumping content edit lands here as a
# re-ready in the same write: the fresh revision exists to be worked.
_TARGET_SETTLED_STATES = frozenset({"blocked", "completed"})
# Internal target id shape (`_normalize_optional_identifier(prefix="target")` →
# ``target-<uuid4 hex[:16]>``). Used to tell an id reference from a label.
_TARGET_ID_RE = re.compile(r"target-[0-9a-f]{16}")


def _role_ignored(roles: RoleSetFilter, conn: sqlite3.Connection, key: str) -> bool:
    return roles(conn, key) if callable(roles) else key in roles


def _target_label_key(value: str) -> str:
    """Normalized uniqueness key for a target label.

    Trims, collapses internal whitespace to a single space, and case-folds, so
    label uniqueness (and label-based lookup) is case- and spacing-insensitive
    while the stored ``label`` keeps its authored form. Distinct from
    ``common.normalize_label`` (an identifier-style canonicalizer for node
    labels), which is too lossy for human-sentence target labels."""
    return re.sub(r"\s+", " ", value.strip()).casefold()


class _TargetsMixin:
    """Targets surface."""

    def target_create(
        self,
        *,
        label: str,
        type: str = "essential",
        deliverables: Sequence[str] | None = None,
        suggested_stages: Sequence[str] | None = None,
        suggested_nodes: Sequence[str] | None = None,
        suggested_artifacts: Sequence[str] | None = None,
        one_off_instructions: Sequence[str] | None = None,
        make_plan_if_none_present: bool | None = None,
        state: str = "draft",
        active: bool = False,
        dependencies: Sequence[str] | None = None,
        actor: Actor = "human",
        target_id: str | None = None,
    ) -> dict[str, Any]:
        """User-vetted creation path; writes state='draft' unless the caller
        names `state='ready'`."""
        return self._target_insert(
            label=label,
            type=type,
            deliverables=deliverables,
            suggested_stages=suggested_stages,
            suggested_nodes=suggested_nodes,
            suggested_artifacts=suggested_artifacts,
            one_off_instructions=one_off_instructions,
            make_plan_if_none_present=make_plan_if_none_present,
            state=state,
            active=active,
            dependencies=dependencies,
            actor=actor,
            target_id=target_id,
            operation="create",
        )

    def target_propose(
        self,
        *,
        label: str,
        type: str = "essential",
        deliverables: Sequence[str] | None = None,
        suggested_stages: Sequence[str] | None = None,
        suggested_nodes: Sequence[str] | None = None,
        suggested_artifacts: Sequence[str] | None = None,
        one_off_instructions: Sequence[str] | None = None,
        make_plan_if_none_present: bool | None = None,
        dependencies: Sequence[str] | None = None,
        actor: Actor = "agent",
        target_id: str | None = None,
    ) -> dict[str, Any]:
        """Mid-project Assistant-driven target proposal.

        Always writes `state='draft', active=False`; user promotes by
        running the relevant per-transition module
        (``openphysics.workflow.transitions``) for the draft → ready edge.
        """
        return self._target_insert(
            label=label,
            type=type,
            deliverables=deliverables,
            suggested_stages=suggested_stages,
            suggested_nodes=suggested_nodes,
            suggested_artifacts=suggested_artifacts,
            one_off_instructions=one_off_instructions,
            make_plan_if_none_present=make_plan_if_none_present,
            state="draft",
            active=False,
            dependencies=dependencies,
            actor=actor,
            target_id=target_id,
            operation="propose",
        )

    def target_update(
        self,
        target_id: str,
        *,
        actor: Actor = "human",
        ignore_role_sets: RoleSetFilter = frozenset(),
        stage_when_gated: bool = False,
        **changes: Any,
    ) -> dict[str, Any]:
        """Apply a partial update; each changed field is logged separately.

        One transaction carries the whole sequence — read, classify, write,
        ``change_log``, revision bump, and the row read back — so the row the
        caller receives is the row the write produced.

        ``stage_when_gated`` routes an edit the gate classifies as ``"stage"``
        (:meth:`target_update_gate`) to the target's ``pending_edit`` instead of
        applying it, and marks the returned row ``staged_pending_edit``. The
        classification and the write it selects share the transaction, so a brief
        landing mid-call cannot let an edit through the gate it opened. Which
        actors gate is the service's call (:meth:`BackendService.target_update`);
        the store applies the mechanics.
        """
        self._require_initialized()
        if not target_id:
            raise ValidationError("target_id must be provided.")
        unknown = set(changes) - _TARGET_UPDATABLE_FIELDS
        if unknown:
            raise ValidationError(
                f"Unknown target fields: {sorted(unknown)}; "
                f"updatable fields are {sorted(_TARGET_UPDATABLE_FIELDS)}."
            )
        if not changes:
            return self.target_get(target_id)
        self._validate_actor(actor)
        now = utc_now()
        with self._write_transaction() as conn:
            existing = self._fetch_target_row(conn, target_id)
            if existing is None:
                raise NotFoundError(f"Target not found: {target_id}")
            gate = (
                self._target_update_gate_in_conn(
                    conn,
                    existing,
                    changes=changes,
                    ignore_role_sets=ignore_role_sets,
                )
                if stage_when_gated
                else "apply"
            )
            if gate == "refuse":
                # P-A17's gated-path string; the direct/accept path meets the
                # same condition through ``_require_in_place_bump_allowed``.
                raise ConflictError(
                    f"Target {existing['label']!r} has a dispatch in motion "
                    f"({existing['state']}) — a subagent may be working the "
                    "current revision, so a content edit cannot be recorded "
                    "against it. Wait for the loop to report."
                )
            staged = gate == "stage"
            if staged:
                self._stage_pending_edit_in_conn(
                    conn, existing, fields=changes, actor=actor, now=now
                )
                content_changed, revision_warning = False, None
            else:
                content_changed, revision_warning = self._target_update_in_conn(
                    conn,
                    target_id,
                    actor=actor,
                    changes=changes,
                    now=now,
                    ignore_role_sets=ignore_role_sets,
                )
            result = self._target_row_to_dict(
                conn, self._fetch_target_row(conn, target_id)
            )
        if staged:
            result["staged_pending_edit"] = True
            return result
        if revision_warning is not None:
            result["revision_warning"] = revision_warning
        # Transient policy signals for the service layer (a workless agent edit
        # with the effective workflow.auto_target off demotes the target);
        # popped before reaching any client payload. The disposition travels
        # rather than being re-derived, so the two cannot drift.
        result["_content_changed"] = content_changed
        result["_gate"] = gate
        return result

    def _target_update_in_conn(
        self,
        conn: sqlite3.Connection,
        target_id: str,
        *,
        actor: Actor,
        changes: Mapping[str, Any],
        now: str,
        ignore_role_sets: RoleSetFilter = frozenset(),
    ) -> tuple[bool, str | None]:
        """Apply ``target_update`` semantics inside the caller's transaction.

        Keeping this operation connection-scoped lets pending-edit acceptance
        apply and clear one exact staged patch atomically. Public callers still
        use :meth:`target_update`, which owns its transaction and result shaping.
        """
        existing = self._fetch_target_row(conn, target_id)
        if existing is None:
            raise NotFoundError(f"Target not found: {target_id}")
        normalized = {
            field: self._normalize_target_field(field, raw)
            for field, raw in changes.items()
        }
        label_snapshot = normalized.get("label", existing["label"])
        bumped = False
        content_changed = False
        for field, new_value in normalized.items():
            old_value = existing[field]
            if field == "dependencies":
                new_value = self._resolve_target_dependencies(
                    conn,
                    new_value,
                    owner_id=target_id,
                    owner_label_key=_target_label_key(existing["label"]),
                )
            column_value = self._target_column_value(field, new_value)
            if column_value == old_value:
                continue
            logged_old, logged_new = old_value, column_value
            if field == "dependencies":
                # Dependencies are stored as ids; the audit trail names targets
                # by label, as a node's dependency edit does.
                logged_old = json.dumps(
                    self._target_dependency_labels(
                        conn, self._load_json_string_list(old_value)
                    )
                )
                logged_new = json.dumps(
                    self._target_dependency_labels(conn, new_value)
                )
            if field == "label":
                # `label` carries a derived `label_key`; keep them in lockstep
                # and reject a rename that collides with another live target.
                new_key = _target_label_key(column_value)
                if new_key != _target_label_key(existing["label"]):
                    self._require_label_available(conn, new_key, exclude_id=target_id)
                conn.execute(
                    "UPDATE targets SET label = ?, label_key = ?, "
                    "last_modified_at = ? WHERE id = ?",
                    (column_value, new_key, now, target_id),
                )
            else:
                conn.execute(
                    f"UPDATE targets SET {field} = ?, last_modified_at = ? WHERE id = ?",
                    (column_value, now, target_id),
                )
            self._log_target_change(
                conn,
                target_kind="target",
                target_id=target_id,
                target_label_snapshot=label_snapshot,
                operation="update",
                actor=actor,
                field=field,
                old_value=str(logged_old) if logged_old is not None else None,
                new_value=str(logged_new) if logged_new is not None else None,
                created_at=now,
            )
            bumped = True
            if self._field_is_substantive_change(existing, field, new_value):
                content_changed = True
        # A dispatch in motion refuses every substantive edit, whatever the
        # revision has produced: a bump would supersede the revision under a
        # running subagent, and a bump-less edit would desync the brief that
        # subagent reads. Checked before the work test, so a fresh dispatch
        # that has produced nothing yet is guarded too, and on this method —
        # the one path a direct agent edit, a direct human edit, and an
        # accepted staged edit all apply through.
        if content_changed:
            self._require_in_place_bump_allowed(conn, existing, ignore_role_sets)
        # A substantive content edit supersedes produced work, so it bumps
        # the target-revision (the next dispatch starts a fresh loop with a
        # fresh working directory) — but only when the current revision has
        # work to supersede. A no-work edit applies in place: the revision
        # already isolates any prior loop's artifacts.
        new_revision = int(existing["revision"])
        revision_warning: str | None = None
        if content_changed and self._target_has_current_revision_work(
            conn, target_id, new_revision, ignore_role_sets
        ):
            self._require_revision_bumpable(conn, target_id)
            # Inventoried before the bump — the summary reads the revision
            # column, and it is the outgoing revision's work being superseded.
            stranded = self.stranded_work_summary_in_conn(conn, target_id)
            new_revision += 1
            conn.execute(
                "UPDATE targets SET revision = ? WHERE id = ?",
                (new_revision, target_id),
            )
            self._log_target_change(
                conn,
                target_kind="target",
                target_id=target_id,
                target_label_snapshot=label_snapshot,
                operation="bump_revision",
                actor=actor,
                field="revision",
                old_value=str(existing["revision"]),
                new_value=str(new_revision),
                created_at=now,
            )
            # Names the superseded work or says nothing: a category list with
            # no items is not actionable, and the bump itself already shows on
            # the row.
            revision_warning = (
                # The warning of a bump, the target named by its label.
                f"Content edit bumped target {label_snapshot!r} to revision "
                f"{new_revision}. Superseded now: {stranded}."
                if stranded
                else None
            )
            # A bumping edit on a settled target re-readies it in the same
            # write: the fresh revision is there to be worked, and leaving the
            # target `blocked`/`completed` would strand it at a revision no
            # dispatch can reach. Bump and re-ready are never separable.
            self._reready_on_edit_in_conn(
                conn,
                existing,
                label_snapshot=label_snapshot,
                actor=actor,
                now=now,
            )
            bumped = True
        if bumped:
            self._bump_revision_in_conn(conn, "targets", actor=actor)
        return content_changed, revision_warning

    def _dispatch_in_motion(
        self,
        conn: sqlite3.Connection,
        existing: sqlite3.Row,
        ignore_role_sets: RoleSetFilter = frozenset(),
    ) -> bool:
        """Whether a subagent may be working the target's current revision.

        One shape: an open brief for the current revision on an ``inflight`` or
        ``queued`` target. ``inflight`` is entered on a brief write, but a round
        whose reports are all in and whose next brief is not yet written is
        ``inflight`` with nothing running — the window in which the user reads
        both reports and decides to revise — so the state alone does not answer;
        the open brief does. ``queued`` carries one only between the brief
        write and the daemon's reconcile. Every other state has nothing running
        by definition: a ``queued`` target with no open brief is a derived
        signal off ``active``, not a loop.

        Abandoned briefs read as absent (the shared filter), so a declared-dead
        dispatch does not hold the target frozen. ``ignore_role_sets`` carries
        the Analyst exemption: an open Analyst brief asks *about* the target
        rather than working it, so it is not a dispatch in motion — exactly the
        standard opening move, where the Analyst's plan comes back and the
        orchestrator writes it onto a `queued` target.
        """
        if existing["state"] not in ("inflight", "queued"):
            return False
        return self._open_brief_exists_in_conn(
            conn, existing["id"], ignore_role_sets
        )

    def _open_brief_exists_in_conn(
        self,
        conn: sqlite3.Connection,
        target_id: str,
        ignore_role_sets: RoleSetFilter = frozenset(),
    ) -> bool:
        """Whether the target's current revision carries an unreported brief.

        Asks the question of the owner (:meth:`open_revision_briefs`) on the
        caller's transaction, so an abandoned brief is not a dispatch in
        motion. ``ignore_role_sets`` drops the role-sets whose brief is not a
        loop in flight — the Analyst's, per the service's resolution; the store
        holds no role machinery."""
        return any(
            not _role_ignored(ignore_role_sets, conn, brief["role_set"])
            for brief in self.open_revision_briefs(target_id=target_id, conn=conn)
        )

    def _require_in_place_bump_allowed(
        self,
        conn: sqlite3.Connection,
        existing: sqlite3.Row,
        ignore_role_sets: RoleSetFilter = frozenset(),
    ) -> None:
        """Refuse a substantive content edit while a dispatch is in motion.

        A bump would supersede the revision under a running subagent, orphaning
        its work with nothing to tell it; a bump-less edit would desync the brief
        that subagent reads. Neither outcome is acceptable, so the edit is
        refused outright — for every actor. This sits on
        :meth:`_target_update_in_conn`, the one path a direct agent edit, a
        direct human edit, and an accepted staged edit all apply through, and it
        runs before any work-existence test: a dispatch that has produced
        nothing yet is exactly the case a work test would wave through.

        Deliberately NOT on the shared bump guard
        (:meth:`_require_revision_bumpable`): that one governs curation, and the
        failed-dispatch revert out of ``inflight`` must stay open.
        """
        if not self._dispatch_in_motion(conn, existing, ignore_role_sets):
            return
        raise ConflictError(
            f"Target {existing['label']!r} has a dispatch in motion "
            f"({existing['state']}) — a running subagent cannot be superseded "
            "by an in-place edit. Wait for the loop to report."
        )

    def _reready_on_edit_in_conn(
        self,
        conn: sqlite3.Connection,
        existing: sqlite3.Row,
        *,
        label_snapshot: str,
        actor: Actor,
        now: str,
    ) -> None:
        """Re-ready a settled target as part of the bumping edit that landed.

        A ``blocked``/``completed`` target whose content was substantively
        edited moves to ``ready`` and rejoins the active set (the
        ``draft → ready`` symmetry) in the caller's transaction, and a
        ``completed`` target's confirm-done ack retires with it. The transition
        row is written here rather than through a transition module because the
        bump and the state move are one write: separating them is the
        double-bump this model retired."""
        if existing["state"] not in _TARGET_SETTLED_STATES:
            return
        target_id = existing["id"]
        conn.execute(
            "UPDATE targets SET state = 'ready', last_modified_at = ? WHERE id = ?",
            (now, target_id),
        )
        self._log_target_change(
            conn,
            target_kind="target",
            target_id=target_id,
            target_label_snapshot=label_snapshot,
            operation="reready_on_edit",
            actor=actor,
            field="state",
            old_value=existing["state"],
            new_value="ready",
            created_at=now,
        )
        if not existing["active"]:
            conn.execute(
                "UPDATE targets SET active = 1, last_modified_at = ? WHERE id = ?",
                (now, target_id),
            )
            self._log_target_change(
                conn,
                target_kind="target",
                target_id=target_id,
                target_label_snapshot=label_snapshot,
                operation="update",
                actor=actor,
                field="active",
                old_value=str(existing["active"]),
                new_value="1",
                created_at=now,
            )
        if existing["state"] == "completed":
            self._unack_attention_item_in_conn(
                conn, f"target_completed:{target_id}"
            )

    def demote_target_on_edit(
        self, target_id: str, *, actor: Actor = "agent"
    ) -> dict[str, Any]:
        """Apply the ``demote_on_edit`` re-approval demotion and return the row.

        The public entry point for the caller that owns the actor policy (the
        service): the store applies the mechanics. Idempotent on a ``draft``
        target, which has no sign-off left to withdraw."""
        self._require_initialized()
        self._validate_actor(actor)
        now = utc_now()
        with self._write_transaction() as conn:
            existing = self._fetch_target_row(conn, target_id)
            if existing is None:
                raise NotFoundError(f"Target not found: {target_id}")
            self.demote_on_edit_in_conn(
                conn,
                existing,
                label_snapshot=existing["label"],
                actor=actor,
                now=now,
            )
            if existing["state"] != "draft":
                self._bump_revision_in_conn(conn, "targets", actor=actor)
            return self._target_row_to_dict(
                conn, self._fetch_target_row(conn, target_id)
            )

    def demote_on_edit_in_conn(
        self,
        conn: sqlite3.Connection,
        existing: sqlite3.Row,
        *,
        label_snapshot: str,
        actor: Actor,
        now: str,
    ) -> None:
        """Demote a target to ``draft`` for re-approval after a workless edit.

        An agent content edit made while the effective ``workflow.auto_target``
        is off, on a revision with no produced work, applies without a bump;
        the sign-off the target carries predates it, so the target falls back
        to ``draft``, whose gate is the re-sanction surface. Reached from
        ``ready``, ``queued``, and a workless ``blocked``/``completed`` — where
        the edit signals intent to work the target. ``active`` stands: a
        ``draft`` target is inert to the reconcilers either way.

        Written here, not through a transition module: these edges exist only
        for the edit path, so registering them would advertise them as
        requestable."""
        if existing["state"] == "draft":
            return
        target_id = existing["id"]
        validate_target_transition(existing["state"], "draft")
        conn.execute(
            "UPDATE targets SET state = 'draft', last_modified_at = ? WHERE id = ?",
            (now, target_id),
        )
        self._log_target_change(
            conn,
            target_kind="target",
            target_id=target_id,
            target_label_snapshot=label_snapshot,
            operation="demote_on_edit",
            actor=actor,
            field="state",
            old_value=existing["state"],
            new_value="draft",
            created_at=now,
        )
        if existing["state"] == "completed":
            self._unack_attention_item_in_conn(
                conn, f"target_completed:{target_id}"
            )

    def _require_revision_bumpable(
        self, conn: sqlite3.Connection, target_id: str
    ) -> None:
        """Refuse a revision bump that would withdraw curation, done or running.

        A bump clears the approval of every prenode on the target. Two states
        make that destructive:

        * **Curated stable nodes exist.** The bump would retroactively un-approve
          the prenodes those nodes were minted from. Permanent — the refusal
          points at a new target.
        * **Curation is in flight.** An open (unreported) Curator brief plus
          prenodes of the current revision that the Curator may curate: the
          basis the Curator is promoting on right now would vanish underneath
          it. Transient — it clears when the Curator reports.

        Scoped to promoted (non-prenode) nodes, not prenodes: a target carrying
        uncurated drafts would otherwise be permanently un-editable, which is not
        the provenance the rule protects. Completion state is not consulted —
        curation follows completion in practice, so the two coincide, but what
        the bump would strand is the curation, not the state.

        The bump has one site now — the content edit — so this guard has one
        caller. The dispatch-in-motion refusal is a separate, narrower rule and
        lives in :meth:`_require_in_place_bump_allowed`.
        """
        promoted = conn.execute(
            "SELECT 1 FROM nodes WHERE target_id = ? AND status != 'prenode' LIMIT 1",
            (target_id,),
        ).fetchone()
        if promoted is not None:
            # The permanent condition wins when both hold: a wait-for-the-report
            # message would be false advice.
            raise ConflictError(
                "Target has curated stable nodes, so its revision can no longer "
                "be bumped — create a new target if necessary."
            )
        if self._curation_in_flight(conn, target_id):
            raise ConflictError(
                "A Curator dispatch is in flight; wait for its report before "
                "editing this target."
            )

    def _curation_in_flight(
        self, conn: sqlite3.Connection, target_id: str
    ) -> bool:
        """Whether a Curator is mid-promotion on this target's current revision.

        Both halves must hold: an *open* Curator brief (no report references it)
        and at least one prenode the Curator may curate still awaiting
        promotion (``_count_approved_pending_curation_in_conn``). A Curator
        brief with nothing left to promote strands nothing; curatable prenodes
        with no Curator dispatched are the ordinary post-completion state.

        Read here rather than through the service's ``open_brief_role_sets``:
        the store cannot call up a layer, and the guard must read on the
        caller's open write transaction (following
        :meth:`_target_has_current_revision_work`). The open briefs come from the
        owner's question (:meth:`open_revision_briefs`), which leaves an
        abandoned brief out, so an abandoned Curator dispatch does not read as
        curation-in-flight forever — the contract promises this condition is
        transient.
        """
        revision = conn.execute(
            "SELECT revision FROM targets WHERE id = ?", (target_id,)
        ).fetchone()["revision"]
        # A composed staff member's key is `--`-joined, so membership is by
        # segment, not substring ('curator' must not match 'curator_critic').
        curating = any(
            "curator" in str(brief.get("role_set") or "").split("--")
            for brief in self.open_revision_briefs(target_id=target_id, conn=conn)
        )
        if not curating:
            return False
        return bool(
            self._count_approved_pending_curation_in_conn(
                conn, target_id=target_id, revision=revision
            )
        )

    def target_update_gate(
        self,
        target_id: str,
        *,
        ignore_role_sets: RoleSetFilter = frozenset(),
        **changes: Any,
    ) -> str:
        """Classify an update before applying it — the agent-edit policy read.

        ``"refuse"``: a substantive content edit while a dispatch is in motion
        (``inflight``, or ``queued`` with an open current-revision brief) — a
        subagent may be working the revision. ``"stage"``: a substantive content
        edit while the current revision carries produced work to supersede — the
        edit must go through the pending-edit accept. ``"reapprove"``: a
        substantive content edit on a sanctioned target with no produced work —
        it applies without a bump, and the caller demotes for re-approval.
        ``"apply"``: no gate. Read-only; the same normalization + compare as
        :meth:`target_update`, which runs the classification inside its own
        write transaction (``stage_when_gated``)."""
        self._require_initialized()
        unknown = set(changes) - _TARGET_UPDATABLE_FIELDS
        if unknown:
            raise ValidationError(
                f"Unknown target fields: {sorted(unknown)}; "
                f"updatable fields are {sorted(_TARGET_UPDATABLE_FIELDS)}."
            )
        with self._connect() as conn:
            existing = self._fetch_target_row(conn, target_id)
            if existing is None:
                raise NotFoundError(f"Target not found: {target_id}")
            return self._target_update_gate_in_conn(
                conn, existing, changes=changes, ignore_role_sets=ignore_role_sets
            )

    def _target_update_gate_in_conn(
        self,
        conn: sqlite3.Connection,
        existing: sqlite3.Row,
        *,
        changes: Mapping[str, Any],
        ignore_role_sets: RoleSetFilter = frozenset(),
    ) -> str:
        """Classify ``changes`` against ``existing`` on the caller's connection.

        Raises :class:`ConflictError` when the edit is not merely gated but
        refused (:meth:`_require_revision_bumpable`) — staging an edit the user
        could only reject is not a gate, so the classifier fails closed at
        proposal time instead.
        """
        content_changed = any(
            self._field_is_substantive_change(
                existing, field, self._normalize_target_field(field, raw)
            )
            for field, raw in changes.items()
            if field in _TARGET_CONTENT_FIELDS
        )
        if not content_changed:
            return "apply"
        if self._dispatch_in_motion(conn, existing, ignore_role_sets):
            # A subagent may be reading this revision's brief right now, so
            # there is nothing useful to stage either: the accept would meet the
            # same refusal, and the proposal would sit in the user's gate list
            # as an offer that cannot be taken. Refusing at edit time tells the
            # caller now, while it can still wait or escalate.
            return "refuse"
        if self._target_has_current_revision_work(
            conn,
            existing["id"],
            int(existing["revision"]),
            ignore_role_sets,
        ):
            self._require_revision_bumpable(conn, existing["id"])
            return "stage"
        # Workless: the edit applies without a bump, but the sign-off the target
        # carries predates it. A `draft` target carries none to withdraw.
        return "apply" if existing["state"] == "draft" else "reapprove"

    def stage_target_pending_edit(
        self, target_id: str, *, fields: Mapping[str, Any], actor: Actor = "agent"
    ) -> dict[str, Any]:
        """Stage a patch for user review instead of applying it.

        Validates and normalizes ``fields`` exactly as :meth:`target_update`
        would, then stores the normalized patch on the row — one pending edit
        per target; a later staging replaces it. The patch applies only via
        :meth:`resolve_target_pending_edit` with ``accept=True``."""
        self._require_initialized()
        self._validate_actor(actor)
        if not fields:
            raise ValidationError("A pending edit must carry at least one field.")
        unknown = set(fields) - _TARGET_UPDATABLE_FIELDS
        if unknown:
            raise ValidationError(
                f"Unknown target fields: {sorted(unknown)}; "
                f"updatable fields are {sorted(_TARGET_UPDATABLE_FIELDS)}."
            )
        now = utc_now()
        with self._write_transaction() as conn:
            existing = self._fetch_target_row(conn, target_id)
            if existing is None:
                raise NotFoundError(f"Target not found: {target_id}")
            self._stage_pending_edit_in_conn(
                conn, existing, fields=fields, actor=actor, now=now
            )
            return self._target_row_to_dict(
                conn, self._fetch_target_row(conn, target_id)
            )

    def _stage_pending_edit_in_conn(
        self,
        conn: sqlite3.Connection,
        existing: sqlite3.Row,
        *,
        fields: Mapping[str, Any],
        actor: Actor,
        now: str,
    ) -> None:
        """Write ``fields`` to the row's ``pending_edit`` on the caller's connection.

        Connection-scoped so :meth:`target_update` can classify and stage in the
        one transaction. Public callers use :meth:`stage_target_pending_edit`,
        which owns its transaction and result shaping.
        """
        target_id = existing["id"]
        normalized = {
            field: self._normalize_target_field(field, raw)
            for field, raw in fields.items()
        }
        if "dependencies" in normalized:
            normalized["dependencies"] = self._resolve_target_dependencies(
                conn,
                normalized["dependencies"],
                owner_id=target_id,
                owner_label_key=_target_label_key(existing["label"]),
            )
        prior = self._parse_pending_edit(existing["pending_edit"])
        payload = {"fields": normalized, "proposed_at": now, "actor": actor}
        conn.execute(
            "UPDATE targets SET pending_edit = ?, last_modified_at = ? WHERE id = ?",
            (json.dumps(payload, sort_keys=True), now, target_id),
        )
        self._log_target_change(
            conn,
            target_kind="target",
            target_id=target_id,
            target_label_snapshot=existing["label"],
            operation="stage_pending_edit",
            actor=actor,
            field="pending_edit",
            old_value=(", ".join(sorted(prior["fields"])) if prior else None),
            new_value=", ".join(sorted(normalized)),
            created_at=now,
        )
        self._bump_revision_in_conn(conn, "targets", actor=actor)

    def resolve_target_pending_edit(
        self,
        target_id: str,
        *,
        accept: bool,
        actor: Actor = "human",
        ignore_role_sets: RoleSetFilter = frozenset(),
        edit_token: Any = None,
        require_token: bool = False,
    ) -> dict[str, Any]:
        """Apply (``accept=True``) or discard the staged pending edit.

        Accepting applies the patch with the same semantics as
        :meth:`target_update` and clears it in one write transaction. The
        bump-and-warn path therefore runs exactly as for a direct edit, while a
        failed apply rolls back both content and audit writes and leaves the edit
        re-acceptable. Rejecting clears without applying.

        ``edit_token`` names the staged edit the person was shown (the token
        the row is served with; ``None`` is none), and ``require_token`` says
        an accept must carry one. Inside the transaction, before anything is
        applied or cleared, the call is refused, in this order, where nothing
        is staged, where the token is no string, where an accept that must
        carry a token carries none, and where the token is not the staged
        edit's. Each refusal is a :class:`StagedEditRefused`, which the
        transaction expects; a refusal of the apply itself is logged as a
        failed write. A reject with no token discards what is staged."""
        self._require_initialized()
        self._validate_actor(actor)
        revision_warning: str | None = None
        now = utc_now()
        with self._write_transaction(expected=(StagedEditRefused,)) as conn:
            existing = self._fetch_target_row(conn, target_id)
            if existing is None:
                raise NotFoundError(f"Target not found: {target_id}")
            pending = self._parse_pending_edit(existing["pending_edit"])
            if pending is None:
                raise StagedEditRefused(
                    f"Target {existing['label']!r} has no pending edit to resolve."
                )
            if edit_token is not None and not isinstance(edit_token, str):
                raise StagedEditRefused(EDIT_TOKEN_NOT_TEXT)
            if accept and require_token and edit_token is None:
                raise StagedEditRefused(STAGED_TARGET_ACCEPT_UNNAMED)
            if edit_token is not None and edit_token != staged_edit_token(pending["fields"]):
                raise StagedEditRefused(STAGED_TARGET_EDIT_CHANGED)
            if accept:
                _content_changed, revision_warning = self._target_update_in_conn(
                    conn,
                    target_id,
                    actor=actor,
                    changes=pending["fields"],
                    now=now,
                    ignore_role_sets=ignore_role_sets,
                )
            conn.execute(
                "UPDATE targets SET pending_edit = NULL, last_modified_at = ? WHERE id = ?",
                (now, target_id),
            )
            self._log_target_change(
                conn,
                target_kind="target",
                target_id=target_id,
                target_label_snapshot=existing["label"],
                operation="accept_pending_edit" if accept else "reject_pending_edit",
                actor=actor,
                field="pending_edit",
                old_value=", ".join(sorted(pending["fields"])),
                new_value=None,
                created_at=now,
            )
            self._bump_revision_in_conn(conn, "targets", actor=actor)
        result = self.target_get(target_id)
        if revision_warning is not None:
            result["revision_warning"] = revision_warning
        return result

    def _parse_pending_edit(self, raw: Any) -> dict[str, Any] | None:
        if not raw:
            return None
        try:
            payload = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict) or not isinstance(payload.get("fields"), dict):
            return None
        return payload

    def target_get(
        self, target_id: str, *, conn: sqlite3.Connection | None = None
    ) -> dict[str, Any]:
        self._require_initialized()
        with self._reading(conn) as reading:
            row = self._fetch_target_row(reading, target_id)
            if row is None:
                raise NotFoundError(f"Target not found: {target_id}")
            return self._target_row_to_dict(reading, row)

    def target_is_untouched_seed(self, target_id: str) -> bool:
        """Whether a target is still exactly what its seeding wrote.

        True while the target sits in ``draft`` with no change-log row past
        its ``create`` and no communication addressed to it: nothing has
        edited, transitioned, or dispatched it. Removing an import deletes
        such a target along with the copy it was seeded for; anything with
        history stays.
        """
        self._require_initialized()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT state FROM targets WHERE id = ?", (target_id,)
            ).fetchone()
            if row is None or row["state"] != "draft":
                return False
            history = conn.execute(
                """
                SELECT 1 FROM change_log
                WHERE target_kind = 'target' AND target_id = ?
                  AND operation != 'create'
                LIMIT 1
                """,
                (target_id,),
            ).fetchone()
            if history is not None:
                return False
            addressed = conn.execute(
                "SELECT 1 FROM communications WHERE target_id = ? LIMIT 1",
                (target_id,),
            ).fetchone()
            return addressed is None

    def target_get_by_label(self, label: str) -> dict[str, Any] | None:
        """The target whose label matches ``label`` under the label-key
        normalization, or ``None``. Labels are unique per project by key, so
        at most one row matches."""
        self._require_initialized()
        key = _target_label_key(label)
        if not key:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM targets WHERE label_key = ?", (key,)
            ).fetchone()
            return self._target_row_to_dict(conn, row) if row is not None else None

    def stranded_work_summary_in_conn(
        self, conn: sqlite3.Connection, target_id: str
    ) -> str:
        """A terse inventory of the current revision's work, for a bump warning.

        The revision bump's payload is not "your revision changed" — it is *what
        is now superseded*. Enumerated from the current revision (call before the
        bump): open prenodes, briefs and reports, and the working directories the
        briefs resolved. Returns ``""`` when the revision produced nothing, so an
        edit to untouched work carries no warning at all.

        Takes the caller's connection so the inventory is read inside the same
        transaction that performs the bump — the counts and the bump they
        describe cannot disagree.

        Counts, not listings: the inventory tells the reader what to go resolve,
        and the surfaces that name individual artifacts already exist.
        Abandoned lineage is excluded for the same reason the work test excludes
        it: naming a declared-dead dispatch's rows as "superseded now" tells the
        reader to go resolve work that was never produced.
        """
        rows = conn.execute(
            f"""
            SELECT c.kind, c.payload_json
            FROM communications c
            WHERE c.target_id = ?
              AND c.revision IS (SELECT revision FROM targets WHERE id = ?)
              AND {abandoned_lineage_exclusion('c')}
            """,
            (target_id, target_id),
        ).fetchall()
        briefs = [r for r in rows if r["kind"] == "brief"]
        reports = [r for r in rows if r["kind"] == "report"]
        open_prenodes = int(
            conn.execute(
                """
                SELECT COUNT(*)
                FROM nodes n
                JOIN draft_handles dh ON dh.origin_node_id = n.node_id
                WHERE n.status = 'prenode'
                  AND dh.resolution_state = 'open'
                  AND n.target_id = ?
                  AND n.revision IS (SELECT revision FROM targets WHERE id = ?)
                """,
                (target_id, target_id),
            ).fetchone()[0]
        )
        # Working dirs are stamped onto brief payloads post-creation, under the
        # bare and the family-prefixed key names.
        dir_keys = (
            "shared_directory",
            "record_directory",
            "calc_shared_directory",
            "calc_record_directory",
            "code_shared_directory",
            "code_record_directory",
            "write_up_directory",
        )
        working_dirs: set[str] = set()
        for brief in briefs:
            try:
                payload = json.loads(brief["payload_json"] or "{}")
            except (TypeError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            for key in dir_keys:
                value = payload.get(key)
                if value:
                    working_dirs.add(str(value))
        parts: list[str] = []
        if open_prenodes:
            parts.append(
                f"{open_prenodes} open prenode{'s' if open_prenodes != 1 else ''}"
            )
        if briefs:
            parts.append(f"{len(briefs)} brief{'s' if len(briefs) != 1 else ''}")
        if reports:
            parts.append(f"{len(reports)} report{'s' if len(reports) != 1 else ''}")
        if working_dirs:
            parts.append(
                f"{len(working_dirs)} working "
                f"director{'ies' if len(working_dirs) != 1 else 'y'}"
            )
        return ", ".join(parts)

    def resolve_target_ref(self, ref: str) -> str:
        """Resolve an agent/CLI target reference to the internal target id.

        Accepts either a ``target-<hex>`` id (verified to exist) or a label
        (matched case/spacing-insensitively via ``label_key``; unique by the
        ``uq_targets_label_key`` constraint). Raises ``NotFoundError`` phrased by
        the caller's own reference so no *other* internal id ever leaks back."""
        self._require_initialized()
        with self._connect() as conn:
            return self._resolve_target_ref_in_conn(conn, ref)[0]

    def _resolve_target_ref_in_conn(
        self, conn: sqlite3.Connection, ref: str
    ) -> tuple[str, int]:
        """``(id, current revision)`` for a target reference, on an open connection.

        The resolution half of :meth:`resolve_target_ref` plus the target's
        current ``revision``, for the node writers: a (pre)node emitted outside a
        brief records the loop the target is on now, and both reads have to see
        the same row as the insert that follows them in the transaction.
        """
        text = self._require_text("target", ref)
        if _TARGET_ID_RE.fullmatch(text):
            row = conn.execute(
                "SELECT id, revision FROM targets WHERE id = ? LIMIT 1", (text,)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"Target not found: {text}")
            return row["id"], int(row["revision"])
        row = conn.execute(
            "SELECT id, revision FROM targets WHERE label_key = ? LIMIT 1",
            (_target_label_key(text),),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"No target with label {text!r}.")
        return row["id"], int(row["revision"])

    def set_target_active(
        self,
        target_id: str,
        *,
        active: bool,
        actor: Actor = "human",
    ) -> dict[str, Any]:
        """Flip the dashboard-only ``active`` flag.

        ``active`` is the user-selected dashboard flag and no agent tool
        flips it — this writer is the dashboard's
        path. Logs a ``target_change`` audit row and bumps
        ``targets_revision`` so the SSE generator emits ``targets_changed``.
        """
        self._require_initialized()
        if not target_id:
            raise ValidationError("target_id must be provided.")
        self._validate_actor(actor)
        new_value = 1 if active else 0
        now = utc_now()
        with self._write_transaction() as conn:
            existing = self._fetch_target_row(conn, target_id)
            if existing is None:
                raise NotFoundError(f"Target not found: {target_id}")
            old_value = existing["active"]
            if old_value == new_value:
                return self._target_row_to_dict(conn, existing)
            conn.execute(
                "UPDATE targets SET active = ?, last_modified_at = ? WHERE id = ?",
                (new_value, now, target_id),
            )
            self._log_target_change(
                conn,
                target_kind="target",
                target_id=target_id,
                target_label_snapshot=existing["label"],
                operation="update",
                actor=actor,
                field="active",
                old_value=str(old_value),
                new_value=str(new_value),
                created_at=now,
            )
            self._bump_revision_in_conn(conn, "targets", actor=actor)
        return self.target_get(target_id)

    def target_delete(
        self,
        target_id: str,
        *,
        actor: Actor = "human",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Hard-delete a target — the dashboard's human-exclusive delete.

        Refuses while the target still holds live work: a stable node promoted
        under it, or an open prenode. Those rows are the graph and the queue, and
        `nodes.target_id` is ON DELETE RESTRICT.

        A target left holding only abandoned prenode husks and their Stages is
        deletable, and the delete takes those rows with it — the husk `nodes`
        rows, the `draft_handles` rows stored under the target, and the
        `draft_resolution_targets` rows beneath them — logging each removal. They
        are the record of a loop whose work did not outlive it, and nothing else
        can reach them: a husk is out of every prenode listing and its Stage is
        closed for good.

        ``dry_run=True`` answers the same refusals and returns the same
        ``removes`` inventory without writing anything — what the dashboard lists
        in its confirmation, so the user commits knowing what goes.

        Logs a ``delete`` ``target_change`` audit row (the label/state snapshot
        survives the row removal, since ``change_log`` keeps only a snapshot, not
        a foreign key) and bumps ``targets_revision``.
        """
        self._require_initialized()
        if not target_id:
            raise ValidationError("target_id must be provided.")
        self._validate_actor(actor)
        if not isinstance(dry_run, bool):
            raise ValidationError("dry_run must be a boolean.")
        if dry_run:
            # The preview writes nothing, so it reads on an ordinary connection.
            # One read of the same two inventories the delete works from, behind
            # the same refusals: a preview that refuses is the refusal the delete
            # would give.
            with self._connect() as conn:
                existing, removes, _, _ = self._target_delete_plan_in_conn(
                    conn, target_id
                )
                return {
                    "id": target_id,
                    "label": existing["label"],
                    "deleted": False,
                    "dry_run": True,
                    "removes": removes,
                }
        now = utc_now()
        with self._write_transaction() as conn:
            existing, removes, husks, edges = self._target_delete_plan_in_conn(
                conn, target_id
            )
            husk_label_by_id = {int(row["node_id"]): row["label"] for row in husks}
            # One delete → one cascade, as on a node delete: every edge rewritten
            # here is a consequence of this one operation, so the rows share a
            # mark and the pulse folds them into one entry anchored on the target
            # they were deleted with. Each row also carries the `upstream
            # deleted: <husk>` marker `delete_node` puts on its cascade rows,
            # which is what classifies the folded entry — here it is the only row
            # in the cascade, since a prenode takes no flag or review row.
            cascade = self._new_cascade_mark(existing["label"])
            # Every edge into a husk goes, whichever side of the delete set it
            # comes from: the FK is ON DELETE RESTRICT, so a husk cannot go while
            # one points at it, and an edge between two husks of this target would
            # otherwise make the removal order matter. A dependent still inside
            # the set is being deleted itself, so its own `delete` row is the
            # record; one outside logs the dependency it lost. The plan has
            # already refused any dependent that is not a husk, and the flag and
            # review cascades `delete_node` runs are no-ops on every dependent
            # that is left: `_ensure_flag` skips prenodes, and only a prenode can
            # declare a prenode (`flags.py` `_ensure_flag`), so the cone below one
            # is prenodes all the way down.
            for edge in edges:
                dependent_id = int(edge["node_id"])
                inside = dependent_id in husk_label_by_id
                old_dependencies = (
                    [] if inside else self._load_dependency_labels(conn, dependent_id)
                )
                self._remove_dependency_edge(
                    conn,
                    node_id=dependent_id,
                    depends_on_node_id=int(edge["depends_on_node_id"]),
                )
                if inside:
                    continue
                self._log_change(
                    conn,
                    dependent_id,
                    edge["label"],
                    "update",
                    actor,
                    field="dependencies",
                    old_value=self._dump_list(old_dependencies),
                    new_value=self._dump_list(
                        self._load_dependency_labels(conn, dependent_id)
                    ),
                    created_at=now,
                    cascade=cascade,
                    reason=(
                        "upstream deleted: "
                        f"{husk_label_by_id[int(edge['depends_on_node_id'])]}"
                    ),
                )
            for husk in husks:
                self._log_change(
                    conn,
                    int(husk["node_id"]),
                    husk["label"],
                    "delete",
                    actor,
                    created_at=now,
                )
                self._delete_node_row(conn, int(husk["node_id"]))
            for stage in removes["stages"]:
                self.delete_stage_in_conn(conn, stage, actor=actor, now=now)
            # Drop this target from any other target that depends on it, so the
            # delete never leaves a dangling dependency (which would block further
            # dependency edits on that dependent). Runs before the row is removed
            # so the audit values can still name the deleted target.
            self._drop_dependency_id(
                conn,
                deleted_id=target_id,
                actor=actor,
                now=now,
            )
            self._bump_revisions_the_target_delete_clears(conn, target_id, actor=actor)
            self._delete_loop_requests_in_conn(conn, target_id)
            conn.execute("DELETE FROM targets WHERE id = ?", (target_id,))
            self._log_target_change(
                conn,
                target_kind="target",
                target_id=target_id,
                target_label_snapshot=existing["label"],
                operation="delete",
                actor=actor,
                field=None,
                old_value=existing["state"],
                new_value=None,
                created_at=now,
            )
            self._bump_revision_in_conn(conn, "targets", actor=actor)
        return {
            "id": target_id,
            "label": existing["label"],
            "deleted": True,
            "dry_run": False,
            "removes": removes,
        }

    def _target_delete_plan_in_conn(
        self, conn: sqlite3.Connection, target_id: str
    ) -> tuple[sqlite3.Row, dict[str, Any], list[sqlite3.Row], list[sqlite3.Row]]:
        """What a delete of ``target_id`` refuses, and what it would remove.

        Returns the target row, the ``removes`` inventory the route publishes,
        the husk ``nodes`` rows, and every dependency edge declared into them.
        Raises the delete's refusals, so the dry run and the delete answer a
        held-back target identically.

        The two inventories come from their owners — the node rows keyed on
        ``nodes.target_id``, the Stages on ``draft_handles.target_id`` — because a
        Stage outlives its prenode and a husk's Stage is the other half of what
        the delete takes.
        """
        existing = self._fetch_target_row(conn, target_id)
        if existing is None:
            raise NotFoundError(f"Target not found: {target_id}")
        label = existing["label"]
        nodes = self.nodes_for_target_in_conn(conn, target_id)
        stages = self.stages_for_target_in_conn(conn, target_id)
        stable = next((row for row in nodes if row["status"] != "prenode"), None)
        if stable is not None:
            raise ConflictError(
                f"Target {label!r} still carries stable graph work "
                f"(e.g. {stable['label']}, {stable['status']}); the target is the "
                "record of the loop that produced it, so it cannot be deleted."
            )
        open_stage = next(
            (stage for stage in stages if stage["resolution_state"] == "open"), None
        )
        if open_stage is not None:
            raise ConflictError(
                f"Target {label!r} still has an open prenode "
                f"({open_stage['draft_handle']}); curate or abandon it before "
                "deleting the target."
            )
        husk_label_by_id = {int(row["node_id"]): row["label"] for row in nodes}
        edges = self.dependents_of_nodes_in_conn(conn, list(husk_label_by_id))
        live = next(
            (
                edge
                for edge in edges
                if int(edge["node_id"]) not in husk_label_by_id and not edge["husk"]
            ),
            None,
        )
        if live is not None:
            raise ConflictError(
                f"{live['label']} still declares "
                f"{husk_label_by_id[int(live['depends_on_node_id'])]} as a "
                f"dependency, so deleting target {label!r} would take a node out "
                "from under work that is still open; curate or abandon that work "
                "first."
            )
        removes = {
            "husks": [{"label": row["label"], "uid": row["uid"]} for row in nodes],
            "stages": [
                {
                    "draft_handle": stage["draft_handle"],
                    "uid": stage["uid"],
                    "resolution_state": stage["resolution_state"],
                    "products": stage["products"],
                }
                for stage in stages
            ],
        }
        return existing, removes, nodes, edges

    def list_targets(
        self,
        *,
        state: str | None = None,
        active: bool | None = None,
    ) -> list[dict[str, Any]]:
        self._require_initialized()
        clauses: list[str] = []
        params: list[Any] = []
        if state is not None:
            if state not in _TARGET_STATES:
                raise ValidationError(f"state must be one of {sorted(_TARGET_STATES)}.")
            clauses.append("state = ?")
            params.append(state)
        if active is not None:
            clauses.append("active = ?")
            params.append(1 if active else 0)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, label, type, deliverables, suggested_stages, suggested_nodes,
                       suggested_artifacts, one_off_instructions, make_plan_if_none_present, state,
                       active, dependencies, revision, pending_edit, created_at, last_modified_at
                FROM targets
                {where}
                ORDER BY created_at ASC, id ASC
                """,
                params,
            ).fetchall()
            return [self._target_row_to_dict(conn, row) for row in rows]

    def _target_insert(
        self,
        *,
        label: str,
        type: str,
        deliverables: Sequence[str] | None,
        suggested_stages: Sequence[str] | None,
        suggested_nodes: Sequence[str] | None,
        suggested_artifacts: Sequence[str] | None,
        one_off_instructions: Sequence[str] | None,
        make_plan_if_none_present: bool | None,
        state: str,
        active: bool,
        dependencies: Sequence[str] | None,
        actor: Actor,
        target_id: str | None,
        operation: str,
    ) -> dict[str, Any]:
        self._require_initialized()
        label_text = self._require_text("label", label)
        if type not in _TARGET_TYPES:
            raise ValidationError(f"type must be one of {sorted(_TARGET_TYPES)}.")
        if state not in _TARGET_STATES:
            raise ValidationError(f"state must be one of {sorted(_TARGET_STATES)}.")
        self._validate_actor(actor)
        if make_plan_if_none_present is None:
            # The project setting is the default for new targets; each target
            # then carries its own copy, which the card can override.
            workflow = self.load_config().get("workflow") or {}
            make_plan_if_none_present = bool(
                workflow.get("make_plan_if_none_present", True)
            )
        ident = self._normalize_optional_identifier(target_id, prefix="target")
        label_key = _target_label_key(label_text)
        deliverables_json = json.dumps(self._normalize_ordered_text_list(deliverables))
        suggested_stages_json = json.dumps(
            self._normalize_ordered_text_list(suggested_stages)
        )
        suggested_json = json.dumps(self._normalize_ordered_text_list(suggested_nodes))
        artifacts_json = json.dumps(self._normalize_ordered_text_list(suggested_artifacts))
        instructions_json = json.dumps(
            self._normalize_ordered_text_list(one_off_instructions)
        )
        now = utc_now()
        with self._write_transaction() as conn:
            self._require_label_available(conn, label_key)
            dependencies_json = json.dumps(
                self._resolve_target_dependencies(
                    conn, dependencies, owner_id=ident, owner_label_key=label_key
                )
            )
            conn.execute(
                """
                INSERT INTO targets (
                    id, label, label_key, type, deliverables, suggested_stages, suggested_nodes,
                    suggested_artifacts, one_off_instructions,
                    make_plan_if_none_present, state, active, dependencies,
                    created_at, last_modified_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ident,
                    label_text,
                    label_key,
                    type,
                    deliverables_json,
                    suggested_stages_json,
                    suggested_json,
                    artifacts_json,
                    instructions_json,
                    1 if make_plan_if_none_present else 0,
                    state,
                    1 if active else 0,
                    dependencies_json,
                    now,
                    now,
                ),
            )
            self._log_target_change(
                conn,
                target_kind="target",
                target_id=ident,
                target_label_snapshot=label_text,
                operation=operation,
                actor=actor,
                field=None,
                old_value=None,
                new_value=state,
                created_at=now,
            )
            self._bump_revision_in_conn(conn, "targets", actor=actor)
        return self.target_get(ident)

    def _require_label_available(
        self, conn: sqlite3.Connection, label_key: str, *, exclude_id: str | None = None
    ) -> None:
        """Reject a label whose normalized key already belongs to a live target.

        A friendly pre-check in front of the ``uq_targets_label_key`` constraint
        (the DB-level backstop). ``exclude_id`` skips the target being renamed."""
        if exclude_id is None:
            row = conn.execute(
                "SELECT 1 FROM targets WHERE label_key = ? LIMIT 1", (label_key,)
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT 1 FROM targets WHERE label_key = ? AND id != ? LIMIT 1",
                (label_key, exclude_id),
            ).fetchone()
        if row is not None:
            raise ValidationError("label already in use")

    def _resolve_target_dependencies(
        self,
        conn: sqlite3.Connection,
        dependencies: Sequence[str] | None,
        *,
        owner_id: str | None = None,
        owner_label_key: str | None = None,
    ) -> list[str]:
        """Validate target dependencies and return the referenced targets' ids.

        Each dependency must reference an existing target. A reference matching a
        live target's label resolves to that target (matched
        case/spacing-insensitively via ``label_key``); a ``target-<hex>``
        reference matching no label resolves by id. Label first, so a target
        whose authored label happens to be another target's id still names
        itself — the precedence the hierarchy projection resolves by
        (``graph_hierarchy._target_dependency_ids``).

        The stored value is the referenced target's id, so a rename leaves it
        alone; :meth:`_target_dependency_labels` puts the authored label back on
        every read surface. Rejects a self-reference — by either form — and an
        unknown target. Deduped, order-preserving."""
        resolved: list[str] = []
        seen: set[str] = set()
        for dep in self._normalize_ordered_text_list(dependencies):
            key = _target_label_key(dep)
            # Checked before the lookup: at create the owner's own row does not
            # exist yet, so a self-reference by label would otherwise read as an
            # unknown target.
            if owner_label_key is not None and key == owner_label_key:
                raise ValidationError(f"a target cannot depend on itself: {dep!r}.")
            row = conn.execute(
                "SELECT id FROM targets WHERE label_key = ? LIMIT 1", (key,)
            ).fetchone()
            if row is None and _TARGET_ID_RE.fullmatch(dep):
                if dep == owner_id:
                    raise ValidationError(f"a target cannot depend on itself: {dep!r}.")
                row = conn.execute(
                    "SELECT id FROM targets WHERE id = ? LIMIT 1", (dep,)
                ).fetchone()
            if row is None:
                raise ValidationError(f"dependency references unknown target: {dep!r}.")
            if owner_id is not None and row["id"] == owner_id:
                raise ValidationError(f"a target cannot depend on itself: {dep!r}.")
            if row["id"] in seen:
                continue
            resolved.append(row["id"])
            seen.add(row["id"])
        return resolved

    def _target_dependency_labels(
        self, conn: sqlite3.Connection, dependency_ids: Sequence[str]
    ) -> list[str]:
        """The authored labels of the referenced targets, in stored order.

        Dependencies are stored as target ids and named by label everywhere they
        are read or logged. An id with no live target passes through verbatim
        rather than dropping out of the list."""
        ids = [dep for dep in dependency_ids if isinstance(dep, str)]
        if not ids:
            return []
        unique = sorted(set(ids))
        placeholders = ",".join("?" * len(unique))
        labels = {
            row["id"]: row["label"]
            for row in conn.execute(
                f"SELECT id, label FROM targets WHERE id IN ({placeholders})",
                tuple(unique),
            )
        }
        return [labels.get(dep, dep) for dep in ids]

    def _bump_revisions_the_target_delete_clears(
        self, conn: sqlite3.Connection, target_id: str, *, actor: Actor
    ) -> None:
        """Move the revisions of the rows whose target the delete is about to clear.

        Communications, Critic judgments and paper notes hold their Goal by a
        foreign key that clears on delete, and the `communication`,
        `product_judgment` and `literature_entry` families publish it
        (sharing.md §"Preview validity").
        """
        judged = conn.execute(
            "SELECT 1 FROM product_judgments WHERE target_id = ? LIMIT 1", (target_id,)
        ).fetchone()
        notes = conn.execute(
            "SELECT 1 FROM paper_notes WHERE target_id = ? LIMIT 1", (target_id,)
        ).fetchone()
        if judged is not None or self._communications_name_target_in_conn(conn, target_id):
            self._bump_revision_in_conn(conn, "briefs", actor=actor)
        if notes is not None:
            self._bump_revision_in_conn(conn, "literature", actor=actor)

    def _drop_dependency_id(
        self,
        conn: sqlite3.Connection,
        *,
        deleted_id: str,
        actor: Actor,
        now: str,
    ) -> None:
        """Remove ``deleted_id`` from every other target's dependency list, on the
        row and inside a staged ``pending_edit``.

        A dependency naming a target that no longer exists blocks any further
        dependency edit on that dependent, since the resolver rejects it, so the
        delete drops the entry; a staged patch carrying one would refuse its own
        acceptance and reach the pending-edit surfaces as a bare id. The order of
        the surviving entries is preserved. Each write sets ``last_modified_at``
        (matching every other target write) and logs its change in labels, so the
        audit trail explains why the field moved — resolvable here because the
        walk runs before the deleted row is removed. It is not a substantive edit
        — ``dependencies`` is outside the content-field set and the direct UPDATE
        bypasses the revision path — so no dependent's revision is bumped."""
        rows = conn.execute(
            "SELECT id, label, dependencies, pending_edit FROM targets "
            "WHERE id != ? AND ("
            "  (dependencies IS NOT NULL AND dependencies != '[]')"
            "  OR pending_edit IS NOT NULL"
            ")",
            (deleted_id,),
        ).fetchall()
        for row in rows:
            current = self._load_json_string_list(row["dependencies"])
            if deleted_id in current:
                updated = [dep for dep in current if dep != deleted_id]
                conn.execute(
                    "UPDATE targets SET dependencies = ?, last_modified_at = ? "
                    "WHERE id = ?",
                    (json.dumps(updated), now, row["id"]),
                )
                self._log_dependency_drop(
                    conn,
                    row=row,
                    field="dependencies",
                    before=current,
                    after=updated,
                    actor=actor,
                    now=now,
                )
            pending = self._parse_pending_edit(row["pending_edit"])
            staged = pending["fields"].get("dependencies") if pending else None
            if not isinstance(staged, list) or deleted_id not in staged:
                continue
            remaining = [dep for dep in staged if dep != deleted_id]
            payload = {
                **pending,
                "fields": {**pending["fields"], "dependencies": remaining},
            }
            conn.execute(
                "UPDATE targets SET pending_edit = ?, last_modified_at = ? "
                "WHERE id = ?",
                (json.dumps(payload, sort_keys=True), now, row["id"]),
            )
            self._log_dependency_drop(
                conn,
                row=row,
                field="pending_edit",
                before=staged,
                after=remaining,
                actor=actor,
                now=now,
            )

    def _log_dependency_drop(
        self,
        conn: sqlite3.Connection,
        *,
        row: sqlite3.Row,
        field: str,
        before: Sequence[str],
        after: Sequence[str],
        actor: Actor,
        now: str,
    ) -> None:
        """Audit one dependent's dependency list moving, named in labels."""
        self._log_target_change(
            conn,
            target_kind="target",
            target_id=row["id"],
            target_label_snapshot=row["label"],
            operation="update",
            actor=actor,
            field=field,
            old_value=json.dumps(self._target_dependency_labels(conn, before)),
            new_value=json.dumps(self._target_dependency_labels(conn, after)),
            created_at=now,
        )

    def dependency_states(self, labels: Sequence[str]) -> dict[str, str]:
        """Map each dependency label → the referenced target's state.

        A single batched lookup keyed by normalized label; a label with no live
        target is omitted (its target was deleted after the dependency was
        recorded). Feeds the ``get_target`` completion markers."""
        by_key = {_target_label_key(label): label for label in labels}
        if not by_key:
            return {}
        placeholders = ",".join("?" * len(by_key))
        out: dict[str, str] = {}
        with self._connect() as conn:
            for row in conn.execute(
                f"SELECT label_key, state FROM targets WHERE label_key IN ({placeholders})",
                tuple(by_key),
            ):
                out[by_key[row["label_key"]]] = row["state"]
        return out

    def _fetch_target_row(
        self, conn: sqlite3.Connection, target_id: str
    ) -> sqlite3.Row | None:
        return conn.execute(
            """
            SELECT id, label, type, deliverables, suggested_stages, suggested_nodes,
                   suggested_artifacts, one_off_instructions, make_plan_if_none_present, state,
                   active, dependencies, revision, pending_edit, created_at, last_modified_at
            FROM targets
            WHERE id = ?
            """,
            (target_id,),
        ).fetchone()

    def _field_is_substantive_change(
        self, existing: sqlite3.Row, field: str, normalized_value: Any
    ) -> bool:
        """Whether writing ``normalized_value`` to ``field`` changes target content.

        The field must be in the revision-bearing content set and its stored value
        must actually change.
        """
        if field not in _TARGET_CONTENT_FIELDS:
            return False
        if self._target_column_value(field, normalized_value) == existing[field]:
            return False
        return True

    def _target_has_current_revision_work(
        self,
        conn: sqlite3.Connection,
        target_id: str,
        revision: int,
        ignore_role_sets: RoleSetFilter = frozenset(),
    ) -> bool:
        """Whether the current revision has **produced work** a content edit
        would supersede: artifacts made *against* the revision's content —
        reports and judgments (communications rows other than briefs) and
        (pre)nodes stamped with the revision.

        A brief is not produced work. It is the dispatch instruction, written
        from the target's content rather than derived from it, so a revision
        carrying only a brief has nothing to supersede. Whether a dispatch is
        currently in motion is a separate, narrower question, guarded by
        :meth:`_require_in_place_bump_allowed`.

        ``ignore_role_sets`` names communications role-sets whose rows do not
        count as work-to-supersede — the Analyst's keys, since it is dispatched to
        ask about a target rather than to produce its deliverables. Every other
        role's rows count. Supplied by the service (the store holds no role
        machinery); empty means count every row.

        Abandoned lineage is excluded: a zombie's late report against a brief
        whose dispatch was declared dead is a truthful record, not work the
        revision produced. Without the filter it would re-gate the very edits
        the abandon exists to unblock — and make a second workless dispatch's
        revert stop abandoning.

        The ``nodes`` probe stays unfiltered: a node row is deliverable work
        whoever minted it, including a Curator promotion, which inherits the
        target/revision from the resolved draft handle."""
        roles = conn.execute(
            "SELECT DISTINCT c.role_set FROM communications c WHERE c.target_id = ? "
            "AND c.revision IS ? AND c.kind != 'brief' "
            f"AND {abandoned_lineage_exclusion('c')}",
            (target_id, revision),
        )
        if any(not _role_ignored(ignore_role_sets, conn, row["role_set"]) for row in roles):
            return True
        row = conn.execute(
            "SELECT 1 FROM nodes WHERE target_id = ? AND revision IS ? LIMIT 1",
            (target_id, revision),
        ).fetchone()
        return row is not None

    def _normalize_target_field(self, field: str, value: Any) -> Any:
        if field in _TARGET_JSON_LIST_FIELDS:
            return self._normalize_ordered_text_list(value)
        if field == "label":
            return self._require_text("label", str(value))
        if field == "type":
            if value not in _TARGET_TYPES:
                raise ValidationError(f"type must be one of {sorted(_TARGET_TYPES)}.")
            return value
        if field in {"make_plan_if_none_present", "active"}:
            return bool(value)
        return value

    def _target_column_value(self, field: str, value: Any) -> Any:
        if field in _TARGET_JSON_LIST_FIELDS:
            return json.dumps(value)
        if field in {"make_plan_if_none_present", "active"}:
            return 1 if value else 0
        return value

    def _target_row_to_dict(
        self, conn: sqlite3.Connection, row: sqlite3.Row
    ) -> dict[str, Any]:
        """Shape one row for the read surface.

        Dependencies are stored as target ids and named by label here — on the
        row and inside a staged ``pending_edit`` — so every consumer of a target
        payload keeps reading labels. A staged ``pending_edit`` carries its
        ``edit_token``, taken over its ``fields`` as stored, before the
        dependencies are named."""
        pending_edit = self._parse_pending_edit(row["pending_edit"])
        if pending_edit is not None:
            pending_edit = {
                **pending_edit,
                "edit_token": staged_edit_token(pending_edit["fields"]),
            }
        if pending_edit is not None and isinstance(
            pending_edit["fields"].get("dependencies"), list
        ):
            pending_edit = {
                **pending_edit,
                "fields": {
                    **pending_edit["fields"],
                    "dependencies": self._target_dependency_labels(
                        conn, pending_edit["fields"]["dependencies"]
                    ),
                },
            }
        return {
            "id": row["id"],
            "label": row["label"],
            "type": row["type"],
            "deliverables": self._load_json_string_list(row["deliverables"]),
            "suggested_stages": self._load_json_string_list(
                row["suggested_stages"]
            ),
            "suggested_nodes": self._load_json_string_list(row["suggested_nodes"]),
            "suggested_artifacts": self._load_json_string_list(row["suggested_artifacts"]),
            "one_off_instructions": self._load_json_string_list(
                row["one_off_instructions"]
            ),
            "make_plan_if_none_present": bool(row["make_plan_if_none_present"]),
            "state": row["state"],
            "active": bool(row["active"]),
            "dependencies": self._target_dependency_labels(
                conn, self._load_json_string_list(row["dependencies"])
            ),
            "revision": int(row["revision"]),
            "pending_edit": pending_edit,
            "created_at": row["created_at"],
            "last_modified_at": row["last_modified_at"],
        }

    # --- shared-material install ------------------------------------------

    def apply_shared_goals(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """Write one `targets` row per `goal` unit.

        `id` is a portable identity, so the write is an upsert. `label_key` is a
        projection of `label` and is derived here; `active` is local, so a fresh
        row lands inactive and an existing row keeps whatever this workspace
        chose; `pending_edit` belongs to the `goal_edit_proposal` family
        (sharing.md §"Bulk helpers and their order").
        """
        if not rows:
            return
        with self._write_transaction() as conn:
            for row in rows:
                label = row.get("label")
                conn.execute(
                    """
                    INSERT INTO targets (
                        id, label, label_key, type, deliverables,
                        suggested_stages, suggested_nodes, suggested_artifacts,
                        one_off_instructions, make_plan_if_none_present, state,
                        dependencies, revision, author_user, created_at,
                        last_modified_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        label = excluded.label,
                        label_key = excluded.label_key,
                        type = excluded.type,
                        deliverables = excluded.deliverables,
                        suggested_stages = excluded.suggested_stages,
                        suggested_nodes = excluded.suggested_nodes,
                        suggested_artifacts = excluded.suggested_artifacts,
                        one_off_instructions = excluded.one_off_instructions,
                        make_plan_if_none_present = excluded.make_plan_if_none_present,
                        state = excluded.state,
                        dependencies = excluded.dependencies,
                        revision = excluded.revision,
                        author_user = excluded.author_user,
                        created_at = excluded.created_at,
                        last_modified_at = excluded.last_modified_at
                    """,
                    (
                        str(row["id"]),
                        label,
                        _target_label_key(str(label or "")),
                        row.get("type"),
                        json.dumps(list(row.get("deliverables") or [])),
                        json.dumps(list(row.get("suggested_stages") or [])),
                        json.dumps(list(row.get("suggested_nodes") or [])),
                        json.dumps(list(row.get("suggested_artifacts") or [])),
                        json.dumps(list(row.get("one_off_instructions") or [])),
                        row.get("make_plan_if_none_present"),
                        row.get("state"),
                        json.dumps(list(row.get("dependencies") or [])),
                        row.get("revision"),
                        row.get("author_user"),
                        row.get("created_at"),
                        row.get("last_modified_at"),
                    ),
                )

    def apply_shared_goal_edit_proposals(
        self, rows: Sequence[Mapping[str, Any]]
    ) -> None:
        """Stage one `targets.pending_edit` per `goal_edit_proposal` unit.

        A proposal stays a proposal: the patch lands on the row it was made
        against, and only the user's accept applies it. A proposal whose Goal
        this workspace does not hold has nothing to stage.
        """
        if not rows:
            return
        with self._write_transaction() as conn:
            for row in rows:
                conn.execute(
                    "UPDATE targets SET pending_edit = ? WHERE id = ?",
                    (
                        json.dumps(dict(row.get("pending_edit") or {}), sort_keys=True),
                        str(row["id"]),
                    ),
                )

    def delete_shared_goals(self, goal_ids: Sequence[str]) -> None:
        """Delete the `targets` rows a sharing install's result drops.

        A removed Goal carries its nodes and Stages with it, and the install
        deletes those first; a Goal something here still belongs to is refused
        naming it rather than reaching SQLite as a constraint failure. Each
        deletion is audited as the Goal's own `delete` row (sharing.md §"Bulk
        helpers and their order").
        """
        ids = sorted({str(goal_id) for goal_id in goal_ids})
        if not ids:
            return
        now = utc_now()
        with self._write_transaction() as conn:
            for goal_id in ids:
                existing = conn.execute(
                    "SELECT label, state FROM targets WHERE id = ?", (goal_id,)
                ).fetchone()
                if existing is None:
                    continue
                self._bump_revisions_the_target_delete_clears(conn, goal_id, actor="system")
                try:
                    self._delete_loop_requests_in_conn(conn, goal_id)
                    conn.execute("DELETE FROM targets WHERE id = ?", (goal_id,))
                except sqlite3.IntegrityError as exc:
                    raise ValidationError(
                        f"goal {goal_id} still has nodes or Stages here, so a sharing "
                        "install cannot delete it."
                    ) from exc
                self._log_target_change(
                    conn,
                    target_kind="target",
                    target_id=goal_id,
                    target_label_snapshot=existing["label"],
                    operation="delete",
                    actor="human",
                    field=None,
                    old_value=existing["state"],
                    new_value=None,
                    created_at=now,
                )

    def delete_shared_goal_edit_proposals(self, goal_ids: Sequence[str]) -> None:
        """Clear the pending edits a sharing install's result drops.

        One `goal_edit_proposal` unit per Goal, identified by the Goal.
        """
        ids = sorted({str(goal_id) for goal_id in goal_ids})
        if not ids:
            return
        with self._write_transaction() as conn:
            conn.executemany(
                "UPDATE targets SET pending_edit = NULL WHERE id = ?",
                [(goal_id,) for goal_id in ids],
            )

    @staticmethod
    def _shared_target_exists(conn: sqlite3.Connection, target_id: Any) -> bool:
        """Whether a published Goal reference names a `targets` row that is here.

        The install writes Goal references into columns with a foreign key, so a
        reference this workspace does not hold has to be resolved before the
        write rather than after it, where SQLite answers with a constraint
        failure that names neither the unit nor the family.
        """
        if target_id is None:
            return False
        return (
            conn.execute(
                "SELECT 1 FROM targets WHERE id = ? LIMIT 1", (str(target_id),)
            ).fetchone()
            is not None
        )

"""Node lifecycle operations: review-pass, lock/unlock, downstream invalidation."""

from __future__ import annotations

import json
import sqlite3
from collections import deque
from collections.abc import Callable, Sequence

from ..common import Actor, effective_workflow_flag, utc_now
from ..errors import ConflictError
from .changelog import CascadeMark
from .flag_state import FlagGraph, FlagState, flag_states, read_flag_graph
from .node_models import NodeWriteResult


class _NodeLifecycleMixin:
    """Lifecycle transitions and downstream invalidation closure."""

    def _apply_review_pass_in_conn(
        self, conn: sqlite3.Connection, node_id: int, *, actor: Actor, now: str,
        cascade: CascadeMark | None = None, flag: FlagState | None = None,
    ) -> bool:
        """Record the local review pass on a provisional node and run the
        promotion closure. The caller (``judge_node``'s pass arm) has already
        established the node is provisional."""
        row = self._get_node_row(conn, node_id)
        if row["review_state"] != "local_verified":
            self._update_node_columns(
                conn,
                node_id,
                review_state="local_verified",
                reviewed_at=now,
                reviewed_by=actor,
                updated_at=now,
            )
            self._log_change(
                conn,
                node_id,
                row["label"],
                "review_pass",
                actor,
                field="review_state",
                old_value=row["review_state"],
                new_value="local_verified",
                created_at=now,
                cascade=cascade,
            )
        promoted = self._try_promote_verified(conn, node_id, now=now, cascade=cascade, flag=flag)
        if promoted:
            self._reevaluate_pending_closure(
                conn, [node_id], now=now, cascade=cascade or self._new_cascade_mark(row["label"])
            )
        return promoted

    def lock_node(self, *, label: str, actor: Actor = "human") -> NodeWriteResult:
        self._require_initialized()
        with self._write_transaction() as conn:
            node_id = self._resolve_node_id(conn, label, allow_drafts=False)
            row = self._get_node_row(conn, node_id)
            if row["status"] != "verified":
                raise ConflictError("Only verified nodes can be locked.")
            now = utc_now()
            self._update_node_columns(
                conn,
                node_id,
                status="locked",
                status_changed_at=now,
                status_changed_by=actor,
                updated_at=now,
            )
            self._log_change(
                conn,
                node_id,
                row["label"],
                "lock",
                actor,
                field="status",
                old_value=row["status"],
                new_value="locked",
                created_at=now,
            )
            node = self._load_node(conn, node_id)
        return NodeWriteResult(node=node)

    def unlock_node(self, *, label: str, actor: Actor = "human") -> NodeWriteResult:
        self._require_initialized()
        with self._write_transaction() as conn:
            node_id = self._resolve_node_id(conn, label, allow_drafts=False)
            row = self._get_node_row(conn, node_id)
            if row["status"] != "locked":
                raise ConflictError("Only locked nodes can be unlocked.")
            now = utc_now()
            # Unlock lands the node in `provisional`, carrying whatever local review
            # state survived the lock; the ordinary closure machinery then re-derives
            # `verified`. A node whose dependency closure still holds auto-promotes in
            # this same transaction; one whose closure broke while it was locked stays
            # provisional rather than being blindly restored to verified.
            self._update_node_columns(
                conn,
                node_id,
                status="provisional",
                status_changed_at=now,
                status_changed_by=actor,
                updated_at=now,
            )
            self._log_change(
                conn,
                node_id,
                row["label"],
                "unlock",
                actor,
                field="status",
                old_value=row["status"],
                new_value="provisional",
                created_at=now,
            )
            promoted = self._try_promote_verified(conn, node_id, now=now)
            if promoted:
                self._reevaluate_pending_closure(
                    conn, [node_id], now=now, cascade=self._new_cascade_mark(row["label"])
                )
            else:
                # The node stayed provisional, so the locked trust its dependents'
                # closure rested on is gone: demote any verified dependent whose
                # closure now fails. Status-only — the node's content did not
                # change, so their local review passes stay valid and they
                # re-promote through the closure machinery once trust upstream is
                # restored.
                self._demote_dependents_without_closure(
                    conn, node_id, now=now, cascade=self._new_cascade_mark(row["label"])
                )
            node = self._load_node(conn, node_id)
        return NodeWriteResult(node=node)

    def _demote_dependents_without_closure(
        self,
        conn: sqlite3.Connection,
        node_id: int,
        *,
        now: str,
        cascade: CascadeMark,
    ) -> None:
        """Demote verified dependents of the root that just lost locked trust."""
        graph = read_flag_graph(conn)
        # A queued node depends directly on the now-provisional root or on a
        # node this walk just demoted. Either status already breaks closure.
        queue = deque(
            (child, graph.nodes[node_id].label) for child in sorted(graph.children.get(node_id, ()))
        )
        seen: set[int] = set()
        demotions: list[tuple[int, str, str | None]] = []
        while queue:
            dependent_id, failed_upstream = queue.popleft()
            if dependent_id in seen:
                continue
            seen.add(dependent_id)
            dependent = graph.nodes[dependent_id]
            if dependent.status != "verified":
                continue
            demotions.append((dependent_id, dependent.label, f"upstream no longer verified: {failed_upstream}"))
            queue.extend(
                (child, dependent.label) for child in sorted(graph.children.get(dependent_id, ()))
            )
        if demotions:
            self._write_system_node_statuses(
                conn, [node_id for node_id, _, _ in demotions], status="provisional", now=now,
            )
            self._log_verification_changes(conn, demotions, verified=False, now=now, cascade=cascade)

    def _validate_editable(self, conn: sqlite3.Connection, row: sqlite3.Row, *, actor: Actor) -> None:
        if row["status"] == "locked":
            raise ConflictError("Locked nodes are immutable.")
        if row["status"] == "verified" and actor == "agent":
            config = self.load_config()
            # Two routes open a verified node, and they delegate different
            # things. ``auto_node_edits`` is the autonomy leaf: agents may write
            # nodes directly, flagged or not. The integrity mechanism is the
            # edit cascade, which demotes the subject and verified dependents
            # however the edit was authorized; the pre-edit flag was never what
            # protected the cone, and requiring one left a below-threshold
            # defect — which never flags a node — with no agent route at all.
            if effective_workflow_flag(config, "auto_node_edits"):
                return
            # ``flag_repair_mode`` is the surgical scope: it opens the flagged
            # region a briefed Curator was sent to repair, and with agent
            # flag-clearing off that Curator can correct without re-blessing.
            # A scope is not a delegation, so the leaf sits outside the
            # ``full_auto`` umbrella and is read straight off the resolved
            # mapping rather than through ``effective_workflow_flag``.
            workflow = config.get("workflow") if isinstance(config, dict) else None
            flag_repair_mode = bool((workflow or {}).get("flag_repair_mode", False))
            if flag_repair_mode and flag_states(conn, rows=(row,))[row["node_id"]].flagged:
                return
            raise ConflictError(
                f"Node {row['label']} is verified and closed to agent edits: "
                "workflow.auto_node_edits is off (workflow.full_auto also turns "
                "it on), and workflow.flag_repair_mode opens a flagged node "
                "only. Until the user enables one, put the edit to them with "
                "graph.propose_node_edit: their accept applies it."
            )

    def _invalidate_self_review(
        self, conn: sqlite3.Connection, node_id: int, *, actor: Actor, now: str,
        cascade: CascadeMark | None = None, reason: str | None = None,
    ) -> None:
        """Clear ``node_id``'s own review pass and demote it out of ``verified``.

        ``reason`` names the upstream event both rows record — why this node's
        status was taken away, and why its review pass went with it. It is the
        only surviving record of that: ``nodes`` pairs ``flagged`` with
        ``flag_reason`` but gives ``status`` a when and a who and no why. Both
        rows carry it because either one may be the only row a given node
        produces, and the pulse classifies a cascade by reading the marker off
        the rows it finds.
        """
        row = self._get_node_row(conn, node_id)
        if row["review_state"] == "local_verified":
            self._update_node_columns(
                conn,
                node_id,
                review_state="unreviewed",
                reviewed_at=None,
                reviewed_by=None,
                updated_at=now,
            )
            self._log_change(
                conn,
                node_id,
                row["label"],
                "clear_review_pass",
                actor,
                field="review_state",
                old_value="local_verified",
                new_value="unreviewed",
                created_at=now,
                cascade=cascade,
                reason=reason,
            )
        if row["status"] == "verified":
            self._update_node_columns(
                conn,
                node_id,
                status="provisional",
                status_changed_at=now,
                status_changed_by=actor,
                updated_at=now,
            )
            self._log_change(
                conn,
                node_id,
                row["label"],
                "unverify",
                actor,
                field="status",
                old_value="verified",
                new_value="provisional",
                created_at=now,
                cascade=cascade,
                reason=reason,
            )

    def _invalidate_downstream(
        self,
        conn: sqlite3.Connection,
        source_node_id: int,
        *,
        actor: Actor,
        reason: str,
        cascade: CascadeMark,
    ) -> list[str]:
        # Only direct dependents lose a review pass. Every reachable
        # verified descendant is demoted under this audit mark.
        direct_child_ids = [
            row["node_id"]
            for row in conn.execute(
                "SELECT node_id FROM dependencies WHERE depends_on_node_id = ?",
                (source_node_id,),
            ).fetchall()
        ]
        queue = deque(direct_child_ids)
        seen: set[int] = set()
        direct_child_labels: list[str] = []
        direct_child_set = set(direct_child_ids)
        now = utc_now()
        while queue:
            node_id = queue.popleft()
            if node_id in seen:
                continue
            seen.add(node_id)
            row = self._get_node_row(conn, node_id)
            if node_id in direct_child_set and row["label"] not in direct_child_labels:
                direct_child_labels.append(row["label"])
            # A review pass covers the node's own content and the soundness of
            # its *declared* dependencies, so only a direct dependent's pass was
            # taken against what just changed. Deeper nodes keep theirs and
            # re-promote on their own through `_reevaluate_pending_closure` as the
            # chain heals; clearing them would throw away the very state that
            # machinery runs on and put every descendant in front of a human for a
            # review nothing invalidated. Demotion still walks the whole cone.
            if node_id in direct_child_set and row["review_state"] == "local_verified":
                self._update_node_columns(
                    conn,
                    node_id,
                    review_state="unreviewed",
                    reviewed_at=None,
                    reviewed_by=None,
                    updated_at=now,
                )
                self._log_change(
                    conn,
                    node_id,
                    row["label"],
                    "clear_review_pass",
                    actor,
                    field="review_state",
                    old_value="local_verified",
                    new_value="unreviewed",
                    created_at=now,
                    cascade=cascade,
                    reason=reason,
                )
            if row["status"] == "verified":
                self._update_node_columns(
                    conn,
                    node_id,
                    status="provisional",
                    status_changed_at=now,
                    status_changed_by=actor,
                    updated_at=now,
                )
                self._log_change(
                    conn,
                    node_id,
                    row["label"],
                    "unverify",
                    actor,
                    field="status",
                    old_value="verified",
                    new_value="provisional",
                    created_at=now,
                    cascade=cascade,
                    reason=reason,
                )
            for child in conn.execute(
                "SELECT node_id FROM dependencies WHERE depends_on_node_id = ?",
                (node_id,),
            ).fetchall():
                queue.append(child["node_id"])
        return direct_child_labels

    def apply_shared_derived_state(
        self,
        *,
        stale_reviews: Sequence[str] = (),
        written: Sequence[str] = (),
        reason: str,
    ) -> None:
        """Recompute a sharing install's derived state over its assembled result.

        Runs inside the install's own transaction, after every row has landed
        (sharing.md §"Bulk helpers and their order"). ``stale_reviews`` names the
        nodes whose review pass the install left inapplicable — the result gives
        them dependencies the side the pass came from did not review them over —
        and each loses its pass with a `clear_review_pass` change row carrying
        ``reason``. The promotion closure uses derived flags and recomputes
        `verified` as the least fixed point over the provisional
        and verified nodes: a node whose review pass stands, that carries no
        flag, and whose dependencies are all verified or locked and unflagged.
        A node in ``written`` keeps the `status_changed_at` its unit carried;
        any other node whose status moves takes this pass's time. The overlay
        and the status are projections, so neither writes a change row.
        """
        now = utc_now()
        with self._write_transaction() as conn:
            for uid in sorted({str(uid) for uid in stale_reviews}):
                row = conn.execute(
                    "SELECT node_id, label, review_state FROM nodes WHERE uid = ?", (uid,)
                ).fetchone()
                if row is None or row["review_state"] != "local_verified":
                    continue
                self._update_node_columns(
                    conn,
                    int(row["node_id"]),
                    review_state="unreviewed",
                    reviewed_at=None,
                    reviewed_by=None,
                )
                self._log_change(
                    conn,
                    int(row["node_id"]),
                    row["label"],
                    "clear_review_pass",
                    "system",
                    field="review_state",
                    old_value="local_verified",
                    new_value="unreviewed",
                    created_at=now,
                    reason=reason,
                )
            self._rederive_verified(conn, written={str(uid) for uid in written}, now=now)

    @staticmethod
    def _verification_closure(
        graph: FlagGraph, rows: dict[int, sqlite3.Row], candidates: set[int],
        is_flagged: Callable[[int], bool], trusted_statuses: set[str],
    ) -> list[int]:
        """Resolve each candidate's blocked prerequisite count in dependency order."""
        pending = {
            node_id: sum(
                rows[parent]["status"] not in trusted_statuses or is_flagged(parent)
                for parent in graph.parents.get(node_id, ())
            )
            for node_id in candidates
            if not is_flagged(node_id)
        }
        queue = deque(sorted(node_id for node_id, count in pending.items() if not count))
        promoted: list[int] = []
        while queue:
            node_id = queue.popleft()
            promoted.append(node_id)
            for child in sorted(graph.children.get(node_id, ())):
                if child in pending:
                    pending[child] -= 1
                    if pending[child] == 0:
                        queue.append(child)
        return promoted

    @staticmethod
    def _verification_rows(
        conn: sqlite3.Connection, ids: set[int] | None = None,
    ) -> dict[int, sqlite3.Row]:
        sql = "SELECT node_id, uid, label, status, review_state FROM nodes"
        params = ()
        if ids is not None:
            sql += " WHERE node_id IN (SELECT value FROM json_each(?))"
            params = (json.dumps(list(ids)),)
        return {row["node_id"]: row for row in conn.execute(sql, params)}

    def _rederive_verified(self, conn: sqlite3.Connection, *, written: set[str], now: str) -> None:
        """Set verified to its least fixed point over the assembled sharing result."""
        graph = read_flag_graph(conn)
        flags = graph.derive()
        rows = self._verification_rows(conn)
        candidates = {
            node_id for node_id, row in rows.items() if row["status"] in {"provisional", "verified"}
        }
        verified = set(self._verification_closure(
            graph, rows, {node_id for node_id in candidates if rows[node_id]["review_state"] == "local_verified"},
            lambda node_id: flags[node_id].flagged, {"locked"},
        ))
        for node_id in sorted(candidates):
            row = rows[node_id]
            status = "verified" if node_id in verified else "provisional"
            if status == row["status"]:
                continue
            if row["uid"] in written:
                self._update_node_columns(conn, node_id, status=status)
            else:
                self._update_node_columns(
                    conn, node_id, status=status, status_changed_at=now, status_changed_by="system",
                )

    def _promote_verified(
        self, conn: sqlite3.Connection, node_id: int, label: str, *, now: str,
        cascade: CascadeMark | None,
    ) -> None:
        self._update_node_columns(
            conn, node_id, status="verified", status_changed_at=now,
            status_changed_by="system", updated_at=now,
        )
        self._log_change(
            conn, node_id, label, "verify", "system", field="status",
            old_value="provisional", new_value="verified", created_at=now, cascade=cascade,
        )

    def _try_promote_verified(
        self, conn: sqlite3.Connection, node_id: int, *, now: str,
        cascade: CascadeMark | None = None, flag: FlagState | None = None,
    ) -> bool:
        row = self._get_node_row(conn, node_id)
        if row["status"] != "provisional" or row["review_state"] != "local_verified":
            return False
        candidate = flag if flag is not None else flag_states(conn, rows=(row,))[node_id]
        # A stable node without any flag already rules out a flagged parent.
        if candidate.flagged or conn.execute(
            """
            SELECT 1 FROM dependencies d JOIN nodes parent ON parent.node_id = d.depends_on_node_id
            WHERE d.node_id = ? AND parent.status NOT IN ('verified', 'locked') LIMIT 1
            """,
            (node_id,),
        ).fetchone() is not None:
            return False
        self._promote_verified(conn, node_id, row["label"], now=now, cascade=cascade)
        return True

    def _promote_released_flags(
        self, conn: sqlite3.Connection, graph: FlagGraph, flags: dict[int, FlagState],
        seeds: set[int], *, now: str, cascade: CascadeMark | None = None,
        anchor_id: int | None = None, rows: dict[int, sqlite3.Row] | None = None,
    ) -> list[int]:
        if not seeds:
            return []
        if rows is None:
            rows = self._verification_rows(conn)
        promoted = self._released_promotions(
            graph, rows, graph.descendants(seeds, stable_only=True), lambda node_id: flags[node_id].flagged,
        )
        if promoted:
            self._verify_node_rows(conn, promoted, now=now)
            self._log_verifications(
                conn, [(node_id, rows[node_id]["label"]) for node_id in promoted],
                now=now, cascade=cascade, anchor_id=anchor_id,
            )
        return promoted

    def _released_promotions(
        self, graph: FlagGraph, rows: dict[int, sqlite3.Row], affected: set[int],
        is_flagged: Callable[[int], bool],
    ) -> list[int]:
        candidates = {
            node_id for node_id in affected
            if rows[node_id]["status"] == "provisional"
            and rows[node_id]["review_state"] == "local_verified"
        }
        return self._verification_closure(
            graph, rows, candidates, is_flagged, {"verified", "locked"},
        )

    def _flag_clear_frontier(
        self, conn: sqlite3.Connection, graph: FlagGraph, flags: dict[int, FlagState],
        released: set[int], *, rows: dict[int, sqlite3.Row] | None = None,
        promoted: Sequence[int] = (),
    ) -> set[int]:
        if not released:
            return set()
        if rows is None:
            rows = self._verification_rows(conn)
        newly_verified = set(promoted)
        return {
            node_id for node_id in released
            if rows[node_id]["status"] == "provisional"
            and rows[node_id]["review_state"] == "unreviewed"
            and all(
                (parent in newly_verified or rows[parent]["status"] in {"verified", "locked"})
                and not flags[parent].flagged
                for parent in graph.parents.get(node_id, ())
            )
        }

    def _reevaluate_pending_closure(
        self, conn: sqlite3.Connection, seed_node_ids: Sequence[int], *,
        now: str, cascade: CascadeMark | None = None,
    ) -> None:
        candidates = {
            row["node_id"] for row in conn.execute(
                """
                WITH RECURSIVE descendants(node_id) AS (
                    SELECT d.node_id FROM json_each(?) seeds
                    JOIN nodes seed ON seed.node_id = seeds.value AND seed.status != 'prenode'
                    JOIN dependencies d ON d.depends_on_node_id = seeds.value
                    JOIN nodes child ON child.node_id = d.node_id AND child.status != 'prenode'
                    UNION
                    SELECT d.node_id FROM descendants x
                    JOIN dependencies d ON d.depends_on_node_id = x.node_id
                    JOIN nodes child ON child.node_id = d.node_id AND child.status != 'prenode'
                )
                SELECT n.node_id FROM descendants x JOIN nodes n ON n.node_id = x.node_id
                WHERE n.status = 'provisional' AND n.review_state = 'local_verified'
                """,
                (json.dumps(list(seed_node_ids)),),
            )
        }
        if not candidates:
            return
        graph = read_flag_graph(conn, candidates, include_prenode_parents=True)
        flags = graph.derive()
        rows = self._verification_rows(conn, set(graph.nodes))
        self._promote_released_flags(
            conn, graph, flags, candidates, now=now, cascade=cascade, rows=rows,
        )

    def _promote_after_flag_migration(
        self, conn: sqlite3.Connection, before: dict[int, FlagState],
    ) -> None:
        if not before:
            return
        graph = read_flag_graph(conn)
        after = graph.derive()
        now = utc_now()
        lost = self._record_inheritance_change(
            conn, before, after, anchor=None, cause="migration", now=now, cascade=None,
        )
        released = {node_id for node_id in lost if not after[node_id].flagged}
        self._promote_released_flags(conn, graph, after, released, now=now)

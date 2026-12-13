"""Node deletion + repair-delete dependent rewriting."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from typing import Any

from ..common import Actor, effective_workflow_flag, utc_now
from ..errors import ConflictError, NotFoundError, ValidationError
from .changelog import CascadeMark
from .flag_state import read_flag_graph
from .node_models import DeleteInventory, DeleteResult

# How many labels a refusal names before it counts the rest.
_NAMED_LABELS = 10

# How many nodes one read of their dependents names: SQLite bounds the
# variables a statement binds (32,766 by default, 999 in builds before 3.32).
_DEPENDENTS_PER_READ = 500


def _label_list(labels: Sequence[str]) -> str:
    """``A, B, C``, or the first ten and ``and {m} more`` after them."""
    named = list(labels[:_NAMED_LABELS])
    rest = len(labels) - len(named)
    return f"{', '.join(named)} and {rest} more" if rest > 0 else ", ".join(named)


def deleted_dependency_label(row: Mapping[str, Any]) -> str | None:
    if (
        row.get("operation") != "update"
        or row.get("field") != "dependencies"
        or not row.get("cascade_id")
    ):
        return None
    reason = row.get("reason") or ""
    prefix = "upstream deleted: "
    if reason.startswith(prefix):
        return reason[len(prefix):] or None
    anchor = row.get("cascade_anchor_label")
    if (
        not reason and anchor
        and anchor in (row.get("old_value") or "").split(",")
        and anchor not in (row.get("new_value") or "").split(",")
    ):
        return anchor
    return None


class _NodeDeletionMixin:
    """Stable + prenode delete, with repair-delete dependent rewriting."""

    def delete_node(
        self,
        *,
        label: str,
        actor: Actor = "agent",
        repair: bool = False,
        dry_run: bool = False,
    ) -> DeleteResult | DeleteInventory:
        """Delete a ``prenode``, ``provisional`` or ``verified`` node.

        The refusals come in the order of what the node is, then of who asks,
        each raised before anything is written: a label that does not resolve;
        a locked node; a node that a locked node declares as a dependency; an
        agent, with the effective ``workflow.auto_node_edits`` off, deleting a
        verified node or passing ``repair=True``; a node with dependents where
        ``repair`` is false.

        ``dry_run=True`` answers the same refusals but the last, and returns
        the :class:`DeleteInventory` of what a delete would meet, reading
        inside one snapshot and writing nothing.
        """
        self._require_initialized()
        for name, value in (("repair", repair), ("dry_run", dry_run)):
            if not isinstance(value, bool):
                # The refusal of a repair or a dry_run that is no boolean.
                raise ValidationError(f"{name} must be true or false.")
        if dry_run:
            with self._read_transaction() as conn:
                node_id, row, dependents = self._delete_plan_in_conn(
                    conn, label, actor=actor, repair=repair
                )
                blocking = [dependent for dependent in dependents if not dependent["husk"]]
                return DeleteInventory(
                    label=row["label"],
                    dependents=[
                        {"label": dependent["label"], "status": dependent["status"]}
                        for dependent in blocking
                    ],
                    downstream=self._stable_count_below_in_conn(
                        conn,
                        node_id,
                        [int(dependent["node_id"]) for dependent in blocking if not dependent["prenode"]],
                    ),
                )
        with self._write_transaction(expected=(ConflictError, NotFoundError)) as conn:
            node_id, row, dependents = self._delete_plan_in_conn(
                conn, label, actor=actor, repair=repair
            )
            now = utc_now()
            # A husk's edge is bookkeeping on a draft that has
            # already closed, so it is not downstream work the delete would
            # break and it does not gate the normal surface. An *open* prenode
            # is live declared work and still blocks. Either way every edge is
            # rewritten below — `dependencies.depends_on_node_id` is
            # ON DELETE RESTRICT, so the row cannot go while an edge points at it.
            blocking = [dependent for dependent in dependents if not dependent["husk"]]
            # Two different questions, so two different lists. Blocking is about
            # live work the delete would break, which an open prenode is. This
            # names the dependents that come out of the cascade carrying a repair
            # flag, and no prenode does — ``_ensure_own_flag`` skips them all, so an
            # open prenode belongs here no more than a husk does.
            affected_dependents = [
                dependent["label"] for dependent in dependents if not dependent["prenode"]
            ]
            affected_drafts: list[str] = []
            if blocking and not repair:
                count = len(blocking)
                # The refusal of a deletion with dependents and no repair.
                raise ConflictError(
                    f"{row['label']} has {count} dependent{'' if count == 1 else 's'}: "
                    f"{_label_list([dependent['label'] for dependent in blocking])}. "
                    "A repair delete removes that dependency from each; the graph "
                    "nodes among them lose their review pass and receive their own "
                    "flag if they lack one. Nodes directly below them lose their "
                    "review pass too, and verified nodes at or below them return "
                    "to provisional."
                )
            graph = read_flag_graph(conn) if affected_dependents else None
            before = graph.derive() if graph is not None else {}
            cascade = None
            if dependents:
                # One delete → one pulse cascade: every consequence row (edge
                # rewrites, flags, downstream invalidation) shares this mark,
                # anchored on the deleted node's snapshotted label so it still
                # reads "«A» deleted → N affected" after A itself is gone.
                cascade = self._new_cascade_mark(row["label"])
                for dependent in dependents:
                    remaining = self._rewrite_deleted_dependency(
                        conn, dependent, node_id, actor=actor, now=now, cascade=cascade
                    )
                    handle = dependent["open_draft"]
                    if handle is not None and dependent["node_id"] != node_id:
                        self._sync_draft_dependencies(conn, handle, remaining, now=now)
                        affected_drafts.append(handle)
                    # The dependent loses its own review pass and, where it is
                    # verified — a verified node's direct dependents can be —
                    # its status; both rows carry the delete as their reason.
                    self._invalidate_self_review(
                        conn, dependent["node_id"], actor="system", now=now,
                        cascade=cascade,
                        reason=f"upstream deleted: {row['label']}",
                    )
                    raised = self._ensure_own_flag(
                        conn, dependent["node_id"], reason=f"upstream deleted: {row['label']}",
                        now=now, cascade=cascade,
                    )
                    if raised and graph is not None:
                        graph.set_own(dependent["node_id"], True, f"upstream deleted: {row['label']}")
                    self._invalidate_downstream(
                        conn,
                        dependent["node_id"],
                        actor="system",
                        reason=f"upstream deleted: {row['label']}",
                        cascade=cascade,
                    )
            lost = set()
            if graph is not None:
                anchor = graph.nodes[node_id]
                graph.remove(node_id)
                after = graph.derive()
                lost = self._record_inheritance_change(
                    conn, before, after, anchor=anchor, cause="delete", now=now, cascade=cascade,
                )

            self._log_change(conn, node_id, row["label"], "delete", actor, created_at=now)
            # The prenode of an open Stage: a Stage that lists a product is
            # resolved, the prenode's report carried to its products before the
            # prenode's row goes; one that lists none is abandoned.
            draft_row = None
            listed: list[sqlite3.Row] = []
            if row["status"] == "prenode":
                draft_row = self._get_draft_row(conn, row["label"])
                if draft_row is not None and draft_row["resolution_state"] != "open":
                    draft_row = None
                if draft_row is not None:
                    listed = self._listed_products(conn, draft_row["draft_handle"])
                    if listed:
                        self._resolve_draft_at_prenode_deletion(
                            conn, draft_row, listed, resolved_at=now, resolved_by=actor
                        )
            self._delete_node_row(conn, node_id)
            if graph is not None:
                self._promote_released_flags(conn, graph, after, lost, now=now, cascade=cascade)
            if draft_row is not None:
                if not listed:
                    self._abandon_draft(
                        conn,
                        draft_handle=draft_row["draft_handle"],
                        resolved_at=now,
                        resolved_by=actor,
                    )
                self._log_change(
                    conn,
                    None,
                    row["label"],
                    "resolve_draft",
                    actor,
                    field="draft_handles.resolution_state",
                    old_value="open",
                    new_value="resolved" if listed else "abandoned",
                    created_at=now,
                )
        return DeleteResult(
            deleted_label=row["label"],
            affected_dependents=affected_dependents,
            affected_drafts=sorted(affected_drafts),
        )

    def _rewrite_deleted_dependency(
        self,
        conn: sqlite3.Connection,
        dependent: sqlite3.Row,
        deleted_id: int,
        *,
        actor: Actor,
        now: str,
        cascade: CascadeMark,
    ) -> list[str]:
        dependent_id = dependent["node_id"]
        old_dependencies = self._load_dependency_labels(conn, dependent_id)
        self._remove_dependency_edge(conn, node_id=dependent_id, depends_on_node_id=deleted_id)
        new_dependencies = self._load_dependency_labels(conn, dependent_id)
        self._log_change(
            conn,
            dependent_id,
            dependent["label"],
            "update",
            actor,
            field="dependencies",
            old_value=self._dump_list(old_dependencies),
            new_value=self._dump_list(new_dependencies),
            created_at=now,
            cascade=cascade,
            reason=f"upstream deleted: {cascade.anchor_label}",
        )
        return new_dependencies

    def delete_shared_nodes(
        self, uids: Sequence[str], *, rewired: Sequence[str] = ()
    ) -> dict[str, CascadeMark]:
        """Delete the nodes a sharing install's result drops, as a repair delete
        does, though a locked dependent does not refuse it.

        Every edge into a deleted node goes first, since the column refuses a
        deletion an edge still points at. A dependent the result keeps loses its
        edge the way `delete_node(repair=True)` rewrites one: the edge change is
        logged, its own review pass and its direct dependents' go, and it takes a
        direct concern `upstream deleted: <label>`. A dependent in ``rewired`` —
        a node the install writes, whose written dependencies are the result's —
        and a dependent deleted with it lose the edge and nothing else. The
        overlay and the statuses are left to the install's derived-state pass
        (sharing.md §"Bulk helpers and their order").

        Return the deletion marks by UID so the final draft repairs can use
        the same cascade as the edge removals they record.
        """
        targets = sorted({str(uid) for uid in uids})
        cascades: dict[str, CascadeMark] = {}
        if not targets:
            return cascades
        exempt = set(targets) | {str(uid) for uid in rewired}
        now = utc_now()
        with self._write_transaction() as conn:
            index = self._node_ids_by_uid(conn)
            doomed = [(index[uid], uid) for uid in targets if uid in index]
            for node_id, node_uid in doomed:
                row = self._get_node_row(conn, node_id)
                dependents = conn.execute(
                    """
                    SELECT n.node_id, n.uid, n.label
                    FROM dependencies d
                    JOIN nodes n ON n.node_id = d.node_id
                    WHERE d.depends_on_node_id = ?
                    ORDER BY n.label ASC
                    """,
                    (node_id,),
                ).fetchall()
                cascade = self._new_cascade_mark(row["label"])
                cascades[node_uid] = cascade
                reason = f"upstream deleted: {row['label']}"
                for dependent in dependents:
                    if dependent["uid"] in exempt:
                        self._remove_dependency_edge(
                            conn, node_id=dependent["node_id"], depends_on_node_id=node_id
                        )
                        continue
                    self._rewrite_deleted_dependency(
                        conn, dependent, node_id, actor="human", now=now, cascade=cascade
                    )
                    self._invalidate_self_review(
                        conn, dependent["node_id"], actor="system", now=now,
                        cascade=cascade, reason=reason,
                    )
                    self._ensure_own_flag(conn, dependent["node_id"], reason=reason, now=now, cascade=cascade)
                    self._invalidate_downstream(
                        conn,
                        dependent["node_id"],
                        actor="system",
                        reason=reason,
                        cascade=cascade,
                    )
                self._log_change(conn, node_id, row["label"], "delete", "human", created_at=now)
                self._delete_node_row(conn, node_id)
        return cascades

    def _resolve_for_delete(self, conn: sqlite3.Connection, label: str) -> tuple[int, sqlite3.Row]:
        if self._is_draft_label(label):
            draft_row = self._get_draft_row(conn, self._normalize_draft_handle(label))
            if draft_row is None or draft_row["origin_node_id"] is None:
                raise NotFoundError(f"Draft origin node not found for {label}")
            node_id = draft_row["origin_node_id"]
        else:
            node_id = self._resolve_node_id(conn, label, allow_drafts=False)
        return node_id, self._get_node_row(conn, node_id)

    def _delete_plan_in_conn(
        self, conn: sqlite3.Connection, label: str, *, actor: Actor, repair: bool
    ) -> tuple[int, sqlite3.Row, list[sqlite3.Row]]:
        """Resolve the node a delete names and raise the refusals that come
        before its dependents' count, in their order; the node and every edge
        declared into it, one row per dependent in label order.

        A lock holds against every actor, whatever ``repair`` says, so a locked
        node and a node that a locked node declares are refused before the
        actor's own permission is read: the user is never sent to a setting for
        a deletion a lock still refuses.
        """
        node_id, row = self._resolve_for_delete(conn, label)
        stored = row["label"]
        if row["status"] == "locked":
            # The refusal of a locked node.
            raise ConflictError(
                f"{stored} is locked, and a locked node is not deleted. It has to "
                "be unlocked first."
            )
        dependents = conn.execute(
            """
            SELECT n.node_id, n.label, n.status,
                   n.status = 'prenode' AS prenode,
                   (n.status = 'prenode'
                    AND dh.resolution_state IN ('resolved', 'abandoned')) AS husk,
                   CASE WHEN n.status = 'prenode' AND dh.resolution_state = 'open'
                        THEN dh.draft_handle END AS open_draft
            FROM dependencies d
            JOIN nodes n ON n.node_id = d.node_id
            LEFT JOIN draft_handles dh ON dh.origin_node_id = n.node_id
            WHERE d.depends_on_node_id = ?
            ORDER BY n.label ASC
            """,
            (node_id,),
        ).fetchall()
        locked = [dependent["label"] for dependent in dependents if dependent["status"] == "locked"]
        if locked:
            # The refusal of a node that a locked node declares.
            raise ConflictError(
                f"{stored} is not deleted while a locked node depends on it: "
                f"{_label_list(locked)}. A locked node has to be unlocked first."
            )
        if actor == "agent" and (row["status"] == "verified" or repair):
            # Deleting a verified node, and rewriting a node's live dependents,
            # are both the user's decisions: the autonomy delegation,
            # ``auto_node_edits``, is the gate that fits, and
            # ``flag_repair_mode``, a scope on one flagged node, opens neither.
            if not effective_workflow_flag(self.load_config(), "auto_node_edits"):
                if row["status"] == "verified":
                    # The refusal of an agent's deletion of a verified node with the setting off.
                    raise ConflictError(
                        f"Deleting the verified node {stored} is the user's "
                        "decision, and workflow.auto_node_edits is off "
                        "(workflow.full_auto also turns it on). Until the user "
                        "enables it, put the deletion to them."
                    )
                raise ConflictError(
                    f"Deleting {stored} with repair=true rewrites every node that "
                    "declares it as a dependency, and workflow.auto_node_edits is "
                    "off (workflow.full_auto also turns it on). Until the user "
                    "enables it, put the deletion to them."
                )
        return node_id, row, dependents

    def _stable_count_below_in_conn(
        self, conn: sqlite3.Connection, node_id: int, roots: Sequence[int]
    ) -> int:
        """The stable nodes strictly below ``roots``, a dry run's own read-only
        walk over the edges a repair delete's cascade follows.

        ``roots`` are the stable dependents of ``node_id``. Neither they nor
        ``node_id`` itself are counted, so a node that is a dependent and also
        below another counts as a dependent, and a cycle back through the node
        being deleted stops there. The walk passes through prenodes, as the
        cascade's does, and counts none. Each read of dependents names at most
        ``_DEPENDENTS_PER_READ`` nodes, so a frontier of any width stays within
        the engine's bound on the variables one statement binds.
        """
        seen = {int(node_id), *(int(root) for root in roots)}
        frontier = sorted({int(root) for root in roots})
        below: set[int] = set()
        while frontier:
            reached: list[int] = []
            for start in range(0, len(frontier), _DEPENDENTS_PER_READ):
                batch = frontier[start:start + _DEPENDENTS_PER_READ]
                for edge in self.dependents_of_nodes_in_conn(conn, batch):
                    child = int(edge["node_id"])
                    if child in seen:
                        continue
                    seen.add(child)
                    reached.append(child)
                    if edge["status"] != "prenode":
                        below.add(child)
            frontier = reached
        return len(below)

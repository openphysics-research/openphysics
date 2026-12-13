"""Table owner for `nodes`: node row loading + label resolution."""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Mapping, Sequence

from ..common import Actor, NodeRecord, normalize_label, utc_now
from ..errors import ConflictError, NotFoundError, ValidationError
from ._internal import new_uid
from .flag_state import FlagState, flag_states
from .node_metadata import downstream_affected_for_node
from .node_models import HumanNodeDetail, NodeWriteResult
from .papers import match_do_not_build_refs


def _node_record(
    row: sqlite3.Row,
    *,
    dependencies: list[str],
    tags: list[str],
    variables_introduced: list[str],
    variables_used: list[str],
    assumptions: list[str],
    paper_references: list[str],
    do_not_build_references: list[str],
    flag: FlagState,
) -> NodeRecord:
    """Assemble one `NodeRecord` from a `nodes` row plus its resolved satellites.

    Single-node and whole-graph loading differ only in how the satellites are
    fetched, so both hand them to this builder.
    """
    return NodeRecord(
        label=row["label"],
        description=row["description"],
        content=row["content"],
        status=row["status"],
        review_state=row["review_state"],
        reviewed_at=row["reviewed_at"],
        reviewed_by=row["reviewed_by"],
        flagged=flag.flagged,
        flag_reason=flag.reason,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        status_changed_at=row["status_changed_at"],
        status_changed_by=row["status_changed_by"],
        notes=row["notes"],
        dependencies=dependencies,
        tags=tags,
        variables_introduced=variables_introduced,
        variables_used=variables_used,
        assumptions=assumptions,
        paper_references=paper_references,
        do_not_build_references=do_not_build_references,
        provenance_report_id=row["provenance_report_id"],
        origin_report_id=row["origin_report_id"],
        flag_source=flag.source,
        flag_source_label=flag.source_label,
        flag_inherited_from=flag.inherited_from_label,
        uid=row["uid"],
        target_id=row["target_id"],
    )


class _NodeRepositoryMixin:
    """Reads and writes for the `nodes` table."""

    def rename_node(self, *, label: str, new_label: str, actor: Actor = "human") -> NodeWriteResult:
        self._require_initialized()
        if self._is_draft_label(label):
            raise ValidationError("Stable label rename does not accept draft handles.")
        if new_label is None:
            raise ValidationError("new_label must be non-empty.")
        requested_label = self._require_text("new_label", str(new_label))
        canonical_new_label = normalize_label(requested_label)
        if not canonical_new_label:
            raise ValidationError("new_label must normalize to a non-empty stable label.")
        if self.load_config().get("workflow", {}).get("labels_locked", True):
            raise ConflictError("Labels are locked. Unlock labels before renaming stable nodes.")

        with self._write_transaction() as conn:
            node_id = self._resolve_node_id(conn, label, allow_drafts=False)
            row = self._get_node_row(conn, node_id)
            old_label = row["label"]
            if canonical_new_label == old_label:
                return NodeWriteResult(
                    node=self._load_node(conn, node_id),
                    operation="noop",
                )
            collision = conn.execute(
                "SELECT node_id FROM nodes WHERE label = ? AND node_id != ?",
                (canonical_new_label, node_id),
            ).fetchone()
            if collision is not None:
                raise ConflictError(f"Stable label already exists: {canonical_new_label}")

            now = utc_now()
            self._update_node_columns(conn, node_id, label=canonical_new_label, updated_at=now)
            self._log_change(
                conn,
                node_id,
                canonical_new_label,
                "rename",
                actor,
                old_value=old_label,
                new_value=canonical_new_label,
                created_at=now,
            )
            return NodeWriteResult(
                node=self._load_node(conn, node_id),
                operation="rename",
            )

    def backfill_provenance_report_id(
        self, *, label: str, report_id: str
    ) -> bool:
        """Set ``provenance_report_id`` on a node/prenode after-the-fact.

        Used by ``comm.write_report`` to back-link the prenodes the subagent
        produced earlier in the run (when the report did not yet exist)
        to the report row this call just wrote. Only writes when the
        node currently has no ``provenance_report_id``; returns ``True``
        when the column was updated, ``False`` when the node already
        carried a provenance link (preserving the original attribution
        rather than overwriting it).
        """

        self._require_initialized()
        with self._write_transaction() as conn:
            node_id = self._resolve_node_id(conn, label, allow_drafts=True)
            row = conn.execute(
                "SELECT label, provenance_report_id, target_id, revision FROM nodes WHERE node_id = ?",
                (node_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"Node not found: {label}")
            # Already linked: keep the original attribution. This runs BEFORE the
            # source-of-truth guard below, because the guard exists to refuse a
            # *new* mis-attribution and there is none to refuse here — the column
            # is not being written either way. Raising instead would break the
            # documented one-way idempotence (``_backlink_artifacts_to_report``:
            # "a prenode already carrying a report id keeps it") for exactly the
            # case a repair lane produces: a report re-folding the same artifacts
            # after a revision bump, which fails the whole ``write_report`` for a
            # link that was never going to change.
            if row["provenance_report_id"] is not None:
                return False
            # Source-of-truth guard: the (pre)node's emission-time
            # (target_id, revision) pair is authoritative — it names the loop that
            # produced the node. If the back-linking report names a different
            # target OR a different target-revision, the node was emitted against
            # the wrong loop (e.g. a stale active-brief binding across a bump).
            # Surface it rather than silently re-attributing; the emission-time
            # pair is never overwritten.
            #
            # A prenode the owning loop legitimately carries into a later
            # target-revision does not reach here: ``store_prenode`` advances its
            # ``revision`` on that re-emission (the ``readvance_revision`` log
            # row), so the node and the new revision's report agree.
            report_row = conn.execute(
                "SELECT target_id, revision FROM communications WHERE id = ?",
                (str(report_id),),
            ).fetchone()
            report_target_id = report_row["target_id"] if report_row is not None else None
            report_revision = report_row["revision"] if report_row is not None else None
            if (
                row["target_id"] is not None
                and report_target_id is not None
                and row["target_id"] != report_target_id
            ):
                raise ValidationError(
                    f"Node '{label}' was emitted for target {row['target_id']!r} but its "
                    f"report is for target {report_target_id!r}. The prenode's emission "
                    "target is authoritative; reconcile the dispatch before reporting."
                )
            if (
                row["revision"] is not None
                and report_revision is not None
                and row["revision"] != report_revision
            ):
                raise ValidationError(
                    f"Node '{label}' was emitted in target-revision {row['revision']!r} "
                    f"but its report is for revision {report_revision!r} of the same "
                    "target. The prenode's emission revision is authoritative; a "
                    "cross-revision back-link signals a stale active-brief binding — "
                    "re-dispatch under the current revision with fresh handles, "
                    "referencing only stable nodes."
                )
            now = utc_now()
            self._update_node_columns(
                conn,
                node_id,
                provenance_report_id=report_id,
                updated_at=now,
            )
            self._log_change(
                conn,
                node_id,
                row["label"],
                "backfill_provenance",
                "system",
                field="provenance_report_id",
                new_value=report_id,
                created_at=now,
            )
            return True

    def _carry_origin_report_to_targets(
        self,
        conn: sqlite3.Connection,
        *,
        origin_node_id: int | None,
        target_node_ids: list[int],
        now: str | None = None,
    ) -> None:
        """Carry the origin prenode's author-report link onto its resolution
        targets' ``origin_report_id`` at curation.

        This is the derivation-evidence link — the author's report that produced
        the prenode. Moving it to ``origin_report_id`` frees each target's
        ``provenance_report_id`` for the producing (Curator's) report to back-fill
        via ``comm.write_report``. Write-once per target column; each carry logs
        a ``carry_origin_report`` change_log row (audit parity with
        ``backfill_provenance_report_id`` and the ``store_prenode`` backfill).

        ``now`` is the resolving caller's timestamp, so one curation's audit
        writes share one instant."""
        if origin_node_id is None:
            return
        origin = conn.execute(
            "SELECT origin_report_id, provenance_report_id FROM nodes WHERE node_id = ?",
            (origin_node_id,),
        ).fetchone()
        if origin is None:
            return
        # The prenode's derivation evidence is its own origin link when set, else
        # its producing (author) report — the report that minted the prenode.
        report_id = origin["origin_report_id"] or origin["provenance_report_id"]
        if report_id is None:
            return
        now = now or utc_now()
        for target_id in target_node_ids:
            row = conn.execute(
                "SELECT label, origin_report_id FROM nodes WHERE node_id = ?",
                (target_id,),
            ).fetchone()
            if row is not None and row["origin_report_id"] is None:  # write-once
                self._update_node_columns(
                    conn, target_id, origin_report_id=report_id, updated_at=now
                )
                self._log_change(
                    conn,
                    target_id,
                    row["label"],
                    "carry_origin_report",
                    "system",
                    field="origin_report_id",
                    new_value=report_id,
                    created_at=now,
                )

    def _load_node(
        self, conn: sqlite3.Connection, node_id: int, *, flag: FlagState | None = None,
    ) -> NodeRecord:
        row = self._get_node_row(conn, node_id)
        introduced, used = self._load_variables(conn, node_id)
        paper_references = self._load_json_string_list(row["paper_references"])
        return _node_record(
            row,
            dependencies=self._load_dependency_labels(conn, node_id),
            tags=self._load_tags(conn, node_id),
            variables_introduced=introduced,
            variables_used=used,
            assumptions=self._load_assumptions(conn, node_id),
            paper_references=paper_references,
            do_not_build_references=self._match_do_not_build_refs(conn, paper_references),
            flag=flag if flag is not None else flag_states(conn, rows=(row,))[node_id],
        )

    def _load_nodes(
        self, conn: sqlite3.Connection, rows: Sequence[sqlite3.Row]
    ) -> list[NodeRecord]:
        """Batched :meth:`_load_node` for whole-graph reads: one query per
        satellite table, then assembly in Python.

        ``rows`` are full `nodes` rows (``SELECT *``) in the caller's order; the
        returned records follow it. Each satellite read covers its whole table
        and the assembly takes each node's slice, so the query count is fixed.
        """
        dependency_ids, dependencies = self._load_dependencies_by_node(conn)
        tags = self._load_tags_by_node(conn)
        variables = self._load_variables_by_node(conn)
        assumptions = self._load_assumptions_by_node(conn)
        references = {
            int(row["node_id"]): self._load_json_string_list(row["paper_references"])
            for row in rows
        }
        prefixes = (
            self._do_not_build_prefixes(conn) if any(references.values()) else []
        )
        flags = flag_states(conn, rows=rows, dependency_ids=dependency_ids)

        records: list[NodeRecord] = []
        for row in rows:
            node_id = int(row["node_id"])
            introduced, used = variables.get(node_id, ([], []))
            paper_references = references[node_id]
            records.append(
                _node_record(
                    row,
                    dependencies=dependencies.get(node_id, []),
                    tags=tags.get(node_id, []),
                    variables_introduced=introduced,
                    variables_used=used,
                    assumptions=assumptions.get(node_id, []),
                    paper_references=paper_references,
                    do_not_build_references=match_do_not_build_refs(
                        paper_references, prefixes
                    ),
                    flag=flags[node_id],
                )
            )
        return records

    def _load_human_node_detail(
        self,
        conn: sqlite3.Connection,
        node_id: int,
        *,
        draft_row: sqlite3.Row | None = None,
    ) -> HumanNodeDetail:
        dependencies = self._node_link_rows(conn, node_id, direction="dependencies")
        dependents = self._node_link_rows(conn, node_id, direction="dependents")
        selected = {node_id, *(row["node_id"] for row in dependencies + dependents)}
        flags = flag_states(conn, selected)
        flag = flags[node_id]
        node = self._load_node(conn, node_id, flag=flag)
        change_history, flag_members = self._load_change_history(conn, node_id, flag.uid)
        detail = HumanNodeDetail(
            node=node,
            annotations=self._load_annotations(conn, node_id),
            provenance=self._load_provenance_records(conn, node_id),
            flag_history=self._load_flag_history(conn, flag, change_history, flag_members),
            change_history=change_history,
            dependency_details=self._node_link_records(dependencies, flags),
            dependent_details=self._node_link_records(dependents, flags),
            downstream_affected=downstream_affected_for_node(conn, node_id),
        )
        if flag.own:
            detail.active_flag_judgment = self._load_active_flag_judgment(conn, node_id)
            detail.clear_suggestion_judgment = self._load_clear_suggestion_judgment(conn, node_id)
            detail.flag_token = self._own_flag_token(conn, flag)
        if draft_row is not None:
            detail.draft_handle = draft_row["draft_handle"]
            detail.draft_resolution_state = draft_row["resolution_state"]
            detail.draft_target_labels = self._load_draft_target_labels(conn, draft_row["draft_handle"])
            # The verdicts belong to the open draft's own prenode: a product
            # the Stage records carries the same draft row and none of them.
            if (
                draft_row["resolution_state"] == "open"
                and draft_row["origin_node_id"] is not None
                and int(draft_row["origin_node_id"]) == int(node_id)
                and node.status == "prenode"
            ):
                detail.critic_verdicts = self._critic_verdicts_in_conn(conn, node_id=int(node_id))
        return detail

    def _resolve_node_id(self, conn: sqlite3.Connection, label: str, *, allow_drafts: bool) -> int:
        normalized = self._normalize_draft_handle(label) if self._is_draft_label(label) else normalize_label(label)
        query = "SELECT node_id FROM nodes WHERE label = ?"
        params: tuple[Any, ...] = (normalized,)
        if not allow_drafts and normalized.startswith("draft:"):
            raise NotFoundError(f"Stable node not found: {normalized}")
        if not normalized.startswith("draft:") and not allow_drafts:
            query += " AND status != 'prenode'"
        row = conn.execute(query, params).fetchone()
        if row is None:
            raise NotFoundError(f"Node not found: {normalized}")
        return row["node_id"]

    def _get_node_row(self, conn: sqlite3.Connection, node_id: int) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM nodes WHERE node_id = ?", (node_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"Node not found: {node_id}")
        return row

    def _validate_report_reference(
        self, conn: sqlite3.Connection, report_id: str | None, *, column: str
    ) -> None:
        """Require ``column`` to point at a `communications(kind='report')` row."""
        if report_id is None:
            return
        row = conn.execute(
            "SELECT kind FROM communications WHERE id = ?",
            (str(report_id),),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"{column} not found in communications: {report_id}")
        if row["kind"] != "report":
            raise ValidationError(
                f"{column} must reference a communications(kind='report') row; got kind={row['kind']}."
            )

    def _validate_provenance_report_id(
        self, conn: sqlite3.Connection, report_id: str | None
    ) -> None:
        self._validate_report_reference(
            conn, report_id, column="provenance_report_id"
        )

    def _validate_origin_report_id(
        self, conn: sqlite3.Connection, report_id: str | None
    ) -> None:
        self._validate_report_reference(conn, report_id, column="origin_report_id")

    def _validate_target_id(self, conn: sqlite3.Connection, target_id: str | None) -> None:
        """Require `target_id` to point at an existing `targets` row.

        The `nodes.target_id` FK is enforced by SQLite, but this pre-check raises
        a clear actionable error instead of a raw FK failure when a (pre)node is
        emitted against an unknown target. A ``None`` reaches the NOT NULL
        constraint instead, which the writers refuse ahead of: every creating
        surface resolves a target or refuses before it gets here.
        """
        if target_id is None:
            return
        row = conn.execute(
            "SELECT 1 FROM targets WHERE id = ?", (str(target_id),)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"target_id not found in targets: {target_id}")

    def nodes_for_target_in_conn(
        self, conn: sqlite3.Connection, target_id: str
    ) -> list[sqlite3.Row]:
        """Every ``nodes`` row stored under ``target_id``, in emission order.

        ``node_id``, ``uid``, ``label`` and ``status``, which is what a caller
        deciding what a target still carries needs: a row whose status is not
        ``prenode`` is stable graph work, and the prenode rows are the target's
        husks once its Stages are all closed. The target delete reads it
        (``targets.py`` ``target_delete``).
        """
        return conn.execute(
            """
            SELECT node_id, uid, label, status
            FROM nodes
            WHERE target_id = ?
            ORDER BY node_id ASC
            """,
            (target_id,),
        ).fetchall()

    def _node_uid(self, conn: sqlite3.Connection, node_id: int) -> str:
        """The travel identity of ``node_id``.

        The portable id other tables store as a value, so their row still names
        the node once the integer key is gone.
        """
        row = conn.execute(
            "SELECT uid FROM nodes WHERE node_id = ?", (int(node_id),)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"Node not found: {node_id}")
        return str(row["uid"])

    def _insert_node_row(
        self,
        conn: sqlite3.Connection,
        *,
        label: str,
        description: str,
        content: str,
        status: str,
        review_state: str,
        reviewed_at: str | None,
        reviewed_by: str | None,
        flagged: int,
        flag_reason: str | None,
        created_at: str,
        created_by: str,
        updated_at: str,
        status_changed_at: str,
        status_changed_by: str,
        notes: str,
        paper_references: str,
        target_id: str,
        revision: int,
        provenance_report_id: str | None = None,
        origin_role_set: str | None = None,
    ) -> int:
        """Insert a `nodes` row and return the new node_id.

        ``target_id`` and ``revision`` have no default: every node belongs to a
        target, so each caller settles the loop before the insert.
        """
        self._validate_provenance_report_id(conn, provenance_report_id)
        self._validate_target_id(conn, target_id)
        conn.execute(
            """
            INSERT INTO nodes (
                uid, label, description, content, status, review_state, reviewed_at, reviewed_by,
                flagged, flag_reason, created_at, created_by, updated_at, status_changed_at,
                status_changed_by, notes, paper_references, provenance_report_id, target_id,
                revision, origin_role_set
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                new_uid("node"),
                label,
                description,
                content,
                status,
                review_state,
                reviewed_at,
                reviewed_by,
                flagged,
                flag_reason,
                created_at,
                created_by,
                updated_at,
                status_changed_at,
                status_changed_by,
                notes,
                paper_references,
                provenance_report_id,
                target_id,
                int(revision),
                origin_role_set,
            ),
        )
        return int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])

    def _verify_node_rows(
        self, conn: sqlite3.Connection, node_ids: Sequence[int], *, now: str,
    ) -> None:
        self._write_system_node_statuses(conn, node_ids, status="verified", now=now)

    @staticmethod
    def _write_system_node_statuses(
        conn: sqlite3.Connection, node_ids: Sequence[int], *, status: str, now: str,
    ) -> None:
        conn.execute(
            """
            UPDATE nodes SET status = ?, status_changed_at = ?,
                status_changed_by = 'system', updated_at = ?
            WHERE node_id IN (SELECT value FROM json_each(?))
            """,
            (status, now, now, json.dumps(node_ids)),
        )

    def _update_node_columns(
        self,
        conn: sqlite3.Connection,
        node_id: int,
        **columns: Any,
    ) -> None:
        """Update node columns and record actual content changes atomically.

        Comparing stored values here covers direct writes, accepted proposals
        and batch writes without treating a supplied unchanged body as an edit.
        """
        if not columns:
            return
        if "provenance_report_id" in columns:
            self._validate_provenance_report_id(conn, columns["provenance_report_id"])
        if "origin_report_id" in columns:
            self._validate_origin_report_id(conn, columns["origin_report_id"])
        if "target_id" in columns:
            self._validate_target_id(conn, columns["target_id"])
        previous = (
            conn.execute(
                "SELECT status, content FROM nodes WHERE node_id = ?", (node_id,)
            ).fetchone()
            if "content" in columns else None
        )
        set_clause = ", ".join(f"{col} = ?" for col in columns)
        conn.execute(
            f"UPDATE nodes SET {set_clause} WHERE node_id = ?",
            (*columns.values(), node_id),
        )
        if previous is not None and previous["content"] != columns["content"]:
            self._record_node_content_change(
                conn, node_id, is_prenode=previous["status"] == "prenode"
            )

    def _delete_node_row(self, conn: sqlite3.Connection, node_id: int) -> None:
        """Delete one node row, moving the revisions its cascades reach beyond `graph`.

        The delete clears the node from the Critic judgments that named it and
        drops its viewer position, which the `product_judgment` and
        `presentation_state` families publish (sharing.md §"Preview validity").
        Every other family it reaches moves `graph`, with the change row the
        caller logs. Deleting a stable product dirties its resolved Stage links
        before the foreign key is nulled; deleting narrative text clears none.
        """
        subject = conn.execute(
            "SELECT status, uid FROM nodes WHERE node_id = ?", (node_id,)
        ).fetchone()
        if subject is not None:
            self._drop_installed_concern_mark(conn, subject["uid"])
        if subject is not None and subject["status"] != "prenode":
            self._record_node_content_change(conn, node_id, is_prenode=False)
        judged = conn.execute(
            "SELECT 1 FROM product_judgments WHERE node_id = ? LIMIT 1", (node_id,)
        ).fetchone()
        placed = conn.execute(
            "SELECT 1 FROM node_layout WHERE node_id = ?", (node_id,)
        ).fetchone()
        conn.execute("DELETE FROM nodes WHERE node_id = ?", (node_id,))
        if judged is not None:
            self._bump_revision_in_conn(conn, "briefs", actor="system")
        if placed is not None:
            self._bump_revision_in_conn(conn, "presentation", actor="system")

    # --- shared-material install ------------------------------------------
    #
    # The `node` and `node_assessment` families' bulk helpers, per sharing.md
    # §"Bulk helpers and their order". Both write the same `nodes` row: the first
    # creates it and carries the published `kind`, the second carries the
    # published trust half and completes the status inverse. Raw SQL stays with
    # the table owner; `sharing/install.py` is the service that orders the
    # helpers and holds the transaction.

    def apply_shared_nodes(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """Write one `nodes` row per `node` unit, then its metadata children.

        Each row is a deserialized `node` unit: the table's own columns by name,
        with `dependencies`, `tags`, `node_variables` and `node_assumptions`
        alongside. `uid` is a portable identity, so the write is an upsert and
        only published columns move — `flagged`, `review_state` and the rest of
        the trust half belong to the node's `node_assessment`.

        `status` arrives as the `prenode` / `provisional` half of its inverse; a
        lock raises it to `locked` when the assessment lands. A stable unit
        keeps the `locked` or `verified` an existing stable row holds: the lock
        is the assessment's to change, which an install writes only where it
        differs, and `verified` is the derived-state pass's.

        Every node belongs to a Goal, so a `target` this workspace does not hold
        refuses the write; the two report links are nullable, so one that names
        no local row becomes null rather than a foreign-key failure that names
        neither the unit nor the family.

        `label` is unique, and the result may give a held node another label
        and its old one to another written node, so every held node the batch
        relabels leaves its label before any row is written.
        """
        if not rows:
            return
        with self._write_transaction() as conn:
            self._move_relabelled_nodes_aside(conn, rows)
            for row in rows:
                uid = str(row["uid"])
                target_id = row.get("target_id")
                if not self._shared_target_exists(conn, target_id):
                    raise ValidationError(
                        f"node {uid} names a Goal that is not in this workspace: "
                        f"{target_id}"
                    )
                provenance_report_id = row.get("provenance_report_id")
                if not self._shared_communication_exists(conn, provenance_report_id):
                    provenance_report_id = None
                origin_report_id = row.get("origin_report_id")
                if not self._shared_communication_exists(conn, origin_report_id):
                    origin_report_id = None
                previous = conn.execute(
                    "SELECT node_id, status, content FROM nodes WHERE uid = ?", (uid,)
                ).fetchone()
                conn.execute(
                    """
                    INSERT INTO nodes (
                        uid, label, description, content, status, created_at,
                        created_by, author_user, updated_at, status_changed_at,
                        status_changed_by, notes, paper_references,
                        provenance_report_id, origin_report_id, target_id,
                        revision, origin_role_set
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(uid) DO UPDATE SET
                        label = excluded.label,
                        description = excluded.description,
                        content = excluded.content,
                        status = CASE
                            WHEN excluded.status = 'prenode' THEN 'prenode'
                            WHEN nodes.status IN ('locked', 'verified') THEN nodes.status
                            ELSE excluded.status
                        END,
                        created_at = excluded.created_at,
                        created_by = excluded.created_by,
                        author_user = excluded.author_user,
                        updated_at = excluded.updated_at,
                        status_changed_at = excluded.status_changed_at,
                        status_changed_by = excluded.status_changed_by,
                        notes = excluded.notes,
                        paper_references = excluded.paper_references,
                        provenance_report_id = excluded.provenance_report_id,
                        origin_report_id = excluded.origin_report_id,
                        target_id = excluded.target_id,
                        revision = excluded.revision,
                        origin_role_set = excluded.origin_role_set
                    """,
                    (
                        uid,
                        row.get("label"),
                        row.get("description"),
                        row.get("content"),
                        row.get("status"),
                        row.get("created_at"),
                        row.get("created_by"),
                        row.get("author_user"),
                        row.get("updated_at"),
                        row.get("status_changed_at"),
                        row.get("status_changed_by"),
                        row.get("notes"),
                        json.dumps(list(row.get("paper_references") or [])),
                        provenance_report_id,
                        origin_report_id,
                        target_id,
                        row.get("revision"),
                        row.get("origin_role_set"),
                    ),
                )
                if previous is not None and previous["content"] != row.get("content"):
                    self._record_node_content_change(
                        conn, int(previous["node_id"]),
                        is_prenode=previous["status"] == "prenode",
                    )
            self._apply_shared_node_metadata(conn, rows)

    @staticmethod
    def _move_relabelled_nodes_aside(
        conn: sqlite3.Connection, rows: Sequence[Mapping[str, Any]]
    ) -> None:
        """Give every held node the batch writes under another label a
        placeholder label of its own, so each written label is free before any
        row takes it. The upsert that follows writes the unit's label."""
        written = {str(row["uid"]): row.get("label") for row in rows}
        moving = [
            str(held["uid"])
            for held in conn.execute("SELECT uid, label FROM nodes").fetchall()
            if str(held["uid"]) in written and held["label"] != written[str(held["uid"])]
        ]
        conn.executemany(
            "UPDATE nodes SET label = ? WHERE uid = ?",
            [(f"~{uid}", uid) for uid in moving],
        )

    def apply_shared_node_assessments(
        self, rows: Sequence[Mapping[str, Any]], *, checkpoint: bool = False,
    ) -> None:
        """Write the trust half of a `nodes` row from its `node_assessment` unit.

        Completes the status inverse: a prenode keeps its kind, a locked node
        becomes `locked`, everything else becomes `provisional`. `verified` is
        never written — it is derived, and the install's derived-state pass raises
        the nodes that earn it.

        The published concern is the node's own flag. Inheritance is derived
        from the assembled graph.
        """
        if not rows:
            return
        with self._write_transaction() as conn:
            for row in rows:
                uid = str(row["uid"])
                written = conn.execute(
                    """
                    UPDATE nodes SET
                        review_state = ?,
                        reviewed_at = ?,
                        reviewed_by = ?,
                        flagged = ?,
                        flag_reason = ?,
                        status = CASE
                            WHEN status = 'prenode' THEN 'prenode'
                            WHEN ? = 1 THEN 'locked'
                            ELSE 'provisional'
                        END
                    WHERE uid = ?
                    """,
                    (
                        row.get("review_state"),
                        row.get("reviewed_at"),
                        row.get("reviewed_by"),
                        row.get("flagged"),
                        row.get("flag_reason"),
                        1 if row.get("locked") else 0,
                        uid,
                    ),
                )
                if written.rowcount and not checkpoint:
                    if row.get("flagged"):
                        self._mark_installed_concern(conn, uid)
                    else:
                        self._drop_installed_concern_mark(conn, uid)

    def _node_ids_by_uid(self, conn: sqlite3.Connection) -> dict[str, int]:
        """Every local node's integer row id, keyed by its travel identity.

        Built once per install helper: a published `live` node reference is a
        uid, and the column that holds it locally is a row id.
        """
        return {
            str(row["uid"]): int(row["node_id"])
            for row in conn.execute("SELECT node_id, uid FROM nodes").fetchall()
        }

    @staticmethod
    def _shared_node_id(
        index: Mapping[str, int], uid: Any, *, subject: str
    ) -> int | None:
        """The local row id a published node reference names.

        ``None`` for a reference the unit did not carry. A reference this
        workspace cannot resolve is a refusal rather than a silently dropped
        edge; the caller decides whether its own column tolerates the null.
        """
        if uid is None:
            return None
        node_id = index.get(str(uid))
        if node_id is None:
            raise ValidationError(
                f"{subject} names a node that is not in this workspace: {uid}"
            )
        return node_id

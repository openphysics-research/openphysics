"""Read-only source snapshot for the graph hierarchy derivation.

The semantic attribution and wire projection live in
``openphysics.graph_hierarchy``.  This store mixin owns the SQLite joins over
draft stages, resolution products, and node provenance so callers never need
to reach through the store's private connection helper.

The Stage rows carry the Stage's own travel identity and stored ``(target_id,
revision)`` — the hierarchy as recorded rather than re-derived from the prenode
row — and each resolution product carries the product node's travel identity
beside its integer key.
"""

from __future__ import annotations

from typing import Any


class _GraphHierarchyMixin:
    """Narrow source read used by the graph hierarchy projection."""

    def _load_graph_hierarchy_source(
        self, connection: Any
    ) -> dict[str, list[dict[str, Any]]]:
        """Load hierarchy source rows from an already-open read connection."""

        stage_rows = connection.execute(
            """
            SELECT
                h.draft_handle,
                h.uid,
                h.resolution_state,
                h.description,
                h.created_at,
                h.updated_at,
                h.resolved_at,
                h.target_id,
                h.revision,
                origin.provenance_report_id AS origin_provenance_report_id
            FROM draft_handles AS h
            LEFT JOIN nodes AS origin ON origin.node_id = h.origin_node_id
            ORDER BY h.draft_handle ASC
            """
        ).fetchall()
        product_rows = connection.execute(
            """
            SELECT
                resolution.draft_handle,
                resolution.resolved_node_id,
                resolution.resolved_node_uid,
                resolution.resolved_label_snapshot,
                resolution.sort_order,
                node.label AS current_label
            FROM draft_resolution_targets AS resolution
            LEFT JOIN nodes AS node ON node.node_id = resolution.resolved_node_id
            ORDER BY
                resolution.draft_handle ASC,
                resolution.sort_order ASC,
                resolution.resolved_label_snapshot ASC,
                resolution.resolved_node_id ASC
            """
        ).fetchall()
        node_rows = connection.execute(
            """
            SELECT node_id, uid, label, target_id, created_at, origin_report_id
            FROM nodes
            WHERE status != 'prenode'
            ORDER BY label ASC
            """
        ).fetchall()

        stages = [
            {
                "draft_handle": row["draft_handle"],
                "uid": row["uid"],
                "resolution_state": row["resolution_state"],
                "description": row["description"],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "resolved_at": row["resolved_at"],
                "target_id": row["target_id"],
                "revision": row["revision"],
                "origin_provenance_report_id": row["origin_provenance_report_id"],
            }
            for row in stage_rows
        ]
        products = [
            {
                "draft_handle": row["draft_handle"],
                "resolved_node_id": row["resolved_node_id"],
                "resolved_node_uid": row["resolved_node_uid"],
                "resolved_label_snapshot": row["resolved_label_snapshot"],
                "sort_order": row["sort_order"],
                "current_label": row["current_label"],
            }
            for row in product_rows
        ]
        nodes = [
            {
                "node_id": row["node_id"],
                "uid": row["uid"],
                "label": row["label"],
                "target_id": row["target_id"],
                "created_at": row["created_at"],
                "origin_report_id": row["origin_report_id"],
            }
            for row in node_rows
        ]
        return {"stages": stages, "products": products, "nodes": nodes}

    def get_graph_hierarchy_snapshot(self) -> dict[str, list[dict[str, Any]]]:
        """Return owned, JSON-shaped hierarchy source rows.

        The returned dictionaries deliberately contain copied scalar values,
        not ``sqlite3.Row`` objects.  Ordering is deterministic at this read
        boundary; the projection layer applies its semantic Stage ordering
        independently of database insertion order.
        """

        self._require_initialized()
        with self._read_transaction() as connection:
            return self._load_graph_hierarchy_source(connection)

    def get_graph_view_snapshot(self) -> dict[str, Any]:
        """Read every input to ``/graph`` from one immutable SQLite snapshot.

        The public list/read methods intentionally remain independently useful,
        while this composition method uses their private connection-scoped
        loaders so node metadata, draft context, targets, layouts, the
        hierarchy's raw provenance rows, and the derived Stage staleness cannot
        straddle a concurrent commit.
        """

        self._require_initialized()
        with self._read_transaction() as connection:
            node_rows = connection.execute(
                "SELECT * FROM nodes ORDER BY label ASC"
            ).fetchall()
            nodes = self._load_nodes(connection, node_rows)

            draft_rows = connection.execute(
                """
                SELECT *
                FROM draft_handles
                ORDER BY draft_handle ASC
                """
            ).fetchall()
            drafts = [self._draft_record(connection, row) for row in draft_rows]

            target_rows = connection.execute(
                """
                SELECT id, label, type, deliverables, suggested_stages, suggested_nodes,
                       suggested_artifacts, one_off_instructions, make_plan_if_none_present, state,
                       active, dependencies, revision, pending_edit, created_at, last_modified_at
                FROM targets
                ORDER BY created_at ASC, id ASC
                """
            ).fetchall()
            targets = [
                self._target_row_to_dict(connection, row) for row in target_rows
            ]

            layout_rows = connection.execute(
                """
                SELECT n.label, nl.x, nl.y
                FROM nodes n
                LEFT JOIN node_layout nl ON nl.node_id = n.node_id
                ORDER BY n.label ASC
                """
            ).fetchall()
            layout = {
                row["label"]: {"x": row["x"], "y": row["y"]}
                for row in layout_rows
            }

            hierarchy = self._load_graph_hierarchy_source(connection)
            stage_staleness = self._load_stage_staleness(connection)
            pending_proposals = self._load_pending_proposal_ids_by_label(connection)
            # A coordinator must compare revisions from this same snapshot,
            # rather than pair newer counters with older graph contents.
            revisions = {
                row["revision_key"]: int(row["revision"])
                for row in connection.execute(
                    "SELECT revision_key, revision FROM project_state_revisions"
                )
            }

        return {
            "nodes": nodes,
            "drafts": drafts,
            "targets": targets,
            "layout": layout,
            "hierarchy": hierarchy,
            "stage_staleness": stage_staleness,
            "pending_proposals": pending_proposals,
            "revisions": revisions,
        }


__all__ = ["_GraphHierarchyMixin"]

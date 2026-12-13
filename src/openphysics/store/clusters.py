"""Table owner for `cluster_graphs` and `cluster_nodes` — the Cartographer
pipeline.

Cluster identity uses the ``cluster:<slug>`` namespace on the read surface;
each row also carries a travel-identity ``uid``. ``member_ids`` is a JSON list
of identities: node ``uid``s and the ``uid``s of nested cluster rows
(hierarchical clustering is free at no schema cost). Authored membership is
written and read in labels — a stable node's label, a nested cluster's
``cluster:<slug>`` id — and this module is the translation boundary, so a
rename leaves stored membership untouched.

Derived state (edges, recently-changed-members, computed quality warnings)
lives in :mod:`openphysics.capabilities.cartography.cluster_compute` — this
module owns persistent storage only.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Callable, Mapping, Sequence

from ..common import normalize_label, utc_now
from ..errors import NotFoundError, ValidationError
from ._internal import new_uid


_DEFAULT_CLUSTER_GRAPH_ID = "cluster_graph:default"
_DEFAULT_CLUSTER_GRAPH_LABEL = "Default cluster graph"
# Stored membership entries are travel identities. A node label is normalized
# (``[A-Z0-9_]``), and a cluster id is ``cluster:``-namespaced, so neither can
# collide with these prefixes.
_NODE_UID_PREFIX = "node-"
_CLUSTER_UID_PREFIX = "cl-"
_CLUSTER_ID_PREFIX = "cluster:"
_GRAPH_ID_PREFIX = "cluster_graph:"


class _ClustersMixin:
    """CRUD + read helpers for cluster-graph storage."""

    # ------------------------------------------------------------------
    # membership identity translation

    def _resolve_member_identities(
        self, conn: Any, member_ids: Sequence[str]
    ) -> list[str]:
        """Resolve authored membership entries to the identities the row stores.

        Accepts a stable node by label or ``uid`` and a nested cluster by
        ``cluster:<slug>`` id or ``uid``; returns node ``uid``s and cluster
        ``uid``s, deduped, order-preserving. A label reference resolves as
        authored or under :func:`openphysics.common.normalize_label`, the same
        two forms a node dependency reference resolves by. Prenodes are excluded
        from cluster membership. An entry naming nothing live is rejected.
        """
        entries = [m for m in member_ids if isinstance(m, str)]
        label_entries = [m for m in entries if not self._is_member_identity(m)]
        labels = set(label_entries) | {normalize_label(m) for m in label_entries}
        node_uids = {m for m in entries if m.startswith(_NODE_UID_PREFIX)}
        cluster_ids = {m for m in entries if m.startswith(_CLUSTER_ID_PREFIX)}
        cluster_uids = {m for m in entries if m.startswith(_CLUSTER_UID_PREFIX)}

        by_label: dict[str, Any] = {}
        by_node_uid: dict[str, Any] = {}
        if labels:
            for row in self._member_node_rows(conn, "label", labels):
                by_label[row["label"]] = row
        if node_uids:
            for row in self._member_node_rows(conn, "uid", node_uids):
                by_node_uid[row["uid"]] = row
        by_cluster_id: dict[str, str] = {}
        by_cluster_uid: dict[str, str] = {}
        if cluster_ids:
            for row in self._member_cluster_rows(conn, "cluster_id", cluster_ids):
                by_cluster_id[row["cluster_id"]] = row["uid"]
        if cluster_uids:
            for row in self._member_cluster_rows(conn, "uid", cluster_uids):
                by_cluster_uid[row["uid"]] = row["uid"]

        resolved: list[str] = []
        seen: set[str] = set()
        prenodes: list[str] = []
        unresolved: list[str] = []
        for entry in entries:
            if entry.startswith(_CLUSTER_ID_PREFIX):
                identity = by_cluster_id.get(entry)
            elif entry.startswith(_CLUSTER_UID_PREFIX):
                identity = by_cluster_uid.get(entry)
            else:
                row = (
                    by_node_uid.get(entry)
                    if entry.startswith(_NODE_UID_PREFIX)
                    else by_label.get(entry) or by_label.get(normalize_label(entry))
                )
                if row is not None and row["status"] == "prenode":
                    prenodes.append(row["label"])
                    continue
                identity = None if row is None else row["uid"]
            if identity is None:
                unresolved.append(entry)
                continue
            if identity in seen:
                continue
            seen.add(identity)
            resolved.append(identity)
        if prenodes:
            raise ValidationError(
                "Prenodes are excluded from cluster membership; "
                f"rejected: {sorted(set(prenodes))}"
            )
        if unresolved:
            raise ValidationError(
                "Cluster membership must name a live stable node (by label) or "
                "cluster (by `cluster:<slug>` id); no such member: "
                f"{sorted(set(unresolved))}"
            )
        return resolved

    def _member_name_map(self, conn: Any, stored: Sequence[Any]) -> dict[str, str]:
        """Map each resolvable stored identity in ``stored`` to its read name.

        A node ``uid`` reads back as the node's current label and a nested
        cluster ``uid`` as its ``cluster:<slug>`` id, so every reader of
        membership keeps speaking labels. An identity whose row is gone — a
        deleted node — is absent from the map and passes through verbatim, which
        is what keeps it visible as the
        ``stale_membership_after_graph_edits`` warning it is.
        """
        entries = [m for m in stored if isinstance(m, str)]
        node_uids = {m for m in entries if m.startswith(_NODE_UID_PREFIX)}
        cluster_uids = {m for m in entries if m.startswith(_CLUSTER_UID_PREFIX)}
        names: dict[str, str] = {}
        if node_uids:
            for row in self._member_node_rows(conn, "uid", node_uids):
                names[row["uid"]] = row["label"]
        if cluster_uids:
            for row in self._member_cluster_rows(conn, "uid", cluster_uids):
                names[row["uid"]] = row["cluster_id"]
        return names

    def _member_read_names(self, conn: Any, stored: Sequence[Any]) -> list[Any]:
        """One row's membership, resolved to the read surface."""
        return _apply_member_names(self._member_name_map(conn, stored), stored)

    @staticmethod
    def _is_member_identity(entry: str) -> bool:
        return entry.startswith(
            (_NODE_UID_PREFIX, _CLUSTER_UID_PREFIX, _CLUSTER_ID_PREFIX)
        )

    @staticmethod
    def _member_node_rows(conn: Any, column: str, values: set[str]) -> list[Any]:
        placeholders = ",".join("?" * len(values))
        return conn.execute(
            f"SELECT uid, label, status FROM nodes WHERE {column} IN ({placeholders})",
            tuple(sorted(values)),
        ).fetchall()

    @staticmethod
    def _member_cluster_rows(conn: Any, column: str, values: set[str]) -> list[Any]:
        placeholders = ",".join("?" * len(values))
        return conn.execute(
            f"SELECT uid, cluster_id FROM cluster_nodes WHERE {column} IN ({placeholders})",
            tuple(sorted(values)),
        ).fetchall()

    # ------------------------------------------------------------------
    # cluster_graphs

    def ensure_default_cluster_graph(self) -> str:
        """Create the default cluster graph row if absent; return its id."""
        self._require_initialized()
        with self._write_transaction() as conn:
            row = conn.execute(
                "SELECT cluster_graph_id FROM cluster_graphs WHERE cluster_graph_id = ?",
                (_DEFAULT_CLUSTER_GRAPH_ID,),
            ).fetchone()
            if row is not None:
                return _DEFAULT_CLUSTER_GRAPH_ID
            now = utc_now()
            conn.execute(
                """
                INSERT INTO cluster_graphs (
                    cluster_graph_id, uid, label, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    _DEFAULT_CLUSTER_GRAPH_ID,
                    new_uid("cg"),
                    _DEFAULT_CLUSTER_GRAPH_LABEL,
                    now,
                    now,
                ),
            )
            self._bump_revision_in_conn(conn, "cluster_graph", actor="system")
        return _DEFAULT_CLUSTER_GRAPH_ID

    def list_cluster_graph_ids(self) -> list[str]:
        self._require_initialized()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT cluster_graph_id FROM cluster_graphs ORDER BY cluster_graph_id ASC"
            ).fetchall()
        return [str(row["cluster_graph_id"]) for row in rows]

    # ------------------------------------------------------------------
    # cluster_nodes

    def store_cluster_node(
        self,
        *,
        cluster_id: str,
        summary: str | None = None,
        member_ids: Sequence[str] | None = None,
        quality_warnings: Sequence[dict[str, Any]] | None = None,
        cluster_graph_id: str | None = None,
    ) -> dict[str, Any]:
        """Create-or-update one cluster node (partial-merge upsert).

        Mirrors ``store_node``'s partial-merge contract: omitted fields are
        left unchanged on an existing cluster, and list fields (``member_ids``)
        are full-list replace only when passed. Creates the row if absent,
        deriving ``label`` from the ``cluster:<slug>`` id. ``member_ids`` is
        supplied in stable node labels (the flat v0.1 model — hierarchy is
        deferred) and stored by identity
        (:meth:`_resolve_member_identities`).
        """
        self._require_initialized()
        if not cluster_id.startswith("cluster:"):
            raise ValidationError(
                f"cluster_id must be in 'cluster:<slug>' namespace; got {cluster_id!r}"
            )
        if quality_warnings is not None:
            from ..sharing.canonical import NESTING_BOUND, nesting

            if nesting(list(quality_warnings)) > NESTING_BOUND:
                # The bound's refusal at a writer, the
                # sharing library's sentence.
                raise ValidationError(
                    f"{'quality_warnings'!r} nests deeper than {NESTING_BOUND} levels"
                )
        # Idempotent; mirrors create's behavior and avoids a nested write txn.
        graph_id = cluster_graph_id or self.ensure_default_cluster_graph()
        now = utc_now()
        with self._write_transaction() as conn:
            row = conn.execute(
                """
                SELECT summary, member_ids, quality_warnings
                FROM cluster_nodes WHERE cluster_id = ?
                """,
                (cluster_id,),
            ).fetchone()
            members_json = (
                None
                if member_ids is None
                else json.dumps(self._resolve_member_identities(conn, list(member_ids)))
            )
            if row is None:
                label = cluster_id.split(":", 1)[1]
                conn.execute(
                    """
                    INSERT INTO cluster_nodes (
                        cluster_id, uid, cluster_graph_id, label, summary, member_ids,
                        parent_cluster_id, quality_warnings, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cluster_id,
                        new_uid("cl"),
                        graph_id,
                        label,
                        summary or "",
                        members_json or "[]",
                        None,
                        json.dumps(list(quality_warnings or [])),
                        now,
                        now,
                    ),
                )
            else:
                new_summary = row["summary"] if summary is None else summary
                new_members = row["member_ids"] if members_json is None else members_json
                new_warnings = (
                    row["quality_warnings"]
                    if quality_warnings is None
                    else json.dumps(list(quality_warnings))
                )
                conn.execute(
                    """
                    UPDATE cluster_nodes
                       SET summary = ?, member_ids = ?, quality_warnings = ?,
                           updated_at = ?
                     WHERE cluster_id = ?
                    """,
                    (new_summary, new_members, new_warnings, now, cluster_id),
                )
            self._bump_revision_in_conn(conn, "cluster_graph", actor="agent")
        return self.get_cluster_node(cluster_id)

    def delete_cluster_node(self, cluster_id: str) -> dict[str, Any]:
        """Delete a cluster node; return the deleted row.

        Flat v0.1: membership holds stable nodes only, so no cluster is nested
        in another and a delete has no cluster-side dependents to dangle — no
        cascade. Raises ``NotFoundError`` if absent.
        """
        self._require_initialized()
        deleted = self.get_cluster_node(cluster_id)  # raises NotFoundError if absent
        with self._write_transaction() as conn:
            conn.execute(
                "DELETE FROM cluster_nodes WHERE cluster_id = ?", (cluster_id,)
            )
            self._bump_revision_in_conn(conn, "cluster_graph", actor="agent")
        return deleted

    def get_cluster_node(self, cluster_id: str) -> dict[str, Any]:
        self._require_initialized()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT cluster_id, cluster_graph_id, label, summary, member_ids,
                       parent_cluster_id, quality_warnings, created_at, updated_at
                FROM cluster_nodes
                WHERE cluster_id = ?
                """,
                (cluster_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"Cluster not found: {cluster_id}")
            members = self._member_read_names(conn, json.loads(row["member_ids"] or "[]"))
        return _row_to_cluster_dict(row, members)

    def list_cluster_nodes(
        self, *, cluster_graph_id: str | None = None
    ) -> list[dict[str, Any]]:
        self._require_initialized()
        if cluster_graph_id is None:
            sql = """
                SELECT cluster_id, cluster_graph_id, label, summary, member_ids,
                       parent_cluster_id, quality_warnings, created_at, updated_at
                FROM cluster_nodes
                ORDER BY cluster_id ASC
            """
            params: tuple[Any, ...] = ()
        else:
            sql = """
                SELECT cluster_id, cluster_graph_id, label, summary, member_ids,
                       parent_cluster_id, quality_warnings, created_at, updated_at
                FROM cluster_nodes
                WHERE cluster_graph_id = ?
                ORDER BY cluster_id ASC
            """
            params = (cluster_graph_id,)
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            stored = [json.loads(row["member_ids"] or "[]") for row in rows]
            # One name map over every row's membership, so listing a cluster
            # graph costs a fixed number of queries.
            names = self._member_name_map(
                conn, [entry for members in stored for entry in members]
            )
        return [
            _row_to_cluster_dict(row, _apply_member_names(names, members))
            for row, members in zip(rows, stored)
        ]

    def transitive_cluster_members(self, cluster_id: str) -> list[str]:
        """Return the flat set of node labels reachable through nested clusters.

        A nested-cluster identity whose row is gone contributes no members, so
        it is skipped; a node identity whose row is gone stays in the list, as
        the stale membership it is.
        """
        seen_clusters: set[str] = set()
        out: list[str] = []
        seen_nodes: set[str] = set()
        stack = [cluster_id]
        while stack:
            current = stack.pop()
            if current in seen_clusters:
                continue
            seen_clusters.add(current)
            try:
                node = self.get_cluster_node(current)
            except NotFoundError:
                continue
            for member in node["member_ids"]:
                if not isinstance(member, str):
                    continue
                if member.startswith(_CLUSTER_ID_PREFIX):
                    stack.append(member)
                elif member.startswith(_CLUSTER_UID_PREFIX):
                    continue
                elif member not in seen_nodes:
                    seen_nodes.add(member)
                    out.append(member)
        return out

    # --- shared-material install ------------------------------------------

    def apply_shared_cluster_graphs(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """Write one `cluster_graphs` row per `cluster_graph` unit.

        `uid` is the portable identity, so the write is an upsert;
        `cluster_graph_id` is a local naming convention a colliding install
        disambiguates before the row reaches here (sharing.md §"Bulk helpers and
        their order"). The result may give a held graph another id, and its old
        one to another written graph, so every held graph the batch renames
        moves, with the clusters in it, to a placeholder id and then to its
        written id before any row is written.
        """
        if not rows:
            return
        with self._write_transaction() as conn:
            self._rename_held_rows(
                conn,
                rows,
                table="cluster_graphs",
                key="cluster_graph_id",
                prefix=_GRAPH_ID_PREFIX,
                move=self._move_cluster_graph_in_conn,
            )
            for row in rows:
                conn.execute(
                    """
                    INSERT INTO cluster_graphs (
                        cluster_graph_id, uid, label, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(uid) DO UPDATE SET
                        cluster_graph_id = excluded.cluster_graph_id,
                        label = excluded.label,
                        created_at = excluded.created_at,
                        updated_at = excluded.updated_at
                    """,
                    (
                        row.get("cluster_graph_id"),
                        str(row["uid"]),
                        row.get("label"),
                        row.get("created_at"),
                        row.get("updated_at"),
                    ),
                )

    @staticmethod
    def _rename_held_rows(
        conn: sqlite3.Connection,
        rows: Sequence[Mapping[str, Any]],
        *,
        table: str,
        key: str,
        prefix: str,
        move: Callable[[sqlite3.Connection, str, str], None],
    ) -> None:
        """Rename every held row of ``table`` the batch writes under another
        ``key`` to that key, before any row is written: every such row first
        leaves its key for the placeholder ``<prefix>~<uid>``, then takes its
        written one, each step a ``move`` that carries the row's dependents. So
        each written key is free before any row takes it, and two rows may
        exchange keys; the upsert that follows changes no key."""
        written = {str(row["uid"]): str(row.get(key)) for row in rows}
        renamed = [
            (str(held["uid"]), str(held[key]))
            for held in conn.execute(f"SELECT uid, {key} FROM {table}").fetchall()
            if str(held["uid"]) in written and written[str(held["uid"])] != held[key]
        ]
        for uid, current in renamed:
            move(conn, current, f"{prefix}~{uid}")
        for uid, _ in renamed:
            move(conn, f"{prefix}~{uid}", written[uid])

    @staticmethod
    def _move_cluster_graph_in_conn(
        conn: sqlite3.Connection, graph_id: str, new_graph_id: str
    ) -> None:
        """Give the graph ``graph_id`` the id ``new_graph_id``, with the clusters
        in it.

        The clusters name the graph by a foreign key with no update action, so
        the graph is written again under the new id (its uid set aside for the
        moment), the clusters repointed, and the old row deleted.
        """
        held = conn.execute(
            "SELECT uid, label, created_at, updated_at FROM cluster_graphs "
            "WHERE cluster_graph_id = ?",
            (graph_id,),
        ).fetchone()
        uid = str(held["uid"])
        conn.execute(
            "UPDATE cluster_graphs SET uid = ? WHERE cluster_graph_id = ?",
            (f"{uid}~", graph_id),
        )
        conn.execute(
            """
            INSERT INTO cluster_graphs (cluster_graph_id, uid, label, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (new_graph_id, uid, held["label"], held["created_at"], held["updated_at"]),
        )
        conn.execute(
            "UPDATE cluster_nodes SET cluster_graph_id = ? WHERE cluster_graph_id = ?",
            (new_graph_id, graph_id),
        )
        conn.execute("DELETE FROM cluster_graphs WHERE cluster_graph_id = ?", (graph_id,))

    def apply_shared_cluster_nodes(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """Write one `cluster_nodes` row per `cluster_node` unit.

        `uid` is the portable identity, so the write is an upsert. Membership is
        stored by identity already, so `member_ids` travels as it stands. The
        parent is a second pass over every written row: the reference is into
        this same family, and a child may arrive before its parent. Each row
        takes the parent its unit names, or none. The column is nullable — a
        cluster whose parent this workspace does not hold is a root here — so a
        parent that resolves to nothing leaves it empty (sharing.md §"Bulk
        helpers and their order").

        The result may give a held cluster another id, and its old one to
        another written cluster, so every held cluster the batch renames moves,
        with the clusters nested in it, to a placeholder id and then to its
        written id before any row is written.
        """
        if not rows:
            return
        with self._write_transaction() as conn:
            self._rename_held_rows(
                conn,
                rows,
                table="cluster_nodes",
                key="cluster_id",
                prefix=_CLUSTER_ID_PREFIX,
                move=self._move_cluster_node_in_conn,
            )
            for row in rows:
                graph_uid = row.get("cluster_graph_id")
                graph = conn.execute(
                    "SELECT cluster_graph_id FROM cluster_graphs WHERE uid = ?",
                    (None if graph_uid is None else str(graph_uid),),
                ).fetchone()
                if graph is None:
                    raise ValidationError(
                        f"cluster_node {row['uid']} names a cluster graph that is "
                        f"not in this workspace: {graph_uid}"
                    )
                conn.execute(
                    """
                    INSERT INTO cluster_nodes (
                        cluster_id, uid, cluster_graph_id, label, summary,
                        member_ids, quality_warnings, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(uid) DO UPDATE SET
                        cluster_id = excluded.cluster_id,
                        cluster_graph_id = excluded.cluster_graph_id,
                        label = excluded.label,
                        summary = excluded.summary,
                        member_ids = excluded.member_ids,
                        quality_warnings = excluded.quality_warnings,
                        created_at = excluded.created_at,
                        updated_at = excluded.updated_at
                    """,
                    (
                        row.get("cluster_id"),
                        str(row["uid"]),
                        str(graph["cluster_graph_id"]),
                        row.get("label"),
                        row.get("summary"),
                        json.dumps(list(row.get("member_ids") or [])),
                        json.dumps(list(row.get("quality_warnings") or [])),
                        row.get("created_at"),
                        row.get("updated_at"),
                    ),
                )
            for row in rows:
                parent_uid = row.get("parent_cluster_id")
                conn.execute(
                    """
                    UPDATE cluster_nodes
                    SET parent_cluster_id = (
                        SELECT cluster_id FROM cluster_nodes WHERE uid = ?
                    )
                    WHERE uid = ?
                    """,
                    (None if parent_uid is None else str(parent_uid), str(row["uid"])),
                )

    @staticmethod
    def _move_cluster_node_in_conn(
        conn: sqlite3.Connection, cluster_id: str, new_cluster_id: str
    ) -> None:
        """Give the cluster ``cluster_id`` the id ``new_cluster_id``, with the
        clusters nested in it.

        A nested cluster names its parent by a nullable foreign key with no
        update action, so the children let go of the parent while its id
        changes and take it again under the new one.
        """
        children = [
            str(child["uid"])
            for child in conn.execute(
                "SELECT uid FROM cluster_nodes WHERE parent_cluster_id = ?", (cluster_id,)
            ).fetchall()
        ]
        conn.execute(
            "UPDATE cluster_nodes SET parent_cluster_id = NULL WHERE parent_cluster_id = ?",
            (cluster_id,),
        )
        conn.execute(
            "UPDATE cluster_nodes SET cluster_id = ? WHERE cluster_id = ?",
            (new_cluster_id, cluster_id),
        )
        conn.executemany(
            "UPDATE cluster_nodes SET parent_cluster_id = ? WHERE uid = ?",
            [(new_cluster_id, child) for child in children],
        )

    def delete_shared_cluster_graphs(self, unit_ids: Sequence[str]) -> None:
        """Delete the `cluster_graphs` rows a sharing install's result drops.

        One row per `cluster_graph` unit, by its portable identity (sharing.md
        §"Bulk helpers and their order").
        """
        ids = sorted({str(unit_id) for unit_id in unit_ids})
        if not ids:
            return
        with self._write_transaction() as conn:
            conn.executemany(
                "DELETE FROM cluster_graphs WHERE uid = ?", [(unit_id,) for unit_id in ids]
            )

    def delete_shared_cluster_nodes(self, unit_ids: Sequence[str]) -> None:
        """Delete the `cluster_nodes` rows a sharing install's result drops.

        One row per `cluster_node` unit, by its portable identity (sharing.md
        §"Bulk helpers and their order").
        """
        ids = sorted({str(unit_id) for unit_id in unit_ids})
        if not ids:
            return
        with self._write_transaction() as conn:
            conn.executemany(
                "DELETE FROM cluster_nodes WHERE uid = ?", [(unit_id,) for unit_id in ids]
            )


def _apply_member_names(names: dict[str, str], stored: Sequence[Any]) -> list[Any]:
    """Membership as the read surface names it, in stored order."""
    return [names.get(m, m) if isinstance(m, str) else m for m in stored]


def _row_to_cluster_dict(row: Any, member_ids: list[Any]) -> dict[str, Any]:
    """Shape one row for the read surface.

    ``member_ids`` arrives already resolved to the read names
    (:meth:`_ClustersMixin._member_read_names`); the stored identities do not
    leave this module.
    """
    quality_warnings = json.loads(row["quality_warnings"] or "[]")
    return {
        "cluster_id": row["cluster_id"],
        "cluster_graph_id": row["cluster_graph_id"],
        "label": row["label"],
        "summary": row["summary"],
        "member_ids": member_ids,
        "parent_cluster_id": row["parent_cluster_id"],
        "quality_warnings": quality_warnings,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }

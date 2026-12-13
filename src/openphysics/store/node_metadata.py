"""Table owner for `dependencies`, `tags`, `node_variables`, `node_assumptions`."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from typing import Any, Iterable, Mapping, Sequence

from ..common import normalize_draft_handle, normalize_label
from ..errors import NotFoundError, ValidationError
from .flag_state import FlagGraph, flag_states, own_flag_tip


class _NodeMetadataMixin:
    """Graph-metadata loaders, replace-helpers, and dependency resolution.

    Each per-node ``_load_x`` loader has a ``_load_x_by_node`` counterpart for
    whole-graph reads: one query over the table, grouped by ``node_id`` in
    Python. Grouping preserves row order, so a node's slice of the table-wide
    ``ORDER BY`` is the same list its per-node query returns.
    """

    def _resolve_dependencies(
        self,
        conn: sqlite3.Connection,
        labels: Sequence[str],
        *,
        allow_drafts: bool,
        surface: str,
        flag_graph: FlagGraph | None = None,
        known_unflagged: bool = False,
    ) -> tuple[list[int], list[str]]:
        notices: list[str | tuple[int, str]] = []
        dep_ids: list[int] = []
        seen: set[int] = set()
        for raw in labels:
            if self._is_draft_label(raw):
                if not allow_drafts:
                    raise ValidationError("Stable nodes cannot depend on draft handles.")
                resolved_label = self._normalize_draft_handle(raw)
                row = conn.execute(
                    "SELECT node_id FROM nodes WHERE label = ?",
                    (resolved_label,),
                ).fetchone()
                if row is None:
                    raise NotFoundError(f"Dependency not found: {resolved_label}")
                dependency_label = resolved_label
            else:
                stable_label = normalize_label(raw)
                draft_collision = conn.execute(
                    "SELECT 1 FROM draft_handles WHERE draft_handle = ?",
                    (normalize_draft_handle(raw),),
                ).fetchone()
                if draft_collision is not None:
                    notices.append(
                        f"Dependency {stable_label} also has a draft handle; bare labels resolve only against the stable graph."
                    )
                row = conn.execute(
                    "SELECT node_id FROM nodes WHERE label = ? AND status != 'prenode'",
                    (stable_label,),
                ).fetchone()
                if row is None:
                    raise NotFoundError(
                        f"Stable dependency not found: {stable_label}"
                        + ("; use the explicit draft handle if you meant draft work." if draft_collision else "")
                    )
                dependency_label = stable_label
            node_id = row["node_id"]
            if node_id in seen:
                continue
            seen.add(node_id)
            dep_ids.append(node_id)
            notices.append((node_id, dependency_label))
        if known_unflagged:
            return dep_ids, [notice for notice in notices if isinstance(notice, str)]
        flags = flag_states(conn, dep_ids) if flag_graph is None else flag_graph.derive(set(dep_ids))
        warnings = []
        for notice in notices:
            if isinstance(notice, str):
                warnings.append(notice)
                continue
            node_id, dependency_label = notice
            flag = flags[node_id]
            if flag.flagged:
                reason = (flag.reason or "").strip()
                warnings.append(
                    f"{surface.capitalize()} write depends on flagged node {dependency_label}"
                    + (f": {reason}" if reason else "")
                )
        return dep_ids, warnings

    def _load_dependency_labels(self, conn: sqlite3.Connection, node_id: int | None) -> list[str]:
        if node_id is None:
            return []
        return [
            row["label"]
            for row in conn.execute(
                """
                SELECT n.label
                FROM dependencies d
                JOIN nodes n ON n.node_id = d.depends_on_node_id
                WHERE d.node_id = ?
                ORDER BY n.label ASC
                """,
                (node_id,),
            ).fetchall()
        ]

    def _flagged_dependency_labels(
        self, conn: sqlite3.Connection, node_id: int | None
    ) -> list[str]:
        """Labels of the node's direct dependencies with an effective flag."""
        if node_id is None:
            return []
        ids = (
            row[0] for row in conn.execute(
                "SELECT depends_on_node_id FROM dependencies WHERE node_id = ?", (node_id,),
            )
        )
        return sorted(flag.label for flag in flag_states(conn, ids).values() if flag.flagged)

    def _load_dependencies_by_node(
        self, conn: sqlite3.Connection
    ) -> tuple[dict[int, list[int]], dict[int, list[str]]]:
        parents: dict[int, list[int]] = defaultdict(list)
        labels: dict[int, list[str]] = defaultdict(list)
        for node_id, parent, label in conn.execute(
            """
            SELECT d.node_id, d.depends_on_node_id, n.label
            FROM dependencies d
            JOIN nodes n ON n.node_id = d.depends_on_node_id
            ORDER BY n.label ASC
            """
        ):
            parents[node_id].append(parent)
            labels[node_id].append(label)
        return parents, labels

    def _load_tags(self, conn: sqlite3.Connection, node_id: int) -> list[str]:
        return [
            row["tag"]
            for row in conn.execute(
                "SELECT tag FROM tags WHERE node_id = ? ORDER BY tag ASC",
                (node_id,),
            ).fetchall()
        ]

    def _load_tags_by_node(self, conn: sqlite3.Connection) -> dict[int, list[str]]:
        grouped: dict[int, list[str]] = defaultdict(list)
        for row in conn.execute(
            "SELECT node_id, tag FROM tags ORDER BY tag ASC"
        ).fetchall():
            grouped[int(row["node_id"])].append(row["tag"])
        return dict(grouped)

    def _load_variables(self, conn: sqlite3.Connection, node_id: int) -> tuple[list[str], list[str]]:
        rows = conn.execute(
            """
            SELECT variable, role
            FROM node_variables
            WHERE node_id = ?
            ORDER BY role ASC, variable ASC
            """,
            (node_id,),
        ).fetchall()
        introduced = [row["variable"] for row in rows if row["role"] == "introduced"]
        used = [row["variable"] for row in rows if row["role"] == "used"]
        return introduced, used

    def _load_variables_by_node(
        self, conn: sqlite3.Connection
    ) -> dict[int, tuple[list[str], list[str]]]:
        grouped: dict[int, tuple[list[str], list[str]]] = {}
        for row in conn.execute(
            """
            SELECT node_id, variable, role
            FROM node_variables
            ORDER BY role ASC, variable ASC
            """
        ).fetchall():
            introduced, used = grouped.setdefault(int(row["node_id"]), ([], []))
            if row["role"] == "introduced":
                introduced.append(row["variable"])
            elif row["role"] == "used":
                used.append(row["variable"])
        return grouped

    def _load_assumptions(self, conn: sqlite3.Connection, node_id: int) -> list[str]:
        return [
            row["assumption"]
            for row in conn.execute(
                "SELECT assumption FROM node_assumptions WHERE node_id = ? ORDER BY assumption ASC",
                (node_id,),
            ).fetchall()
        ]

    def _load_assumptions_by_node(self, conn: sqlite3.Connection) -> dict[int, list[str]]:
        grouped: dict[int, list[str]] = defaultdict(list)
        for row in conn.execute(
            "SELECT node_id, assumption FROM node_assumptions ORDER BY assumption ASC"
        ).fetchall():
            grouped[int(row["node_id"])].append(row["assumption"])
        return dict(grouped)

    def dependents_of_nodes_in_conn(
        self, conn: sqlite3.Connection, node_ids: Sequence[int]
    ) -> list[sqlite3.Row]:
        """Every edge declared *into* ``node_ids``, one row per edge.

        ``depends_on_node_id`` names the node depended on, and ``node_id`` /
        ``label`` / ``status`` the dependent that declares it, with ``husk``
        marking a dependent whose own draft has already closed. The columns the
        delete paths ask for: ``dependencies.depends_on_node_id`` is
        ``ON DELETE RESTRICT``, so a node cannot go while an edge points at it,
        and whether the dependent is live work or closed bookkeeping decides
        whether the edge is rewritten or the delete refused.
        """
        ids = sorted({int(node_id) for node_id in node_ids})
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        return conn.execute(
            f"""
            SELECT d.depends_on_node_id, d.node_id, n.label, n.status,
                   (n.status = 'prenode'
                    AND dh.resolution_state IN ('resolved', 'abandoned')) AS husk
            FROM dependencies d
            JOIN nodes n ON n.node_id = d.node_id
            LEFT JOIN draft_handles dh ON dh.origin_node_id = n.node_id
            WHERE d.depends_on_node_id IN ({placeholders})
            ORDER BY n.label ASC
            """,
            tuple(ids),
        ).fetchall()

    def _remove_dependency_edge(
        self,
        conn: sqlite3.Connection,
        *,
        node_id: int,
        depends_on_node_id: int,
    ) -> None:
        """Drop one dependency edge `node_id -> depends_on_node_id` (used by the repair delete)."""
        conn.execute(
            "DELETE FROM dependencies WHERE node_id = ? AND depends_on_node_id = ?",
            (node_id, depends_on_node_id),
        )

    def _replace_dependencies(
        self,
        conn: sqlite3.Connection,
        node_id: int,
        dependency_ids: Sequence[int],
        *,
        label: str,
    ) -> None:
        """Rewrite one node's dependency edges — the single seam every write
        surface that can create a cycle passes through.

        ``store_node`` (create and update), ``store_prenode`` (mint and
        re-emission) and the draft resolution that rides ``store_node`` all land
        here, which is why the cycle marker is set here rather than at four
        tools. ``label`` names the node the edges belong to, because that is what
        the marker and the sweep's walk speak in.
        """
        conn.execute("DELETE FROM dependencies WHERE node_id = ?", (node_id,))
        for dep_id in dependency_ids:
            if dep_id == node_id:
                raise ValidationError("Nodes cannot depend on themselves.")
            conn.execute(
                "INSERT OR IGNORE INTO dependencies (node_id, depends_on_node_id) VALUES (?, ?)",
                (node_id, dep_id),
            )
        self.note_dependency_write(label)

    def note_dependency_write(self, label: str) -> None:
        """Mark ``label`` as a node whose dependency edges want a cycle sweep.

        The entire write-path cost of cycle detection: one ``set.add``, taken
        inside the transaction that rewrote the edges. A transaction that later
        rolls back leaves its label marked; the sweep then walks a cone nothing
        changed in and finds nothing, which is the cheap direction to be wrong
        in.
        """
        with self._dependency_dirt_lock:
            self._dependency_dirt.add(label)

    def drain_dependency_dirt(self) -> set[str]:
        """Take every marked label, leaving the marker empty.

        The sweeper takes rather than reads, so a write landing while it walks
        marks the next sweep instead of being swept twice. A sweep that fails
        hands back what it took (:meth:`restore_dependency_dirt`).
        """
        with self._dependency_dirt_lock:
            drained = self._dependency_dirt
            self._dependency_dirt = set()
        return drained

    def restore_dependency_dirt(self, labels: Iterable[str]) -> None:
        """Return labels a failed sweep took but did not walk."""
        with self._dependency_dirt_lock:
            self._dependency_dirt.update(labels)

    def load_dependency_edges(self) -> dict[str, list[str]]:
        """Every node's dependency labels, as ``{label: [dependency, …]}``.

        The cycle sweep's whole graph read: two indexed columns joined to their
        labels, where a ``list_nodes`` walk would carry every node body with it.
        Prenodes are in: a stable node can never depend on a draft handle, but
        one prenode may depend on another, so a prenode pair is a cycle the
        stable graph alone cannot see. Sorted, so a reported cycle path is the
        same one on every sweep.
        """
        if not self.paths.db_path.exists():
            return {}
        with self._connect() as conn:
            adjacency: dict[str, list[str]] = {
                row["label"]: []
                for row in conn.execute("SELECT label FROM nodes ORDER BY label ASC")
            }
            for row in conn.execute(
                """
                SELECT node.label AS label, dep.label AS depends_on
                FROM dependencies d
                JOIN nodes node ON node.node_id = d.node_id
                JOIN nodes dep ON dep.node_id = d.depends_on_node_id
                ORDER BY node.label ASC, dep.label ASC
                """
            ):
                adjacency[row["label"]].append(row["depends_on"])
        return adjacency

    def _replace_tags(self, conn: sqlite3.Connection, node_id: int, tags: Sequence[str]) -> None:
        conn.execute("DELETE FROM tags WHERE node_id = ?", (node_id,))
        for tag in tags:
            conn.execute("INSERT OR IGNORE INTO tags (node_id, tag) VALUES (?, ?)", (node_id, tag))

    def _replace_variables(
        self,
        conn: sqlite3.Connection,
        node_id: int,
        introduced: Sequence[str],
        used: Sequence[str],
    ) -> None:
        conn.execute("DELETE FROM node_variables WHERE node_id = ?", (node_id,))
        for variable in introduced:
            conn.execute(
                "INSERT OR IGNORE INTO node_variables (node_id, variable, role) VALUES (?, ?, 'introduced')",
                (node_id, variable),
            )
        for variable in used:
            conn.execute(
                "INSERT OR IGNORE INTO node_variables (node_id, variable, role) VALUES (?, ?, 'used')",
                (node_id, variable),
            )

    def _replace_assumptions(self, conn: sqlite3.Connection, node_id: int, assumptions: Sequence[str]) -> None:
        conn.execute("DELETE FROM node_assumptions WHERE node_id = ?", (node_id,))
        for assumption in assumptions:
            conn.execute(
                "INSERT OR IGNORE INTO node_assumptions (node_id, assumption) VALUES (?, ?)",
                (node_id, assumption),
            )

    def _labels_for_ids(self, conn: sqlite3.Connection, ids: Sequence[int]) -> list[str]:
        if not ids:
            return []
        rows = conn.execute(
            f"SELECT node_id, label FROM nodes WHERE node_id IN ({','.join('?' for _ in ids)})",
            tuple(ids),
        ).fetchall()
        mapping = {row["node_id"]: row["label"] for row in rows}
        return [mapping[node_id] for node_id in ids]

    # --- shared-material install ------------------------------------------

    def _apply_shared_node_metadata(
        self, conn: sqlite3.Connection, rows: Sequence[Mapping[str, Any]]
    ) -> None:
        """Write the `node` family's four child collections for `rows`.

        The step-4 second pass of the install, called by the `nodes` owner once
        every node row of the family has landed, so a dependency edge can name
        any of them (sharing.md §"Bulk helpers and their order"). A written unit
        is the node's whole result, so each collection is replaced by the one it
        lists: an element it no longer lists goes, and each element it lists is
        a set-membership row, inserted or ignored (sharing.md §"Identity and
        labels").

        A dependency naming a node this workspace does not hold cannot be
        written at all: the edge is substantive scientific material, so it is a
        refusal rather than a silent omission.
        """
        index = self._node_ids_by_uid(conn)
        for row in rows:
            uid = str(row["uid"])
            node_id = index[uid]
            for table in ("dependencies", "tags", "node_variables", "node_assumptions"):
                conn.execute(f"DELETE FROM {table} WHERE node_id = ?", (node_id,))
            for dependency in row.get("dependencies") or ():
                conn.execute(
                    "INSERT OR IGNORE INTO dependencies (node_id, depends_on_node_id) "
                    "VALUES (?, ?)",
                    (
                        node_id,
                        self._shared_node_id(
                            index, dependency, subject=f"node {uid}'s dependency"
                        ),
                    ),
                )
            for tag in row.get("tags") or ():
                conn.execute(
                    "INSERT OR IGNORE INTO tags (node_id, tag) VALUES (?, ?)",
                    (node_id, str(tag)),
                )
            for variable in row.get("node_variables") or ():
                conn.execute(
                    "INSERT OR IGNORE INTO node_variables (node_id, variable, role) "
                    "VALUES (?, ?, ?)",
                    (node_id, variable.get("variable"), variable.get("role")),
                )
            for assumption in row.get("node_assumptions") or ():
                conn.execute(
                    "INSERT OR IGNORE INTO node_assumptions (node_id, assumption) "
                    "VALUES (?, ?)",
                    (node_id, str(assumption)),
                )


def downstream_affected_for_node(conn: sqlite3.Connection, node_id: int) -> int:
    """Count stable descendants of a stable own flag, once each."""
    own = own_flag_tip(conn, node_id)
    if own is None or own.status == "prenode":
        return 0
    return int(conn.execute(
        """
        WITH RECURSIVE descendants(id) AS (
            VALUES (?)
            UNION
            SELECT d.node_id FROM descendants
            JOIN dependencies d ON d.depends_on_node_id = descendants.id
            JOIN nodes n ON n.node_id = d.node_id AND n.status != 'prenode'
        )
        SELECT COUNT(*) - 1 FROM descendants
        """,
        (node_id,),
    ).fetchone()[0])

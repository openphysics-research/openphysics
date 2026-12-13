"""Read live node flags on the caller's SQLite snapshot."""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict, deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from ..common import FlagSource


@dataclass(frozen=True, slots=True)
class FlagState:
    node_id: int
    uid: str
    label: str
    status: str
    own: bool
    reason: str | None
    inherited_from_id: int | None
    inherited_from_label: str | None
    inherited_from_uid: str | None = None

    @property
    def flagged(self) -> bool:
        return self.own or self.inherited_from_id is not None

    @property
    def source(self) -> FlagSource | None:
        if self.own:
            return "direct"
        return "inherited" if self.inherited_from_id is not None else None

    @property
    def source_label(self) -> str | None:
        return None if self.own else self.inherited_from_label


def inherited_flag_reason(label: str) -> str:
    return f"upstream flagged: {label}"


_OWN_COLUMNS = "n.node_id, n.uid, n.label, n.status, n.flagged, n.flag_reason"


def own_flag_sql(alias: str) -> str:
    """Stored own-flag predicate for a node joined by its SQL alias."""
    return f"{alias}.flagged = 1"


def flag_reason_sql(alias: str) -> str:
    """Stored own-flag reason for a node joined by its SQL alias."""
    return f"{alias}.flag_reason"


def own_flag_state(row: sqlite3.Row) -> FlagState:
    own = bool(row["flagged"])
    return FlagState(
        node_id=row["node_id"], uid=row["uid"], label=row["label"], status=row["status"],
        own=own, reason=row["flag_reason"] if own else None,
        inherited_from_id=None, inherited_from_label=None,
    )


def own_flag_tip(conn: sqlite3.Connection, node_id: int) -> FlagState | None:
    row = conn.execute(
        f"SELECT {_OWN_COLUMNS} FROM nodes n WHERE n.node_id = ? AND {own_flag_sql('n')}",
        (node_id,),
    ).fetchone()
    return own_flag_state(row) if row is not None else None


def read_stored_v5_flags(conn: sqlite3.Connection) -> dict[int, FlagState]:
    """The served v5 snapshot immediately before the workspace drops its stamps."""
    if not any(row[1] == "flag_source_node_id" for row in conn.execute("PRAGMA table_info(nodes)")):
        return {}
    flags = {}
    for row in conn.execute(
        f"""
        SELECT {_OWN_COLUMNS}, source.node_id AS source_id,
               source.uid AS source_uid, source.label AS source_label
        FROM nodes n LEFT JOIN nodes source ON source.node_id = n.flag_source_node_id
        """
    ):
        state = own_flag_state(row)
        if state.own and row["source_id"] is not None:
            state = replace(
                state, own=False, inherited_from_uid=row["source_uid"],
                inherited_from_label=row["source_label"], inherited_from_id=row["source_id"],
            )
        flags[state.node_id] = state
    return flags


def has_stable_own_flags(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        f"SELECT 1 FROM nodes n WHERE n.status != 'prenode' AND {own_flag_sql('n')} LIMIT 1"
    ).fetchone() is not None


def _nearest_sources(
    tips: Iterable[int], children: Mapping[int, Iterable[int]], *, stable: set[int] | None = None,
) -> dict[int, list[int]]:
    nearest: dict[int, list[int]] = defaultdict(list)
    queue = deque((tip, tip) for tip in tips)
    while queue:
        node_id, tip = queue.popleft()
        sources = nearest[node_id]
        # A third source cannot outrank both earlier sources along this path,
        # even if one of them is the subject itself.
        if len(sources) == 2 or tip in sources:
            continue
        sources.append(tip)
        for child in children.get(node_id, ()):
            if stable is None or child in stable:
                queue.append((child, tip))
    return nearest


def _inherited_tip(nearest: Mapping[int, list[int]], node_id: int) -> int | None:
    sources = nearest.get(node_id)
    if not sources:
        return None
    if sources[0] != node_id:
        return sources[0]
    return sources[1] if len(sources) == 2 else None


def _with_inherited(state: FlagState, source_uid: str, source_label: str, source_id: int) -> FlagState:
    return FlagState(
        state.node_id, state.uid, state.label, state.status, state.own,
        state.reason if state.own else inherited_flag_reason(source_label),
        source_id, source_label, source_uid,
    )


@dataclass(slots=True)
class FlagGraph:
    """One graph snapshot, with adjacency shared by derivation and promotion."""

    nodes: dict[int, FlagState]
    parents: dict[int, set[int]]
    children: dict[int, set[int]]

    def set_parents(self, node_id: int, parents: Iterable[int]) -> None:
        previous = self.parents.get(node_id, set())
        current = set(parents)
        for parent in previous - current:
            self.children[parent].discard(node_id)
        for parent in current - previous:
            self.children.setdefault(parent, set()).add(node_id)
        self.parents[node_id] = current

    def remove(self, node_id: int) -> None:
        self.set_parents(node_id, ())
        self.parents.pop(node_id, None)
        for child in self.children.pop(node_id, ()):
            self.parents[child].discard(node_id)
        self.nodes.pop(node_id)

    def set_own(self, node_id: int, own: bool, reason: str | None) -> None:
        self.nodes[node_id] = replace(self.nodes[node_id], own=own, reason=reason)

    def descendants(self, roots: Iterable[int], *, stable_only: bool = False) -> set[int]:
        seen = {
            node_id for node_id in roots
            if not stable_only or self.nodes[node_id].status != "prenode"
        }
        queue = deque(seen)
        while queue:
            node_id = queue.popleft()
            for child in self.children.get(node_id, ()):
                if child in seen or (stable_only and self.nodes[child].status == "prenode"):
                    continue
                seen.add(child)
                queue.append(child)
        return seen

    def derive(self, ids: set[int] | None = None) -> dict[int, FlagState]:
        selected = self.nodes.keys() if ids is None else self.nodes.keys() & ids
        if ids is None:
            scope = self.nodes.keys()
        else:
            scope = set(selected)
            ancestors = deque(scope)
            while ancestors:
                child = ancestors.popleft()
                if self.nodes[child].status == "prenode":
                    continue
                new = self.parents.get(child, set()) - scope
                scope.update(new)
                ancestors.extend(new)
        nearest = self.nearest_sources(scope)
        result: dict[int, FlagState] = {}
        for node_id in selected:
            state = self.nodes[node_id]
            inherited = _inherited_tip(nearest, node_id)
            if inherited is not None:
                source = self.nodes[inherited]
                state = _with_inherited(state, source.uid, source.label, inherited)
            result[node_id] = state
        return result

    def nearest_sources(self, scope: Iterable[int] | None = None) -> dict[int, list[int]]:
        """Return at most two reachable own flags, including the node itself."""
        scope = self.nodes.keys() if scope is None else scope
        tips = sorted(
            (self.nodes[node_id] for node_id in scope
             if self.nodes[node_id].own and self.nodes[node_id].status != "prenode"),
            key=lambda state: state.uid,
        )
        if not tips:
            return {}
        stable = {node_id for node_id in scope if self.nodes[node_id].status != "prenode"}
        return _nearest_sources((tip.node_id for tip in tips), self.children, stable=stable)


def _selected_flags(
    conn: sqlite3.Connection, ids: set[int], supplied_rows: Iterable[sqlite3.Row] | None,
) -> dict[int, FlagState]:
    encoded = json.dumps(list(ids))
    rows = supplied_rows if supplied_rows is not None else conn.execute(
        f"SELECT {_OWN_COLUMNS} FROM nodes n WHERE n.node_id IN (SELECT value FROM json_each(?))",
        (encoded,),
    )
    selected = {row["node_id"]: own_flag_state(row) for row in rows}
    if not has_stable_own_flags(conn):
        return selected
    children: dict[int, list[int]] = defaultdict(list)
    sources = {
        node_id: (state.uid, state.label) for node_id, state in selected.items()
        if state.own and state.status != "prenode"
    }
    for node_id, parent, uid, label in conn.execute(
        f"""
        WITH RECURSIVE ancestors(node_id) AS (
            SELECT n.node_id FROM json_each(?) selected
            JOIN nodes n ON n.node_id = selected.value AND n.status != 'prenode'
            UNION
            SELECT d.depends_on_node_id FROM ancestors a
            JOIN dependencies d ON d.node_id = a.node_id
            JOIN nodes parent ON parent.node_id = d.depends_on_node_id AND parent.status != 'prenode'
        )
        SELECT d.node_id, parent.node_id,
               CASE WHEN {own_flag_sql('parent')} THEN parent.uid END,
               CASE WHEN {own_flag_sql('parent')} THEN parent.label END
        FROM ancestors a
        JOIN dependencies d ON d.node_id = a.node_id
        JOIN nodes parent ON parent.node_id = d.depends_on_node_id AND parent.status != 'prenode'
        """,
        (encoded,),
    ):
        children[parent].append(node_id)
        if uid is not None:
            sources[parent] = (uid, label)
    nearest = _nearest_sources(sorted(sources, key=sources.__getitem__), children)
    for node_id, state in selected.items():
        inherited = _inherited_tip(nearest, node_id)
        if inherited is not None:
            uid, label = sources[inherited]
            selected[node_id] = _with_inherited(state, uid, label, inherited)
    return selected


def read_flag_graph(
    conn: sqlite3.Connection, ids: set[int] | None = None, *, include_prenode_parents: bool = False,
) -> FlagGraph:
    """Load own flags and edges on the caller's transaction.

    A restricted read loads the named nodes and their stable ancestors. For
    lifecycle closure it can also retain prenode parents as untrusted endpoints.
    """
    if ids is None:
        rows = conn.execute(f"SELECT {_OWN_COLUMNS} FROM nodes n")
    else:
        parent_filter = "" if include_prenode_parents else "AND parent.status != 'prenode'"
        rows = conn.execute(
            f"""
            WITH RECURSIVE ancestors(node_id) AS (
                SELECT value FROM json_each(?)
                UNION
                SELECT d.depends_on_node_id
                FROM ancestors a
                JOIN nodes child ON child.node_id = a.node_id AND child.status != 'prenode'
                JOIN dependencies d ON d.node_id = a.node_id
                JOIN nodes parent ON parent.node_id = d.depends_on_node_id {parent_filter}
            )
            SELECT {_OWN_COLUMNS} FROM ancestors a JOIN nodes n ON n.node_id = a.node_id
            """,
            (json.dumps(list(ids)),),
        )
    nodes = {row["node_id"]: own_flag_state(row) for row in rows}
    edge_query = "SELECT node_id, depends_on_node_id FROM dependencies"
    edge_params: tuple[str, ...] = ()
    if ids is not None:
        edge_query += " WHERE node_id IN (SELECT value FROM json_each(?))"
        edge_params = (json.dumps(list(nodes)),)
    parents: dict[int, set[int]] = defaultdict(set)
    children: dict[int, set[int]] = defaultdict(set)
    for child, parent in conn.execute(edge_query, edge_params):
        if child in nodes and parent in nodes:
            parents[child].add(parent)
            children[parent].add(child)
    return FlagGraph(nodes, parents, children)


def flag_states(
    conn: sqlite3.Connection, node_ids: Iterable[int] | None = None,
    *, rows: Iterable[sqlite3.Row] | None = None,
    dependency_ids: dict[int, list[int]] | None = None,
    dependency_labels: dict[int, list[str]] | None = None,
) -> dict[int, FlagState]:
    """Derive effective flags for the selected nodes or the whole graph."""
    if dependency_labels is not None:
        if rows is None or node_ids is not None or dependency_ids is not None:
            raise ValueError("Flag state selectors are mutually exclusive.")
        rows = list(rows)
        by_label = {row["label"]: row["node_id"] for row in rows}
        try:
            dependency_ids = {
                node_id: [by_label[label] for label in labels]
                for node_id, labels in dependency_labels.items()
            }
        except KeyError:
            return flag_states(conn, rows=rows)
    if dependency_ids is not None:
        if rows is None or node_ids is not None:
            raise ValueError("An assembled flag graph needs its nodes and dependencies.")
        assembled = {row["node_id"]: row for row in rows}
        tips = {
            node_id: row for node_id, row in assembled.items()
            if row["flagged"] and row["status"] != "prenode"
        }
        children: dict[int, list[int]] = defaultdict(list)
        for node_id, parents in dependency_ids.items():
            if node_id not in assembled or assembled[node_id]["status"] == "prenode":
                continue
            for parent in parents:
                if parent not in assembled:
                    return flag_states(conn, set(assembled))
                if tips:
                    children[parent].append(node_id)
        nearest = _nearest_sources(sorted(tips, key=lambda node_id: tips[node_id]["uid"]), children)
        result = {}
        for node_id, row in assembled.items():
            inherited = _inherited_tip(nearest, node_id)
            if inherited is None:
                result[node_id] = own_flag_state(row)
            else:
                tip = tips[inherited]
                own = bool(row["flagged"])
                result[node_id] = FlagState(
                    node_id, row["uid"], row["label"], row["status"], own,
                    row["flag_reason"] if own else inherited_flag_reason(tip["label"]),
                    inherited, tip["label"], tip["uid"],
                )
        return result
    if rows is not None:
        if node_ids is not None:
            raise ValueError("Flag state selectors are mutually exclusive.")
        rows = list(rows)
        node_ids = (row["node_id"] for row in rows)
    ids = None if node_ids is None else set(node_ids)
    if ids is not None and not ids:
        return {}
    def derive() -> dict[int, FlagState]:
        if ids is None:
            return read_flag_graph(conn).derive()
        return _selected_flags(conn, ids, rows)

    if conn.in_transaction:
        return derive()
    conn.execute("BEGIN")
    try:
        return derive()
    finally:
        conn.execute("ROLLBACK")


# The independent fixture and previous-stage probes use this name.
derived_flag_states = flag_states


def flagged_node_ids(
    conn: sqlite3.Connection, node_ids: Iterable[int] | None = None, *, stable_only: bool = False
) -> set[int]:
    return {
        node_id for node_id, flag in flag_states(conn, node_ids).items()
        if flag.flagged and (not stable_only or flag.status != "prenode")
    }


def flagged_stable_labels(conn: sqlite3.Connection) -> list[str]:
    return [row["label"] for row in conn.execute(
        f"""
        WITH RECURSIVE affected(node_id) AS (
            SELECT n.node_id FROM nodes n WHERE n.status != 'prenode' AND {own_flag_sql('n')}
            UNION
            SELECT d.node_id FROM affected a
            JOIN dependencies d ON d.depends_on_node_id = a.node_id
            JOIN nodes n ON n.node_id = d.node_id AND n.status != 'prenode'
        )
        SELECT n.label FROM affected a JOIN nodes n ON n.node_id = a.node_id
        ORDER BY n.label
        """
    )]

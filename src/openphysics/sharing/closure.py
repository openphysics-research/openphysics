"""Complete-Goal closure: the least fixed point of ``Sₙ₊₁ = H(D(Sₙ))``.

The sharing contract's §"Complete-Goal closure" defines two operators over a
seed set of units. **D** adds the transitive closure of the ``dependencies``
edges over the nodes in the set. **H** completes every Goal a member belongs to:
the Goal, every Stage of it, each Stage's prenode and each of its resolution
products. A node belongs to Goal *g* when ``nodes.target_id = g``, a Stage when
``draft_handles.target_id = g``.

Completion introduces siblings whose own dependencies lie outside the set, so
one dependency expansion followed by one Goal expansion need not suffice and the
two operators alternate until the set stops growing. The expansion here works
from frontiers: each round reads only the nodes and Goals the previous round
added, never the whole accumulated set.

The result is stated in contribution units — the families a provenance entry's
``units`` list may name. A dependent family travels under its subject, so the
closure carries a node's assessments and a Goal's Stages without naming them,
and a seed naming one of those dependents is resolved to the subject it belongs
to before the expansion starts.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Mapping, Sequence

from ..errors import ValidationError
from .canonical import canonical_json, parse_file_unit_id
from .diff import StateReads, comparable_checkpoint, comparable_workspace, state_payloads
from .families import FAMILY_NAMES, SCOPE_KEY_BY_FAMILY
from .families.change_event import subject_family
from .families.literature_entry import FAMILY_BY_POLICY, citation_identity
from .families.product_judgment import product_subject
from .types import (
    CaptureContext,
    Materialization,
    OriginDraft,
    ScopeKey,
    UnitRef,
)


__all__ = ["adopted_scope", "contribution_closure", "move_base_seed"]


#: SQLite compiles a ceiling on host parameters — 999 on the oldest builds this
#: project runs against — so every ``IN`` list is read in chunks under it.
_CHUNK = 400

#: Families whose unit identity is the node's own ``uid``.
_NODE_IDENTITY_FAMILIES = frozenset({"node", "node_assessment"})

#: Families whose unit identity is the Goal's own ``targets.id``.
_GOAL_IDENTITY_FAMILIES = frozenset({"goal", "goal_edit_proposal"})

#: A dependent family whose subject is a node, with the live table its identity
#: keys and the column naming that node.
_NODE_SUBJECT_SOURCES: Mapping[str, tuple[str, str, str]] = {
    "node_annotation": ("node_annotations", "uid", "node_id"),
    "node_provenance": ("provenance", "uid", "node_id"),
    "flag_event": ("flag_history", "uid", "node_id"),
    "node_review_judgment": ("node_review_judgments", "judgment_id", "node_id"),
    "node_edit_proposal": ("node_edit_proposals", "uid", "subject_node_id"),
}

#: Contribution units carried as themselves, with the live table and column that
#: say the unit still exists. A family absent from this map is carried without a
#: lookup: its existence is a filesystem or settings-file question its own family
#: serializer answers.
_SELF_CARRIED_SOURCES: Mapping[str, tuple[str, str]] = {
    "guidance_entry": ("project_guidance_entries", "id"),
    "cluster_graph": ("cluster_graphs", "uid"),
}
_SELF_CARRIED_UNCHECKED = frozenset(
    {"research_context", "record_directory", "imported_material"}
)

#: Families that carry no contribution unit of their own. The two attribution
#: families follow a unit that references them, and the three projections over
#: workspace state travel under the checkpoint's effective scope without an
#: entry (sharing contract, §"Contribution units").
_NO_CONTRIBUTION_UNIT = frozenset(
    {
        "attribution_session",
        "attribution_delegation",
        "operational_preferences",
        "presentation_state",
        "workspace_bookkeeping",
    }
)


def contribution_closure(
    context: CaptureContext, seed: Sequence[UnitRef]
) -> tuple[UnitRef, ...]:
    """Return the contribution units the least fixed point of ``H(D(S))`` covers.

    ``seed`` may name any family: a dependent unit is resolved to the subject it
    follows, and a unit outside the context's effective scope is dropped, since
    coverage is limited to the units within that scope. A seed whose subject the
    store no longer holds contributes nothing, except the units carried as named
    without a store lookup: `research_context`, `record_directory`,
    `imported_material`, and a file that is its own contribution unit.

    The whole computation reads one immutable snapshot, so the Goals, Stages and
    dependencies it walks are one coherent state.
    """

    refs = tuple(seed)
    with context.store.read_transaction() as connection:
        state = _Closure(connection, tuple(context.scope))
        state.absorb(refs)
        state.expand()
        return state.units()


def move_base_seed(
    context: CaptureContext,
    draft: OriginDraft,
    base: Materialization | None,
    *,
    reads: StateReads | None = None,
) -> tuple[UnitRef, ...]:
    """Return the seed a Move Base hands :func:`contribution_closure`.

    The seed is the units that differ between the workspace and ``base``,
    together with every unit the draft's pending-source boundaries name that
    still exists locally — the current result of work already considered stays
    carried even where the workspace now equals the base. The base is read
    through the family readers over its materialization, and a unit is compared
    with the workspace's by the canonical bytes of its published object, as the
    Diff reads both. With no base, every unit in scope is local material and
    seeds the closure.

    The draft covers its base only within `base_scope`, the scope the base was
    adopted under, so the base is read within it. A category outside it admits
    no clean comparison, so every local unit of such a family seeds the closure
    as a candidate (design section 10, item 4).

    A unit the base carries and the workspace no longer holds is a recognized
    removal. Removals travel as decisions in the draft's bookkeeping, not as
    seeds: there is no local material to carry.
    """

    read = state_payloads if reads is None else reads.borrow_payloads
    local = _entries(
        read(comparable_workspace(context.store, context.paths, context.scope))
    )
    if base is None:
        seeded = set(local)
    else:
        published = _entries(
            read(comparable_checkpoint(base, adopted_scope(context.scope, draft)))
        )
        seeded = {
            key
            for key, payload in local.items()
            if not _covered_by_scope(key[0], draft.base_scope)
            or published.get(key) != payload
        }
    for source in draft.pending_sources:
        for decided in source.units:
            key = (decided.unit.family, decided.unit.unit_id)
            if key in local:
                seeded.add(key)
    return tuple(UnitRef(family, unit_id) for family, unit_id in sorted(seeded))


def adopted_scope(scope: Sequence[ScopeKey], draft: OriginDraft) -> tuple[ScopeKey, ...]:
    """The keys of ``scope`` within the draft's `base_scope`, the scope its base
    was adopted under: what the base is compared over, since the draft covers
    its base only within that scope (§ `history.py`)."""
    adopted = set(draft.base_scope)
    return tuple(key for key in scope if key in adopted)


# --- the fixed point ------------------------------------------------------


class _Closure:
    """One run of the expansion over one read snapshot.

    ``nodes`` and ``goals`` are the graph part of the set; ``carried`` holds the
    contribution units outside the scientific graph, which the operators do not
    expand. The two frontiers hold what the previous round added.
    """

    def __init__(self, connection: sqlite3.Connection, scope: tuple[ScopeKey, ...]):
        self._connection = connection
        self._scope = scope
        self._nodes: set[str] = set()
        self._goals: set[str] = set()
        self._carried: set[tuple[str, str]] = set()
        self._node_frontier: list[str] = []
        self._goal_frontier: list[str] = []
        self._papers: dict[str, str] | None = None

    # -- seeding

    def absorb(self, refs: Sequence[UnitRef]) -> None:
        """Resolve every seed to the subject it follows into the contribution."""

        by_family: dict[str, list[str]] = {}
        for ref in refs:
            by_family.setdefault(ref.family, []).append(ref.unit_id)
        for family, unit_ids in by_family.items():
            self._absorb_family(family, unit_ids)

    def _absorb_family(self, family: str, unit_ids: Sequence[str]) -> None:
        if family not in FAMILY_NAMES:
            # An unknown family is a `ValidationError`.
            raise ValidationError(
                f"Unknown published unit family in a contribution seed: {family!r}."
            )
        if family in _NO_CONTRIBUTION_UNIT:
            return
        scope_key = SCOPE_KEY_BY_FAMILY.get(family)
        if scope_key is not None and scope_key not in self._scope:
            return
        if family in _NODE_IDENTITY_FAMILIES:
            for unit_id in unit_ids:
                self._add_node(unit_id)
            return
        if family in _GOAL_IDENTITY_FAMILIES:
            for goal_id in self._existing_goals(unit_ids):
                self._add_goal(goal_id)
            return
        if family in _NODE_SUBJECT_SOURCES:
            table, key_column, node_column = _NODE_SUBJECT_SOURCES[family]
            sql = (
                f"SELECT node.uid AS uid FROM {table} AS subject "
                f"JOIN nodes AS node ON node.node_id = subject.{node_column} "
                f"WHERE subject.{key_column} IN ({{placeholders}})"
            )
            for row in self._select(sql, unit_ids):
                self._add_node(row["uid"])
            return
        if family in _SELF_CARRIED_UNCHECKED:
            for unit_id in unit_ids:
                self._carried.add((family, unit_id))
            return
        if family in _SELF_CARRIED_SOURCES:
            table, key_column = _SELF_CARRIED_SOURCES[family]
            sql = (
                f"SELECT {key_column} AS unit_id FROM {table} "
                f"WHERE {key_column} IN ({{placeholders}})"
            )
            for row in self._select(sql, unit_ids):
                self._carried.add((family, row["unit_id"]))
            return
        handler = getattr(self, f"_absorb_{family}")
        handler(unit_ids)

    def _absorb_stage(self, unit_ids: Sequence[str]) -> None:
        sql = (
            "SELECT target_id FROM draft_handles WHERE uid IN ({placeholders})"
        )
        for row in self._select(sql, unit_ids):
            self._add_goal(row["target_id"])

    def _absorb_product_judgment(self, unit_ids: Sequence[str]) -> None:
        """A verdict follows the product it judged, by the product's kind
        (:func:`~.families.product_judgment.product_subject`).

        A prenode verdict's Stage, the one it was cast on by `uid`, carries the
        Goal; a target completion names its Goal; a write-up file is carried as
        its own `research_file` unit; a literature note follows the literature
        entry whose projection folder holds it. A code directory, a verdict
        whose Stage or literature entry this workspace does not hold, and one
        whose literature entry sits in a family the effective scope omits follow
        the Goal of its round.
        """

        sql = (
            "SELECT judgment.product_kind AS product_kind, "
            "CASE WHEN judgment.product_kind = 'prenode' "
            "THEN judgment.stage_uid ELSE judgment.product_ref END AS product_ref, "
            "judgment.target_id AS round_goal, stage.target_id AS stage_goal "
            "FROM product_judgments AS judgment "
            "LEFT JOIN draft_handles AS stage "
            "ON judgment.product_kind = 'prenode' "
            "AND stage.uid = judgment.stage_uid "
            "WHERE judgment.judgment_id IN ({placeholders})"
        )
        goal_ids: list[str] = []
        by_folder: dict[str, list[str | None]] = {}
        for row in self._select(sql, unit_ids):
            subject = product_subject(row["product_kind"], row["product_ref"])
            kind, ref = subject if subject is not None else ("round", "")
            if kind == "research_file":
                self._carried.add(("research_file", ref))
                continue
            if kind == "paper_folder":
                by_folder.setdefault(ref, []).append(row["round_goal"])
                continue
            goal = {"goal": ref, "stage": row["stage_goal"]}.get(kind)
            goal_ids.append(goal if goal is not None else row["round_goal"])
        if by_folder:
            held = {
                str(row["folder"]): (str(row["paper_id"]), str(row["build_policy"]))
                for row in self._select(
                    "SELECT folder, paper_id, build_policy FROM papers "
                    "WHERE folder IN ({placeholders})",
                    list(by_folder),
                )
            }
            carried: list[str] = []
            for folder, round_goals in by_folder.items():
                paper = held.get(folder)
                scope_key = (
                    None
                    if paper is None
                    else SCOPE_KEY_BY_FAMILY.get(FAMILY_BY_POLICY[paper[1]])
                )
                if paper is None or (scope_key is not None and scope_key not in self._scope):
                    goal_ids.extend(round_goals)
                else:
                    carried.append(paper[0])
            self._carry_papers_by_row_id(carried)
        for goal_id in self._existing_goals([goal for goal in goal_ids if goal]):
            self._add_goal(goal_id)

    def _absorb_communication(self, unit_ids: Sequence[str]) -> None:
        """A communication's Goal, or the project for a targetless one."""

        sql = "SELECT target_id FROM communications WHERE id IN ({placeholders})"
        for row in self._select(sql, unit_ids):
            if row["target_id"] is None:
                self._carried.add(("research_context", "project"))
            else:
                self._add_goal(row["target_id"])

    def _absorb_change_event(self, unit_ids: Sequence[str]) -> None:
        """A change event's subject: a node, a Goal, a paper, or a setting."""

        sql = (
            "SELECT change.target_kind, change.target_id, node.uid AS node_uid "
            "FROM change_log AS change "
            "LEFT JOIN nodes AS node ON node.node_id = change.node_id "
            "WHERE change.uid IN ({placeholders})"
        )
        paper_ids: list[str] = []
        goal_ids: list[str] = []
        for row in self._select(sql, unit_ids):
            kind = row["target_kind"]
            if kind == "node":
                if row["node_uid"] is not None:
                    self._add_node(row["node_uid"])
            elif kind == "target":
                if row["target_id"] is not None:
                    goal_ids.append(row["target_id"])
            elif kind == "paper":
                if row["target_id"] is not None:
                    paper_ids.append(row["target_id"])
            elif (
                kind == "config"
                and subject_family(kind, row["target_id"], None) == "research_context"
            ):
                self._carried.add(("research_context", "project"))
        for goal_id in self._existing_goals(goal_ids):
            self._add_goal(goal_id)
        self._carry_papers_by_row_id(paper_ids)

    def _absorb_literature_entry(self, unit_ids: Sequence[str]) -> None:
        self._carry_papers_by_identity("literature_entry", unit_ids)

    def _absorb_restricted_literature_entry(self, unit_ids: Sequence[str]) -> None:
        self._carry_papers_by_identity("restricted_literature_entry", unit_ids)

    def _absorb_cluster_node(self, unit_ids: Sequence[str]) -> None:
        sql = (
            "SELECT graph.uid AS graph_uid FROM cluster_nodes AS cluster "
            "JOIN cluster_graphs AS graph "
            "ON graph.cluster_graph_id = cluster.cluster_graph_id "
            "WHERE cluster.uid IN ({placeholders})"
        )
        for row in self._select(sql, unit_ids):
            self._carried.add(("cluster_graph", row["graph_uid"]))

    def _absorb_research_file(self, unit_ids: Sequence[str]) -> None:
        """A research file follows its anchor.

        Under a ``project`` anchor the file is a contribution unit of its own;
        under a ``working_dir`` anchor its Goal covers it; under a ``paper_dir``
        anchor its literature entry covers it.
        """

        for unit_id in unit_ids:
            anchor, _path = parse_file_unit_id(unit_id)
            if anchor.kind == "working_dir":
                if anchor.target is not None:
                    for goal_id in self._existing_goals([anchor.target]):
                        self._add_goal(goal_id)
            elif anchor.kind == "paper_dir":
                if anchor.paper is not None:
                    self._carry_papers_by_identity(
                        "literature_entry", [anchor.paper]
                    )
            else:
                self._carried.add(("research_file", unit_id))

    def _absorb_restricted_literature_file(self, unit_ids: Sequence[str]) -> None:
        """A restricted note file is covered by its restricted literature entry."""

        papers = [
            anchor.paper
            for anchor, _path in (parse_file_unit_id(unit_id) for unit_id in unit_ids)
            if anchor.paper is not None
        ]
        self._carry_papers_by_identity("restricted_literature_entry", papers)

    def _absorb_user_note_file(self, unit_ids: Sequence[str]) -> None:
        self._carry_files("user_note_file", unit_ids)

    def _absorb_main_agent_file(self, unit_ids: Sequence[str]) -> None:
        self._carry_files("main_agent_file", unit_ids)

    def _carry_files(self, family: str, unit_ids: Sequence[str]) -> None:
        for unit_id in unit_ids:
            self._carried.add((family, unit_id))

    def _carry_papers_by_identity(
        self, family: str, identities: Sequence[str]
    ) -> None:
        """Carry the papers whose published identity the seeds name.

        A paper's identity is `<kind>:<value>` over the highest-priority
        identifier it carries, and its `build_policy` decides which of the two
        literature families publishes it.

        Every caller reaches this through `_absorb_family`, which has already
        gated the seed's family on its scope key, so the family named here is one
        the effective scope admits. `_carry_papers_by_row_id` resolves its family
        from a `papers` row rather than from a seed, so it checks the key itself.
        """

        wanted = set(identities)
        if not wanted:
            return
        for identity, policy in self._paper_identities().items():
            if identity not in wanted:
                continue
            if FAMILY_BY_POLICY[policy] == family:
                self._carried.add((family, identity))

    def _carry_papers_by_row_id(self, paper_ids: Sequence[str]) -> None:
        """Carry the literature entries a set of `papers` row ids names."""

        rows = self._select(
            "SELECT paper_id, inspire_texkey, arxiv_id, doi, build_policy "
            "FROM papers WHERE paper_id IN ({placeholders})",
            paper_ids,
        )
        for row in rows:
            family = FAMILY_BY_POLICY[row["build_policy"]]
            scope_key = SCOPE_KEY_BY_FAMILY.get(family)
            if scope_key is not None and scope_key not in self._scope:
                continue
            self._carried.add((family, citation_identity(dict(row))))

    def _paper_identities(self) -> dict[str, str]:
        """Every paper's published identity with its build policy, read once."""

        if self._papers is not None:
            return self._papers
        rows = self._connection.execute(
            "SELECT inspire_texkey, arxiv_id, doi, build_policy FROM papers"
        ).fetchall()
        identities = {citation_identity(dict(row)): row["build_policy"] for row in rows}
        self._papers = identities
        return identities

    # -- expansion

    def expand(self) -> None:
        """Alternate D and H from the frontiers until the set stops growing."""

        while self._node_frontier or self._goal_frontier:
            while self._node_frontier:
                batch = self._node_frontier
                self._node_frontier = []
                self._expand_nodes(batch)
            if self._goal_frontier:
                batch = self._goal_frontier
                self._goal_frontier = []
                self._expand_goals(batch)

    def _expand_nodes(self, batch: Sequence[str]) -> None:
        """D over the new nodes, and the Goals they belong to."""

        present: set[str] = set()
        for row in self._select(
            "SELECT uid, target_id FROM nodes WHERE uid IN ({placeholders})", batch
        ):
            present.add(row["uid"])
            self._add_goal(row["target_id"])
        # A seed can name a node the store no longer holds; it carries no local
        # material, so it leaves the set rather than standing in it unresolved.
        self._nodes.difference_update(set(batch) - present)
        if not present:
            return
        for row in self._select(
            "SELECT required.uid AS uid FROM dependencies AS edge "
            "JOIN nodes AS dependent ON dependent.node_id = edge.node_id "
            "JOIN nodes AS required ON required.node_id = edge.depends_on_node_id "
            "WHERE dependent.uid IN ({placeholders})",
            sorted(present),
        ):
            self._add_node(row["uid"])

    def _expand_goals(self, batch: Sequence[str]) -> None:
        """H over the new Goals: their nodes, Stage prenodes, and products."""

        queries = (
            "SELECT uid FROM nodes WHERE target_id IN ({placeholders})",
            "SELECT prenode.uid AS uid FROM draft_handles AS stage "
            "JOIN nodes AS prenode ON prenode.node_id = stage.origin_node_id "
            "WHERE stage.target_id IN ({placeholders})",
            "SELECT product.uid AS uid FROM draft_resolution_targets AS resolution "
            "JOIN draft_handles AS stage "
            "ON stage.draft_handle = resolution.draft_handle "
            "JOIN nodes AS product ON product.uid = resolution.resolved_node_uid "
            "WHERE stage.target_id IN ({placeholders})",
        )
        for sql in queries:
            for row in self._select(sql, batch):
                self._add_node(row["uid"])

    # -- result

    def units(self) -> tuple[UnitRef, ...]:
        """The contribution units the closed set covers."""

        carried = set(self._carried)
        carried.update(("goal", goal_id) for goal_id in self._goals)
        carried.update(
            ("cluster_graph", graph_uid) for graph_uid in self._cluster_graphs()
        )
        return tuple(
            UnitRef(family, unit_id) for family, unit_id in sorted(carried)
        )

    def _cluster_graphs(self) -> set[str]:
        """The cluster graphs any carried member puts in the contribution.

        A graph is carried when any member is: a member node in the closed set,
        or a nested cluster whose own graph is already carried.
        """

        rows = self._connection.execute(
            "SELECT cluster.uid AS cluster_uid, cluster.member_ids AS member_ids, "
            "graph.uid AS graph_uid FROM cluster_nodes AS cluster "
            "JOIN cluster_graphs AS graph "
            "ON graph.cluster_graph_id = cluster.cluster_graph_id"
        ).fetchall()
        clusters = {
            row["cluster_uid"]: (
                row["graph_uid"],
                tuple(json.loads(row["member_ids"] or "[]")),
            )
            for row in rows
        }
        carried = {
            graph_uid for family, graph_uid in self._carried if family == "cluster_graph"
        }
        growing = True
        while growing:
            growing = False
            for graph_uid, members in clusters.values():
                if graph_uid in carried:
                    continue
                for member in members:
                    nested = clusters.get(member)
                    if member in self._nodes or (
                        nested is not None and nested[0] in carried
                    ):
                        carried.add(graph_uid)
                        growing = True
                        break
        return carried

    # -- helpers

    def _add_node(self, uid: str) -> None:
        if uid not in self._nodes:
            self._nodes.add(uid)
            self._node_frontier.append(uid)

    def _add_goal(self, goal_id: str) -> None:
        if goal_id not in self._goals:
            self._goals.add(goal_id)
            self._goal_frontier.append(goal_id)

    def _existing_goals(self, goal_ids: Sequence[str]) -> list[str]:
        return [
            row["id"]
            for row in self._select(
                "SELECT id FROM targets WHERE id IN ({placeholders})", goal_ids
            )
        ]

    def _select(self, sql: str, values: Sequence[str]) -> list[sqlite3.Row]:
        rows: list[sqlite3.Row] = []
        for chunk in _chunks(values):
            placeholders = ",".join("?" * len(chunk))
            rows.extend(
                self._connection.execute(
                    sql.format(placeholders=placeholders), tuple(chunk)
                ).fetchall()
            )
        return rows


def _chunks(values: Sequence[str]) -> Iterator[list[str]]:
    items = list(values)
    for start in range(0, len(items), _CHUNK):
        yield items[start : start + _CHUNK]


# --- the Move Base seed ---------------------------------------------------


def _entries(
    payloads: Mapping[str, Mapping[str, Mapping[str, object]]],
) -> dict[tuple[str, str], bytes]:
    """One side's units by identity, each its published object's canonical
    bytes, so the comparison is one lookup per unit."""
    return {
        (family, unit_id): canonical_json(payload)
        for family, units in payloads.items()
        for unit_id, payload in units.items()
    }


def _covered_by_scope(family: str, scope: Sequence[ScopeKey]) -> bool:
    """Whether a checkpoint published under ``scope`` carried this family."""

    scope_key = SCOPE_KEY_BY_FAMILY.get(family)
    return scope_key is None or scope_key in scope

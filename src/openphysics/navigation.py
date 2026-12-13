"""Read-only graph navigation over the artifact-store boundary."""

from __future__ import annotations

import heapq
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
from typing import Iterable, Iterator, Mapping, Protocol, Sequence

from .common import DraftHandleRecord, NodeRecord, normalize_draft_handle
from .errors import NotFoundError, ValidationError


@dataclass(slots=True)
class GraphStatistics:
    total_stable_nodes: int
    per_status: dict[str, int]
    flagged_count: int
    root_count: int
    leaf_count: int
    pending_prenode_count: int


@dataclass(slots=True)
class GraphIndexEntry:
    """One index row: the label, plus the two overlays that qualify it.

    The index is an orientation surface — it answers which nodes exist and
    which need attention. Descriptions and tags belong to the reads that follow
    it (``graph.get_nodes_by_status``, ``graph.get_node``), which is also what
    keeps a large graph's index small enough to read whole.
    """

    label: str
    status: str
    review_state: str
    flagged: bool


@dataclass(slots=True)
class GraphIndexResult:
    statistics: GraphStatistics
    entries_by_status: dict[str, list[GraphIndexEntry]]


@dataclass(slots=True)
class ContextEntry:
    label: str
    description: str
    distance: int


@dataclass(slots=True)
class ShadowingWarning:
    variable: str
    introduced_here: str
    upstream_sources: list[str]


@dataclass(slots=True)
class ContextResult:
    label: str
    cumulative_variables: dict[str, list[str]]
    cumulative_assumptions: dict[str, list[str]]
    available_results: list[ContextEntry]
    shadowing_warnings: list[ShadowingWarning]
    cycle_warnings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ContextIndex:
    """The stable graph, loaded once, answering context queries against itself.

    A single ``get_context`` is a whole-graph read; a caller asking the same
    question of every node (the shadowing and assumption reports) builds the
    index once and queries it, so the graph is read once for the whole sweep.
    """

    #: Stable nodes by label.
    nodes: dict[str, NodeRecord]
    #: Each label's dependencies, restricted to labels present in ``nodes``.
    upstream: dict[str, list[str]]

    def get_context(self, label: str) -> ContextResult:
        node = self.nodes.get(label)
        if node is None:
            raise NotFoundError(f"node '{label}' not found")

        upstream_distances, cycle_warnings = _walk_reachable(
            self.upstream,
            label,
            include_start=False,
        )
        upstream_nodes = [self.nodes[item] for item in upstream_distances]

        cumulative_variables: dict[str, list[str]] = defaultdict(list)
        cumulative_assumptions: dict[str, list[str]] = defaultdict(list)
        for upstream in _sorted_nodes(upstream_nodes):
            for variable in upstream.variables_introduced:
                cumulative_variables[variable].append(upstream.label)
            for assumption in upstream.assumptions:
                cumulative_assumptions[assumption].append(upstream.label)

        shadowing_warnings: list[ShadowingWarning] = []
        for variable in node.variables_introduced:
            if variable in cumulative_variables:
                shadowing_warnings.append(
                    ShadowingWarning(
                        variable=variable,
                        introduced_here=node.label,
                        upstream_sources=list(cumulative_variables[variable]),
                    )
                )

        available_results = sorted(
            (
                ContextEntry(
                    label=upstream.label,
                    description=upstream.description,
                    distance=upstream_distances[upstream.label],
                )
                for upstream in upstream_nodes
            ),
            key=lambda entry: (entry.distance, entry.label),
        )

        return ContextResult(
            label=label,
            cumulative_variables=dict(sorted(cumulative_variables.items())),
            cumulative_assumptions=dict(sorted(cumulative_assumptions.items())),
            available_results=available_results,
            shadowing_warnings=shadowing_warnings,
            cycle_warnings=cycle_warnings,
        )


@dataclass(slots=True)
class SubgraphLine:
    label: str
    status: str
    description: str
    flagged: bool
    depth: int
    cycle: bool = False
    revisit: bool = False
    truncated: bool = False


@dataclass(slots=True)
class FrontierEntry:
    label: str
    status: str
    description: str
    tags: list[str]
    flagged: bool = False
    flag_reason: str | None = None


@dataclass(slots=True)
class PrenodeQueueEntry:
    draft_handle: str
    resolution_state: str
    description: str
    dependencies: list[str]
    dependency_state: str
    blocking_draft_dependencies: list[str]
    target_labels: list[str]
    created_at: str
    updated_at: str
    warnings: list[str]
    recommended_order: int
    resolution_note: str | None = None
    origin_label: str | None = None


@dataclass(slots=True)
class NeighborhoodEntry:
    label: str
    status: str
    review_state: str
    flagged: bool
    flag_reason: str | None
    tags: list[str]
    description: str
    flag_source: str | None = None
    flag_inherited_from: str | None = None


@dataclass(slots=True)
class NeighborhoodResult:
    center: NeighborhoodEntry
    upstream: list[NeighborhoodEntry]
    downstream: list[NeighborhoodEntry]


@dataclass(slots=True)
class ChainEntry:
    label: str
    status: str
    description: str


@dataclass(slots=True)
class TopologyEntry:
    """One row of the dependency-order listing: structure only, no content."""

    label: str
    status: str
    #: Provisional with a local review pass.
    reviewed: bool
    flagged: bool
    #: The direct stable dependencies, in label order.
    dependencies: list[str]
    #: On a dependency cycle: one of several nodes that reach each other, or a
    #: node that depends on itself.
    cycle: bool = False


@dataclass(slots=True)
class GrepMatch:
    label: str
    status: str
    description: str
    field: str
    distance: int
    contexts: list[str]
    #: Flag state rides every listing surface — grep is a primary discovery
    #: tool, so a flagged node must not read as clean here.
    flagged: bool = False
    flag_reason: str | None = None


class NavigationStore(Protocol):
    """Read-only boundary that the navigation layer expects from the store."""

    def list_nodes(self) -> Sequence[NodeRecord]:
        """Return all node records."""

    def get_node(self, label: str) -> NodeRecord | None:
        """Return a node by label."""

    def list_drafts(self, include_resolved: bool = False) -> Sequence[DraftHandleRecord]:
        """Return draft handles."""

    def get_provenance_count(self, label: str) -> int:
        """Return the number of provenance records for the label."""


#: Fields ``grep`` will substring-search. The default set covers graph content;
#: ``GREP_FIELDS`` is the closed set a caller may request instead. Private human
#: ``notes`` are absent because this is an agent-visible surface.
GREP_DEFAULT_FIELDS: tuple[str, ...] = (
    "variables_introduced",
    "variables_used",
    "assumptions",
    "content",
)
GREP_FIELDS: frozenset[str] = frozenset(
    {*GREP_DEFAULT_FIELDS, "label", "tags", "description"}
)


#: Characters of surrounding text kept on each side of a grep hit. ``content``
#: is a default grep field and can hold whole TeX derivations, so returning the
#: raw value would not be a useful local snippet.
_GREP_SNIPPET_MARGIN = 60


def _grep_snippet(value: str, lowered_query: str) -> str:
    """A bounded window of ``value`` around its first match of ``lowered_query``.

    Elision is marked with a leading/trailing ellipsis so the agent can see the
    snippet is a cut, and reach for ``graph.get_node`` when it wants the body.
    Values already inside the window render whole and unmarked.
    """
    index = value.lower().find(lowered_query)
    if index < 0:
        return value
    start = index - _GREP_SNIPPET_MARGIN
    end = index + len(lowered_query) + _GREP_SNIPPET_MARGIN
    snippet = value[max(start, 0):end]
    if start > 0:
        snippet = f"…{snippet}"
    if end < len(value):
        snippet = f"{snippet}…"
    return snippet


def _sorted_nodes(nodes: Iterable[NodeRecord]) -> list[NodeRecord]:
    return sorted(nodes, key=lambda node: node.label)


def _stable_only(nodes: Iterable[NodeRecord]) -> list[NodeRecord]:
    return [node for node in nodes if node.status != "prenode" and not node.label.startswith("draft:")]


def _stable_nodes(store: NavigationStore) -> list[NodeRecord]:
    return _stable_only(store.list_nodes())


def _node_map(nodes: Iterable[NodeRecord]) -> dict[str, NodeRecord]:
    return {node.label: node for node in nodes}


def _build_reverse_edges(nodes: Mapping[str, NodeRecord]) -> dict[str, list[str]]:
    downstream: dict[str, list[str]] = {label: [] for label in nodes}
    for node in nodes.values():
        for dep in node.dependencies:
            if dep in nodes:
                downstream[dep].append(node.label)
    for labels in downstream.values():
        labels.sort()
    return downstream


def _min_depths(adjacency: Mapping[str, Sequence[str]], start: str) -> dict[str, int]:
    """Shortest-path depth of every label reachable from ``start`` (plain BFS)."""
    depths: dict[str, int] = {start: 0}
    queue: deque[str] = deque([start])
    while queue:
        label = queue.popleft()
        next_depth = depths[label] + 1
        for neighbor in adjacency.get(label, ()):
            if neighbor not in depths:
                depths[neighbor] = next_depth
                queue.append(neighbor)
    return depths


def _walk_paths(
    adjacency: Mapping[str, Sequence[str]],
    start: str,
    *,
    depth: int | None = None,
) -> tuple[list[tuple[str, int, bool, bool, bool]], list[str]]:
    """Iterative pre-order walk from ``start`` over ``adjacency``.

    Each node's subtree is expanded at most once (``expanded`` set), so a
    diamond re-convergence costs one marker line, not a re-walked subtree, and
    the walk is O(V+E) rather than combinatorial. A node re-reached along its
    own ancestor path is a cycle (terminal, cycle warning); a node re-reached
    after being expanded elsewhere is a revisit (terminal, no warning). The
    walk is iterative, so deep chains cannot raise ``RecursionError``.

    ``depth`` is the caller's bound; ``None`` walks the whole cone.

    Truncation is decided against each node's *shortest* depth from ``start``,
    so the marker (and the trailing note it drives) fires iff the node's
    children are genuinely never shown: a node also reachable within the cap
    expands at whichever arrival is processed first, even a deeper one. Two
    deliberate consequences: an emitted level may exceed the cap (the node
    still expands exactly once, so line count is unchanged — the effect is
    indent only), and on graphs mixing cycles with over-cap alternate paths
    the representative ``cycle_warnings`` paths can differ from the pre-order
    a cap-truncated walk would have produced (each reported path is still a
    genuine cycle).

    Returns per-node ``(label, level, cycle, revisit, truncated)`` tuples plus
    the ordered cycle-path warnings. :func:`_walk_reachable` reads its cycles
    off this walk, so the rule here is the disclosure every cone walk reports.
    """
    min_depth = _min_depths(adjacency, start) if depth is not None else {}
    lines: list[tuple[str, int, bool, bool, bool]] = []
    cycle_warnings: list[str] = []
    expanded: set[str] = set()

    # The open route: one copy of the ancestor path, not one per pushed entry.
    # Everything processed between a label's expansion and a given child of it
    # sits deeper than that child, so trimming to the popped entry's level
    # leaves exactly that entry's ancestors. ``on_route`` answers the
    # revisits-an-ancestor test in O(1); its labels are distinct, because a
    # label already on the route is terminal and never joins it twice. The
    # path is materialized only to report a cycle.
    ancestors: list[str] = []
    on_route: set[str] = set()

    # Stack of (label, level). Children are pushed in reverse so they pop in
    # natural adjacency order (pre-order, matching the tree shape).
    stack: list[tuple[str, int]] = [(start, 0)]
    while stack:
        label, level = stack.pop()
        while len(ancestors) > level:
            on_route.discard(ancestors.pop())
        cycle = label in on_route
        if cycle:
            lines.append((label, level, True, False, False))
            cycle_warnings.append(" -> ".join((*ancestors, label)))
            continue
        if label in expanded:
            lines.append((label, level, False, True, False))
            continue
        neighbors = tuple(adjacency.get(label, ()))
        truncated = (
            depth is not None
            and bool(neighbors)
            and min_depth.get(label, depth) >= depth
        )
        lines.append((label, level, False, False, truncated))
        if truncated:
            continue
        expanded.add(label)
        ancestors.append(label)
        on_route.add(label)
        for neighbor in reversed(neighbors):
            stack.append((neighbor, level + 1))

    return lines, cycle_warnings


def _walk_reachable(
    adjacency: Mapping[str, Sequence[str]],
    start: str,
    *,
    include_start: bool,
    depth: int | None = None,
) -> tuple[dict[str, int], list[str]]:
    """Shortest-distance BFS from ``start``, with the cone's cycles disclosed.

    The distance map doubles as the visited set: a node's best-known distance
    is recorded when it is *enqueued*, so it enters the frontier once per
    improvement rather than once per predecessor and the walk stays O(V+E) on
    graphs whose alternate paths would otherwise multiply the frontier level
    over level. That is the expand-once discipline ``_walk_paths`` and
    :func:`get_chain` already keep.

    A frontier held to one entry per node carries one ancestor path per node,
    and that path is a distance structure: a back-edge whose target sits off it
    reads as a cross-edge. The disclosure therefore rides on ``_walk_paths``,
    the ancestor-DFS :func:`get_subgraph` walks, where a node re-reached along
    its own ancestor path is a cycle and terminal. Run over the same adjacency,
    start and ``depth`` it expands exactly the labels this walk distances, once
    each, and prices each back-edge at one witness path, so ``get_subgraph``,
    ``get_context`` and ``grep`` disclose one set of cycles over a cone — the
    rule :func:`get_chain` keeps over its own search.
    """
    # ``start`` is seeded so the guard treats it as visited: it is never
    # re-enqueued and holds distance 0. It is dropped below when the caller
    # excludes it.
    distances: dict[str, int] = {start: 0}
    queue: deque[tuple[str, int]] = deque([(start, 0)])

    while queue:
        label, distance = queue.popleft()
        if depth is not None and distance >= depth:
            continue
        next_distance = distance + 1
        for neighbor in adjacency.get(label, ()):
            if next_distance < distances.get(neighbor, next_distance + 1):
                distances[neighbor] = next_distance
                queue.append((neighbor, next_distance))

    _, cycle_warnings = _walk_paths(adjacency, start, depth=depth)

    if not include_start:
        distances.pop(start, None)
    return distances, sorted(set(cycle_warnings))


def find_dependency_cycles(
    adjacency: Mapping[str, Sequence[str]],
    starts: Iterable[str],
) -> list[list[str]]:
    """Every dependency cycle reachable from ``starts``, one path per back edge.

    Depth-first over the same dependency edges the read walks follow, under a
    three-colour discipline: a label on the current stack is grey, a label whose
    whole ancestor cone has been explored is black. An edge into a grey label
    closes a cycle, and the stack from that label down is the loop; the walk
    records it and carries on past that edge rather than down it, so a sweep
    names every loop standing in the subgraph instead of the first one it meets.
    An edge into a black label is already proven cycle-free and costs nothing to
    meet again.

    The black set persists *across* starts, so sweeping k starts over one graph
    is a single O(V+E) pass rather than k of them — every label is pushed once,
    whatever it took to reach it. That is the expand-once discipline
    :func:`_walk_reachable` keeps, carried to a walk over a whole subgraph;
    materializing a path is what each back edge costs on top of it.

    Each path comes back as ``[a, b, …, a]`` — the closing label repeated, so it
    reads as the loop it is. Two back edges closing over the same labels are two
    paths: an edge is what a repair removes. Labels with no entry in
    ``adjacency`` are leaves.
    """
    cycles: list[list[str]] = []
    black: set[str] = set()
    for start in starts:
        if start in black:
            continue
        grey: dict[str, int] = {start: 0}
        stack: list[tuple[str, Iterator[str]]] = [(start, iter(adjacency.get(start, ())))]
        while stack:
            label, neighbors = stack[-1]
            descended = False
            for neighbor in neighbors:
                if neighbor in black:
                    continue
                if neighbor in grey:
                    cycles.append(
                        [frame[0] for frame in stack[grey[neighbor]:]] + [neighbor]
                    )
                    continue
                grey[neighbor] = len(stack)
                stack.append((neighbor, iter(adjacency.get(neighbor, ()))))
                descended = True
                break
            if not descended:
                black.add(label)
                del grey[label]
                stack.pop()
    return cycles


def compute_graph_statistics(store: NavigationStore) -> GraphStatistics:
    nodes = _stable_nodes(store)
    node_by_label = _node_map(nodes)
    downstream = _build_reverse_edges(node_by_label)
    roots = [
        node.label
        for node in nodes
        if not [dep for dep in node.dependencies if dep in node_by_label]
    ]
    leaves = [label for label, dependents in downstream.items() if not dependents]
    per_status = Counter(node.status for node in nodes)
    pending_prenode_count = sum(
        1 for draft in store.list_drafts(include_resolved=False) if draft.resolution_state == "open"
    )
    return GraphStatistics(
        total_stable_nodes=len(nodes),
        per_status={status: per_status.get(status, 0) for status in ("locked", "verified", "provisional")},
        flagged_count=sum(1 for node in nodes if node.flagged),
        root_count=len(roots),
        leaf_count=len(leaves),
        pending_prenode_count=pending_prenode_count,
    )


def get_graph_index(store: NavigationStore) -> GraphIndexResult:
    entries: dict[str, list[GraphIndexEntry]] = {"locked": [], "verified": [], "provisional": []}
    for node in _sorted_nodes(_stable_nodes(store)):
        entries.setdefault(node.status, []).append(
            GraphIndexEntry(
                label=node.label,
                status=node.status,
                review_state=node.review_state,
                flagged=node.flagged,
            )
        )
    return GraphIndexResult(statistics=compute_graph_statistics(store), entries_by_status=entries)


def get_node(store: NavigationStore, label: str) -> NodeRecord | DraftHandleRecord:
    node = store.get_node(label)
    if node is not None:
        return node
    for draft in store.list_drafts(include_resolved=True):
        if draft.draft_handle == label:
            return draft
    raise NotFoundError(f"node '{label}' not found")


def build_context_index(nodes: Iterable[NodeRecord]) -> ContextIndex:
    """Index ``nodes`` (unfiltered, as the store returns them) for context reads."""
    node_map = _node_map(_stable_only(nodes))
    return ContextIndex(
        nodes=node_map,
        upstream={
            item.label: [dep for dep in item.dependencies if dep in node_map]
            for item in node_map.values()
        },
    )


def get_context(store: NavigationStore, label: str) -> ContextResult:
    return build_context_index(store.list_nodes()).get_context(label)


def get_subgraph(
    store: NavigationStore,
    label: str,
    *,
    direction: str,
    depth: int | None = None,
) -> tuple[list[SubgraphLine], list[str]]:
    """Upstream/downstream cone from ``label``.

    ``depth`` is optional and defaults to unlimited; an explicit ``depth``
    bounds the walk and marks
    the nodes whose children are not shown. The walk dedups expansions, so an
    unbounded cone costs one line per reachable node plus one marker per
    re-convergence, not a path enumeration.
    """
    if direction not in {"upstream", "downstream"}:
        raise ValidationError("direction must be 'upstream' or 'downstream'")
    nodes = _node_map(_stable_nodes(store))
    if label not in nodes:
        raise NotFoundError(f"node '{label}' not found")

    adjacency: dict[str, Sequence[str]]
    if direction == "upstream":
        adjacency = {item.label: [dep for dep in item.dependencies if dep in nodes] for item in nodes.values()}
    else:
        adjacency = _build_reverse_edges(nodes)

    walked, cycle_warnings = _walk_paths(adjacency, label, depth=depth)
    lines = [
        SubgraphLine(
            label=item,
            status=nodes[item].status,
            description=nodes[item].description,
            flagged=nodes[item].flagged,
            depth=level,
            cycle=cycle,
            revisit=revisit,
            truncated=truncated,
        )
        for item, level, cycle, revisit, truncated in walked
    ]
    return lines, cycle_warnings


def _trusted(node: NodeRecord) -> bool:
    """The closure rule's test: ``verified`` or ``locked``, and unflagged."""
    return node.status in {"verified", "locked"} and not node.flagged


def get_frontier(store: NavigationStore, *, kind: str) -> list[FrontierEntry]:
    nodes = _node_map(_stable_nodes(store))
    downstream = _build_reverse_edges(nodes)

    def entry(node: NodeRecord) -> FrontierEntry:
        # Flag state rides every entry: `roots` and `leaves` do not filter
        # flagged nodes out, and the response carries no other flag signal.
        return FrontierEntry(
            label=node.label,
            status=node.status,
            description=node.description,
            tags=list(node.tags),
            flagged=node.flagged,
            flag_reason=node.flag_reason,
        )

    if kind == "roots":
        matches = [node for node in nodes.values() if not [dep for dep in node.dependencies if dep in nodes]]
    elif kind == "leaves":
        matches = [nodes[label] for label, dependents in downstream.items() if not dependents]
    elif kind == "verification":
        matches = []
        for node in nodes.values():
            if node.status != "provisional" or node.review_state != "unreviewed" or node.flagged:
                continue
            deps = [nodes[dep] for dep in node.dependencies if dep in nodes]
            if all(_trusted(dep) for dep in deps):
                matches.append(node)
    elif kind == "review_blockers":
        blockers: dict[str, NodeRecord] = {}
        for node in nodes.values():
            if node.status != "provisional" or node.review_state != "local_verified":
                continue
            for dep_label in node.dependencies:
                dep = nodes.get(dep_label)
                if dep is None:
                    continue
                if dep.status == "provisional" and dep.review_state == "unreviewed":
                    blockers[dep.label] = dep
        matches = list(blockers.values())
    elif kind == "pending_closure":
        # Locally reviewed provisional nodes still
        # waiting on upstream trust closure — symmetric to ``review_blockers``.
        matches = []
        for node in nodes.values():
            if node.status != "provisional" or node.review_state != "local_verified":
                continue
            deps = [nodes[dep] for dep in node.dependencies if dep in nodes]
            if not deps:
                continue
            if any(not _trusted(dep) for dep in deps):
                matches.append(node)
    else:
        raise ValidationError(
            "kind must be one of 'leaves', 'roots', 'verification', "
            "'pending_closure', 'review_blockers'"
        )

    return [entry(node) for node in _sorted_nodes(matches)]


def get_prenode_queue(store: NavigationStore, *, include_resolved: bool = False) -> list[PrenodeQueueEntry]:
    all_drafts = list(store.list_drafts(include_resolved=True))
    drafts = all_drafts if include_resolved else [draft for draft in all_drafts if draft.resolution_state == "open"]
    drafts_by_handle = {draft.draft_handle: draft for draft in all_drafts}
    open_drafts = {
        draft.draft_handle: draft
        for draft in drafts
        if draft.resolution_state == "open"
    }
    stable_nodes = _stable_nodes(store)
    stable_labels = {node.label for node in stable_nodes}
    flagged_labels = {node.label for node in stable_nodes if node.flagged}

    sorter = TopologicalSorter()
    for draft in open_drafts.values():
        sorter.add(
            draft.draft_handle,
            *(dep for dep in draft.dependencies if dep in open_drafts),
        )
    try:
        recommended_order = {handle: index + 1 for index, handle in enumerate(sorter.static_order())}
    except CycleError:
        recommended_order = {
            handle: index + 1 for index, handle in enumerate(sorted(open_drafts))
        }

    def warnings_for(draft: DraftHandleRecord) -> list[str]:
        warnings: list[str] = []
        for dep in draft.dependencies:
            if dep.startswith("draft:") and dep not in drafts_by_handle:
                warnings.append(f"missing draft dependency: {dep}")
                continue
            if dep.startswith("draft:"):
                dep_record = drafts_by_handle[dep]
                if dep_record.resolution_state == "abandoned":
                    warnings.append(f"depends on abandoned draft: {dep}")
            else:
                colliding_handle = normalize_draft_handle(dep)
                if colliding_handle in drafts_by_handle and dep not in stable_labels:
                    warnings.append(f"stable/draft naming collision risk: {dep} vs {colliding_handle}")
        # A declared dependency flagged after emission. Advisory: it is a
        # curation hint the Curator weighs, so it must not reach
        # ``dependency_state`` below — only the abandoned-draft prefix does.
        # Open drafts only; a husk is already curated.
        if draft.resolution_state == "open":
            flagged = sorted(dep for dep in draft.dependencies if dep in flagged_labels)
            if flagged:
                warnings.append(
                    "Depends on flagged node(s): "
                    f"{', '.join(flagged)}. Read each flag and judge whether it "
                    "undermines this draft before curating it."
                )
        return warnings

    def awaits_target(draft: DraftHandleRecord) -> bool:
        """Whether the origin node's target still has a loop to finish.

        Curation waits for the target's loop to conclude, so a still-open
        prenode under a live target is blocked rather than dropped: the author
        reads this list too, and a silently missing prenode reads as lost work.
        """
        return (
            draft.resolution_state == "open"
            and draft.origin_target_id is not None
            and draft.origin_target_state is not None
            and draft.origin_target_state != "completed"
        )

    entries: list[PrenodeQueueEntry] = []
    for draft in drafts:
        if not include_resolved and draft.resolution_state != "open":
            continue
        warning_messages = warnings_for(draft)
        awaiting_target = awaits_target(draft)
        if awaiting_target:
            warning_messages.append(
                f"Target is {draft.origin_target_state}; curation runs once it "
                "completes."
            )
        blocking = sorted(dep for dep in draft.dependencies if dep in open_drafts)
        dependency_state = "ready"
        if (
            blocking
            or awaiting_target
            or any(message.startswith("depends on abandoned") for message in warning_messages)
        ):
            dependency_state = "blocked"
        entries.append(
            PrenodeQueueEntry(
                draft_handle=draft.draft_handle,
                resolution_state=draft.resolution_state,
                description=draft.description or "",
                dependencies=list(draft.dependencies),
                dependency_state=dependency_state,
                blocking_draft_dependencies=blocking,
                target_labels=list(draft.target_labels),
                created_at=draft.created_at,
                updated_at=draft.resolved_at or draft.created_at,
                warnings=warning_messages,
                recommended_order=recommended_order.get(draft.draft_handle, len(recommended_order) + 1),
                resolution_note=draft.resolution_note,
                origin_label=draft.origin_label,
            )
        )

    def queue_rank(entry: PrenodeQueueEntry) -> tuple[int, int, str, str]:
        has_abandoned_or_missing = any(
            warning.startswith("depends on abandoned") or warning.startswith("missing draft dependency")
            for warning in entry.warnings
        )
        if entry.resolution_state != "open":
            state_rank = 3
        elif entry.dependency_state == "ready":
            state_rank = 0
        elif has_abandoned_or_missing:
            state_rank = 2
        else:
            state_rank = 1
        return (state_rank, entry.recommended_order, entry.created_at, entry.draft_handle)

    return sorted(
        entries,
        key=queue_rank,
    )


def get_neighborhood(store: NavigationStore, label: str) -> NeighborhoodResult:
    nodes = _node_map(_stable_nodes(store))
    node = nodes.get(label)
    if node is None:
        raise NotFoundError(f"node '{label}' not found")
    downstream = _build_reverse_edges(nodes)

    def to_entry(item: NodeRecord) -> NeighborhoodEntry:
        return NeighborhoodEntry(
            label=item.label,
            status=item.status,
            review_state=item.review_state,
            flagged=item.flagged,
            flag_reason=item.flag_reason,
            tags=list(item.tags),
            description=item.description,
            flag_source=item.flag_source,
            flag_inherited_from=item.flag_inherited_from,
        )

    return NeighborhoodResult(
        center=to_entry(node),
        upstream=[to_entry(nodes[dep]) for dep in sorted(node.dependencies) if dep in nodes],
        downstream=[to_entry(nodes[dep]) for dep in downstream.get(label, [])],
    )


def get_chain(store: NavigationStore, from_label: str, to_label: str) -> tuple[list[ChainEntry], list[str]]:
    nodes = _node_map(_stable_nodes(store))
    if from_label not in nodes:
        raise NotFoundError(f"node '{from_label}' not found")
    if to_label not in nodes:
        raise NotFoundError(f"node '{to_label}' not found")

    downstream = _build_reverse_edges(nodes)
    queue: deque[tuple[str, list[str], tuple[str, ...]]] = deque([(from_label, [from_label], ())])
    visited: set[str] = set()
    cycle_warnings: list[str] = []

    while queue:
        label, path, stack = queue.popleft()
        if label == to_label:
            return (
                [ChainEntry(label=item, status=nodes[item].status, description=nodes[item].description) for item in path],
                sorted(set(cycle_warnings)),
            )
        if label in visited:
            continue
        visited.add(label)
        for neighbor in downstream.get(label, ()):
            if neighbor in stack:
                cycle_warnings.append(" -> ".join((*stack, label, neighbor)))
                continue
            queue.append((neighbor, [*path, neighbor], (*stack, label)))

    # A cycle met while searching is the likely explanation for the miss, and
    # this is the one branch whose caller gets no result object to read them
    # off — so they ride the typed error's detail rather than being discarded.
    message = f"no path from '{from_label}' to '{to_label}'"
    if cycle_warnings:
        message += "; cycles traversed: " + ", ".join(sorted(set(cycle_warnings)))
    raise NotFoundError(message)


def grep(
    store: NavigationStore,
    query: str,
    *,
    base: str | None = None,
    direction: str = "upstream",
    depth: int | None = None,
    fields: Sequence[str] | None = None,
) -> tuple[list[GrepMatch], list[str]]:
    if direction not in {"upstream", "downstream"}:
        raise ValidationError("direction must be 'upstream' or 'downstream'")
    nodes = _node_map(_stable_nodes(store))
    if fields is None:
        search_fields = list(GREP_DEFAULT_FIELDS)
    else:
        # An empty list is a caller error, not a request for the default set:
        # silently defaulting hides a mis-built parameter, and an unknown name
        # would otherwise return an empty match list indistinguishable from a
        # genuine miss.
        search_fields = list(fields)
        if not search_fields:
            raise ValidationError(
                f"fields must be a non-empty list; valid fields are {sorted(GREP_FIELDS)}"
            )
        unknown = [name for name in search_fields if name not in GREP_FIELDS]
        if unknown:
            raise ValidationError(
                f"unknown grep fields {sorted(set(unknown))}; "
                f"valid fields are {sorted(GREP_FIELDS)}"
            )

    cycle_warnings: list[str] = []
    if base is None:
        # No base: grep the whole stable graph; distance/direction/depth do not apply.
        reachable: dict[str, int] = {label: 0 for label in nodes}
    else:
        if base not in nodes:
            raise NotFoundError(f"node '{base}' not found")
        if direction == "upstream":
            adjacency: dict[str, Sequence[str]] = {
                item.label: [dep for dep in item.dependencies if dep in nodes] for item in nodes.values()
            }
        else:
            adjacency = _build_reverse_edges(nodes)
        # Include the base node itself (distance 0): a grep with a base should
        # search that node's own fields, not only its cone.
        reachable, cycle_warnings = _walk_reachable(adjacency, base, include_start=True, depth=depth)

    lowered = query.lower()
    matches: list[GrepMatch] = []
    for match_label, distance in reachable.items():
        record = nodes[match_label]
        for field_name in search_fields:
            values = getattr(record, field_name, None)
            if values is None:
                continue
            haystack = values if isinstance(values, list) else [values]
            contexts = [
                _grep_snippet(str(value), lowered)
                for value in haystack
                if lowered in str(value).lower()
            ]
            if contexts:
                matches.append(
                    GrepMatch(
                        label=record.label,
                        status=record.status,
                        description=record.description,
                        field=field_name,
                        distance=distance,
                        contexts=contexts,
                        flagged=record.flagged,
                        flag_reason=record.flag_reason,
                    )
                )
    matches.sort(key=lambda item: (item.distance, item.label, item.field))
    return matches, cycle_warnings


def _strongly_connected_components(
    adjacency: Mapping[str, Sequence[str]],
) -> list[list[str]]:
    """The strongly connected components of ``adjacency``, each in label order.

    Tarjan's algorithm with an explicit stack of ``(label, neighbour iterator)``
    frames, so a deep graph cannot raise ``RecursionError``. Every key of
    ``adjacency`` is a vertex; its values must be keys too.
    """
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    components: list[list[str]] = []

    def visit(label: str) -> tuple[str, Iterator[str]]:
        index[label] = low[label] = len(index)
        stack.append(label)
        on_stack.add(label)
        return label, iter(adjacency[label])

    for root in sorted(adjacency):
        if root in index:
            continue
        frames = [visit(root)]
        while frames:
            label, neighbors = frames[-1]
            descended = False
            for neighbor in neighbors:
                if neighbor not in index:
                    frames.append(visit(neighbor))
                    descended = True
                    break
                if neighbor in on_stack:
                    low[label] = min(low[label], index[neighbor])
            if descended:
                continue
            frames.pop()
            if frames:
                parent = frames[-1][0]
                low[parent] = min(low[parent], low[label])
            if low[label] == index[label]:
                component: list[str] = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == label:
                        break
                components.append(sorted(component))
    return components


def _dependency_order(upstream: Mapping[str, Sequence[str]]) -> list[tuple[str, bool]]:
    """Every label of ``upstream`` in dependency order, with its cycle mark.

    The order is that of the strongly connected components: among the
    components whose dependencies are all listed, the one holding the smallest
    label comes next, so the order is a function of the graph alone. A
    component of several labels, or a label that depends on itself, is a cycle;
    its labels come together in label order, each marked.
    """
    components = _strongly_connected_components(upstream)
    component_of = {
        label: position
        for position, component in enumerate(components)
        for label in component
    }
    waiting_on: list[set[int]] = [set() for _ in components]
    dependents: list[set[int]] = [set() for _ in components]
    for label, dependencies in upstream.items():
        own = component_of[label]
        for dependency in dependencies:
            other = component_of[dependency]
            if other != own:
                waiting_on[own].add(other)
                dependents[other].add(own)

    ready = [
        (component[0], position)
        for position, component in enumerate(components)
        if not waiting_on[position]
    ]
    heapq.heapify(ready)
    order: list[tuple[str, bool]] = []
    while ready:
        _, position = heapq.heappop(ready)
        component = components[position]
        cycle = len(component) > 1 or component[0] in upstream[component[0]]
        order.extend((label, cycle) for label in component)
        for dependent in dependents[position]:
            waiting_on[dependent].discard(position)
            if not waiting_on[dependent]:
                heapq.heappush(ready, (components[dependent][0], dependent))
    return order


def get_topology(
    store: NavigationStore, labels: Sequence[str] | None = None
) -> list[TopologyEntry]:
    """The stable graph in dependency order: each node after all of its
    dependencies, the nodes of a dependency cycle together.

    With ``labels``, the rows are those nodes and every node upstream of them
    that is not trusted, wherever it stands in the upstream cone: a trusted node
    does not end the walk, since an untrusted one can stand upstream of it (a
    locked node, or one whose flag was cleared by hand). The rows keep their
    places in the whole graph's order. Prenodes are no part of
    the order. A label that is no stable node raises the missing-label error.
    """
    nodes = _node_map(_stable_nodes(store))
    upstream = {
        label: sorted({dep for dep in node.dependencies if dep in nodes})
        for label, node in nodes.items()
    }
    order = _dependency_order(upstream)

    if labels:
        requested = list(dict.fromkeys(labels))
        for label in requested:
            if label not in nodes:
                raise NotFoundError(f"node '{label}' not found")
        reached = set(requested)
        queue: deque[str] = deque(requested)
        while queue:
            for dependency in upstream[queue.popleft()]:
                if dependency not in reached:
                    reached.add(dependency)
                    queue.append(dependency)
        named = set(requested)
        keep = {
            label
            for label in reached
            if label in named or not _trusted(nodes[label])
        }
        order = [(label, cycle) for label, cycle in order if label in keep]

    return [
        TopologyEntry(
            label=label,
            status=nodes[label].status,
            reviewed=(
                nodes[label].status == "provisional"
                and nodes[label].review_state == "local_verified"
            ),
            flagged=nodes[label].flagged,
            dependencies=list(upstream[label]),
            cycle=cycle,
        )
        for label, cycle in order
    ]


class NavigationEngine:
    """Mechanical wrapper exposing the documented navigation surface."""

    def __init__(self, store: NavigationStore) -> None:
        self.store = store

    def compute_graph_statistics(self) -> GraphStatistics:
        return compute_graph_statistics(self.store)

    def get_graph_index(self) -> GraphIndexResult:
        return get_graph_index(self.store)

    def get_node(self, label: str) -> NodeRecord | DraftHandleRecord:
        return get_node(self.store, label)

    def get_context(self, label: str) -> ContextResult:
        return get_context(self.store, label)

    def build_context_index(
        self, nodes: Iterable[NodeRecord] | None = None
    ) -> ContextIndex:
        return build_context_index(self.store.list_nodes() if nodes is None else nodes)

    def get_subgraph(
        self,
        label: str,
        *,
        direction: str,
        depth: int | None = None,
    ) -> tuple[list[SubgraphLine], list[str]]:
        return get_subgraph(self.store, label, direction=direction, depth=depth)

    def get_frontier(self, *, kind: str) -> list[FrontierEntry]:
        return get_frontier(self.store, kind=kind)

    def get_prenode_queue(self, *, include_resolved: bool = False) -> list[PrenodeQueueEntry]:
        return get_prenode_queue(self.store, include_resolved=include_resolved)

    def get_neighborhood(self, label: str) -> NeighborhoodResult:
        return get_neighborhood(self.store, label)

    def get_chain(self, from_label: str, to_label: str) -> tuple[list[ChainEntry], list[str]]:
        return get_chain(self.store, from_label, to_label)

    def get_topology(self, labels: Sequence[str] | None = None) -> list[TopologyEntry]:
        return get_topology(self.store, labels)

    def grep(
        self,
        query: str,
        *,
        base: str | None = None,
        direction: str = "upstream",
        depth: int | None = None,
        fields: Sequence[str] | None = None,
    ) -> tuple[list[GrepMatch], list[str]]:
        return grep(self.store, query, base=base, direction=direction, depth=depth, fields=fields)

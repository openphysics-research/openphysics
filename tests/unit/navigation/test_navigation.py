from __future__ import annotations

import random
import time
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import replace

import pytest

from openphysics.common import DraftHandleRecord, NodeRecord
from openphysics.errors import NotFoundError, ValidationError
from openphysics.formatting import (
    format_context,
    format_frontier,
    format_graph_index,
    format_prenode_queue,
    format_subgraph,
)
from openphysics.navigation import (
    NavigationEngine,
    SubgraphLine,
    _walk_paths,
    _walk_reachable,
)


def _node(
    label: str,
    *,
    description: str,
    status: str = "provisional",
    review_state: str = "unreviewed",
    dependencies: list[str] | None = None,
    tags: list[str] | None = None,
    variables_introduced: list[str] | None = None,
    variables_used: list[str] | None = None,
    assumptions: list[str] | None = None,
    flagged: bool = False,
    flag_reason: str | None = None,
    updated_at: str = "2026-04-23T12:00:00Z",
) -> NodeRecord:
    return NodeRecord(
        label=label,
        description=description,
        content=f"${label}$",
        status=status,
        review_state=review_state,
        reviewed_at=None,
        reviewed_by=None,
        flagged=flagged,
        flag_reason=flag_reason,
        created_at="2026-04-23T10:00:00Z",
        updated_at=updated_at,
        status_changed_at="2026-04-23T10:00:00Z",
        status_changed_by="agent",
        dependencies=dependencies or [],
        tags=tags or [],
        variables_introduced=variables_introduced or [],
        variables_used=variables_used or [],
        assumptions=assumptions or [],
    )


class FakeStore:
    def __init__(self, nodes: list[NodeRecord], drafts: list[DraftHandleRecord]) -> None:
        self.nodes = nodes
        self.drafts = drafts
        self.provenance = {}

    def list_nodes(self) -> list[NodeRecord]:
        return list(self.nodes)

    def get_node(self, label: str) -> NodeRecord | None:
        return next((node for node in self.nodes if node.label == label), None)

    def list_drafts(self, include_resolved: bool = False) -> list[DraftHandleRecord]:
        if include_resolved:
            return list(self.drafts)
        return [draft for draft in self.drafts if draft.resolution_state == "open"]

    def get_provenance_count(self, label: str) -> int:
        return self.provenance.get(label, 0)


def make_store() -> FakeStore:
    nodes = [
        _node(
            "AXIOM",
            description="Root input",
            status="verified",
            review_state="local_verified",
            tags=["FOUNDATION"],
            variables_introduced=["x"],
            assumptions=["D = 4"],
        ),
        _node(
            "BETA_STEP",
            description="Intermediate derivation",
            dependencies=["AXIOM"],
            variables_introduced=["x", "y"],
            variables_used=["x"],
            assumptions=["weak coupling"],
        ),
        _node(
            "CHECKPOINT",
            description="Reviewed descendant",
            dependencies=["BETA_STEP"],
            review_state="local_verified",
        ),
        _node(
            "FINAL_RESULT",
            description="Locked endpoint",
            status="locked",
            review_state="local_verified",
            dependencies=["AXIOM"],
            tags=["RESULT"],
            flagged=True,
            flag_reason="needs repair",
        ),
        _node(
            "CYCLE_A",
            description="Cycle start",
            dependencies=["CYCLE_B"],
        ),
        _node(
            "CYCLE_B",
            description="Cycle end",
            dependencies=["CYCLE_A"],
        ),
        replace(
            _node(
                "draft:INLINE",
                description="Draft node should be hidden",
                status="prenode",
            ),
            content="semantic draft",
        ),
    ]
    drafts = [
        DraftHandleRecord(
            draft_handle="draft:ALPHA",
            resolution_state="open",
            resolution_note=None,
            created_at="2026-04-23T09:00:00Z",
            resolved_at=None,
            resolved_by=None,
            origin_label="Alpha draft",
            dependencies=[],
            target_labels=[],
            description="Alpha's drafted result",
        ),
        DraftHandleRecord(
            draft_handle="draft:BETA",
            resolution_state="open",
            resolution_note=None,
            created_at="2026-04-23T09:30:00Z",
            resolved_at=None,
            resolved_by=None,
            origin_label="Beta draft",
            dependencies=["draft:ALPHA"],
            target_labels=[],
        ),
        DraftHandleRecord(
            draft_handle="draft:TMP_ORPHAN",
            resolution_state="open",
            resolution_note=None,
            created_at="2026-04-23T09:45:00Z",
            resolved_at=None,
            resolved_by=None,
            origin_label="Orphan draft",
            dependencies=["draft:ABANDONED", "TMP_ORPHAN"],
            target_labels=[],
        ),
        DraftHandleRecord(
            draft_handle="draft:ABANDONED",
            resolution_state="abandoned",
            resolution_note="superseded",
            created_at="2026-04-23T08:00:00Z",
            resolved_at="2026-04-23T08:30:00Z",
            resolved_by="human",
            origin_label="Abandoned draft",
            dependencies=[],
            target_labels=[],
        ),
        DraftHandleRecord(
            draft_handle="draft:RESOLVED",
            resolution_state="resolved",
            resolution_note="promoted",
            created_at="2026-04-23T07:00:00Z",
            resolved_at="2026-04-23T07:30:00Z",
            resolved_by="human",
            origin_label="Resolved draft",
            dependencies=[],
            target_labels=["CHECKPOINT"],
        ),
    ]
    return FakeStore(nodes, drafts)


def test_graph_index_statistics_and_formatting_exclude_prenodes() -> None:
    engine = NavigationEngine(make_store())

    result = engine.get_graph_index()

    assert result.statistics.total_stable_nodes == 6
    assert result.statistics.per_status == {"locked": 1, "verified": 1, "provisional": 4}
    assert result.statistics.flagged_count == 1
    assert result.statistics.root_count == 1
    assert result.statistics.leaf_count == 2
    assert result.statistics.pending_prenode_count == 3
    assert "draft:INLINE" not in format_graph_index(result)


def test_graph_index_entries_carry_labels_and_markers_only() -> None:
    """The index answers which nodes exist and which need attention; the
    descriptions and tags ride on the reads that follow it."""
    engine = NavigationEngine(make_store())

    rendered = format_graph_index(engine.get_graph_index())

    assert "- FINAL_RESULT [flagged] [reviewed]" in rendered
    assert "- CYCLE_A" in rendered
    assert "Locked endpoint" not in rendered
    assert "tags=" not in rendered
    assert "needs repair" not in rendered


def test_get_context_reports_scope_shadowing_and_cycles() -> None:
    engine = NavigationEngine(make_store())

    context = engine.get_context("BETA_STEP")
    rendered = format_context(context)

    assert context.cumulative_variables == {"x": ["AXIOM"]}
    assert context.cumulative_assumptions == {"D = 4": ["AXIOM"]}
    assert [entry.label for entry in context.available_results] == ["AXIOM"]
    assert context.shadowing_warnings[0].variable == "x"
    assert "Shadowing warnings:" in rendered
    assert "x: upstream=AXIOM" in rendered


def test_get_subgraph_is_cycle_safe_and_marks_cycle_nodes() -> None:
    engine = NavigationEngine(make_store())

    lines, cycle_warnings = engine.get_subgraph("CYCLE_A", direction="upstream")
    rendered = format_subgraph(lines, cycle_warnings=cycle_warnings)

    assert [line.label for line in lines] == ["CYCLE_A", "CYCLE_B", "CYCLE_A"]
    assert lines[-1].cycle is True
    assert any("CYCLE_A -> CYCLE_B -> CYCLE_A" in warning for warning in cycle_warnings)
    assert "[CYCLE]" in rendered


def _linear_chain_store(n: int) -> FakeStore:
    """N0 -> N1 -> ... -> N{n-1} (each depends on the next)."""
    nodes = [
        _node(
            f"N{i}",
            description=f"node {i}",
            dependencies=[f"N{i + 1}"] if i < n - 1 else [],
        )
        for i in range(n)
    ]
    return FakeStore(nodes, [])


def _diamond_stack_store(n: int) -> FakeStore:
    """n stacked diamonds: TOP -> (L_i,R_i) -> J_i -> (L_{i+1},R_{i+1}) -> ...

    Under the old per-path enumeration this walk is 2^n lines (and hangs for
    modest n); the dedup walk expands each join once, so it is O(n)."""
    deps: dict[str, list[str]] = {}
    tops = ["TOP"]
    for i in range(n):
        top = tops[i]
        left, right, join = f"L{i}", f"R{i}", f"J{i}"
        deps[top] = [left, right]
        deps[left] = [join]
        deps[right] = [join]
        deps[join] = []
        tops.append(join)
    nodes = [
        _node(label, description=label, dependencies=children)
        for label, children in deps.items()
    ]
    return FakeStore(nodes, [])


def test_get_subgraph_diamond_stack_is_bounded() -> None:
    """A diamond-heavy graph must not enumerate 2^n paths."""
    engine = NavigationEngine(_diamond_stack_store(30))
    # A depth far beyond the graph means the bound comes from dedup, not the
    # depth limit. Under the old walk this is ~2^30 lines.
    lines, _ = engine.get_subgraph("TOP", direction="upstream", depth=10_000)
    assert len(lines) < 500
    # Each join is expanded once; later reaches are revisit markers.
    assert any(line.revisit for line in lines)


def test_get_subgraph_deep_chain_no_recursion_error() -> None:
    """A chain far deeper than Python's recursion limit must walk iteratively."""
    engine = NavigationEngine(_linear_chain_store(3500))
    lines, cycle_warnings = engine.get_subgraph(
        "N0", direction="upstream", depth=5000
    )
    assert len(lines) == 3500
    assert cycle_warnings == []


def test_get_subgraph_omitted_depth_is_unlimited() -> None:
    """An omitted `depth` walks the whole cone (contract: default unlimited)."""
    engine = NavigationEngine(_linear_chain_store(20))
    lines, _ = engine.get_subgraph("N0", direction="upstream")
    assert [line.label for line in lines] == [f"N{i}" for i in range(20)]
    assert max(line.depth for line in lines) == 19
    assert not any(line.truncated for line in lines)
    assert "depth limit" not in format_subgraph(lines)


def test_get_subgraph_omitted_depth_still_dedups_a_diamond_stack() -> None:
    """Unlimited depth is still one expansion per node, not a path enumeration."""
    engine = NavigationEngine(_diamond_stack_store(30))
    lines, _ = engine.get_subgraph("TOP", direction="upstream")
    assert len(lines) < 500
    assert any(line.revisit for line in lines)


def test_get_subgraph_explicit_depth_honored() -> None:
    engine = NavigationEngine(_linear_chain_store(10))
    lines, _ = engine.get_subgraph("N0", direction="upstream", depth=3)
    assert max(line.depth for line in lines) == 3
    assert any(line.truncated for line in lines)


def test_get_subgraph_shallow_reachable_node_is_not_marked_truncated() -> None:
    """A node beyond the cap along one path but
    within it along another is fully shown — no truncation marker, no trailing
    note, one expansion. (Previously the deep arrival printed a false
    `[depth limit]` line and fired the note although the subtree appeared.)"""
    deps = {
        "S": ["A1", "B"],
        "A1": ["A2"], "A2": ["A3"], "A3": ["A4"], "A4": ["A5"],
        "A5": ["X"],
        "B": ["X"],
        "X": ["X1"],
        "X1": [],
    }
    nodes = [_node(label, description=label, dependencies=children)
             for label, children in deps.items()]
    engine = NavigationEngine(FakeStore(nodes, []))

    lines, cycle_warnings = engine.get_subgraph("S", direction="upstream", depth=6)

    assert not any(line.truncated for line in lines)
    rendered = format_subgraph(lines, cycle_warnings=cycle_warnings)
    assert "depth limit" not in rendered
    x_arrivals = [line for line in lines if line.label == "X"]
    assert len(x_arrivals) == 2
    assert sorted(line.revisit for line in x_arrivals) == [False, True]
    assert sum(1 for line in lines if line.label == "X1") == 1


def test_get_subgraph_cycle_behind_an_over_cap_path_still_warns() -> None:
    """A shallow-reachable node that first arrives beyond the cap expands at
    that arrival; a back-edge in its subtree is reported as a genuine cycle.
    Pins the representative-path behavior the min-depth walk produces."""
    deps = {
        "S": ["D", "H"],
        "D": ["E"],
        "E": ["X"],
        "X": ["E"],
        "H": ["X"],
    }
    nodes = [_node(label, description=label, dependencies=children)
             for label, children in deps.items()]
    engine = NavigationEngine(FakeStore(nodes, []))

    lines, cycle_warnings = engine.get_subgraph("S", direction="upstream", depth=3)

    assert cycle_warnings == ["S -> D -> E -> X -> E"]
    assert not any(line.truncated for line in lines)


def test_frontier_views_follow_documented_filters() -> None:
    engine = NavigationEngine(make_store())

    verification = engine.get_frontier(kind="verification")
    blockers = engine.get_frontier(kind="review_blockers")
    pending = engine.get_frontier(kind="pending_closure")
    roots = engine.get_frontier(kind="roots")
    leaves = engine.get_frontier(kind="leaves")

    assert [entry.label for entry in verification] == ["BETA_STEP"]
    assert [entry.label for entry in blockers] == ["BETA_STEP"]
    # CHECKPOINT is provisional+local_verified with BETA_STEP (provisional+unreviewed)
    # upstream — the textbook ``pending_closure`` shape per daemon-api-contract.md:334.
    assert [entry.label for entry in pending] == ["CHECKPOINT"]
    assert [entry.label for entry in roots] == ["AXIOM"]
    assert [entry.label for entry in leaves] == ["CHECKPOINT", "FINAL_RESULT"]
    assert "Frontier: verification" in format_frontier("verification", verification)


def test_prenode_queue_tracks_blockers_warnings_order_and_resolved_items() -> None:
    engine = NavigationEngine(make_store())

    open_entries = engine.get_prenode_queue()
    all_entries = engine.get_prenode_queue(include_resolved=True)
    rendered = format_prenode_queue(open_entries)

    assert [entry.draft_handle for entry in open_entries] == [
        "draft:ALPHA",
        "draft:BETA",
        "draft:TMP_ORPHAN",
    ]
    assert open_entries[0].dependency_state == "ready"
    assert open_entries[1].blocking_draft_dependencies == ["draft:ALPHA"]
    assert open_entries[1].dependency_state == "blocked"
    assert open_entries[2].dependency_state == "blocked"
    assert any("abandoned draft" in warning for warning in open_entries[2].warnings)
    assert any("naming collision risk" in warning for warning in open_entries[2].warnings)
    assert any(entry.draft_handle == "draft:RESOLVED" for entry in all_entries)
    assert "draft:BETA [open]" in rendered
    # The queue carries the prenode's real description, not its label: the entry
    # once held `origin_label or draft_handle`, which for a prenode is the handle
    # twice over. The Curator triages this list, so the line has to say something.
    assert open_entries[0].description == "Alpha's drafted result"
    assert "desc: Alpha's drafted result" in rendered


def test_prenode_queue_warns_on_a_flagged_declared_dependency() -> None:
    """A declared dependency flagged after emission is advisory: the entry says
    so and stays `ready`.

    This is the queue the Curator actually reads — `graph.get_prenode_queue` and
    `GET /prenode-queue` both resolve here, not to the store method of the same
    name, so the warning has to exist on this side to reach anyone.
    """
    engine = NavigationEngine(
        FakeStore(
            nodes=[
                _node("CLEAN", description="fine"),
                _node("BROKEN", description="suspect", flagged=True, flag_reason="bad algebra"),
            ],
            drafts=[
                DraftHandleRecord(
                    draft_handle="draft:ON_BROKEN",
                    resolution_state="open",
                    resolution_note=None,
                    created_at="2026-04-23T09:00:00Z",
                    resolved_at=None,
                    resolved_by=None,
                    origin_label="draft:ON_BROKEN",
                    dependencies=["BROKEN", "CLEAN"],
                    target_labels=[],
                    description="rests on BROKEN",
                ),
                DraftHandleRecord(
                    draft_handle="draft:ON_CLEAN",
                    resolution_state="open",
                    resolution_note=None,
                    created_at="2026-04-23T09:10:00Z",
                    resolved_at=None,
                    resolved_by=None,
                    origin_label="draft:ON_CLEAN",
                    dependencies=["CLEAN"],
                    target_labels=[],
                    description="rests on nothing flagged",
                ),
            ],
        )
    )

    entries = {entry.draft_handle: entry for entry in engine.get_prenode_queue()}

    warned = entries["draft:ON_BROKEN"]
    assert any("BROKEN" in warning and "flagged" in warning for warning in warned.warnings)
    assert not any("CLEAN" in warning for warning in warned.warnings)
    assert warned.dependency_state == "ready", "advisory: the flag must not block"
    assert entries["draft:ON_CLEAN"].warnings == []
    assert "Depends on flagged node(s): BROKEN" in format_prenode_queue(
        engine.get_prenode_queue()
    )


def test_chain_and_grep_share_graph_walk_behavior() -> None:
    engine = NavigationEngine(make_store())

    chain, cycle_warnings = engine.get_chain("AXIOM", "CHECKPOINT")
    # Default direction is upstream, so grep is a strict superset of the old grep_upstream.
    matches, grep_cycles = engine.grep("x", base="CHECKPOINT", fields=["variables_introduced"])

    assert [entry.label for entry in chain] == ["AXIOM", "BETA_STEP", "CHECKPOINT"]
    assert cycle_warnings == []
    assert [match.label for match in matches] == ["BETA_STEP", "AXIOM"]
    assert [match.distance for match in matches] == [1, 2]
    assert grep_cycles == []


def test_grep_downstream_walks_reverse_edges() -> None:
    engine = NavigationEngine(make_store())

    down, _ = engine.grep("y", base="AXIOM", direction="downstream", fields=["variables_introduced"])
    up, _ = engine.grep("y", base="AXIOM", direction="upstream", fields=["variables_introduced"])

    # BETA_STEP introduces y and is downstream of AXIOM; nothing is upstream of a root.
    assert [match.label for match in down] == ["BETA_STEP"]
    assert up == []


def test_grep_depth_bounds_the_walk() -> None:
    engine = NavigationEngine(make_store())

    shallow, _ = engine.grep("x", base="CHECKPOINT", depth=1, fields=["variables_introduced"])
    deep, _ = engine.grep("x", base="CHECKPOINT", depth=None, fields=["variables_introduced"])

    # depth=1 stops at BETA_STEP (d1); AXIOM (d2) only surfaces on the unbounded walk.
    assert [match.label for match in shallow] == ["BETA_STEP"]
    assert [match.label for match in deep] == ["BETA_STEP", "AXIOM"]


def test_grep_whole_graph_when_base_omitted() -> None:
    engine = NavigationEngine(make_store())

    matches, cycles = engine.grep("x", fields=["variables_introduced"])

    # No base: every stable node is searched, distance does not apply (0).
    assert [match.label for match in matches] == ["AXIOM", "BETA_STEP"]
    assert {match.distance for match in matches} == {0}
    assert cycles == []


def test_grep_searches_the_base_node_itself() -> None:
    # A grep with a base must search the base node's own fields, not only its
    # cone. AXIOM is a root (empty upstream cone) that introduces `x`; before the
    # fix an upstream grep returned nothing.
    engine = NavigationEngine(make_store())

    matches, _ = engine.grep(
        "x", base="AXIOM", direction="upstream", fields=["variables_introduced"]
    )

    assert [match.label for match in matches] == ["AXIOM"]
    assert [match.distance for match in matches] == [0]


def test_grep_depth_zero_returns_only_the_base() -> None:
    # depth=0 bounds the walk to distance 0 — the base node alone.
    engine = NavigationEngine(make_store())

    matches, _ = engine.grep(
        "x", base="AXIOM", depth=0, fields=["variables_introduced"]
    )

    assert [match.label for match in matches] == ["AXIOM"]
    assert [match.distance for match in matches] == [0]


def test_grep_searches_the_base_node_content_field() -> None:
    # The original repro was a variable present in the base node's `content`
    # (a scalar-string field, distinct from the list-typed variables_* path). Pin
    # that exact shape: AXIOM's content is `$AXIOM$`; before the fix a base grep
    # never searched it.
    engine = NavigationEngine(make_store())

    matches, _ = engine.grep("AXIOM", base="AXIOM", fields=["content"])

    assert [(m.label, m.distance, m.field) for m in matches] == [("AXIOM", 0, "content")]


def test_grep_includes_the_base_downstream_too() -> None:
    # Base inclusion is direction-agnostic — the base is the common origin of both
    # cones. AXIOM is a root, so its downstream grep must still return AXIOM itself.
    engine = NavigationEngine(make_store())

    matches, _ = engine.grep(
        "AXIOM", base="AXIOM", direction="downstream", fields=["content"]
    )

    assert matches[0].label == "AXIOM"
    assert matches[0].distance == 0


def test_grep_base_inside_a_cycle_matches_at_distance_zero() -> None:
    # A base sitting in a dependency cycle (CYCLE_A <-> CYCLE_B) must still match at
    # distance 0 exactly once — the walk records the start before any cycle edge can
    # bump it, and never re-queues it.
    engine = NavigationEngine(make_store())

    matches, _ = engine.grep("CYCLE_A", base="CYCLE_A", fields=["content"])

    assert [(m.label, m.distance) for m in matches] == [("CYCLE_A", 0)]


def test_grep_base_without_a_match_is_not_forced_into_results() -> None:
    # Standing invariant: including the base in the SEARCH
    # set must not force it into the RESULTS when its fields do not match. CHECKPOINT
    # introduces no variables, so grepping `x` over variables_introduced from it
    # returns only its cone.
    engine = NavigationEngine(make_store())

    matches, _ = engine.grep(
        "x", base="CHECKPOINT", direction="upstream", fields=["variables_introduced"]
    )

    assert [match.label for match in matches] == ["BETA_STEP", "AXIOM"]
    assert "CHECKPOINT" not in [match.label for match in matches]


def test_grep_rejects_bad_direction() -> None:
    engine = NavigationEngine(make_store())
    with pytest.raises(ValidationError):
        engine.grep("x", base="AXIOM", direction="sideways")


def test_grep_emits_a_bounded_snippet_not_the_whole_field() -> None:
    # `graph.grep` must return a local context snippet per match, not the raw
    # field value: `content` is a default grep field and holds whole TeX
    # derivations, so echoing it re-sends a body the agent could have pulled
    # deliberately with `graph.get_node`.
    body = "A" * 400 + "needle" + "B" * 400
    store = FakeStore([replace(_node("BIG", description="big body"), content=body)], [])
    engine = NavigationEngine(store)

    matches, _ = engine.grep("needle", fields=["content"])

    context = matches[0].contexts[0]
    assert "needle" in context
    assert len(context) < len(body)
    # Both sides were cut, and the cut is marked so the agent can see it.
    assert context.startswith("…") and context.endswith("…")


def test_grep_snippet_keeps_short_values_whole_and_unmarked() -> None:
    # A value already inside the window is not a snippet of anything; it must
    # render unchanged, with no ellipsis implying elision that did not happen.
    engine = NavigationEngine(make_store())

    matches, _ = engine.grep("x", base="AXIOM", fields=["variables_introduced"])

    assert matches[0].contexts == ["x"]


def test_grep_reports_cycles_on_the_walk() -> None:
    # The shared cycle-safe traversal rule: a walk that revisits a node already
    # in its path reports it. grep passes include_start=True, which previously
    # suppressed the re-visit that trips the check, so cycles never surfaced.
    engine = NavigationEngine(make_store())

    _, cycle_warnings = engine.grep("Cycle", base="CYCLE_A", fields=["description"])

    assert cycle_warnings == ["CYCLE_A -> CYCLE_B -> CYCLE_A"]


def test_walk_reachable_reports_a_cycle_that_does_not_touch_the_start() -> None:
    # Cycles off the start path were invisible in BOTH include_start modes: the
    # shortest-distance guard suppressed the re-enqueue and the dequeue-time
    # check never ran.
    adjacency = {"A": ["B"], "B": ["C"], "C": ["B"]}

    for include_start in (True, False):
        _, warnings = _walk_reachable(adjacency, "A", include_start=include_start)
        assert warnings == ["A -> B -> C -> B"], include_start


def test_walk_reachable_is_linear_on_a_chain_with_shortcut_edges() -> None:
    # Alternate paths used to multiply the frontier level over level: a node was
    # re-enqueued once per surviving predecessor entry, so this 500-node chain
    # with skip-7 shortcuts never finished. Recording the distance at enqueue
    # time keeps each node in the frontier once per improvement. The bound is
    # generous — the walk runs in milliseconds; the defect did not finish this
    # topology in 300 s.
    size, skip = 500, 7
    adjacency = {
        f"N{i}": [f"N{j}" for j in (i + 1, i + skip) if j < size] for i in range(size)
    }

    started = time.perf_counter()
    distances, cycle_warnings = _walk_reachable(adjacency, "N0", include_start=True)
    elapsed = time.perf_counter() - started

    assert elapsed < 5.0
    assert cycle_warnings == []
    assert len(distances) == size
    # Shortest path to the far end takes the skip edge as often as it fits,
    # then single steps for the remainder.
    assert distances["N499"] == 499 // skip + 499 % skip


def test_context_and_grep_agree_on_cycle_disclosure() -> None:
    # Same graph, four walks, one answer: get_context (include_start=False) and
    # grep (include_start=True) previously disagreed on the very same cycle.
    engine = NavigationEngine(make_store())

    context = engine.get_context("CYCLE_A")
    _, grep_cycles = engine.grep("Cycle", base="CYCLE_A", fields=["description"])

    assert context.cycle_warnings == grep_cycles == ["CYCLE_A -> CYCLE_B -> CYCLE_A"]


def _cycle_witness_store() -> FakeStore:
    """N1's shortest arrival comes through N2, so N3 is off N1's ancestor path
    and the N0 -> N3 back-edge closes a loop the distance walk never stands on."""
    adjacency = {
        "N0": ["N3"],
        "N1": ["N0"],
        "N2": ["N1"],
        "N3": ["N1", "N2"],
        "N4": ["N2", "N3"],
    }
    return FakeStore(
        [
            _node(label, description=f"witness {label}", dependencies=list(deps))
            for label, deps in adjacency.items()
        ],
        [],
    )


def test_cone_walks_disclose_the_cycle_off_the_shortest_path() -> None:
    # One arrival per node is a distance structure, not a cycle structure: the
    # loop N1 -> N0 -> N3 -> N1 stands entirely off the shortest-path tree, and
    # every walk over the cone has to name it, not only the subgraph tree.
    engine = NavigationEngine(_cycle_witness_store())

    context = engine.get_context("N4")
    _, subgraph_warnings = engine.get_subgraph("N4", direction="upstream")
    _, grep_warnings = engine.grep("witness", base="N4", fields=["description"])

    assert any("N0 -> N3" in warning for warning in context.cycle_warnings)
    assert context.cycle_warnings == grep_warnings == sorted(set(subgraph_warnings))


def _reference_walk_reachable(
    adjacency: Mapping[str, Sequence[str]],
    start: str,
    *,
    include_start: bool,
    depth: int | None = None,
) -> dict[str, int]:
    """Bounded BFS carrying its ancestor path, kept whole as the reference the
    distance map must reproduce — keys, values, and insertion order."""
    distances: dict[str, int] = {start: 0}
    queue: deque[tuple[str, int, tuple[str, ...]]] = deque([(start, 0, ())])
    while queue:
        label, distance, path = queue.popleft()
        if depth is not None and distance >= depth:
            continue
        next_path = (*path, label)
        for neighbor in adjacency.get(label, ()):
            if neighbor in next_path:
                continue
            next_distance = distance + 1
            if next_distance < distances.get(neighbor, next_distance + 1):
                distances[neighbor] = next_distance
                queue.append((neighbor, next_distance, next_path))
    if not include_start:
        distances.pop(start, None)
    return distances


def _sparse_graph_with_back_edges(rng: random.Random, size: int) -> dict[str, list[str]]:
    """A sparse DAG over N0..N{size-1} in label order, plus one to three edges
    running back down that order."""
    labels = [f"N{index}" for index in range(size)]
    adjacency: dict[str, list[str]] = {label: [] for label in labels}
    density = 3.0 / (size - 1)
    for source in range(size):
        for sink in range(source + 1, size):
            if rng.random() < density:
                adjacency[labels[source]].append(labels[sink])
    for _ in range(rng.randint(1, 3)):
        source = rng.randrange(1, size)
        adjacency[labels[source]].append(labels[rng.randrange(0, source)])
    return adjacency


def test_walk_reachable_disclosure_tracks_the_subgraph_walk_over_the_same_cone() -> None:
    # Seeded battery over sparse graphs carrying accidental back-edges, walked
    # in both edge directions, from two starts, in both include_start modes, at
    # four depth caps: the walk's cycles are the subgraph walk's cycles, and the
    # distance map is untouched by where they come from.
    rng = random.Random(20260822)

    for _ in range(300):
        size = rng.randint(6, 22)
        downstream = _sparse_graph_with_back_edges(rng, size)
        upstream: dict[str, list[str]] = {label: [] for label in downstream}
        for label, neighbors in downstream.items():
            for neighbor in neighbors:
                upstream[neighbor].append(label)
        starts = [f"N{rng.randrange(size)}", f"N{rng.randrange(size)}"]

        for adjacency in (downstream, upstream):
            for start in starts:
                for depth in (None, 2, 3, 5):
                    for include_start in (True, False):
                        case = (start, depth, include_start)
                        distances, cycle_warnings = _walk_reachable(
                            adjacency, start, include_start=include_start, depth=depth
                        )
                        expected = sorted(set(_walk_paths(adjacency, start, depth=depth)[1]))
                        assert cycle_warnings == expected, case
                        assert list(distances.items()) == list(
                            _reference_walk_reachable(
                                adjacency, start, include_start=include_start, depth=depth
                            ).items()
                        ), case


def test_walk_reachable_discloses_one_warning_per_back_edge() -> None:
    # Two nodes per level, each level fully connected to the next, the last
    # level edging back to the start: 2^k distinct paths reach that level, so a
    # disclosure taken per path costs 2^k warnings and the time to enumerate
    # them. One expansion per node prices each back-edge once.
    levels = 12
    adjacency: dict[str, list[str]] = {"S": ["A1", "B1"]}
    for level in range(1, levels):
        for side in "AB":
            adjacency[f"{side}{level}"] = [f"A{level + 1}", f"B{level + 1}"]
    for side in "AB":
        adjacency[f"{side}{levels}"] = ["S"]

    started = time.perf_counter()
    distances, cycle_warnings = _walk_reachable(adjacency, "S", include_start=True)
    elapsed = time.perf_counter() - started

    assert elapsed < 5.0
    assert len(distances) == 2 * levels + 1
    assert len(cycle_warnings) == 2
    assert all(warning.endswith(" -> S") for warning in cycle_warnings)


def test_walk_paths_is_linear_on_a_deep_chain() -> None:
    # The ancestor path is held once and trimmed to the popped entry's level,
    # so depth costs the walk nothing per push: a chain 20,000 deep is one path,
    # not 20,000 copies of a growing one. The bound is generous — the walk runs
    # in tens of milliseconds, and a path materialized per push takes seconds.
    size = 20000
    adjacency = {f"N{i}": ([f"N{i + 1}"] if i + 1 < size else []) for i in range(size)}

    started = time.perf_counter()
    lines, cycle_warnings = _walk_paths(adjacency, "N0")
    elapsed = time.perf_counter() - started

    assert elapsed < 2.0
    assert len(lines) == size
    assert cycle_warnings == []


def test_frontier_entries_carry_flag_state() -> None:
    # Frontier payloads include flag state; `roots`/`leaves` do not filter
    # flagged nodes out and carry no other flag signal.
    engine = NavigationEngine(make_store())

    entries = {entry.label: entry for entry in engine.get_frontier(kind="leaves")}

    assert entries["FINAL_RESULT"].flagged is True
    assert entries["FINAL_RESULT"].flag_reason == "needs repair"
    assert entries["CHECKPOINT"].flagged is False
    assert entries["CHECKPOINT"].flag_reason is None


def test_grep_rejects_unknown_field_names() -> None:
    # An unknown field silently scored nothing, so a typo returned an empty
    # match list indistinguishable from a genuine miss.
    engine = NavigationEngine(make_store())

    with pytest.raises(ValidationError, match="unknown grep fields"):
        engine.grep("x", fields=["contnet"])


def test_grep_rejects_an_empty_field_list() -> None:
    # An empty list is a mis-built parameter, not a request for the defaults.
    engine = NavigationEngine(make_store())

    with pytest.raises(ValidationError, match="non-empty"):
        engine.grep("x", fields=[])


def test_get_chain_no_path_error_carries_the_cycles_it_traversed() -> None:
    # The no-path branch is exactly where a cycle in the traversed region is the
    # likely explanation, and the only branch whose caller gets no result object
    # to read the warnings off.
    nodes = [
        _node("A", description="start"),
        _node("B", description="mid", dependencies=["A", "B2"]),
        _node("B2", description="back", dependencies=["C"]),
        _node("C", description="loop", dependencies=["B"]),
        _node("D", description="unreachable"),
    ]
    engine = NavigationEngine(FakeStore(nodes, []))

    with pytest.raises(NotFoundError) as excinfo:
        engine.get_chain("A", "D")

    message = str(excinfo.value)
    assert "no path from 'A' to 'D'" in message
    assert "cycles traversed:" in message
    assert "B -> C -> B2 -> B" in message


def test_format_frontier_marks_flagged_entries() -> None:
    engine = NavigationEngine(make_store())

    rendered = format_frontier("leaves", engine.get_frontier(kind="leaves"))

    assert "- FINAL_RESULT [locked] Locked endpoint" in rendered
    assert "[FLAGGED: needs repair]" in rendered


def test_format_subgraph_indentation_is_linear_in_depth() -> None:
    # The walk is depth-unbounded by default, so `"  " * depth` made a rendering
    # cost O(depth**2) characters while the line count stayed linear.
    nodes = [_node("N0", description="root")]
    for index in range(1, 200):
        nodes.append(
            _node(f"N{index}", description="step", dependencies=[f"N{index - 1}"])
        )
    engine = NavigationEngine(FakeStore(nodes, []))

    lines, _ = engine.get_subgraph("N199", direction="upstream")
    rendered = format_subgraph(lines)

    # Quadratic growth would put this near 200*200*2/2 = 40k characters of
    # indent alone; linear indent keeps the whole rendering far below it.
    assert len(rendered) < 12_000
    # The deep levels stay legible: the level is named where the indent stops
    # (``dist``, not ``d`` — ``d`` reads as the dimension in a physics graph).
    assert "dist199 - N0 [provisional] root" in rendered


def test_format_subgraph_output_is_unchanged_at_shallow_depth() -> None:
    # Existing renderings must be byte-identical: the compact prefix only
    # engages past the indent cap.
    engine = NavigationEngine(make_store())

    lines, cycle_warnings = engine.get_subgraph("CHECKPOINT", direction="upstream")
    rendered = format_subgraph(lines, cycle_warnings=cycle_warnings)

    assert rendered.splitlines()[:4] == [
        "Subgraph",
        "- CHECKPOINT [provisional] Reviewed descendant",
        "  - BETA_STEP [provisional] Intermediate derivation",
        "    - AXIOM [verified] Root input",
    ]


def test_format_subgraph_revisit_line_is_label_and_marker_only() -> None:
    # The contract's row is one line per stable node carrying status and
    # description; a re-convergence is not a second node, so its line repeats
    # neither. On a dense cone the repeats were most of the bytes.
    lines = [
        SubgraphLine("TOP", "provisional", "Top of the cone", False, 0),
        SubgraphLine("SHARED", "verified", "A widely reused result", True, 1),
        SubgraphLine("OTHER", "provisional", "Second branch", False, 1),
        SubgraphLine("SHARED", "verified", "A widely reused result", True, 2, revisit=True),
    ]

    rendered = format_subgraph(lines)

    assert rendered.splitlines() == [
        "Subgraph",
        "- TOP [provisional] Top of the cone",
        "  - SHARED [verified] A widely reused result [FLAGGED]",
        "  - OTHER [provisional] Second branch",
        "    - SHARED [seen above]",
    ]


def test_format_subgraph_description_cap_elides_with_the_house_marker() -> None:
    lines = [
        SubgraphLine("LONG", "provisional", "x" * 200, False, 0),
        SubgraphLine("SHORT", "provisional", "brief", False, 1),
    ]

    rendered = format_subgraph(lines, description_cap=20)

    assert rendered.splitlines() == [
        "Subgraph",
        "- LONG [provisional] " + "x" * 20 + "… (+180 chars)",
        "  - SHORT [provisional] brief",
    ]
    # No cap given, the description stands whole.
    assert "x" * 200 in format_subgraph(lines)


def test_format_subgraph_description_cannot_forge_a_row() -> None:
    # Agent-authored description text is spliced into a line-structured render;
    # an embedded newline would otherwise read as a further node of the walk.
    lines = [
        SubgraphLine(
            "REAL", "provisional", "harmless\n  - FORGED [locked] not a node", False, 0
        ),
    ]

    rendered = format_subgraph(lines)

    assert rendered.splitlines() == [
        "Subgraph",
        "- REAL [provisional] harmless - FORGED [locked] not a node",
    ]

from __future__ import annotations

import pytest

from openphysics.common import NodeRecord
from openphysics.errors import ValidationError
from openphysics.formatting import format_node, format_search_results
from openphysics.navigation import NavigationEngine
from openphysics.search import SearchEngine, field_score, tokenize


def _node(
    label: str,
    *,
    description: str,
    tags: list[str] | None = None,
    content: str = "",
    dependencies: list[str] | None = None,
    updated_at: str = "2026-04-23T12:00:00Z",
) -> NodeRecord:
    return NodeRecord(
        label=label,
        description=description,
        content=content or description,
        status="provisional",
        review_state="unreviewed",
        reviewed_at=None,
        reviewed_by=None,
        flagged=False,
        flag_reason=None,
        created_at="2026-04-23T10:00:00Z",
        updated_at=updated_at,
        status_changed_at="2026-04-23T10:00:00Z",
        status_changed_by="agent",
        dependencies=dependencies or [],
        tags=tags or [],
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
    )


class FakeStore:
    def __init__(self, nodes: list[NodeRecord]) -> None:
        self.nodes = nodes

    def list_nodes(self) -> list[NodeRecord]:
        return list(self.nodes)

    def get_node(self, label: str) -> NodeRecord | None:
        return next((node for node in self.nodes if node.label == label), None)

    def list_drafts(self, include_resolved: bool = False) -> list[object]:
        return []

    def get_provenance_count(self, label: str) -> int:
        return 0


def make_store() -> FakeStore:
    return FakeStore(
        [
            _node(
                "BETA_FUNCTION_1LOOP",
                description="One-loop beta function for scalar field theory",
                tags=["QFT", "RENORMALIZATION"],
                updated_at="2026-04-23T12:00:00Z",
            ),
            _node(
                "SCALAR_PROPAGATOR",
                description="Free scalar propagator in D dimensions",
                tags=["QFT"],
                updated_at="2026-04-23T11:00:00Z",
            ),
            _node(
                "RENORM_COUNTERTERM",
                description="Counterterm needed for renormalization",
                tags=["QFT"],
                dependencies=["BETA_FUNCTION_1LOOP"],
                updated_at="2026-04-23T13:00:00Z",
            ),
            _node(
                "FLOW_SUMMARY",
                description="Summary of the beta function",
                tags=["NOTES"],
                dependencies=["RENORM_COUNTERTERM"],
                updated_at="2026-04-23T14:00:00Z",
            ),
        ]
    )


def test_tokenization_and_field_scoring_follow_spec() -> None:
    assert tokenize("BETA_FUNCTION_1LOOP") == ["beta", "function", "1loop"]
    assert field_score(["beta", "function"], "one loop beta function") == 1.0
    assert field_score(["beta", "function", "loop"], ["beta", "story"]) == 1 / 3


def test_field_matching_is_token_equality_not_substring() -> None:
    assert field_score(["beta", "function"], "ALPHABETA_FUNCTIONAL") == 0.0
    assert field_score(["beta"], ["ALPHABETA"]) == 0.0
    assert field_score(["renorm"], "renormalization note") == 0.0


def test_numeric_tokens_match_whole_and_not_as_substrings() -> None:
    assert field_score(["1loop"], "BETA_FUNCTION_1LOOP") == 1.0
    assert field_score(["loop"], "BETA_FUNCTION_1LOOP") == 0.0
    assert field_score(["1loop"], "BETA_FUNCTION_21LOOP") == 0.0


def test_worked_example_scores_match_the_contract() -> None:
    store = FakeStore(
        [
            _node(
                "BETA_FUNCTION_1LOOP",
                description="One-loop beta function for scalar field theory",
                tags=["QFT", "RENORMALIZATION"],
            ),
            _node(
                "SCALAR_PROPAGATOR",
                description="Free scalar propagator in D dimensions",
                tags=["QFT"],
            ),
        ]
    )

    results = SearchEngine(store).search_graph("beta function")

    assert [(result.label, result.score) for result in results] == [
        ("BETA_FUNCTION_1LOOP", 6.0)
    ]
    assert results[0].matched_fields == ["label", "description"]


def test_search_ranks_label_matches_above_description_and_tag_only_matches() -> None:
    store = make_store()
    search = SearchEngine(store)

    results = search.search_graph("beta function")
    rendered = format_search_results(results)

    assert [result.label for result in results][:2] == ["BETA_FUNCTION_1LOOP", "FLOW_SUMMARY"]
    assert results[0].score > results[1].score
    assert "BETA_FUNCTION_1LOOP" in rendered


def test_search_honors_field_weighting_and_recency_tiebreak() -> None:
    store = FakeStore(
        [
            _node(
                "DESC_ONLY",
                description="Renormalization note",
                updated_at="2026-04-23T10:00:00Z",
            ),
            _node(
                "TAG_ONLY_NEWER",
                description="Something else",
                tags=["RENORMALIZATION"],
                updated_at="2026-04-23T12:00:00Z",
            ),
            _node(
                "TAG_ONLY_OLDER",
                description="Something else",
                tags=["RENORMALIZATION"],
                updated_at="2026-04-23T11:00:00Z",
            ),
        ]
    )
    search = SearchEngine(store)

    results = search.search_graph("renormalization")

    assert [result.label for result in results] == ["TAG_ONLY_NEWER", "TAG_ONLY_OLDER", "DESC_ONLY"]


def test_scoped_search_uses_navigation_subgraphs() -> None:
    store = make_store()
    search = SearchEngine(store)

    upstream = search.search_graph("beta", scope="FLOW_SUMMARY", scope_direction="upstream")
    downstream = search.search_graph("summary", scope="BETA_FUNCTION_1LOOP", scope_direction="downstream")

    assert [result.label for result in upstream] == ["BETA_FUNCTION_1LOOP", "FLOW_SUMMARY"]
    assert [result.label for result in downstream] == ["FLOW_SUMMARY"]


def test_cluster_filter_restricts_to_transitive_members() -> None:
    nodes = [
        _node("ALPHA", description="alpha desc", tags=["physics"]),
        _node("BETA", description="beta desc", tags=["physics"]),
        _node("GAMMA", description="gamma desc", tags=["physics"]),
    ]

    class _ClusterAwareStore(FakeStore):
        def transitive_cluster_members(self, cluster_id: str) -> list[str]:
            if cluster_id == "cluster:left":
                return ["ALPHA", "BETA"]
            return []

    store = _ClusterAwareStore(nodes)
    search = SearchEngine(store)
    results = search.search_graph("physics cluster:left")
    labels = {result.label for result in results}
    assert labels == {"ALPHA", "BETA"}


def test_cluster_filter_only_query_returns_member_set() -> None:
    nodes = [
        _node("ALPHA", description="alpha"),
        _node("BETA", description="beta"),
        _node("UNRELATED", description="unrelated"),
    ]

    class _ClusterAwareStore(FakeStore):
        def transitive_cluster_members(self, cluster_id: str) -> list[str]:
            return ["ALPHA", "BETA"] if cluster_id == "cluster:x" else []

    store = _ClusterAwareStore(nodes)
    search = SearchEngine(store)
    results = search.search_graph("cluster:x")
    assert {r.label for r in results} == {"ALPHA", "BETA"}


def test_node_formatting_supports_store_plus_formatting_boundary() -> None:
    store = make_store()
    engine = NavigationEngine(store)
    node = engine.get_node("BETA_FUNCTION_1LOOP")

    rendered = format_node(node)

    assert "Node: BETA_FUNCTION_1LOOP" in rendered
    # A bare NodeRecord carries no provenance summary; the line elides
    # (provenance rides the NodeDetail path).
    assert "Provenance" not in rendered


def test_hyphen_is_a_tokenization_delimiter() -> None:
    # Hyphenated physics prose is common; keeping the hyphen inside the token
    # loses the recall that "one loop" should have against "One-loop".
    assert tokenize("One-loop") == ["one", "loop"]
    assert tokenize("One-loop beta function") == ["one", "loop", "beta", "function"]


def test_query_matches_hyphenated_prose() -> None:
    store = make_store()
    search = SearchEngine(store)

    results = search.search_graph("one loop")

    # Matched on the description, whose text is "One-loop beta function ...".
    top = results[0]
    assert top.label == "BETA_FUNCTION_1LOOP"
    assert "description" in top.matched_fields


def test_hyphen_split_keeps_numeric_tokens_intact() -> None:
    # The split is on separators only, so numerics survive whole.
    assert tokenize("1loop 2pt D4") == ["1loop", "2pt", "d4"]
    assert tokenize("BETA_FUNCTION_1LOOP") == ["beta", "function", "1loop"]
    assert field_score(["d4"], "DIM_D4") == 1.0


def test_worked_example_survives_the_hyphen_delimiter() -> None:
    # The documented worked example ranks on the standalone beta/function
    # tokens; the hyphen change must not disturb its scores.
    store = make_store()
    search = SearchEngine(store)

    results = {r.label: r.score for r in search.search_graph("beta function")}

    assert results["BETA_FUNCTION_1LOOP"] == 6.0
    assert "SCALAR_PROPAGATOR" not in results


def test_search_results_carry_scope_metadata() -> None:
    # A scoped result set must be legible as scoped from the result itself.
    store = make_store()
    search = SearchEngine(store)

    scoped = search.search_graph("beta", scope="FLOW_SUMMARY", scope_direction="upstream")
    globally = search.search_graph("beta")

    assert all(r.scope == "FLOW_SUMMARY" for r in scoped)
    assert all(r.scope_direction == "upstream" for r in scoped)
    # On a global search the direction would read as a constraint that is not one.
    assert all(r.scope == "all" and r.scope_direction is None for r in globally)


def test_search_result_scope_reaches_the_formatter() -> None:
    store = make_store()
    search = SearchEngine(store)

    scoped = search.search_graph("beta", scope="FLOW_SUMMARY", scope_direction="upstream")
    rendered = format_search_results(scoped)

    assert "scope=FLOW_SUMMARY (upstream)" in rendered
    assert "scope=" not in format_search_results(search.search_graph("beta"))


def test_search_rejects_unknown_field_names() -> None:
    # A typo previously scored nothing and returned an empty result set
    # indistinguishable from a genuine miss.
    store = make_store()
    search = SearchEngine(store)

    with pytest.raises(ValidationError, match="unknown search fields"):
        search.search_graph("beta", fields=["descriptoin"])


def test_search_rejects_an_empty_field_list() -> None:
    # An empty list is a mis-built parameter, not a request for the defaults.
    store = make_store()
    search = SearchEngine(store)

    with pytest.raises(ValidationError, match="non-empty"):
        search.search_graph("beta", fields=[])

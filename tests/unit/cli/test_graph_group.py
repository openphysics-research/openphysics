"""Unit tests for the ``openphysics graph`` Layer-2 reads group.

Covers routing and the dual-use ``human`` graph formatters — chiefly that the
rich daemon node dict surfaces detail the lean agent view omits (private notes).
"""

from __future__ import annotations

import argparse

from openphysics import formatting
from openphysics.cli_graph import _route


def _ns(**kw) -> argparse.Namespace:
    return argparse.Namespace(**kw)


def _real_node_detail(**overrides):
    """A ``_json_safe``'d ``HumanNodeDetail`` — the EXACT shape ``GET /node/{label}``
    serializes — so a formatter reading a non-existent key fails loudly rather than
    silently rendering None. (The reviewer caught fabricated-dict tests that agreed
    with bugs; this builds from the real dataclass.)"""
    from openphysics.common import NodeRecord
    from openphysics.service import _json_safe
    from openphysics.store.node_models import (
        HumanNodeDetail,
        NodeLinkRecord,
        ProvenanceRecord,
    )

    node = NodeRecord(
        label=overrides.get("label", "ENERGY_DENSITY"),
        description="Energy density",
        content="rho = T^00",
        status="provisional",
        review_state="unreviewed",
        reviewed_at=None,
        reviewed_by=None,
        flagged=False,
        flag_reason=None,
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
        status_changed_at="2026-01-01T00:00:00Z",
        status_changed_by="human",
        notes=overrides.get("notes", "private scratch"),
        variables_introduced=["rho"],
    )
    detail = HumanNodeDetail(
        node=node,
        provenance=[
            ProvenanceRecord(
                provenance_id=1,
                backend="wolfram",
                input="i",
                output="o",
                libraries=[],
                session_id=None,
                created_at="2026-01-01T00:00:00Z",
            )
        ],
        dependent_details=[
            NodeLinkRecord(label="PRESSURE", status="provisional", flagged=False, flag_reason=None)
        ],
    )
    return _json_safe(detail)


def test_route_show_and_node_use_human_formatters() -> None:
    _, path, _, fmt = _route(_ns(graph_command="show"))
    assert path == "/graph" and fmt is formatting.format_graph_human
    _, path, _, fmt = _route(_ns(graph_command="node", label="X"))
    assert path == "/node/X" and fmt is formatting.format_node_full_human


def test_route_subgraph_query_and_optional_depth() -> None:
    _, path, query, _ = _route(
        _ns(graph_command="subgraph", label="X", direction="downstream", depth=2)
    )
    assert path == "/subgraph/X"
    assert query == {"direction": "downstream", "depth": 2}
    _, _, query_no_depth, _ = _route(
        _ns(graph_command="subgraph", label="X", direction="upstream", depth=None)
    )
    assert query_no_depth == {"direction": "upstream"}


def test_route_search_builds_query() -> None:
    _, path, query, _ = _route(
        _ns(graph_command="search", query="energy", scope="all", limit=5)
    )
    assert path == "/search"
    assert query == {"q": "energy", "scope": "all", "limit": 5}


def test_route_raw_json_reads_have_no_formatter() -> None:
    for ns in (
        _ns(graph_command="stats"),
        _ns(graph_command="context", label="X"),
        _ns(graph_command="frontier", kind="roots"),
        _ns(graph_command="prenode-queue"),
        _ns(graph_command="blame", label="X"),
        _ns(graph_command="reports", kind="shadowing"),
        _ns(graph_command="clusters"),
    ):
        _, _, _, fmt = _route(ns)
        assert fmt is None


def test_human_node_formatter_surfaces_private_notes() -> None:
    # Real serialized HumanNodeDetail shape (not a hand-built dict).
    out = formatting.format_node_full_human(_real_node_detail())
    assert "Node: ENERGY_DENSITY" in out
    assert "Notes (private): private scratch" in out
    assert "Provenance: 1 record(s)" in out
    assert "Dependents: PRESSURE [provisional]" in out


def test_human_node_formatter_handles_draft_handle() -> None:
    # Use the REAL serialized shape the daemon returns for a bare draft handle —
    # a _json_safe'd DraftHandleRecord — so the formatter is tested against the
    # actual keys (resolution_state / target_labels), not invented ones.
    from openphysics.common import DraftHandleRecord
    from openphysics.service import _json_safe

    record = DraftHandleRecord(
        draft_handle="draft:foo",
        resolution_state="resolved",
        resolution_note=None,
        created_at="2026-01-01T00:00:00Z",
        resolved_at=None,
        resolved_by=None,
        origin_label=None,
        dependencies=[],
        target_labels=["A", "B"],
    )
    out = formatting.format_node_full_human(_json_safe(record))
    assert "Draft Handle: draft:foo" in out
    assert "Resolution: resolved" in out
    assert "Targets: A, B" in out


def test_human_graph_formatter_empty_and_populated() -> None:
    assert formatting.format_graph_human({"nodes": [], "edges": []}) == "Graph: empty (no nodes)."
    # The real GET /graph node-row keys (verified against the live daemon):
    # label/status/description/flagged/flag_reason/dependencies/tags/review_state/x/y.
    out = formatting.format_graph_human(
        {
            "nodes": [
                {
                    "label": "X",
                    "status": "verified",
                    "description": "d",
                    "flagged": False,
                    "flag_reason": None,
                    "dependencies": [],
                    "tags": [],
                    "review_state": "unreviewed",
                    "x": None,
                    "y": None,
                }
            ],
            "edges": [],
        }
    )
    # The header counts only what the render shows — it lists nodes, so no
    # edge count for edges that never render.
    assert out.splitlines()[0] == "Graph: 1 node"
    assert "X [verified]" in out


def test_route_neighborhood_chain_and_grep_upstream() -> None:
    # The three navigation reads whose siblings (subgraph / frontier / search)
    # already had subcommands; a headless human had to drop to `openphysics
    # call` for the same kind of read.
    _, path, query, _ = _route(_ns(graph_command="neighborhood", label="X"))
    assert path == "/node/X/neighborhood"
    assert query is None

    _, path, query, _ = _route(
        _ns(graph_command="chain", from_label="A", to_label="B")
    )
    assert path == "/chain"
    assert query == {"from_label": "A", "to_label": "B"}

    _, path, query, _ = _route(
        _ns(graph_command="grep-upstream", label="X", query="alpha", fields=None)
    )
    assert path == "/grep-upstream"
    assert query == {"label": "X", "q": "alpha"}

    _, _, query, _ = _route(
        _ns(graph_command="grep-upstream", label="X", query="alpha", fields="content")
    )
    assert query == {"label": "X", "q": "alpha", "fields": "content"}


def test_new_graph_subcommands_parse_from_the_command_line() -> None:
    # The routes are only reachable if `add_parser` actually registers them.
    import argparse as _argparse

    from openphysics.cli_graph import add_parser

    parser = _argparse.ArgumentParser()
    add_parser(parser.add_subparsers(dest="command"))

    args = parser.parse_args(["graph", "chain", "A", "B"])
    assert (args.graph_command, args.from_label, args.to_label) == ("chain", "A", "B")

    args = parser.parse_args(["graph", "neighborhood", "X"])
    assert (args.graph_command, args.label) == ("neighborhood", "X")

    args = parser.parse_args(
        ["graph", "grep-upstream", "X", "alpha", "--fields", "content"]
    )
    assert (args.graph_command, args.label, args.query, args.fields) == (
        "grep-upstream",
        "X",
        "alpha",
        "content",
    )

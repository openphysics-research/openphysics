"""Layer-2 ``openphysics graph`` reads group.

Read-only graph surface for a headless human: the full graph, node detail,
context, subgraph, frontiers, the neighborhood, chains, upstream grep, the
prenode queue, search, blame, the diagnostic reports, and the cluster overview.
``graph`` and ``node`` render the daemon's
rich human dicts through the dual-use ``human`` formatters; the remaining reads
print the daemon JSON (no human formatter authored yet — they degrade to raw,
per the dual-use rollout).
"""

from __future__ import annotations

import argparse
import sys
from typing import Any, Callable

from . import formatting
from .cli_client import (
    DaemonHTTPError,
    DaemonUnavailableError,
    daemon_endpoint,
    render_result,
    request,
    resolve_project_root,
)


def add_parser(subparsers: Any) -> None:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--project-root", dest="graph_project_root", default=None, help="Workspace root."
    )
    common.add_argument("--json", action="store_true", dest="json_output")

    parser = subparsers.add_parser("graph", help="Read the dependency graph.")
    sub = parser.add_subparsers(dest="graph_command", required=True)

    sub.add_parser("show", parents=[common], help="The full renderable graph.")
    sub.add_parser("stats", parents=[common], help="Graph statistics.")

    p_node = sub.add_parser("node", parents=[common], help="Full node detail.")
    p_node.add_argument("label")

    p_ctx = sub.add_parser("context", parents=[common], help="Cumulative upstream context.")
    p_ctx.add_argument("label")

    p_sub = sub.add_parser("subgraph", parents=[common], help="Upstream/downstream subgraph.")
    p_sub.add_argument("label")
    p_sub.add_argument("--direction", choices=("upstream", "downstream"), default="upstream")
    p_sub.add_argument("--depth", type=int, default=None)

    p_front = sub.add_parser("frontier", parents=[common], help="A computed frontier set.")
    p_front.add_argument(
        "kind",
        choices=("roots", "leaves", "verification", "pending_closure", "review_blockers"),
    )

    p_neigh = sub.add_parser(
        "neighborhood", parents=[common], help="Direct dependencies and dependents."
    )
    p_neigh.add_argument("label")

    p_chain = sub.add_parser(
        "chain", parents=[common], help="Shortest dependency path between two nodes."
    )
    p_chain.add_argument("from_label")
    p_chain.add_argument("to_label")

    p_grep = sub.add_parser(
        "grep-upstream", parents=[common], help="Substring search over a node's upstream cone."
    )
    p_grep.add_argument("label")
    p_grep.add_argument("query")
    p_grep.add_argument(
        "--fields", default=None, help="Comma-separated field list."
    )

    sub.add_parser("prenode-queue", parents=[common], help="The prenode queue.")

    p_search = sub.add_parser("search", parents=[common], help="Ranked node search.")
    p_search.add_argument("query")
    p_search.add_argument("--scope", default="all")
    p_search.add_argument("--limit", type=int, default=20)

    p_blame = sub.add_parser("blame", parents=[common], help="Creation/modification attribution.")
    p_blame.add_argument("label")

    p_reports = sub.add_parser("reports", parents=[common], help="Diagnostic reports.")
    p_reports.add_argument("kind", choices=("shadowing", "assumptions"))

    sub.add_parser("clusters", parents=[common], help="Cluster-graph overview.")


def run(args: argparse.Namespace) -> int:
    try:
        with daemon_endpoint(resolve_project_root(args, "graph_project_root")) as endpoint:
            method, path, query, formatter = _route(args)
            result = request(endpoint, method, path, query=query)
    except DaemonUnavailableError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except DaemonHTTPError as exc:
        print(f"HTTP {exc.status}: {exc.detail}", file=sys.stderr)
        return 1
    return render_result(result, formatter=formatter, as_json=args.json_output)


def _route(args: argparse.Namespace) -> tuple[str, str, dict[str, Any] | None, Callable | None]:
    cmd = args.graph_command
    if cmd == "show":
        return "GET", "/graph", None, formatting.format_graph_human
    if cmd == "stats":
        return "GET", "/graph/statistics", None, None
    if cmd == "node":
        return "GET", f"/node/{args.label}", None, formatting.format_node_full_human
    if cmd == "context":
        return "GET", f"/node/{args.label}/context", None, None
    if cmd == "subgraph":
        query: dict[str, Any] = {"direction": args.direction}
        if args.depth is not None:
            query["depth"] = args.depth
        return "GET", f"/subgraph/{args.label}", query, None
    if cmd == "frontier":
        return "GET", f"/frontier/{args.kind}", None, None
    if cmd == "neighborhood":
        return "GET", f"/node/{args.label}/neighborhood", None, None
    if cmd == "chain":
        return (
            "GET",
            "/chain",
            {"from_label": args.from_label, "to_label": args.to_label},
            None,
        )
    if cmd == "grep-upstream":
        grep_query: dict[str, Any] = {"label": args.label, "q": args.query}
        if args.fields is not None:
            grep_query["fields"] = args.fields
        return "GET", "/grep-upstream", grep_query, None
    if cmd == "prenode-queue":
        return "GET", "/prenode-queue", None, None
    if cmd == "search":
        return "GET", "/search", {"q": args.query, "scope": args.scope, "limit": args.limit}, None
    if cmd == "blame":
        return "GET", f"/blame/{args.label}", None, None
    if cmd == "reports":
        return "GET", f"/reports/{args.kind}", None, None
    if cmd == "clusters":
        return "GET", "/clusters", None, None
    raise AssertionError(f"unhandled graph command: {cmd}")

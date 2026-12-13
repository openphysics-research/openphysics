"""Unit tests for :mod:`openphysics.mcp.cluster_tools`.

The cluster surface is four tools (cluster-graph-design.md §11): read
``cluster.get_index`` / ``cluster.get_cluster``; author
``cluster.store_cluster`` (upsert) / ``cluster.delete_cluster``. Each tool's
output is the prose its matching ``openphysics.formatting.format_cluster_*``
function emits, so these assert on that prose (success and typed-error).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import openphysics.formatting as _formatting
from openphysics.errors import NotFoundError
from openphysics.mcp import cluster_tools
from openphysics.mcp.registry import collect_registry
from openphysics.store import ensure_project


class _RecordingFormatting:
    """Records each formatter call and returns a per-formatter sentinel."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def __getattr__(self, name: str):
        def formatter(payload):
            self.calls.append((name, payload))
            return f"<<{name}>>"

        return formatter


class _RaisingStore:
    """Every store method raises a typed error, to drive the ``_typed`` path."""

    def __getattr__(self, name: str):
        def raiser(*args, **kwargs):
            raise NotFoundError(f"boom:{name}")

        return raiser


@pytest.mark.parametrize(
    "call",
    [
        lambda b: cluster_tools.cluster_get_index(b),
        lambda b: cluster_tools.cluster_get_cluster(b, cluster_id="cluster:x"),
        lambda b: cluster_tools.cluster_store_cluster(b, cluster_id="cluster:x"),
        lambda b: cluster_tools.cluster_delete_cluster(b, cluster_id="cluster:x"),
    ],
)
def test_cluster_typed_error_output_is_produced_by_the_tools_formatter(call) -> None:
    """The typed-error envelope must be the string the tool's own formatter
    returns — not a side-channel serializer — so the formatting corpus owns
    every cluster output, success or failure."""
    fmt = _RecordingFormatting()
    backend = SimpleNamespace(store=_RaisingStore(), formatting=fmt)
    out = call(backend)
    assert fmt.calls, "the formatter was not invoked on the typed-error path"
    name, payload = fmt.calls[-1]
    assert out == f"<<{name}>>"  # output IS the formatter's return value
    assert payload["ok"] is False
    assert payload["errors"][0]["message"]


CLUSTER_TOOL_IDS = (
    "cluster.get_index",
    "cluster.get_cluster",
    "cluster.store_cluster",
    "cluster.delete_cluster",
)


def test_collect_registry_returns_four_cluster_tools() -> None:
    registry = collect_registry([cluster_tools])
    assert set(registry) == set(CLUSTER_TOOL_IDS)


@pytest.mark.parametrize("tool_id", CLUSTER_TOOL_IDS)
def test_each_cluster_tool_classification(tool_id: str) -> None:
    registry = collect_registry([cluster_tools])
    metadata, _ = registry[tool_id]
    assert metadata.classification == "cluster"
    assert metadata.namespace == "cluster"
    assert metadata.capability_owner == "cartography"


def _make_backend(project_root: Path, *members: str) -> SimpleNamespace:
    """A backend over a real store, with ``members`` present as stable nodes.

    Cluster membership is stored by identity, so a member label has to name a
    live node (cluster-graph-design.md §2).
    """
    store = ensure_project(project_root)
    for label in members:
        store.store_node(
            label=label,
            description="d",
            content="c",
            variables_introduced=[],
            variables_used=[],
            assumptions=[],
            actor="human",
        )
    return SimpleNamespace(store=store, formatting=_formatting)


def test_store_cluster_and_get_cluster(project_root: Path) -> None:
    backend = _make_backend(project_root, "NODE_A", "NODE_B")
    stored = cluster_tools.cluster_store_cluster(
        backend=backend,
        cluster_id="cluster:thermo-loop",
        summary="Thermo loop derivations.",
        member_ids=["NODE_A", "NODE_B"],
    )
    assert "Stored cluster:thermo-loop" in stored

    got = cluster_tools.cluster_get_cluster(
        backend=backend, cluster_id="cluster:thermo-loop"
    )
    # Read formatter surfaces the cartographer-authored summary + membership.
    assert "Cluster: cluster:thermo-loop" in got
    assert "Summary: Thermo loop derivations." in got
    assert "NODE_A, NODE_B" in got


def test_store_cluster_confirmation_surfaces_computed_warnings(project_root: Path) -> None:
    """The write confirmation carries the snapshot-computed quality warnings (#63).

    A cluster stored without a summary draws a ``missing_summary`` computed
    warning — derived in the cluster-graph snapshot, not stored on the row — so
    the Cartographer sees it on the write itself, not only on a follow-up read.
    """
    backend = _make_backend(project_root, "NODE_A")
    stored = cluster_tools.cluster_store_cluster(
        backend=backend, cluster_id="cluster:no-summary", member_ids=["NODE_A"]
    )
    assert "Quality warnings:" in stored
    # The detail (or, failing one, the kind slug) names the defect.
    assert "summary" in stored.lower().split("quality warnings:")[1]


def test_store_cluster_partial_merge_upsert(project_root: Path) -> None:
    backend = _make_backend(project_root, "A", "B", "C")
    cluster_tools.cluster_store_cluster(
        backend=backend, cluster_id="cluster:x", summary="first", member_ids=["A"]
    )
    cluster_tools.cluster_store_cluster(
        backend=backend, cluster_id="cluster:x", summary="second"
    )
    cluster_tools.cluster_store_cluster(
        backend=backend, cluster_id="cluster:x", member_ids=["B", "C"]
    )
    got = cluster_tools.cluster_get_cluster(backend=backend, cluster_id="cluster:x")
    assert "Summary: second" in got
    assert "B, C" in got


def test_get_index_enumerates_clusters(project_root: Path) -> None:
    backend = _make_backend(project_root, "X")
    cluster_tools.cluster_store_cluster(
        backend=backend, cluster_id="cluster:a", summary="has summary", member_ids=["X"]
    )
    cluster_tools.cluster_store_cluster(
        backend=backend, cluster_id="cluster:b", member_ids=[]
    )
    text = cluster_tools.cluster_get_index(backend=backend)
    assert "Cluster index" in text
    assert "cluster:a" in text
    assert "cluster:b" in text
    # cluster:b has no summary -> the index line flags it.
    assert "no summary" in text


def test_delete_cluster_removes_it(project_root: Path) -> None:
    backend = _make_backend(project_root)
    cluster_tools.cluster_store_cluster(
        backend=backend, cluster_id="cluster:gone", summary="bye"
    )
    deleted = cluster_tools.cluster_delete_cluster(
        backend=backend, cluster_id="cluster:gone"
    )
    assert "Deleted cluster:gone" in deleted
    after = cluster_tools.cluster_get_cluster(
        backend=backend, cluster_id="cluster:gone"
    )
    assert "rejected" in after  # typed error: the cluster no longer exists


# ---------------------------------------------------------------------------
# Typed-error envelope (daemon-api-contract.md `cluster.*` tool signatures).
# Each MCP tool converts a store-raised NotFoundError/ConflictError/
# ValidationError into the formatter's error block ("<tool> rejected: ...").


def test_get_cluster_returns_typed_error_on_missing(project_root: Path) -> None:
    backend = _make_backend(project_root)
    text = cluster_tools.cluster_get_cluster(backend=backend, cluster_id="cluster:none")
    assert "rejected" in text
    assert "not found" in text.lower()


def test_store_cluster_returns_typed_error_on_bad_namespace(project_root: Path) -> None:
    backend = _make_backend(project_root)
    text = cluster_tools.cluster_store_cluster(
        backend=backend, cluster_id="not-namespaced"
    )
    assert "rejected" in text
    assert "namespace" in text.lower()


def test_store_cluster_returns_typed_error_on_unknown_member(project_root: Path) -> None:
    """Membership is stored by identity, so a member naming no live node is
    refused — through the same typed-error envelope as every other rejection."""
    backend = _make_backend(project_root)
    text = cluster_tools.cluster_store_cluster(
        backend=backend, cluster_id="cluster:typo", member_ids=["NO_SUCH_NODE"]
    )
    assert "rejected" in text
    assert "no such member" in text.lower()


def test_delete_cluster_returns_typed_error_on_missing(project_root: Path) -> None:
    backend = _make_backend(project_root)
    text = cluster_tools.cluster_delete_cluster(backend=backend, cluster_id="cluster:nope")
    assert "rejected" in text

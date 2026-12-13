"""The cluster-graph reads close the connections they open.

``sqlite3.Connection``'s context manager commits or rolls back and does not
close, so a read written as ``with sqlite3.connect(...) as conn`` leaves its
connection, and the database's WAL and ``-shm`` files, open until the
collector runs. Each read here opens one connection and has closed it by the
time it returns.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from openphysics.capabilities.cartography import cluster_compute
from openphysics.store import ensure_project

_MEMBERS = {"c1": ["A", "B"], "c2": ["C"]}


class _Recorded(sqlite3.Connection):
    closed = False

    def close(self) -> None:
        self.closed = True
        super().close()


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[_Recorded]:
    connections: list[_Recorded] = []
    real_connect = sqlite3.connect

    def connect(*args: Any, **kwargs: Any) -> _Recorded:
        connection = real_connect(*args, factory=_Recorded, **kwargs)
        connections.append(connection)
        return connection

    monkeypatch.setattr(
        cluster_compute,
        "sqlite3",
        SimpleNamespace(connect=connect, Row=sqlite3.Row),
    )
    return connections


@pytest.fixture
def store(project_root: Path) -> SimpleNamespace:
    ensure_project(project_root)
    return SimpleNamespace(
        paths=SimpleNamespace(db_path=project_root / ".openphysics" / "graph.db"),
        list_cluster_nodes=lambda cluster_graph_id: [
            {"cluster_id": cluster_id} for cluster_id in _MEMBERS
        ],
        transitive_cluster_members=lambda cluster_id: list(_MEMBERS[cluster_id]),
    )


_READS: dict[str, Callable[[SimpleNamespace], Any]] = {
    "compute_derived_edges": lambda store: cluster_compute.compute_derived_edges(
        store, "graph"
    ),
    "recently_changed_members": lambda store: cluster_compute.recently_changed_members(
        store, {"cluster_id": "c1", "updated_at": "2026-01-01T00:00:00Z"}
    ),
    "derive_quality_warnings": lambda store: cluster_compute.derive_quality_warnings(
        store, {"cluster_id": "c1", "summary": "A summary."}
    ),
    "_weakly_connected_components": lambda store: (
        cluster_compute._weakly_connected_components(store, {"A", "B"})
    ),
}


@pytest.mark.parametrize("read", sorted(_READS))
def test_the_read_has_closed_its_connection_when_it_returns(
    read: str, store: SimpleNamespace, opened: list[_Recorded]
) -> None:
    _READS[read](store)

    assert len(opened) == 1
    assert opened[0].closed is True

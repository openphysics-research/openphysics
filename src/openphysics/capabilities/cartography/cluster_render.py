"""Render cluster-graph state to JSON artifacts under
``.openphysics/generated/cluster_graphs/``.

Pure derived output — the SQLite cluster tables are source of truth.
The rendered files exist so the extension panel can read a compact
snapshot without re-querying the daemon on every refresh.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from openphysics.project import ProjectPaths

from .cluster_compute import compute_cluster_graph_state


_RENDER_SUBDIR = "generated/cluster_graphs"


def render_root(paths: ProjectPaths) -> Path:
    return paths.openphysics_dir / _RENDER_SUBDIR


def _sanitize_id_for_filename(value: str) -> str:
    return value.replace(":", "__").replace("/", "_")


def render_cluster_graph(
    store: Any,
    paths: ProjectPaths,
    cluster_graph_id: str,
    *,
    snapshot: dict[str, Any] | None = None,
) -> Path:
    """Render a single cluster graph; return the JSON path.

    When ``snapshot`` is provided, the caller has already computed it and
    the render layer skips a second pass through
    :func:`compute_cluster_graph_state`. ``service.list_cluster_graphs``
    uses this on its lazy-on-read path so a base-DAG mutation followed
    by a panel refresh updates the rendered file without double work.
    """
    if snapshot is None:
        snapshot = compute_cluster_graph_state(store, cluster_graph_id)
    out_path = render_root(paths) / f"{_sanitize_id_for_filename(cluster_graph_id)}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(snapshot, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return out_path

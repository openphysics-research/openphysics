"""The page size of the agent's paged list reads.

``graph.get_nodes_by_status``, ``graph.get_topology``,
``target.list_targets`` and ``share.list_contents`` serve one page at a time,
each page the size the project's ``summaries.nodes_by_status_page_size``
setting gives.
"""

from __future__ import annotations

from typing import Any

from ..project import DEFAULT_CONFIG


def list_page_size(backend: Any) -> int:
    """Rows per page of a paged list read (``summaries``)."""
    config = backend.store.load_config() if hasattr(backend.store, "load_config") else {}
    summaries = config.get("summaries") or {}
    size = summaries.get("nodes_by_status_page_size")
    if isinstance(size, int) and not isinstance(size, bool) and size > 0:
        return size
    return DEFAULT_CONFIG["summaries"]["nodes_by_status_page_size"]

"""MCP tool registry — stable ids, classification, capability ownership.

The composer consumes :class:`ToolMetadata` to gate role tool-lists
(prenode-specific vs graph-walking; capability-owned vs core) at
composition time.

Usage pattern in a per-domain tool module::

    from .registry import mcp_tool
    from ._signatures import tool_signature, required_param

    @mcp_tool(
        tool_id="graph.get_node",
        namespace="graph",
        classification="graph_walking",
        signature=tool_signature(required_param("label", str)),
        description="Retrieve a stable node by label.",
    )
    def graph_get_node(backend, *, label: str) -> str:
        return backend.formatting.format_node(backend.navigation.get_node(label))

The decorator stamps ``handler.__mcp_metadata__`` and appends to the calling
module's ``__mcp_tools__`` list. :func:`collect_registry` walks a sequence
of modules and returns a mapping ``tool_id -> (metadata, handler)``.
"""

from __future__ import annotations

import inspect
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from types import ModuleType
from typing import Literal


Classification = Literal[
    "graph_walking",
    "prenode_specific",
    "writeable_artifact",
    "communication",
    "target",
    "guidance",
    "cluster",
    "capability",
    "workflow_read",
    "wizard",
    "sharing",
]


@dataclass(frozen=True)
class ToolMetadata:
    """Stable per-tool metadata consumed by the dispatcher and the composer.

    ``capability_tool_name`` is the flat name the owning capability uses for
    this tool in its ``mcp_tools()`` enumeration; the dispatcher matches
    against it to honor fine-grained capability gating
    (e.g. ``literature.scholar_enabled=False`` drops only ``lit.search_scholar``,
    not the whole ``lit.*`` surface). ``None`` for non-capability tools.
    """

    tool_id: str
    namespace: str
    classification: Classification
    signature: inspect.Signature
    description: str
    handler_module: str
    capability_owner: str | None = None
    capability_tool_name: str | None = None


Handler = Callable[..., object]
Registry = dict[str, tuple[ToolMetadata, Handler]]


def mcp_tool(
    *,
    tool_id: str,
    namespace: str,
    classification: Classification,
    signature: inspect.Signature,
    description: str = "",
    capability_owner: str | None = None,
    capability_tool_name: str | None = None,
) -> Callable[[Handler], Handler]:
    """Register ``handler`` as the implementation of ``tool_id``."""

    def _decorator(handler: Handler) -> Handler:
        metadata = ToolMetadata(
            tool_id=tool_id,
            namespace=namespace,
            classification=classification,
            signature=signature,
            description=description,
            handler_module=handler.__module__,
            capability_owner=capability_owner,
            capability_tool_name=capability_tool_name,
        )
        handler.__mcp_metadata__ = metadata  # type: ignore[attr-defined]
        module = sys.modules[handler.__module__]
        bucket: list[tuple[ToolMetadata, Handler]] | None = getattr(
            module, "__mcp_tools__", None
        )
        if bucket is None:
            bucket = []
            module.__mcp_tools__ = bucket  # type: ignore[attr-defined]
        bucket.append((metadata, handler))
        return handler

    return _decorator


def collect_registry(modules: Iterable[ModuleType]) -> Registry:
    """Walk ``modules`` and return a ``tool_id -> (metadata, handler)`` map.

    Raises :class:`ValueError` on duplicate tool ids — every tool has
    exactly one owner module by contract.
    """

    registry: Registry = {}
    for module in modules:
        for metadata, handler in getattr(module, "__mcp_tools__", []):
            if metadata.tool_id in registry:
                existing = registry[metadata.tool_id][0]
                raise ValueError(
                    f"Duplicate tool id {metadata.tool_id!r}: declared in "
                    f"{existing.handler_module} and {metadata.handler_module}"
                )
            registry[metadata.tool_id] = (metadata, handler)
    return registry

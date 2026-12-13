"""Formatting-coverage contract: every MCP tool routes through ``formatting/``.

Agent-facing tool output is human-authored text from the
``openphysics.formatting`` corpus, not ad-hoc JSON (``daemon-api-contract.md``;
``MCP-RETURN-SHAPE-1``). This test gives that principle teeth: every tool the
registry exposes must hand its result to a ``backend.formatting.format_*``
function, and that function must exist in the package. A new tool that returns
raw JSON fails here until it gets a formatter — author a passthrough stub in
the matching namespace module if its prose is not ready yet.
"""

from __future__ import annotations

import inspect
import re

import openphysics.formatting as formatting
from openphysics.mcp.server import build_registry

# Tools allowed to bypass the formatting corpus. Empty by architecture: the
# VS Code extension consumes the daemon HTTP API, never MCP tools, so every MCP
# tool output is agent-facing and belongs in the corpus. Add an entry only with
# a written reason.
EXEMPT: frozenset[str] = frozenset()

_ROUTE_RE = re.compile(r"backend\.formatting\.(format_\w+)")


def test_every_tool_routes_through_the_formatting_corpus() -> None:
    registry = build_registry()
    assert len(registry) >= 60, "registry looks empty — build_registry regressed"
    unrouted = [
        tool_id
        for tool_id, (_metadata, handler) in registry.items()
        if tool_id not in EXEMPT
        and not _ROUTE_RE.search(inspect.getsource(handler))
    ]
    assert not unrouted, (
        "these tools do not route output through backend.formatting.format_*: "
        + ", ".join(sorted(unrouted))
    )


def test_referenced_formatters_exist_in_the_package() -> None:
    registry = build_registry()
    missing = [
        (tool_id, name)
        for tool_id, (_metadata, handler) in registry.items()
        for name in _ROUTE_RE.findall(inspect.getsource(handler))
        if not callable(getattr(formatting, name, None))
    ]
    assert not missing, (
        "handlers reference formatters absent from openphysics.formatting "
        "(missing re-export or typo): "
        + ", ".join(f"{t}->{n}" for t, n in sorted(missing))
    )

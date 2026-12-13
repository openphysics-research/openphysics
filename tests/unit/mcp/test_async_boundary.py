"""The async MCP boundary must not block the event loop.

Every tool handler is wrapped as ``async def`` so FastMCP awaits it and the
single event loop stays free: a capability-backed coroutine (``lit.*``) is
awaited directly, and a sync store-writing handler runs via
``asyncio.to_thread``. The regressions this guards: the old sync wrapper drove
capability coroutines via ``run_coro_blocking``'s ``thread.join()`` (one slow
literature call hung every other tool), and — before the fix — a sync store write
ran inline on the loop, freezing pings and cancellations for up to busy_timeout.
"""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import threading

import pytest
from mcp.server.fastmcp import FastMCP
from pydantic import ValidationError as PydanticValidationError

from openphysics.mcp import server
from openphysics.mcp._signatures import tool_signature
from openphysics.mcp.registry import ToolMetadata


class _Backend:
    def initialized(self) -> bool:
        return True

    def log_tool_call(self, *args: object, **kwargs: object) -> None:
        return None


def test_both_handler_kinds_wrap_async_so_neither_blocks_the_loop() -> None:
    """A capability-backed (async) handler and a store-writing (sync) handler
    both wrap as ``async def`` so FastMCP awaits them off the single loop — the
    sync one via ``asyncio.to_thread``, the exact freeze commit ``6387cf4``
    fixed for ``cap.*`` reachable through the store."""
    reg = server.build_registry()
    backend = _Backend()

    meta_lit, handler_lit = reg["lit.search_inspire"]
    assert inspect.iscoroutinefunction(
        server._wrap_for_fastmcp(meta_lit, handler_lit, backend)
    )

    graph_id = next(tool_id for tool_id in reg if tool_id.startswith("graph."))
    meta_g, handler_g = reg[graph_id]
    assert inspect.iscoroutinefunction(
        server._wrap_for_fastmcp(meta_g, handler_g, backend)
    )


def test_wrapping_preserves_the_derived_tool_schema() -> None:
    """FastMCP derives each tool's parameter schema from the wrapper's
    ``__signature__``; wrapping (sync or async) must expose the metadata
    signature verbatim, so the off-loop move perturbs no tool's schema."""
    reg = server.build_registry()
    backend = _Backend()

    graph_id = next(tool_id for tool_id in reg if tool_id.startswith("graph."))
    for tool_id in ("lit.search_inspire", graph_id):
        meta, handler = reg[tool_id]
        wrapped = server._wrap_for_fastmcp(meta, handler, backend)
        assert wrapped.__signature__ == meta.signature
        assert inspect.signature(wrapped) == meta.signature


@pytest.mark.parametrize(
    ("tool_id", "parameter", "allowed", "invalid"),
    [
        ("lit.search_inspire", "sort", {"mostcited", "mostrecent"}, "newest"),
        ("lit.fetch_paper", "kind", {"source", "pdf", "both"}, "html"),
        ("workflow.get_changes", "group_by", {"target", "session", "time"}, "actor"),
        (
            "graph.mark_draft_resolved",
            "resolution_state",
            {"resolved", "abandoned"},
            "done",
        ),
    ],
)
def test_fixed_value_parameters_are_enforced_by_emitted_fastmcp_schema(
    tool_id: str,
    parameter: str,
    allowed: set[str],
    invalid: str,
) -> None:
    """Assert the actual FastMCP/Pydantic boundary, not merely a production
    annotation that registration might ignore."""
    metadata, handler = server.build_registry()[tool_id]
    wrapped = server._wrap_for_fastmcp(metadata, handler, _Backend())
    mcp = FastMCP("schema-probe")
    mcp.tool(name=tool_id, description=metadata.description)(wrapped)
    tool = mcp._tool_manager.get_tool(tool_id)
    assert tool is not None

    property_schema = tool.parameters["properties"][parameter]
    enum_values = property_schema.get("enum")
    if enum_values is None:
        enum_values = next(
            branch["enum"]
            for branch in property_schema.get("anyOf", [])
            if "enum" in branch
        )
    assert set(enum_values) == allowed
    valid_required = {
        "lit.search_inspire": {"query": "gravity"},
        "lit.fetch_paper": {"identifier": "2401.00001"},
        "workflow.get_changes": {},
        "graph.mark_draft_resolved": {"draft_handle": "draft:example"},
    }[tool_id]
    with pytest.raises(PydanticValidationError) as exc_info:
        tool.fn_metadata.arg_model.model_validate(
            {**valid_required, parameter: invalid}
        )
    assert any(
        error["loc"] == (parameter,) and error["type"] == "literal_error"
        for error in exc_info.value.errors()
    )


@pytest.mark.asyncio
async def test_slow_sync_handler_does_not_block_a_concurrent_handler() -> None:
    """A blocking sync store handler runs off the loop via ``to_thread``, so a
    concurrent handler completes while it is parked — the regression, where
    an inline ``BEGIN IMMEDIATE`` froze the loop for up to busy_timeout."""
    release = threading.Event()
    entered = threading.Event()

    def slow_sync_handler(backend: object, **kwargs: object) -> str:
        entered.set()
        release.wait()  # blocks the worker thread, never the event loop
        return "slow"

    async def fast_handler(backend: object, **kwargs: object) -> str:
        return "fast"

    meta = ToolMetadata(
        tool_id="graph.slow",
        namespace="graph",
        classification="writeable_artifact",
        signature=tool_signature(),
        description="",
        handler_module=__name__,
    )
    backend = _Backend()
    slow = server._wrap_for_fastmcp(meta, slow_sync_handler, backend)
    fast = server._wrap_for_fastmcp(
        dataclasses.replace(meta, tool_id="graph.fast"), fast_handler, backend
    )

    slow_task = asyncio.create_task(slow())
    await asyncio.to_thread(entered.wait, 1.0)  # the worker thread is running
    # The fast handler completes while the slow one is parked — the loop is free.
    assert await fast() == "fast"
    assert not slow_task.done()

    release.set()
    assert await slow_task == "slow"


@pytest.mark.asyncio
async def test_oversized_reply_is_truncated_with_notice(monkeypatch) -> None:
    """GUI #14: a formatted reply over the bound (turned down to 32 KB here)
    returns the structured too-large notice plus a ~2 KB orientation slice,
    not the raw payload."""
    monkeypatch.setattr(server, "_MAX_TOOL_REPLY_BYTES", 32 * 1024)
    payload = "X" * (40 * 1024)

    async def big_handler(backend: object, **kwargs: object) -> str:
        return payload

    meta = ToolMetadata(
        tool_id="lit.big",
        namespace="lit",
        classification="capability",
        signature=tool_signature(),
        description="",
        handler_module=__name__,
    )
    wrapped = server._wrap_for_fastmcp(meta, big_handler, _Backend())
    out = await wrapped()

    assert out != payload
    assert len(out.encode("utf-8")) < 32 * 1024
    assert "output truncated" in out
    assert "exceeds the 32 KB tool-reply bound" in out
    # First ~2 KB of the payload rides along for orientation.
    assert out.rstrip().endswith("X")


@pytest.mark.asyncio
async def test_normal_reply_is_untouched() -> None:
    reply = "a compact formatted reply"

    async def small_handler(backend: object, **kwargs: object) -> str:
        return reply

    meta = ToolMetadata(
        tool_id="lit.small",
        namespace="lit",
        classification="capability",
        signature=tool_signature(),
        description="",
        handler_module=__name__,
    )
    wrapped = server._wrap_for_fastmcp(meta, small_handler, _Backend())
    assert await wrapped() == reply


def test_bound_is_exact_at_the_boundary(monkeypatch) -> None:
    """With the bound at 32 KB: 32768 bytes passes untouched; 32769 truncates —
    and the notice ceils the size to a tenth of a unit so it can never read
    '32 KB exceeds the 32 KB bound'."""
    monkeypatch.setattr(server, "_MAX_TOOL_REPLY_BYTES", 32 * 1024)
    at_cap = "X" * (32 * 1024)
    assert server._bound_output_size(at_cap) is at_cap

    just_over = "X" * (32 * 1024 + 1)
    out = server._bound_output_size(just_over)
    assert out != just_over
    assert "32.1 KB exceeds the 32 KB tool-reply bound" in out


def test_non_string_result_passes_through_unbounded() -> None:
    """No handler returns non-str today; if one ever does, the bound steps
    aside rather than corrupting structured content."""
    structured = {"rows": ["x" * (40 * 1024)]}
    assert server._bound_output_size(structured) is structured


@pytest.mark.asyncio
async def test_slow_async_handler_does_not_block_a_concurrent_handler() -> None:
    gate = asyncio.Event()

    async def slow_handler(backend: object, **kwargs: object) -> str:
        await gate.wait()
        return "slow"

    async def fast_handler(backend: object, **kwargs: object) -> str:
        return "fast"

    meta = ToolMetadata(
        tool_id="lit.slow",
        namespace="lit",
        classification="capability",
        signature=tool_signature(),
        description="",
        handler_module=__name__,
    )
    backend = _Backend()
    slow = server._wrap_for_fastmcp(meta, slow_handler, backend)
    fast = server._wrap_for_fastmcp(dataclasses.replace(meta, tool_id="lit.fast"), fast_handler, backend)

    slow_task = asyncio.create_task(slow())
    # The fast handler completes while the slow one is parked — the loop is free.
    assert await fast() == "fast"
    assert not slow_task.done()

    gate.set()
    assert await slow_task == "slow"

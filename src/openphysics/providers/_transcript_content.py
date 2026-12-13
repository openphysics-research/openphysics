"""Which tool calls of a held transcript session keep their output.

A session the transcript watcher holds keeps a call's ``output`` only where a
reader reads it back: passive provenance, which links a Wolfram compute call's
result to the nodes written in the same turn. The canonical MCP tool ids are
what a harness records — ``cap.mathematica.evaluate`` bare, or as the
``mcp__<server>__cap_mathematica_evaluate`` wire form
``ToolCallObservation.matches_tool_id`` resolves. The capability's own
tool-surface names sit beside them because transcripts written before the
``cap.*`` ids carry those instead.

This module imports nothing from the provider package, so ``providers/base.py``
and ``service.py`` can both import it.
"""

from __future__ import annotations

from typing import Any

WOLFRAM_EVALUATE_IDS = ("cap.mathematica.evaluate", "evaluate_wolfram")
WOLFRAM_RUN_SCRIPT_IDS = ("cap.mathematica.run_script", "run_wolfram_script")


def matches_tool_ids(call: Any, tool_ids: tuple[str, ...]) -> bool:
    """Is this observed call one of ``tool_ids``, in any form a harness writes?"""
    return any(call.matches_tool_id(tool_id) for tool_id in tool_ids)


def keeps_output(call: Any) -> bool:
    """Whether a held session keeps this call's ``output``: a Wolfram
    evaluation or script run, whose result passive provenance reads."""
    return matches_tool_ids(call, WOLFRAM_EVALUATE_IDS) or matches_tool_ids(
        call, WOLFRAM_RUN_SCRIPT_IDS
    )

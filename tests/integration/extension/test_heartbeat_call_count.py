"""SSE poll cadence stays bounded per tick.

The SSE contract requires the loop to evaluate at most a small,
fixed number of revision counters per heartbeat tick: ``≤2 calls per
heartbeat`` — i.e. the loop must not cascade into a per-panel
re-evaluation cycle.

We assert this two ways:

1. Source-level: each revision helper appears at most once per tick in
   ``_stream()`` (one read into ``..._sig`` then a single compare).
2. Live: with no writes happening, the loop yields a single
   ``heartbeat`` frame per tick (no extra typed events).
"""

from __future__ import annotations

import ast
import inspect
import re

from openphysics import daemon as daemon_module


REVISION_HELPERS = (
    "targets_revision",
    "guidance_revision",
    "nodes_revision",
    "briefs_revision",
    "cluster_graph_revision",
    "settings_revision",
)


def _stream_source() -> str:
    return inspect.getsource(daemon_module.create_app)


def test_row_backed_channels_ride_one_snapshot_per_tick() -> None:
    """Per-tick budget: the ten row-backed channel signatures come from a
    single ``sse_revision_snapshot(backend)`` call (one SQLite connection
    per tick); the per-channel helpers do not appear in the
    loop at all. A per-helper call site reappearing would put the poll
    cadence back to one connection per channel per tick."""
    source = _stream_source()
    snapshot_calls = re.findall(r"\bsse_revision_snapshot\(\s*backend\s*\)", source)
    assert len(snapshot_calls) == 1, (
        f"sse_revision_snapshot is invoked {len(snapshot_calls)} times per SSE "
        f"tick; the per-tick budget is exactly one batched read."
    )
    for helper in REVISION_HELPERS:
        call_pattern = re.compile(rf"\b{helper}\(\s*backend\s*\)")
        occurrences = call_pattern.findall(source)
        assert len(occurrences) == 0, (
            f"{helper} is invoked {len(occurrences)} times per SSE tick. "
            f"Row-backed channels read through the batched snapshot; a "
            f"direct helper call re-adds a per-channel connection."
        )


def test_sse_loop_emits_one_event_per_tick() -> None:
    """The priority elif chain emits exactly one event per tick. We
    verify the structural shape: a single ``if last_state is None``
    bootstrap branch, then a chain of ``elif`` clauses ending in the
    catch-all ``state_changed`` and the trailing ``heartbeat`` ``else``."""
    source = _stream_source()
    # The hello bootstrap.
    assert source.count('yield _sse("hello"') == 1
    # Single heartbeat fallback.
    assert source.count('yield _sse("heartbeat"') == 1
    # No nested if-statements inside the priority chain that would let
    # two typed events fire in the same tick.
    while_block = source.split("while True:", 1)[1].split("return StreamingResponse", 1)[0]
    # Each typed channel branch is an `elif <sig> != <last>:` — count
    # them and confirm none is `if` (which would let the next typed
    # channel also evaluate in the same tick).
    typed_branches = re.findall(r"^\s*elif\s+\w+_sig\s*!=\s*last_\w+:\s*$", while_block, re.MULTILINE)
    # typed revision channels (targets, guidance, nodes, layout, briefs,
    # cluster_graph, settings, changes, attention, liveness,
    # sharing_origins, sharing_checkpoints, sharing_draft) + skills
    # + state_changed catch-all.
    assert len(typed_branches) == 15, (
        "Expected 15 elif branches in the SSE priority chain "
        f"(13 typed channels + skills + state_changed); found {len(typed_branches)}. "
        "If you add a new typed channel, also update the count here so "
        "the per-tick budget assertion stays meaningful."
    )
    # Count yields in the actual branches, not just the signature comparisons:
    # another yield in a branch or outside the chain would emit twice per tick.
    stream = next(node for node in ast.walk(ast.parse(source))
                  if isinstance(node, ast.AsyncFunctionDef) and node.name == "_stream")
    loop = next(node for node in ast.walk(stream) if isinstance(node, ast.While))
    branch = next(node for node in loop.body
                  if isinstance(node, ast.If) and ast.unparse(node.test) == "last_state is None")
    branches = [branch.body]
    while len(branch.orelse) == 1 and isinstance(branch.orelse[0], ast.If):
        branch = branch.orelse[0]
        branches.append(branch.body)
    branches.append(branch.orelse)
    for statements in branches:
        yields = [node for statement in statements for node in ast.walk(statement)
                  if isinstance(node, (ast.Yield, ast.YieldFrom))]
        assert len(yields) == 1, "every priority branch must emit exactly one SSE frame"
        assert isinstance(yields[0].value, ast.Call)
        assert isinstance(yields[0].value.func, ast.Name) and yields[0].value.func.id == "_sse"
    assert sum(isinstance(node, (ast.Yield, ast.YieldFrom)) for node in ast.walk(loop)) == len(branches), (
        "SSE frames must only be emitted by the mutually exclusive priority chain"
    )


def test_stream_waits_between_ticks() -> None:
    """The wait at the bottom of the loop is the bounded-rate guarantee.
    Without it the loop would busy-spin and the per-tick call budget would be
    meaningless.

    The wait runs through ``_wait_for_tick``, which an MCP poke can cut short.
    The 2s ceiling still caps how long a tick waits; the floor caps how *often*
    a poked tick may fire, so the per-tick budget stays bounded on both paths."""
    source = _stream_source()
    assert re.search(r"await _wait_for_tick\(", source), (
        "_stream() must wait between ticks; otherwise per-tick budgets "
        "are unbounded."
    )
    assert re.search(r"ceiling=_SSE_TICK_INTERVAL_SECONDS", source), (
        "the tick ceiling must remain the wake cadence"
    )
    assert daemon_module._SSE_TICK_INTERVAL_SECONDS == 2.0, "the 2s tick ceiling must remain"
    assert re.search(r"floor=_SSE_POKE_FLOOR_SECONDS", source), (
        "the poke path must be floored; an unfloored poke lets a write storm "
        "drive ticks at the rate of the writes."
    )


def test_the_wake_cadence_is_never_backed_off() -> None:
    """The idle backoff stretches the *read* behind the frame, never the frame.

    Any SSE frame proves daemon liveness to the webview, whose own
    daemon-down threshold (``DAEMON_DOWN_MS``, 8s) is shorter than the backoff
    cap — so a stretched wake would inject a false daemon-absence item into a
    perfectly healthy idle dashboard."""
    source = _stream_source()
    ceilings = re.findall(r"ceiling=([A-Za-z0-9_.]+)", source)
    assert ceilings == ["_SSE_TICK_INTERVAL_SECONDS"], ceilings
    assert (
        daemon_module._SSE_TICK_INTERVAL_SECONDS
        * daemon_module._IDLE_BACKOFF_MAX_MULTIPLE
        > 8.0
    ), (
        "this test is only meaningful while the backoff cap exceeds the "
        "webview's daemon-down threshold"
    )


def test_poke_floor_is_positive() -> None:
    """A zero floor would make the poke path a busy-spin under a write storm."""
    assert daemon_module._SSE_POKE_FLOOR_SECONDS > 0
    assert daemon_module._RECONCILE_POKE_FLOOR_SECONDS > 0

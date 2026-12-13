"""End-to-end: an MCP write reaches the SSE stream on the poke, not on the tick.

Exercises the real chain rather than its pieces — a cross-process MCP-backed
write, the daemon's own ``/events`` generator, and the waker between them. The
poke changes only *when* the generator re-reads: the `targets_changed` frame is
still driven by the persisted revision, which is what the write bumped.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from openphysics.daemon import create_app
from openphysics.daemon_runtime import DaemonRuntime
from openphysics.mcp import target_tools
from openphysics.service import BackendService

_CEILING_SECONDS = 2.0


class _ConnectedRequest:
    async def is_disconnected(self) -> bool:
        return False


async def _open_stream(app):
    endpoint = next(
        route.endpoint
        for route in app.routes
        if getattr(route, "path", None) == "/events"
    )
    response = await endpoint(_ConnectedRequest())
    frames = response.body_iterator.__aiter__()
    await frames.__anext__()  # the `hello` frame, emitted before the first wait
    return frames


async def _seconds_until_targets_changed(frames, *, timeout: float) -> float | None:
    started = time.monotonic()
    while time.monotonic() - started < timeout:
        frame = await frames.__anext__()
        if "targets_changed" in frame:
            return time.monotonic() - started
    return None


@pytest.mark.asyncio
async def test_mcp_write_reaches_the_sse_stream_on_the_poke(project_root) -> None:
    """The poked frame must land far inside the ceiling.

    The generator parks for a full ceiling after each read, so a frame arriving
    a few hundred milliseconds after the write cannot have come from the timed
    cadence — it came from the poke.
    """
    backend = BackendService(project_root, process="daemon")
    backend.initialize_project()
    runtime = DaemonRuntime(
        project_root,
        host="127.0.0.1",
        port=0,
        idle_timeout_seconds=0.0,
        lock_check_interval_seconds=_CEILING_SECONDS,
    )
    frames = await _open_stream(create_app(project_root=project_root, runtime=runtime))

    # Let the generator park mid-ceiling, so the next timed read is far off.
    await asyncio.sleep(0.3)

    mcp_backend = BackendService(project_root, process="mcp")
    target_tools.target_propose(mcp_backend, label="Poke probe", type="essential")
    runtime.poke()

    elapsed = await _seconds_until_targets_changed(frames, timeout=_CEILING_SECONDS)
    assert elapsed is not None, "no targets_changed frame arrived"
    assert elapsed < _CEILING_SECONDS / 2, elapsed


@pytest.mark.asyncio
async def test_without_a_poke_the_same_write_waits_for_the_tick(project_root) -> None:
    """The control, and the fallback the design guarantees: an unpoked write is
    still delivered, on the timed cadence."""
    backend = BackendService(project_root, process="daemon")
    backend.initialize_project()
    runtime = DaemonRuntime(
        project_root,
        host="127.0.0.1",
        port=0,
        idle_timeout_seconds=0.0,
        lock_check_interval_seconds=_CEILING_SECONDS,
    )
    frames = await _open_stream(create_app(project_root=project_root, runtime=runtime))

    await asyncio.sleep(0.3)

    mcp_backend = BackendService(project_root, process="mcp")
    target_tools.target_propose(mcp_backend, label="Unpoked probe", type="essential")

    elapsed = await _seconds_until_targets_changed(
        frames, timeout=_CEILING_SECONDS * 2
    )
    assert elapsed is not None, "the timed cadence must still deliver the frame"
    assert elapsed > _CEILING_SECONDS / 2, elapsed


@pytest.mark.asyncio
async def test_a_critic_rounds_closing_is_followed_by_state_changed(
    project_root,
) -> None:
    """A Critic round's closing, as the store closes one (its report's row and
    the stamp on the round's verdicts), moves the `briefs` revision and no
    other channel. Its `briefs_changed` frame is followed, on a later tick, by
    `state_changed`, which is what reaches the panels showing a draft.
    """
    from openphysics.service import sse_revision_snapshot

    critic = "calculator-critic"
    backend = BackendService(project_root, process="daemon")
    backend.initialize_project()
    store = backend.store
    target = store.target_create(label="Round closing probe")
    handle = store.store_prenode(
        label_stem="probe",
        description="probe description",
        content="I(s) at one loop",
        target=target["id"],
        revision=target["revision"],
        role_set="calculator",
    ).draft.draft_handle
    store.judge_product(
        product_kind="prenode",
        product_ref=handle,
        hash=store.prenode_live_hash(handle),
        critic_role_set=critic,
        verdict="NOISSUE",
        feedback="checked",
        round=0,
        target_id=target["id"],
        revision=target["revision"],
    )
    runtime = DaemonRuntime(
        project_root,
        host="127.0.0.1",
        port=0,
        idle_timeout_seconds=0.0,
        lock_check_interval_seconds=_CEILING_SECONDS,
    )
    frames = await _open_stream(create_app(project_root=project_root, runtime=runtime))
    await asyncio.sleep(0.3)

    before = sse_revision_snapshot(backend)
    mcp_store = BackendService(project_root, process="mcp").store
    report = mcp_store.upsert_communication(
        kind="report",
        role_set=critic,
        target_id=target["id"],
        revision=target["revision"],
        round=0,
        payload={"summary": "round 0 closed"},
    )
    stamped = mcp_store.close_round_judgments(
        critic_role_set=critic,
        round=0,
        target_id=target["id"],
        revision=target["revision"],
        report_id=report["id"],
    )
    assert stamped == 1
    after = sse_revision_snapshot(backend)
    assert {channel for channel in after if after[channel] != before[channel]} == {"briefs"}
    runtime.poke()

    seen: list[str] = []
    started = time.monotonic()
    while time.monotonic() - started < _CEILING_SECONDS * 4 and "state_changed" not in seen:
        frame = await frames.__anext__()
        seen.append(frame.split("\n", 1)[0].removeprefix("event: ").strip())
    assert "briefs_changed" in seen, seen
    assert "state_changed" in seen, seen
    assert seen.index("briefs_changed") < seen.index("state_changed"), seen


@pytest.mark.asyncio
async def test_readers_straddling_ticks_leave_stream_backed_off(project_root, monkeypatch):
    from openphysics import daemon, service
    from openphysics.store import ensure_project

    ensure_project(project_root)
    backend = BackendService(project_root, process="daemon")
    service.attention_revision(backend)
    reads = 0
    snapshot = service.sse_revision_snapshot

    def counted_snapshot(backend):
        nonlocal reads
        reads += 1
        return snapshot(backend)

    async def tick(*args, **kwargs):
        return False

    monkeypatch.setattr(daemon, "_wait_for_tick", tick)
    monkeypatch.setattr(service, "sse_revision_snapshot", counted_snapshot)
    frames = await _open_stream(create_app(service=backend))
    wal = backend.paths.db_path.with_suffix(".db-wal")
    try:
        for tick_pair in range(30):
            if tick_pair == 15:
                start_reads = reads
            with backend.store.read_transaction() as reader:
                reader.execute("SELECT count(*) FROM nodes").fetchone()
                assert wal.stat().st_size == 0
                assert (await anext(frames)).startswith("event: heartbeat\n")
            assert not wal.exists()
            assert (await anext(frames)).startswith("event: heartbeat\n")
        assert reads - start_reads == 30 // daemon._IDLE_BACKOFF_MAX_MULTIPLE
        backend.store.bump_settings_revision()
        assert (await anext(frames)).startswith("event: settings_changed\n")
        assert (await anext(frames)).startswith("event: state_changed\n")
    finally:
        await frames.aclose()

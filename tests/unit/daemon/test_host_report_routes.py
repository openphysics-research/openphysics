"""Deterministic daemon adapters for the expensive host-report surfaces.

The service tests own synchronous probe/cache correctness.  These tests pin the
separate ASGI boundary: cancelled HTTP awaiters never cancel the one event-loop
owner, old epochs are only barriers, and observer invalidation happens before
the SSE producer is permitted to publish a semantic revision.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections import Counter
from typing import Any

import pytest
from starlette.requests import Request

from openphysics import daemon
from openphysics.daemon import create_app


class _DebugLogger:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []
        self.old_epoch_barrier_seen: asyncio.Event | None = None
        self.join_seen: asyncio.Event | None = None

    def debug(
        self,
        component: str,
        event: str,
        message: str,
        *,
        context: dict[str, Any] | None = None,
        profile: str = "diagnostic",
    ) -> None:
        record = (
            {
                "component": component,
                "event": event,
                "message": message,
                "context": context or {},
                "profile": profile,
            }
        )
        self.records.append(record)
        if (
            context is not None
            and context.get("disposition") == "old_epoch_barrier"
            and self.old_epoch_barrier_seen is not None
        ):
            self.old_epoch_barrier_seen.set()
        if (
            context is not None
            and context.get("disposition") == "join"
            and self.join_seen is not None
        ):
            self.join_seen.set()


class _HostReportService:
    """Small service double with a shared host-snapshot cache per epoch."""

    def __init__(
        self, *, blocked_kind: str | None = None, initialized: bool = True
    ) -> None:
        self._epochs = {"readiness": 0, "capabilities": 0}
        self._host_epoch = 0
        self._cached_reports: dict[str, tuple[int, dict[str, Any]]] = {}
        self._cached_host_epoch: int | None = None
        self.blocked_kind = blocked_kind
        self._initialized = initialized
        self.release = threading.Event()
        self.finished = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self.started_async: asyncio.Event | None = None
        self.release_async: asyncio.Event | None = None
        self.finished_async: asyncio.Event | None = None
        self._lock = threading.Lock()
        self.report_calls: Counter[str] = Counter()
        self.report_owners: Counter[str] = Counter()
        self.host_snapshot_owners = 0
        self.invalidations = 0
        self.log_calls: list[tuple[str, bool]] = []
        self.log_levels: list[tuple[str, str]] = []
        self.logger = _DebugLogger()

    def bind_event_loop(self) -> None:
        self._loop = asyncio.get_running_loop()
        self.started_async = asyncio.Event()
        self.release_async = asyncio.Event()
        self.finished_async = asyncio.Event()

    def _notify(self, event: asyncio.Event | None) -> None:
        if self._loop is not None and event is not None:
            self._loop.call_soon_threadsafe(event.set)

    def initialized(self) -> bool:
        return self._initialized

    def health(self) -> dict[str, Any]:
        return {"ok": True, "initialized": True}

    def daemon_call(self, method_name: str, *args: Any, **kwargs: Any) -> Any:
        if method_name == "provider_capabilities":
            return [{"provider": "fast"}]
        raise AssertionError(f"Unexpected synchronous route call: {method_name}")

    def log_tool_call(
        self,
        surface: str,
        method_name: str,
        duration_ms: int,
        ok: bool,
        *,
        level: str = "info",
    ) -> None:
        assert surface == "daemon"
        self.log_calls.append((method_name, ok))
        self.log_levels.append((method_name, level))

    def readiness_epoch(self) -> int:
        return self._epochs["readiness"]

    def capabilities_epoch(self) -> int:
        return self._epochs["capabilities"]

    def invalidate_host_topology(self) -> tuple[int, int]:
        with self._lock:
            self.invalidations += 1
            self._host_epoch += 1
            self._epochs["readiness"] += 1
            self._epochs["capabilities"] += 1
            self._cached_reports.clear()
            self._cached_host_epoch = None
            return (self._epochs["readiness"], self._epochs["capabilities"])

    def advance(self, kind: str) -> None:
        """Model a service-side invalidation while the route task is blocked."""
        with self._lock:
            self._epochs[kind] += 1
            self._cached_reports.pop(kind, None)

    def readiness_for_ui(self) -> dict[str, Any]:
        return self._report("readiness")[0]

    def capabilities_for_ui(self) -> dict[str, Any]:
        return self._report("capabilities")[0]

    def host_report_for_ui(self, kind: str) -> tuple[dict[str, Any], bool]:
        return self._report(kind)

    def _report(self, kind: str) -> tuple[dict[str, Any], bool]:
        with self._lock:
            epoch = self._epochs[kind]
            self.report_calls[kind] += 1
            cached = self._cached_reports.get(kind)
            if cached is not None and cached[0] == epoch:
                return dict(cached[1]), True
            self.report_owners[kind] += 1
            if self._cached_host_epoch != self._host_epoch:
                self._cached_host_epoch = self._host_epoch
                self.host_snapshot_owners += 1
            should_block = self.blocked_kind == kind and not self.release.is_set()
            if should_block:
                self._notify(self.started_async)

        if should_block:
            self.release.wait()

        value = {"report": kind, "epoch": epoch}
        with self._lock:
            # An old service owner must not publish after an invalidation.  Its
            # caller receives its local value, which the daemon adapter will
            # discard after its own post-await epoch check.
            if self._epochs[kind] == epoch:
                self._cached_reports[kind] = (epoch, dict(value))
        self.finished.set()
        # The cancellation test waits on the native event only after releasing
        # the owner; completion itself needs no event-loop callback.
        return value, False


def _endpoint(app: Any, path: str) -> Any:
    for route in app.routes:
        if getattr(route, "path", None) == path:
            return route.endpoint
    raise AssertionError(f"Missing route: {path}")


@pytest.fixture
def inline_host_report_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep non-cancellation route tests free of executor scheduling noise."""

    async def _run_inline(func: Any, *args: Any, **kwargs: Any) -> Any:
        return func(*args, **kwargs)

    monkeypatch.setattr(daemon, "_HOST_REPORT_TO_THREAD", _run_inline)


@pytest.fixture(autouse=True)
def inline_host_report_log_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    """Avoid raw executor callbacks for routine metadata assertions in sandbox."""

    async def _run_inline(func: Any, *args: Any, **kwargs: Any) -> Any:
        return func(*args, **kwargs)

    monkeypatch.setattr(daemon, "_HOST_REPORT_LOG_TO_THREAD", _run_inline)


async def _ready_turn() -> None:
    """Yield exactly one event-loop callback turn without a timing sleep."""
    future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    asyncio.get_running_loop().call_soon(future.set_result, None)
    await future


async def _asgi_get(
    app: Any,
    path: str,
    *,
    headers: list[tuple[bytes, bytes]] | None = None,
    disconnect_after_request: bool = False,
) -> list[dict[str, Any]]:
    """Run an in-process ASGI GET; task cancellation is ASGI cancellation."""
    sent: list[dict[str, Any]] = []
    request_seen = False
    response_complete = asyncio.Event()

    async def receive() -> dict[str, Any]:
        nonlocal request_seen
        if not request_seen:
            request_seen = True
            return {"type": "http.request", "body": b"", "more_body": False}
        if disconnect_after_request:
            # Starlette's response listener is allowed to await ``receive``
            # after the handler has responded.  Do not announce a disconnect
            # before that response exists, or middleware can cancel a perfectly
            # healthy fast route while this helper is trying to observe it.
            await response_complete.wait()
            return {"type": "http.disconnect"}
        await asyncio.Future()
        raise AssertionError("unreachable")

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)
        if message["type"] == "http.response.body" and not message.get(
            "more_body", False
        ):
            response_complete.set()

    await app(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": headers or [],
            "client": ("127.0.0.1", 4321),
            "server": ("test", 80),
        },
        receive,
        send,
    )
    return sent


def _asgi_json(messages: list[dict[str, Any]]) -> Any:
    assert messages[0]["type"] == "http.response.start"
    assert messages[0]["status"] == 200
    body = b"".join(
        message.get("body", b"")
        for message in messages
        if message["type"] == "http.response.body"
    )
    return json.loads(body)


async def _host_report_get(
    app: Any, path: str, *, headers: list[tuple[bytes, bytes]] | None = None
) -> Any:
    """Call an async host-report endpoint with a real Starlette request.

    The cancellation test above exercises the full ASGI application.  The epoch
    tests isolate the endpoint adapter so their deferred owner/barrier assertions
    do not depend on the test harness's HTTP response lifecycle.
    """

    async def receive() -> dict[str, Any]:
        await asyncio.Future()
        raise AssertionError("unreachable")

    request = Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": headers or [],
            "client": ("127.0.0.1", 4321),
            "server": ("test", 80),
        },
        receive,
    )
    return await _endpoint(app, path)(request)


@pytest.mark.asyncio
async def test_cancelled_asgi_joiners_leave_one_shielded_owner_and_fast_routes_free(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import fastapi.routing

    async def _run_fast_sync(func: Any, *args: Any, **kwargs: Any) -> Any:
        # The test sandbox cannot start AnyIO's native worker pool.  Keep the
        # complete FastAPI ASGI + response-validation path, but execute this
        # tiny fake synchronous handler inline; production retains FastAPI's
        # independent AnyIO worker pool.  The assertion still proves that the
        # report's blocked asyncio worker does not make the ASGI fast route wait.
        return func(*args, **kwargs)

    monkeypatch.setattr(fastapi.routing, "run_in_threadpool", _run_fast_sync)
    async def _run_report_worker(func: Any, *args: Any, **kwargs: Any) -> Any:
        # The ASGI requests and their shielded app task are real.  The worker
        # body is deferred cooperatively here so cancellation is deterministic
        # under serial pytest (the production binding remains asyncio.to_thread).
        del func
        kind = str(args[0])
        with service._lock:
            epoch = service._epochs[kind]
            service.report_calls[kind] += 1
            service.report_owners[kind] += 1
        assert service.started_async is not None
        assert service.release_async is not None
        assert service.finished_async is not None
        service.started_async.set()
        await service.release_async.wait()
        value = {"report": kind, "epoch": epoch}
        with service._lock:
            if service._epochs[kind] == epoch:
                service._cached_reports[kind] = (epoch, dict(value))
        service.finished.set()
        service.finished_async.set()
        return value, False

    monkeypatch.setattr(daemon, "_HOST_REPORT_TO_THREAD", _run_report_worker)
    service = _HostReportService(blocked_kind="readiness")
    service.bind_event_loop()
    app = create_app(service=service)
    requests: list[asyncio.Task[list[dict[str, Any]]]] = []
    try:
        requests = [
            asyncio.create_task(_asgi_get(app, "/readiness"))
            for _ in range(12)
        ]
        assert service.started_async is not None
        await asyncio.wait_for(service.started_async.wait(), timeout=2)

        # The slow worker is blocked, but fast synchronous handlers remain
        # responsive through the real ASGI stack (rather than a direct endpoint
        # call that would bypass FastAPI's sync dispatch).
        assert _asgi_json(
            await asyncio.wait_for(
                _asgi_get(app, "/health", disconnect_after_request=True), timeout=2
            )
        )["ok"] is True
        assert _asgi_json(
            await asyncio.wait_for(
                _asgi_get(
                    app, "/provider/capabilities", disconnect_after_request=True
                ),
                timeout=2,
            )
        ) == [
            {"provider": "fast"}
        ]

        for request in requests:
            request.cancel()
        cancelled = await asyncio.wait_for(
            asyncio.gather(*requests, return_exceptions=True), timeout=2
        )
        assert all(isinstance(result, asyncio.CancelledError) for result in cancelled)
        assert service.report_owners == Counter({"readiness": 1})

        service.release.set()
        assert service.release_async is not None
        assert service.finished_async is not None
        service.release_async.set()
        await asyncio.wait_for(service.finished_async.wait(), timeout=2)
        # The cancellation/fast-route assertions above exercise ASGI.  Finish
        # through the direct adapter here so this deterministic owner-liveness
        # check is not coupled to Starlette's post-response disconnect listener.
        late = await _host_report_get(app, "/readiness")
    finally:
        service.release.set()
        if service.release_async is not None:
            service.release_async.set()
        for request in requests:
            if not request.done():
                request.cancel()
        if requests:
            await asyncio.gather(*requests, return_exceptions=True)
        record = app.state.host_report_tasks.get("readiness")
        if record is not None and not record.task.done():
            await asyncio.wait_for(asyncio.shield(record.task), timeout=2)

    assert late == {"report": "readiness", "epoch": 0}
    # 12 cancelled ASGI requests + the final cached caller all complete their
    # own daemon logging path when they reached the handler, while exactly one
    # service owner ran.  The request tasks are cancelled as a group, so their
    # scheduler entry order is intentionally not a timing assertion.
    assert service.report_owners == Counter({"readiness": 1})
    assert service.log_calls.count(("readiness", False)) >= 1
    assert service.log_calls.count(("readiness", True)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "kind"),
    [("/readiness", "readiness"), ("/capabilities", "capabilities")],
)
async def test_old_epoch_task_is_only_a_barrier_and_both_callers_get_one_latest_owner(
    path: str, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _HostReportService(blocked_kind=kind)
    service.bind_event_loop()
    app = create_app(service=service)

    async def _deferred_worker(_func: Any, report_kind: str) -> dict[str, Any]:
        """Model one route worker without making serial test teardown a thread race."""
        with service._lock:
            epoch = service._epochs[report_kind]
            service.report_calls[report_kind] += 1
            service.report_owners[report_kind] += 1
            owner_number = service.report_owners[report_kind]
        if owner_number == 1:
            assert service.started_async is not None
            assert service.release_async is not None
            service.started_async.set()
            await service.release_async.wait()
        value = {"report": report_kind, "epoch": epoch}
        with service._lock:
            if service._epochs[report_kind] == epoch:
                service._cached_reports[report_kind] = (epoch, dict(value))
        service.finished.set()
        return value, False

    monkeypatch.setattr(daemon, "_HOST_REPORT_TO_THREAD", _deferred_worker)
    old_request = asyncio.create_task(_host_report_get(app, path))
    current_request: asyncio.Task[Any] | None = None
    try:
        assert service.started_async is not None
        await asyncio.wait_for(service.started_async.wait(), timeout=2)
        service.advance(kind)
        service.logger.old_epoch_barrier_seen = asyncio.Event()
        current_request = asyncio.create_task(_host_report_get(app, path))
        # Release only after the new caller has selected the older app task as
        # its barrier.  This event is emitted by the route's metadata-only debug
        # hook, avoiding scheduling sleeps while proving the exact disposition.
        await asyncio.wait_for(service.logger.old_epoch_barrier_seen.wait(), timeout=2)

        service.release.set()
        assert service.release_async is not None
        service.release_async.set()
        await asyncio.wait_for(service.release_async.wait(), timeout=2)
        # The owner completes from a worker.  Drain its queued task callbacks before
        # checking the joined ASGI waiters; this is a scheduling barrier, not a
        # timing sleep.
        await _ready_turn()
        await _ready_turn()
        old_response, current_response = await asyncio.wait_for(
            asyncio.gather(old_request, current_request), timeout=2
        )
    finally:
        # A failed assertion must not leave the service's deliberately blocked
        # worker running in the shared serial test process.  Release first,
        # then await all request paths so their app-local task callbacks settle.
        service.release.set()
        if service.release_async is not None:
            service.release_async.set()
        pending = [request for request in (old_request, current_request) if request]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    assert old_response == {"report": kind, "epoch": 1}
    assert current_response == {"report": kind, "epoch": 1}
    # Epoch 0 was the barrier and never a published response.  The two HTTP
    # callers join the sole epoch-1 task (two service owners total: old + new).
    assert service.report_owners == Counter({kind: 2})


@pytest.mark.asyncio
async def test_no_cache_invalidates_once_before_readiness_and_capabilities_reuses_snapshot(
    inline_host_report_worker: None,
) -> None:
    service = _HostReportService()
    service.bind_event_loop()
    app = create_app(service=service)
    initial = await _host_report_get(app, "/readiness")
    rescanned = await _host_report_get(
        app, "/readiness", headers=[(b"cache-control", b"no-cache")]
    )
    capabilities = await _host_report_get(app, "/capabilities")

    assert initial == {"report": "readiness", "epoch": 0}
    assert rescanned == {"report": "readiness", "epoch": 1}
    assert capabilities == {"report": "capabilities", "epoch": 1}
    assert service.invalidations == 1
    # Initial + forced current host epoch.  The ordinary capability route did
    # not advance it or make a third shared host probe.
    assert service.host_snapshot_owners == 2


@pytest.mark.asyncio
async def test_an_explicit_rescan_asks_for_the_kernel_routes_to_be_identified_again_first(
    inline_host_report_worker: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before the host topology is invalidated, the Wolfram route without a
    version leaves the process's store and the one with a version is marked
    to be identified again, the same entry; an ordinary read touches
    neither."""
    from pathlib import Path

    from openphysics.capabilities import mathematica as mathematica_module
    from openphysics.project import ProjectPaths

    backend = mathematica_module.WolframScriptBackend(
        ProjectPaths(Path("/stand-in/project"))
    )
    identity = {
        "raw": "14.0.0 for Linux x86 (64-bit)",
        "version_number": 14.0,
        "release_number": 0,
        "system_id": "Linux-x86-64",
        "kernel_command_path": "/stand-in/WolframKernel",
    }
    for name, route_identity in (("identified", identity), ("unidentified", None)):
        mathematica_module._install_route_for_tests(
            backend,
            mathematica_module._ResolvedWolframRoute(
                command=(f"/stand-in/{name}/wolframscript",),
                identity=route_identity,
                fallback_used=False,
                explicit=True,
            ),
            signature=(name,),
        )
    order: list[str] = []
    real_mark = mathematica_module.identify_kernel_routes_again

    def mark() -> None:
        order.append("mark")
        real_mark()

    monkeypatch.setattr(mathematica_module, "identify_kernel_routes_again", mark)
    identified = mathematica_module._SUBSTITUTION_ROUTE_COMPLETED[("identified",)]
    service = _HostReportService()
    real_invalidate = service.invalidate_host_topology

    def invalidate() -> tuple[int, int]:
        order.append("invalidate")
        return real_invalidate()

    service.invalidate_host_topology = invalidate  # type: ignore[method-assign]
    service.bind_event_loop()
    app = create_app(service=service)

    await _host_report_get(app, "/readiness")
    assert order == []
    assert set(mathematica_module._SUBSTITUTION_ROUTE_COMPLETED) == {
        ("identified",),
        ("unidentified",),
    }

    assert mathematica_module._SUBSTITUTION_ROUTE_COMPLETED[("identified",)] is identified

    await _host_report_get(app, "/readiness", headers=[(b"cache-control", b"no-cache")])

    assert order == ["mark", "invalidate"]
    assert list(mathematica_module._SUBSTITUTION_ROUTE_COMPLETED) == [("identified",)]
    marked = mathematica_module._SUBSTITUTION_ROUTE_COMPLETED[("identified",)]
    assert marked.route is identified.route and marked.identify_again is True


_IDENTITIES = {
    "14.0.0": {
        "raw": "14.0.0 for Linux x86 (64-bit)",
        "version_number": 14.0,
        "release_number": 0,
        "system_id": "Linux-x86-64",
        "kernel_command_path": "/stand-in/WolframKernel",
    },
    "13.2.1": {
        "raw": "13.2.1 for Linux x86 (64-bit)",
        "version_number": 13.2,
        "release_number": 1,
        "system_id": "Linux-x86-64",
        "kernel_command_path": "/stand-in/WolframKernel",
    },
}


def _service_with_a_stand_in_kernel(
    project_root, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, list[tuple[str, ...]], dict[str, Any]]:
    """A daemon service whose Mathematica route is a stand-in launcher, the
    calls of its stand-in identity probe, and the probe's answer: the version
    under ``"version"``, ``None`` for a probe that fails."""
    from openphysics.capabilities import mathematica as mathematica_module
    from openphysics.service import BackendService

    service = BackendService(project_root, process="daemon")
    service.initialize_project()
    launcher = tmp_path / "bin" / "wolframscript"
    launcher.parent.mkdir()
    launcher.write_text("#!/bin/sh\nexit 97\n", encoding="utf-8")
    launcher.chmod(0o755)
    service.store.patch_config(
        "capabilities",
        {
            "mathematica": {
                "enabled": True,
                "operating_mode": "binary",
                "wolframscript_path": str(launcher),
            }
        },
    )
    calls: list[tuple[str, ...]] = []
    answer: dict[str, Any] = {"version": "14.0.0"}

    def probe(command, **kwargs):
        calls.append(tuple(command))
        version = answer["version"]
        return None if version is None else dict(_IDENTITIES[version])

    monkeypatch.setattr(mathematica_module, "_probe_kernel_identity", probe)
    service.invalidate_runtime_state("capabilities")
    service.invalidate_host_topology()
    return service, calls, answer


def _kernel_check(service: Any) -> dict[str, Any]:
    checks = {check["id"]: check for check in service.readiness_for_ui()["checks"]}
    return checks["capability_mathematica_kernel"]


def _kernel_digest(service: Any) -> str:
    """The compose signals' digest of the service's capabilities' settings."""
    return service._compose_input_digest(
        staff=[],
        capabilities_config=service.get_settings()["capabilities"],
        provider_capabilities=None,
        compose_state=None,
        running_server_tool_ids=None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("answering", [True, False], ids=["identified", "failed"])
async def test_an_explicit_rescan_identifies_the_kernel_again(
    inline_host_report_worker: None,
    project_root,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    answering: bool,
) -> None:
    """Whether the earlier identification succeeded or failed, the readiness
    computation the rescan starts probes the kernel once more; a version it
    reads makes the store's entry that resolution's, and the next read
    probes no more."""
    from openphysics.capabilities import mathematica as mathematica_module
    service, calls, answer = _service_with_a_stand_in_kernel(
        project_root, tmp_path, monkeypatch
    )
    answer["version"] = "14.0.0" if answering else None
    app = create_app(service=service)

    assert _kernel_check(service)["status"] == ("ready" if answering else "warning")
    assert len(calls) == 1
    signature = service.capabilities.get("mathematica").backend._last_route_signature
    before = mathematica_module._SUBSTITUTION_ROUTE_COMPLETED[signature]

    answer["version"] = "13.2.1"
    await _host_report_get(app, "/readiness", headers=[(b"cache-control", b"no-cache")])

    kernel = _kernel_check(service)
    assert (kernel["status"], kernel["message"]) == ("ready", "Using Wolfram kernel 13.2.1.")
    assert len(calls) == 2
    after = mathematica_module._SUBSTITUTION_ROUTE_COMPLETED[signature]
    assert after.route is not before.route
    assert (after.source, after.version, after.identify_again) == ("probe", "13.2.1", False)
    _kernel_check(service)
    assert len(calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("reads", ["no version", "another version"])
async def test_a_rescan_moves_the_kernel_s_row_and_the_digest_only_where_it_reads_another_version(
    inline_host_report_worker: None,
    project_root,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    reads: str,
) -> None:
    """Through the daemon's application: a rescan whose probe reads no version
    leaves the kernel's row ready with the version held and the compose
    signals' digest as it was; one whose probe reads another version moves
    both."""
    service, calls, answer = _service_with_a_stand_in_kernel(
        project_root, tmp_path, monkeypatch
    )
    app = create_app(service=service)
    assert _kernel_check(service)["message"] == "Using Wolfram kernel 14.0.0."
    digest = _kernel_digest(service)

    answer["version"] = None if reads == "no version" else "13.2.1"
    rescanned = await _host_report_get(
        app, "/readiness", headers=[(b"cache-control", b"no-cache")]
    )

    kernel = {check["id"]: check for check in rescanned["checks"]}[
        "capability_mathematica_kernel"
    ]
    assert len(calls) == 2
    if reads == "no version":
        assert (kernel["status"], kernel["message"]) == (
            "ready",
            "Using Wolfram kernel 14.0.0.",
        )
        assert _kernel_digest(service) == digest
    else:
        assert (kernel["status"], kernel["message"]) == (
            "ready",
            "Using Wolfram kernel 13.2.1.",
        )
        assert _kernel_digest(service) != digest


@pytest.mark.asyncio
async def test_a_cache_served_host_report_is_logged_at_debug(
    inline_host_report_worker: None,
) -> None:
    """The extension polls these two routes on its own cadence, so an audit log
    in which every poll reads like a probe hides the probes."""
    service = _HostReportService()
    service.bind_event_loop()
    app = create_app(service=service)

    assert await _host_report_get(app, "/readiness") == {
        "report": "readiness",
        "epoch": 0,
    }
    assert await _host_report_get(app, "/readiness") == {
        "report": "readiness",
        "epoch": 0,
    }
    service.advance("readiness")
    assert await _host_report_get(app, "/readiness") == {
        "report": "readiness",
        "epoch": 1,
    }

    assert service.log_levels == [
        ("readiness", "info"),
        ("readiness", "debug"),
        ("readiness", "info"),
    ]
    assert service.report_owners == Counter({"readiness": 2})


@pytest.mark.asyncio
async def test_capabilities_remains_available_before_project_initialization(
    inline_host_report_worker: None,
) -> None:
    service = _HostReportService(initialized=False)
    service.bind_event_loop()
    app = create_app(service=service)

    report = await _host_report_get(app, "/capabilities")

    assert report == {"report": "capabilities", "epoch": 0}
    assert service.log_calls == [("capabilities_report", True)]


@pytest.mark.asyncio
async def test_readiness_is_a_409_before_project_initialization(
    inline_host_report_worker: None,
) -> None:
    service = _HostReportService(initialized=False)
    service.bind_event_loop()
    app = create_app(service=service)

    messages = await _asgi_get(app, "/readiness", disconnect_after_request=True)

    assert messages[0]["status"] == 409
    body = b"".join(
        message.get("body", b"")
        for message in messages
        if message["type"] == "http.response.body"
    )
    assert json.loads(body)["detail"] == "OpenPhysics project not initialized"
    assert service.report_calls == Counter()
    assert service.log_calls == [("readiness", False)]


async def _assert_host_report_task_debug_dispositions() -> None:
    service = _HostReportService()
    service.bind_event_loop()
    app = create_app(service=service)

    # A normal unblocked call creates the app-local owner record.
    assert await _host_report_get(app, "/readiness") == {
        "report": "readiness",
        "epoch": 0,
    }

    # A completed app-local task retained through the narrow completion-callback
    # window is reported as a cache disposition.  Insert it directly so this
    # test does not rely on callback ordering.
    done = asyncio.get_running_loop().create_future()
    done.set_result(({"report": "readiness", "epoch": 0}, True))
    app.state.host_report_tasks["readiness"] = daemon._HostReportTask(
        epoch=0, task=done
    )
    assert await _host_report_get(app, "/readiness") == {
        "report": "readiness",
        "epoch": 0,
    }

    # An in-flight record makes a joiner without consuming a worker.  This
    # isolates the logging contract from the cancellation/worker tests.
    joining = asyncio.get_running_loop().create_future()
    app.state.host_report_tasks["capabilities"] = daemon._HostReportTask(
        epoch=0, task=joining
    )
    service.logger.join_seen = asyncio.Event()
    joiner = asyncio.create_task(_host_report_get(app, "/capabilities"))
    await asyncio.wait_for(service.logger.join_seen.wait(), timeout=2)
    joining.set_result(({"report": "capabilities", "epoch": 0}, False))
    assert await joiner == {"report": "capabilities", "epoch": 0}

    records = [
        record
        for record in service.logger.records
        if record["event"] == "host_report_task"
    ]
    dispositions = {record["context"]["disposition"] for record in records}
    assert {"owner", "join", "cache"} <= dispositions
    for record in records:
        assert record["component"] == "daemon"
        assert record["profile"] == "verbose"
        assert set(record["context"]) == {"report", "epoch", "disposition"}


def test_host_report_task_debug_dispositions_are_metadata_only(
    inline_host_report_worker: None,
) -> None:
    # Run this artificial completed/in-flight task-table setup in its own loop.
    # It prevents the synthetic Future records from inheriting a prior ASGI
    # test's loop teardown state in the serial suite.
    asyncio.run(_assert_host_report_task_debug_dispositions())


@pytest.mark.asyncio
async def test_host_report_logging_bridge_leaves_health_and_loop_responsive(
    inline_host_report_worker: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _HostReportService()
    service.bind_event_loop()
    debug_started = asyncio.Event()
    debug_release = asyncio.Event()
    completion_started = asyncio.Event()
    completion_release = asyncio.Event()

    async def _deferred_log_worker(func: Any, *args: Any, **kwargs: Any) -> Any:
        if func.__name__ == "_debug_host_report_task":
            debug_started.set()
            await debug_release.wait()
        elif func.__name__ == "_log_host_report_request":
            completion_started.set()
            await completion_release.wait()
        return func(*args, **kwargs)

    monkeypatch.setattr(
        daemon, "_HOST_REPORT_LOG_TO_THREAD", _deferred_log_worker
    )
    app = create_app(service=service)
    request = asyncio.create_task(_host_report_get(app, "/readiness"))
    try:
        await asyncio.wait_for(debug_started.wait(), timeout=2)
        assert not request.done()

        # Production is waiting on an asyncio.to_thread logger worker here.
        # Drive health in a loop callback: logger lock contention cannot prevent
        # unrelated loop work or the fast endpoint from settling.
        health: asyncio.Future[dict[str, Any]] = (
            asyncio.get_running_loop().create_future()
        )
        asyncio.get_running_loop().call_soon(
            health.set_result, _endpoint(app, "/health")()
        )
        assert (await asyncio.wait_for(health, timeout=2))["ok"] is True

        debug_release.set()
        await asyncio.wait_for(completion_started.wait(), timeout=2)
        assert not request.done()
        responsive: asyncio.Future[bool] = (
            asyncio.get_running_loop().create_future()
        )
        asyncio.get_running_loop().call_soon(responsive.set_result, True)
        assert await asyncio.wait_for(responsive, timeout=2)

        completion_release.set()
        assert await asyncio.wait_for(request, timeout=2) == {
            "report": "readiness",
            "epoch": 0,
        }
    finally:
        debug_release.set()
        completion_release.set()
        if not request.done():
            request.cancel()
        await asyncio.gather(request, return_exceptions=True)

    assert service.log_calls == [("readiness", True)]
    records = [
        record
        for record in service.logger.records
        if record["event"] == "host_report_task"
    ]
    assert len(records) == 1
    assert records[0]["context"] == {
        "report": "readiness",
        "epoch": 0,
        "disposition": "owner",
    }


class _ObservedService:
    def __init__(self, name: str) -> None:
        self.name = name
        self.invalidations: list[str] = []
        self.external_settings_invalidations: list[str] = []

    def invalidate_reports(self) -> None:
        self.invalidations.append(self.name)

    def invalidate_host_topology(self) -> None:
        self.invalidations.append(self.name)

    def invalidate_external_settings_revision(self) -> None:
        self.external_settings_invalidations.append(self.name)


class _DeferredObservedService(_ObservedService):
    """Observer target whose first external invalidation is deterministic."""

    def __init__(self, *, fail_first: bool = False) -> None:
        super().__init__("ambient")
        self.fail_first = fail_first
        self.calls = 0
        self.started = threading.Event()
        self.release = threading.Event()
        self._calls_lock = threading.Lock()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.started_async: asyncio.Event | None = None

    def initialized(self) -> bool:
        return True

    def invalidate_external_settings_revision(self) -> None:
        with self._calls_lock:
            self.calls += 1
            call = self.calls
        if call == 1:
            self.started.set()
            if self.loop is not None and self.started_async is not None:
                self.loop.call_soon_threadsafe(self.started_async.set)
            if not self.release.wait(timeout=2):
                raise AssertionError("deferred invalidation was not released")
            if self.fail_first:
                raise RuntimeError("invalidation failed")
        self.external_settings_invalidations.append(self.name)


def _observer_thread(
    target: Any,
    *,
    done: threading.Event,
    errors: list[BaseException],
) -> threading.Thread:
    def _run() -> None:
        try:
            target()
        except BaseException as exc:
            errors.append(exc)
        finally:
            done.set()

    thread = threading.Thread(target=_run)
    thread.start()
    return thread


def test_revision_observer_baselines_dedupes_and_keeps_ambient_settings_scoped() -> None:
    ambient = _ObservedService("ambient")
    scoped = _ObservedService("scoped")
    observer = daemon._HostReportRevisionObserver()

    original = daemon._scoped_host_report_backends
    try:
        daemon._scoped_host_report_backends = lambda backend: (backend, scoped)
        # First reconcile/SSE observation records a baseline, not an
        # invalidation.  A duplicate observation from the other loop is also a
        # no-op.
        observer.observe(ambient, settings=4, skills=(3, 1.0))
        observer.observe(ambient, settings=4, skills=(3, 1.0))
        assert ambient.invalidations == []
        assert ambient.external_settings_invalidations == []
        assert scoped.invalidations == []

        # Ambient config affects only the ambient backend.  This is the work
        # that must occur before an eventual settings_changed SSE yield.
        observer.observe(ambient, settings=5, skills=(3, 1.0))
        assert ambient.external_settings_invalidations == ["ambient"]
        assert ambient.invalidations == []
        assert scoped.invalidations == []

        # Source changes are global to the loaded library, so all existing
        # authoring scopes are invalidated once.  The same SSE/reconcile sample
        # cannot duplicate either call.
        observer.observe(ambient, settings=5, skills=(4, 2.0))
        observer.observe(ambient, settings=5, skills=(4, 2.0))
    finally:
        daemon._scoped_host_report_backends = original

    # The settings boundary owns its single ambient report invalidation; the
    # later source change then invalidates ambient + scoped report caches.
    assert ambient.external_settings_invalidations == ["ambient"]
    assert ambient.invalidations == ["ambient"]
    assert scoped.invalidations == ["scoped"]


def test_same_revision_joins_invalidation_and_active_flight_rejects_ack(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _DeferredObservedService()
    observer = daemon._HostReportRevisionObserver()
    observer.observe(service, settings=4, skills=(3, 1.0))
    owner_done = threading.Event()
    waiter_done = threading.Event()
    owner_errors: list[BaseException] = []
    waiter_errors: list[BaseException] = []
    waiter_results: list[tuple[int, tuple[int, float]]] = []
    joined = threading.Event()
    original_wait = observer._wait_for_flight

    def _wait_for_flight(flight: Any) -> None:
        joined.set()
        original_wait(flight)

    monkeypatch.setattr(observer, "_wait_for_flight", _wait_for_flight)
    owner = _observer_thread(
        lambda: observer.observe(service, settings=5, skills=(3, 1.0)),
        done=owner_done,
        errors=owner_errors,
    )
    assert service.started.wait(timeout=2)
    waiter = _observer_thread(
        lambda: waiter_results.append(
            observer.observe(service, settings=5, skills=(3, 1.0))
        ),
        done=waiter_done,
        errors=waiter_errors,
    )
    assert joined.wait(timeout=2)

    # The duplicate cannot report completion while the sole invalidator is
    # blocked.  Nor may a local write claim a baseline which is still in flight.
    assert not waiter_done.is_set()
    assert service.calls == 1
    assert not observer.acknowledge_local_settings_revision(
        before_settings=4,
        after_settings=5,
        before_skills=(3, 1.0),
        after_skills=(3, 1.0),
    )

    service.release.set()
    owner.join(timeout=2)
    waiter.join(timeout=2)
    assert owner_done.is_set()
    assert waiter_done.is_set()
    assert owner_errors == []
    assert waiter_errors == []
    assert waiter_results == [(5, (3, 1.0))]
    assert service.calls == 1


def test_paused_successful_joiner_returns_newer_completed_successor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_started = threading.Event()
    first_release = threading.Event()
    second_started = threading.Event()
    second_release = threading.Event()

    class _TwoDeferredService:
        def __init__(self) -> None:
            self.calls = 0

        def invalidate_external_settings_revision(self) -> None:
            self.calls += 1
            if self.calls == 1:
                first_started.set()
                if not first_release.wait(timeout=2):
                    raise AssertionError("first invalidation was not released")
            elif self.calls == 2:
                second_started.set()
                if not second_release.wait(timeout=2):
                    raise AssertionError("successor invalidation was not released")

    service = _TwoDeferredService()
    observer = daemon._HostReportRevisionObserver()
    observer.observe(service, settings=4, skills=(3, 1.0))
    owner_done = threading.Event()
    joiner_done = threading.Event()
    joined = threading.Event()
    successor_joined = threading.Event()
    joiner_paused = threading.Event()
    joiner_resume = threading.Event()
    joiner_ident: list[int] = []
    joiner_results: list[tuple[int, tuple[int, float]]] = []
    successor_results: list[tuple[int, tuple[int, float]]] = []
    successor_done = threading.Event()
    errors: list[BaseException] = []
    original_wait = observer._wait_for_flight
    original_latest = observer._latest_completed_pair

    def _wait_for_flight(flight: Any) -> None:
        if flight.settings == 5:
            joined.set()
        elif flight.settings == 6:
            successor_joined.set()
        original_wait(flight)

    def _latest_completed_pair() -> tuple[int, tuple[int, float]]:
        if joiner_ident and threading.get_ident() == joiner_ident[0]:
            joiner_paused.set()
            if not joiner_resume.wait(timeout=2):
                raise AssertionError("successful joiner was not resumed")
        return original_latest()

    monkeypatch.setattr(observer, "_wait_for_flight", _wait_for_flight)
    monkeypatch.setattr(observer, "_latest_completed_pair", _latest_completed_pair)
    owner = _observer_thread(
        lambda: observer.observe(service, settings=5, skills=(3, 1.0)),
        done=owner_done,
        errors=errors,
    )
    assert first_started.wait(timeout=2)

    def _join() -> None:
        joiner_ident.append(threading.get_ident())
        joiner_results.append(
            observer.observe(service, settings=5, skills=(3, 1.0))
        )

    joiner = _observer_thread(_join, done=joiner_done, errors=errors)
    assert joined.wait(timeout=2)
    first_release.set()
    assert joiner_paused.wait(timeout=2)

    # The awakened duplicate has not read the completed baseline yet.  Start a
    # newer settings+skill flight, then let the duplicate reach the baseline
    # read while that successor remains active.  It must wait for revision 6,
    # not return flight 5's pair or re-observe flight 5's stale skill signature.
    successor = _observer_thread(
        lambda: successor_results.append(
            observer.observe(service, settings=6, skills=(4, 2.0))
        ),
        done=successor_done,
        errors=errors,
    )
    assert second_started.wait(timeout=2)
    joiner_resume.set()
    assert successor_joined.wait(timeout=2)
    assert not joiner_done.is_set()
    second_release.set()
    owner.join(timeout=2)
    joiner.join(timeout=2)
    successor.join(timeout=2)
    assert owner_done.is_set()
    assert joiner_done.is_set()
    assert successor_done.is_set()
    assert errors == []
    assert joiner_results == [(6, (4, 2.0))]
    assert successor_results == [(6, (4, 2.0))]
    assert service.calls == 2


def test_paused_successful_owner_returns_newer_completed_successor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _DeferredObservedService()
    observer = daemon._HostReportRevisionObserver()
    observer.observe(service, settings=4, skills=(3, 1.0))
    owner_done = threading.Event()
    owner_paused = threading.Event()
    owner_resume = threading.Event()
    owner_ident: list[int] = []
    owner_results: list[tuple[int, tuple[int, float]]] = []
    errors: list[BaseException] = []
    original_latest = observer._latest_completed_pair

    def _latest_completed_pair() -> tuple[int, tuple[int, float]]:
        if owner_ident and threading.get_ident() == owner_ident[0]:
            owner_paused.set()
            if not owner_resume.wait(timeout=2):
                raise AssertionError("successful owner was not resumed")
        return original_latest()

    monkeypatch.setattr(observer, "_latest_completed_pair", _latest_completed_pair)

    def _own() -> None:
        owner_ident.append(threading.get_ident())
        owner_results.append(
            observer.observe(service, settings=5, skills=(3, 1.0))
        )

    owner = _observer_thread(_own, done=owner_done, errors=errors)
    assert service.started.wait(timeout=2)
    service.release.set()
    assert owner_paused.wait(timeout=2)
    assert observer.observe(service, settings=6, skills=(4, 2.0)) == (6, (4, 2.0))
    owner_resume.set()
    owner.join(timeout=2)
    assert owner_done.is_set()
    assert errors == []
    assert owner_results == [(6, (4, 2.0))]
    assert service.calls == 2


def test_successful_caller_returns_last_baseline_after_failed_successor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_started = threading.Event()
    first_release = threading.Event()
    second_started = threading.Event()
    second_release = threading.Event()

    class _FailSecondService:
        def __init__(self) -> None:
            self.calls = 0

        def invalidate_external_settings_revision(self) -> None:
            self.calls += 1
            if self.calls == 1:
                first_started.set()
                if not first_release.wait(timeout=2):
                    raise AssertionError("first invalidation was not released")
            elif self.calls == 2:
                second_started.set()
                if not second_release.wait(timeout=2):
                    raise AssertionError("failed successor was not released")
                raise RuntimeError("successor failed")

    service = _FailSecondService()
    observer = daemon._HostReportRevisionObserver()
    observer.observe(service, settings=4, skills=(3, 1.0))
    owner_done = threading.Event()
    owner_paused = threading.Event()
    owner_resume = threading.Event()
    owner_ident: list[int] = []
    owner_results: list[tuple[int, tuple[int, float]]] = []
    owner_errors: list[BaseException] = []
    successor_errors: list[BaseException] = []
    successor_done = threading.Event()
    successor_joined = threading.Event()
    original_latest = observer._latest_completed_pair
    original_wait = observer._wait_for_flight

    def _latest_completed_pair() -> tuple[int, tuple[int, float]]:
        if owner_ident and threading.get_ident() == owner_ident[0]:
            owner_paused.set()
            if not owner_resume.wait(timeout=2):
                raise AssertionError("successful owner was not resumed")
        return original_latest()

    monkeypatch.setattr(observer, "_latest_completed_pair", _latest_completed_pair)

    def _wait_for_flight(flight: Any) -> None:
        if flight.settings == 6:
            successor_joined.set()
        original_wait(flight)

    monkeypatch.setattr(observer, "_wait_for_flight", _wait_for_flight)

    def _own() -> None:
        owner_ident.append(threading.get_ident())
        owner_results.append(
            observer.observe(service, settings=5, skills=(3, 1.0))
        )

    owner = _observer_thread(_own, done=owner_done, errors=owner_errors)
    assert first_started.wait(timeout=2)
    first_release.set()
    assert owner_paused.wait(timeout=2)
    successor = _observer_thread(
        lambda: observer.observe(service, settings=6, skills=(4, 2.0)),
        done=successor_done,
        errors=successor_errors,
    )
    assert second_started.wait(timeout=2)
    owner_resume.set()
    assert successor_joined.wait(timeout=2)
    assert not owner_done.is_set()
    second_release.set()
    owner.join(timeout=2)
    successor.join(timeout=2)
    assert owner_done.is_set()
    assert successor_done.is_set()
    assert owner_errors == []
    assert len(successor_errors) == 1
    assert isinstance(successor_errors[0], RuntimeError)
    assert str(successor_errors[0]) == "successor failed"
    assert owner_results == [(5, (3, 1.0))]
    assert service.calls == 2


def test_different_revision_waits_then_re_evaluates_against_completed_baseline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _DeferredObservedService()
    observer = daemon._HostReportRevisionObserver()
    observer.observe(service, settings=4, skills=(3, 1.0))
    owner_done = threading.Event()
    latest_done = threading.Event()
    errors: list[BaseException] = []
    joined = threading.Event()
    original_wait = observer._wait_for_flight

    def _wait_for_flight(flight: Any) -> None:
        joined.set()
        original_wait(flight)

    monkeypatch.setattr(observer, "_wait_for_flight", _wait_for_flight)
    owner = _observer_thread(
        lambda: observer.observe(service, settings=5, skills=(3, 1.0)),
        done=owner_done,
        errors=errors,
    )
    assert service.started.wait(timeout=2)
    latest = _observer_thread(
        lambda: observer.observe(service, settings=6, skills=(3, 1.0)),
        done=latest_done,
        errors=errors,
    )
    assert joined.wait(timeout=2)
    assert not latest_done.is_set()

    service.release.set()
    owner.join(timeout=2)
    latest.join(timeout=2)
    assert owner_done.is_set()
    assert latest_done.is_set()
    assert errors == []
    assert service.calls == 2
    # Revision 6 was committed only after its own invalidation.
    observer.observe(service, settings=6, skills=(3, 1.0))
    assert service.calls == 2


def test_delayed_lower_settings_sample_keeps_completed_revision_for_reconcile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _DeferredObservedService()
    observer = daemon._HostReportRevisionObserver()
    observer.observe(service, settings=4, skills=(3, 1.0))
    owner_done = threading.Event()
    delayed_done = threading.Event()
    errors: list[BaseException] = []
    delayed_result: list[tuple[int, tuple[int, float]]] = []
    joined = threading.Event()
    original_wait = observer._wait_for_flight

    def _wait_for_flight(flight: Any) -> None:
        joined.set()
        original_wait(flight)

    monkeypatch.setattr(observer, "_wait_for_flight", _wait_for_flight)
    owner = _observer_thread(
        lambda: observer.observe(service, settings=5, skills=(3, 1.0)),
        done=owner_done,
        errors=errors,
    )
    assert service.started.wait(timeout=2)
    delayed = _observer_thread(
        lambda: delayed_result.append(
            observer.observe(service, settings=4, skills=(3, 1.0))
        ),
        done=delayed_done,
        errors=errors,
    )
    assert joined.wait(timeout=2)
    assert not delayed_done.is_set()

    service.release.set()
    owner.join(timeout=2)
    delayed.join(timeout=2)
    assert owner_done.is_set()
    assert delayed_done.is_set()
    assert errors == []
    assert delayed_result == [(5, (3, 1.0))]
    assert service.calls == 1

    reconciled: list[dict[str, Any]] = []
    service._daemon_host_report_revision_observer = observer
    service.reconcile_derivations = lambda revisions: reconciled.append(revisions)
    monkeypatch.setattr(
        daemon,
        "_composition_revisions",
        lambda _backend: {"settings": 4, "skills": (3, 1.0)},
    )
    daemon._reconcile_once(service)
    assert service.calls == 1
    assert reconciled == [{"settings": 5, "skills": (3, 1.0)}]
    assert observer.observe(service, settings=4, skills=(3, 1.0)) == (
        5,
        (3, 1.0),
    )


def test_stale_settings_sample_still_serializes_independent_skill_change() -> None:
    service = _ObservedService("ambient")
    observer = daemon._HostReportRevisionObserver()
    observer.observe(service, settings=5, skills=(3, 1.0))

    assert observer.observe(service, settings=4, skills=(4, 2.0)) == (
        5,
        (4, 2.0),
    )
    assert service.external_settings_invalidations == []
    assert service.invalidations == ["ambient"]


def test_forced_settings_observation_is_not_satisfied_by_skill_only_flight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    invalidation_started = threading.Event()
    invalidation_release = threading.Event()
    skill_invalidations = 0
    external_invalidations = 0

    class _Service:
        def invalidate_reports(self) -> None:
            nonlocal skill_invalidations
            skill_invalidations += 1
            if skill_invalidations == 1:
                invalidation_started.set()
                if not invalidation_release.wait(timeout=2):
                    raise AssertionError("skill invalidation was not released")

        def invalidate_external_settings_revision(self) -> None:
            nonlocal external_invalidations
            external_invalidations += 1

    service = _Service()
    observer = daemon._HostReportRevisionObserver()
    observer.observe(service, settings=4, skills=(3, 1.0))
    skill_done = threading.Event()
    force_done = threading.Event()
    errors: list[BaseException] = []
    joined = threading.Event()
    original_wait = observer._wait_for_flight

    def _wait_for_flight(flight: Any) -> None:
        joined.set()
        original_wait(flight)

    monkeypatch.setattr(observer, "_wait_for_flight", _wait_for_flight)
    skill_owner = _observer_thread(
        lambda: observer.observe(service, settings=4, skills=(4, 2.0)),
        done=skill_done,
        errors=errors,
    )
    assert invalidation_started.wait(timeout=2)
    forced = _observer_thread(
        lambda: observer.observe(
            service,
            settings=4,
            skills=(4, 2.0),
            force_settings_invalidation=True,
        ),
        done=force_done,
        errors=errors,
    )
    assert joined.wait(timeout=2)
    assert not force_done.is_set()

    invalidation_release.set()
    skill_owner.join(timeout=2)
    forced.join(timeout=2)
    assert skill_done.is_set()
    assert force_done.is_set()
    assert errors == []
    assert skill_invalidations == 1
    assert external_invalidations == 1


def test_failed_invalidation_wakes_joiner_for_retry_without_false_baseline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _DeferredObservedService(fail_first=True)
    observer = daemon._HostReportRevisionObserver()
    observer.observe(service, settings=4, skills=(3, 1.0))
    owner_done = threading.Event()
    waiter_done = threading.Event()
    owner_errors: list[BaseException] = []
    waiter_errors: list[BaseException] = []
    waiter_results: list[tuple[int, tuple[int, float]]] = []
    joined = threading.Event()
    original_wait = observer._wait_for_flight

    def _wait_for_flight(flight: Any) -> None:
        joined.set()
        original_wait(flight)

    monkeypatch.setattr(observer, "_wait_for_flight", _wait_for_flight)
    owner = _observer_thread(
        lambda: observer.observe(service, settings=5, skills=(3, 1.0)),
        done=owner_done,
        errors=owner_errors,
    )
    assert service.started.wait(timeout=2)
    waiter = _observer_thread(
        lambda: waiter_results.append(
            observer.observe(service, settings=5, skills=(3, 1.0))
        ),
        done=waiter_done,
        errors=waiter_errors,
    )
    assert joined.wait(timeout=2)

    service.release.set()
    owner.join(timeout=2)
    waiter.join(timeout=2)
    assert owner_done.is_set()
    assert waiter_done.is_set()
    assert len(owner_errors) == 1
    assert isinstance(owner_errors[0], RuntimeError)
    assert waiter_errors == []
    assert waiter_results == [(5, (3, 1.0))]
    assert service.calls == 2
    assert service.external_settings_invalidations == ["ambient"]
    observer.observe(service, settings=5, skills=(3, 1.0))
    assert service.calls == 2


def test_revision_observer_rejects_ambiguous_local_acknowledgement() -> None:
    service = _ObservedService("ambient")
    observer = daemon._HostReportRevisionObserver()
    observer.observe(service, settings=4, skills=(3, 1.0))

    # A single known monotonic local revision is acknowledged without an extra
    # report invalidation.  A two-step/concurrent revision cannot be claimed;
    # the caller must observe it conservatively instead.
    assert observer.acknowledge_local_settings_revision(
        before_settings=4,
        after_settings=5,
        before_skills=(3, 1.0),
        after_skills=(3, 1.0),
    )
    observer.observe(service, settings=5, skills=(3, 1.0))
    assert service.external_settings_invalidations == []
    assert not observer.acknowledge_local_settings_revision(
        before_settings=5,
        after_settings=7,
        before_skills=(3, 1.0),
        after_skills=(3, 1.0),
    )


def test_async_local_settings_write_ticket_acks_exactly_or_forces_observation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _ObservedService("ambient")
    observer = daemon._HostReportRevisionObserver()
    current: dict[str, Any] = {"settings": 4, "skills": (3, 1.0)}
    monkeypatch.setattr(
        daemon, "_composition_revisions", lambda _backend: dict(current)
    )

    exact_ticket = observer.begin_local_settings_write(service)
    # Model the install terminal transition's own service invalidation before
    # its worker bumps the settings revision.
    service.invalidate_host_topology()
    current["settings"] = 5
    assert observer.complete_local_settings_write(service, exact_ticket)
    observer.observe(service, settings=5, skills=(3, 1.0))
    assert service.invalidations == ["ambient"]
    assert service.external_settings_invalidations == []

    ambiguous_ticket = observer.begin_local_settings_write(service)
    service.invalidate_host_topology()
    current["settings"] = 7
    assert not observer.complete_local_settings_write(service, ambiguous_ticket)
    # The terminal service invalidation still happened once; the ambiguous
    # two-step delta additionally takes the conservative external boundary.
    assert service.invalidations == ["ambient", "ambient"]
    assert service.external_settings_invalidations == ["ambient"]


def test_slow_install_terminal_completion_acks_once_or_falls_back_conservatively(
    project_root, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openphysics.service import BackendService, settings_revision

    assert "install_capability_package" not in daemon._SETTINGS_REVISION_WRITE_METHODS
    service = BackendService(project_root, process="daemon")
    service.initialize_project()
    create_app(service=service)
    observer = service._daemon_host_report_revision_observer
    monkeypatch.setattr(daemon, "skill_source_signature", lambda: (3, 1.0))
    observer.observe(
        service,
        settings=settings_revision(service),
        skills=(3, 1.0),
    )
    monkeypatch.setattr(
        "openphysics.capabilities.base.clear_package_presence_cache", lambda: None
    )

    invalidation_calls = 0
    invalidation_started = threading.Event()
    invalidation_release = threading.Event()
    invalidation_lock = threading.Lock()
    original_invalidate = service.invalidate_host_topology

    def _deferred_invalidate() -> tuple[int, int]:
        nonlocal invalidation_calls
        with invalidation_lock:
            invalidation_calls += 1
            call = invalidation_calls
        if call == 1:
            invalidation_started.set()
            if not invalidation_release.wait(timeout=2):
                raise AssertionError("install terminal invalidation was not released")
        return original_invalidate()

    monkeypatch.setattr(service, "invalidate_host_topology", _deferred_invalidate)
    service._install_jobs["sympy"] = {"state": "running", "message": ""}
    before_settings = settings_revision(service)
    before_epochs = (service.readiness_epoch(), service.capabilities_epoch())
    terminal_done = threading.Event()
    terminal_errors: list[BaseException] = []
    terminal = _observer_thread(
        lambda: service._finish_install_job("sympy", error="install failed"),
        done=terminal_done,
        errors=terminal_errors,
    )
    assert invalidation_started.wait(timeout=2)
    assert not terminal_done.is_set()

    invalidation_release.set()
    terminal.join(timeout=2)
    assert terminal_done.is_set()
    assert terminal_errors == []
    assert settings_revision(service) == before_settings + 1
    assert invalidation_calls == 1
    assert (
        service.readiness_epoch(),
        service.capabilities_epoch(),
    ) == (before_epochs[0] + 1, before_epochs[1] + 1)
    observer.observe(
        service,
        settings=settings_revision(service),
        skills=(3, 1.0),
    )
    assert invalidation_calls == 1

    # A concurrent/ambiguous two-step terminal bump cannot be claimed by the
    # worker ticket.  The service still performs its ordinary terminal
    # invalidation, then the observer takes one conservative external boundary.
    original_bump = service.store.bump_settings_revision

    def _bump_twice() -> None:
        original_bump()
        original_bump()

    monkeypatch.setattr(service.store, "bump_settings_revision", _bump_twice)
    service._install_jobs["sympy"] = {"state": "running", "message": ""}
    before_settings = settings_revision(service)
    before_epochs = (service.readiness_epoch(), service.capabilities_epoch())
    service._finish_install_job("sympy", error="install failed again")
    assert settings_revision(service) == before_settings + 2
    # Only the terminal transition re-asks the host, so the counter sees one
    # more call; the conservative external boundary is a reports invalidation
    # and shows up in the epoch deltas below instead.
    assert invalidation_calls == 2
    assert (
        service.readiness_epoch(),
        service.capabilities_epoch(),
    ) == (before_epochs[0] + 2, before_epochs[1] + 2)


@pytest.mark.asyncio
async def test_sse_observation_runs_off_loop_and_publishes_after_invalidation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import openphysics.service as service_module

    service = _DeferredObservedService()
    service.loop = asyncio.get_running_loop()
    service.started_async = asyncio.Event()
    release_async = asyncio.Event()
    service.paths = type(
        "_Paths",
        (),
        {
            "db_path": daemon.Path("/tmp/openphysics-sse-observer.db"),
            "config_path": daemon.Path("/tmp/openphysics-sse-observer.json"),
        },
    )()
    current_settings = 4

    def _sse_revisions(_backend: Any) -> dict[str, int]:
        return {
            "targets": 1,
            "guidance": 1,
            "nodes": 1,
            "briefs": 1,
            "cluster_graph": 1,
            "settings": current_settings,
            "changes": 1,
            "liveness": 1,
            "sharing_origins": 1,
            "sharing_checkpoints": 1,
            "sharing_draft": 1,
        }

    async def _no_wait(*_args: Any, **_kwargs: Any) -> None:
        return None

    class _ConnectedRequest:
        async def is_disconnected(self) -> bool:
            return False

    monkeypatch.setattr(daemon, "skill_source_signature", lambda: (3, 1.0))
    monkeypatch.setattr(daemon, "_wait_for_tick", _no_wait)
    monkeypatch.setattr(service_module, "attention_revision", lambda _backend: 1)
    monkeypatch.setattr(service_module, "sse_revision_snapshot", _sse_revisions)
    app = create_app(service=service)
    observer = service._daemon_host_report_revision_observer
    observer_bridge_calls = 0

    async def _controlled_to_thread(
        func: Any, *args: Any, **kwargs: Any
    ) -> Any:
        """Deterministic model of the production ``asyncio.to_thread`` bridge."""
        nonlocal observer_bridge_calls
        if getattr(func, "__self__", None) is observer:
            observer_bridge_calls += 1
            if observer_bridge_calls == 2:
                assert service.started_async is not None
                service.started_async.set()
                await release_async.wait()
        return func(*args, **kwargs)

    monkeypatch.setattr(daemon.asyncio, "to_thread", _controlled_to_thread)
    response = await _endpoint(app, "/events")(_ConnectedRequest())
    stream = response.body_iterator
    pending: asyncio.Task[Any] | None = None
    try:
        assert "event: hello" in await asyncio.wait_for(anext(stream), timeout=2)
        current_settings = 5
        pending = asyncio.create_task(anext(stream))
        assert service.started_async is not None
        await asyncio.wait_for(service.started_async.wait(), timeout=2)

        # The synchronous observer is suspended behind the same asynchronous
        # bridge used by production's ``asyncio.to_thread`` call.  A callback
        # on the ASGI loop still runs, while the semantic event remains
        # unpublished.
        responsive: asyncio.Future[bool] = (
            asyncio.get_running_loop().create_future()
        )
        asyncio.get_running_loop().call_soon(responsive.set_result, True)
        assert await asyncio.wait_for(responsive, timeout=2)
        assert not pending.done()
        assert service.calls == 0

        service.release.set()
        release_async.set()
        assert "event: settings_changed" in await asyncio.wait_for(
            pending, timeout=2
        )
        assert observer_bridge_calls == 2
        assert service.calls == 1
    finally:
        service.release.set()
        release_async.set()
        if pending is not None and not pending.done():
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        await asyncio.wait_for(stream.aclose(), timeout=2)


class _MemoizedWrapService:
    """Small config-write double with a derivation revision memo."""

    def __init__(self, *, fail_invalidation: bool = False) -> None:
        self.current_settings = 10
        self.component = "stale-provider"
        self.fail_invalidation = fail_invalidation
        self.events: list[str] = []
        self.handled: tuple[int, tuple[int, float]] | None = None
        self.artifact: str | None = None
        self.compose_calls = 0

    def update_workflow_settings(self, **_fields: Any) -> dict[str, Any]:
        raise AssertionError("daemon_call owns this test seam")

    def resolve_component_method(self, method_name: str) -> Any:
        assert method_name == "update_workflow_settings"
        return self.update_workflow_settings

    def daemon_call(self, method_name: str, **_fields: Any) -> dict[str, Any]:
        assert method_name == "update_workflow_settings"
        self.current_settings = 12
        self.events.append("write:12")
        return {"ok": True}

    def invalidate_external_settings_revision(self) -> None:
        if self.fail_invalidation:
            self.events.append("invalidate:failed")
            raise RuntimeError("external invalidation failed")
        self.component = "fresh-provider"
        self.events.append("invalidate")

    def reconcile_derivations(self, revisions: dict[str, Any]) -> None:
        pair = (int(revisions["settings"]), revisions["skills"])
        if pair == self.handled:
            self.events.append(f"memo-hit:{pair[0]}")
            return
        self.handled = pair
        self.compose_calls += 1
        self.artifact = self.component
        self.events.append(f"compose:{pair[0]}:{self.component}")


def _wrap_revisions(service: _MemoizedWrapService) -> dict[str, Any]:
    return {"settings": service.current_settings, "skills": (3, 1.0)}


def test_wrap_invalidates_external_components_before_derivation_memo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _MemoizedWrapService()
    monkeypatch.setattr(daemon, "_composition_revisions", _wrap_revisions)
    app = create_app(service=service)
    observer = service._daemon_host_report_revision_observer
    observer.observe(service, settings=10, skills=(3, 1.0))

    # Revision 11 represents an external provider write.  The local workflow
    # route then persists revision 12.  Its one-step route delta is not safely
    # acknowledgeable against the observer's still-completed revision 10.
    service.current_settings = 11
    assert _endpoint(app, "/settings/workflow")({"max_rounds": 5}) == {
        "ok": True
    }
    assert service.events == [
        "write:12",
        "invalidate",
        "compose:12:fresh-provider",
    ]
    assert service.artifact == "fresh-provider"
    assert service.handled == (12, (3, 1.0))
    assert service.compose_calls == 1

    # The periodic path sees revision 12 already handled; critically, the memo
    # contains the fresh artifact rather than permanently suppressing repair of
    # one composed against the stale provider component.
    daemon._reconcile_once(service)
    assert service.events[-1] == "memo-hit:12"
    assert service.compose_calls == 1


def test_wrap_observation_failure_does_not_memoize_stale_derivation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = _MemoizedWrapService(fail_invalidation=True)
    monkeypatch.setattr(daemon, "_composition_revisions", _wrap_revisions)
    app = create_app(service=service)
    observer = service._daemon_host_report_revision_observer
    observer.observe(service, settings=10, skills=(3, 1.0))
    service.current_settings = 11

    # Preserve the successful route response, but never tell the derivation
    # manager that revision 12 was handled with stale lazy components.
    assert _endpoint(app, "/settings/workflow")({"max_rounds": 5}) == {
        "ok": True
    }
    assert service.events == ["write:12", "invalidate:failed"]
    assert service.handled is None
    assert service.artifact is None

    # The periodic owner retries the uncommitted observer flight, refreshes the
    # component, then composes and records revision 12 exactly once.
    service.fail_invalidation = False
    daemon._reconcile_once(service)
    assert service.events[-2:] == ["invalidate", "compose:12:fresh-provider"]
    assert service.handled == (12, (3, 1.0))
    assert service.artifact == "fresh-provider"
    assert service.compose_calls == 1


def test_external_settings_observation_rebuilds_real_daemon_components_once(
    project_root,
) -> None:
    """A second service process must refresh the daemon's lazy runtime state."""
    from openphysics.service import BackendService, settings_revision

    daemon_service = BackendService(project_root, process="daemon")
    writer_service = BackendService(project_root, process="mcp")
    daemon_service.initialize_project()
    writer_service.update_provider_setting("claude_code")

    # Warm all settings-derived lazy components in the daemon process.  The
    # provider assertion uses the real adapter selection; the remaining object
    # identities prove those real component slots were discarded as well.
    old_provider = daemon_service.provider
    old_capabilities = daemon_service.capabilities
    old_transcripts = daemon_service.transcripts
    old_search = daemon_service.search
    assert old_provider.provider_name == "claude_code"
    daemon_service._git_identity_cache = {"name": "stale"}
    daemon_service._git_identity_cache_at = 1.0

    observer = daemon._HostReportRevisionObserver()
    skills = daemon.skill_source_signature()
    observer.observe(
        daemon_service,
        settings=settings_revision(daemon_service),
        skills=skills,
    )
    before_epochs = (
        daemon_service.readiness_epoch(),
        daemon_service.capabilities_epoch(),
    )

    # A real independent service changes both provider config and the Git
    # identity configuration.  The latter deliberately goes through its own
    # store to model an external config writer without touching daemon memory.
    writer_service.update_provider_setting("codex")
    writer_service.store.patch_config(
        "capabilities.git.user_name", "External Identity", actor="human"
    )
    observer.observe(
        daemon_service,
        settings=settings_revision(daemon_service),
        skills=skills,
    )

    assert daemon_service._provider is None
    assert daemon_service._capabilities is None
    assert daemon_service._transcripts is None
    assert daemon_service._search is None
    assert daemon_service._git_identity_cache is None
    assert (
        daemon_service.readiness_epoch(),
        daemon_service.capabilities_epoch(),
    ) == (before_epochs[0] + 1, before_epochs[1] + 1)
    assert daemon_service.provider.provider_name == "codex"
    assert daemon_service.provider is not old_provider
    assert daemon_service.capabilities is not old_capabilities
    assert daemon_service.transcripts is not old_transcripts
    assert daemon_service.search is not old_search


def test_daemon_local_settings_write_acknowledges_observer_and_keeps_one_probe(
    project_root, monkeypatch
) -> None:
    """The write's own invalidation is not repeated by reconcile or SSE."""
    from openphysics.service import BackendService, settings_revision

    service = BackendService(project_root, process="daemon")
    service.initialize_project()
    app = create_app(service=service)
    observer = service._daemon_host_report_revision_observer
    skills = daemon.skill_source_signature()
    observer.observe(service, settings=settings_revision(service), skills=skills)
    monkeypatch.setattr(service, "reconcile_derivations", lambda _revisions: [])

    host_owners = 0
    report_owners = 0

    def snapshot() -> dict[str, Any]:
        nonlocal host_owners
        host_owners += 1
        return {"capabilities": {}, "availability": {}}

    def readiness(_host: object) -> dict[str, Any]:
        nonlocal report_owners
        report_owners += 1
        return {
            "project_root": str(project_root),
            "provider": service.get_settings()["provider"],
            "overall_status": "ready",
            "checks": [],
            "setup_actions": [],
        }

    monkeypatch.setattr(service, "_capability_host_snapshot_uncached", snapshot)
    monkeypatch.setattr(service, "_readiness_uncached", readiness)
    # Init took its own real snapshot; drop it so the counters below see the
    # probe the settings write's readers cause, not one taken before them.
    service.invalidate_host_topology()
    before_epochs = (service.readiness_epoch(), service.capabilities_epoch())

    # This uses the daemon route wrapper, which samples before/after settings
    # revisions and acknowledges exactly one local monotonic update.
    _endpoint(app, "/settings/provider")({"provider": "claude_code"})
    assert service.readiness_for_ui()["provider"] == "claude_code"
    after_write_epochs = (service.readiness_epoch(), service.capabilities_epoch())
    assert after_write_epochs == (before_epochs[0] + 1, before_epochs[1] + 1)

    # Both observer paths see the same acknowledged revision.  Neither makes a
    # fresh epoch/probe, and the ordinary current-epoch read uses the cache.
    daemon._reconcile_once(service)
    observer.observe(
        service,
        settings=settings_revision(service),
        skills=daemon.skill_source_signature(),
    )
    assert service.readiness_for_ui()["provider"] == "claude_code"
    assert (service.readiness_epoch(), service.capabilities_epoch()) == after_write_epochs
    assert (host_owners, report_owners) == (1, 1)


def test_reconcile_observes_revision_change_before_reconciling(monkeypatch) -> None:
    events: list[str] = []

    class _ReconcileService:
        def invalidate_reports(self) -> None:
            events.append("invalidate")

        def reconcile_derivations(self, revisions: dict[str, Any]) -> None:
            events.append(f"reconcile:{revisions['settings']}")

    service = _ReconcileService()
    service._daemon_host_report_revision_observer = daemon._HostReportRevisionObserver()
    revisions = {"settings": 4, "skills": (3, 1.0)}
    monkeypatch.setattr(daemon, "_composition_revisions", lambda backend: revisions)

    daemon._reconcile_once(service)
    revisions = {"settings": 5, "skills": (3, 1.0)}
    daemon._reconcile_once(service)

    assert events == ["reconcile:4", "invalidate", "reconcile:5"]


@pytest.mark.asyncio
async def test_startup_derivations_run_behind_the_ready_line_in_order(
    project_root, monkeypatch
) -> None:
    """The daemon announces itself as soon as it is bound.

    The lifespan therefore returns with none of the expensive startup work
    done: the compose, the reconcile priming and the readiness prewarm run on
    a task behind it, in that order, and the transcript sync loop — the tick
    that competes hardest for the GIL — is created only once the compose has
    landed. Gating the ready line on all of it is what let a 36-55 s startup
    read as a dead daemon to the extension's spawn deadline.
    """
    from openphysics.service import BackendService

    service = BackendService(project_root, process="daemon")
    service.initialize_project()
    order: list[str] = []

    monkeypatch.setattr(
        service,
        "ensure_project_venv",
        lambda *, trigger: order.append(f"venv:{trigger}"),
    )
    monkeypatch.setattr(
        daemon,
        "_request_compose",
        lambda backend, *, trigger: order.append(f"compose:{trigger}"),
    )
    monkeypatch.setattr(daemon, "_reconcile_once", lambda backend: order.append("reconcile"))
    monkeypatch.setattr(service, "prewarm_readiness", lambda: order.append("prewarm"))
    monkeypatch.setattr(
        service,
        "wait_for_readiness_refresh",
        lambda: order.append("wait_for_readiness"),
    )
    monkeypatch.setattr(service, "reconcile_git_identity", lambda: None)

    async def _run_startup_inline(func: Any, *args: Any, **kwargs: Any) -> Any:
        return func(*args, **kwargs)

    # The lifecycle contract is ordering/non-blocking, not executor ownership.
    # Avoid creating a default-executor thread solely to run patched no-op
    # startup seams, which otherwise leaves pytest-asyncio teardown waiting.
    monkeypatch.setattr(daemon.asyncio, "to_thread", _run_startup_inline)

    app = create_app(service=service)
    async with app.router.lifespan_context(app):
        assert order == [], "nothing expensive runs before the daemon is ready"
        await app.state.startup_task
        # The environment is created before the compose that names its
        # interpreter in the bundles.
        assert order[:4] == ["venv:startup", "compose:startup", "reconcile", "prewarm"]
        assert app.state.reconcile_task is not None
        assert app.state.transcript_task is not None
    assert order[-1] == "wait_for_readiness"


@pytest.mark.asyncio
async def test_a_failing_startup_step_still_leaves_the_daemon_its_loops(
    project_root, monkeypatch
) -> None:
    """A daemon that lost its reconcile and transcript loops to an exception
    in an earlier startup step is the silent wedge this stage exists to end.
    Both steps ahead of them are guarded, and both report as a degraded
    reconcile rather than taking the loops with them — each under its own
    dedupe key, so a boot that loses both records both."""
    from openphysics.logging import read_log_records
    from openphysics.service import BackendService

    service = BackendService(project_root, process="daemon")
    service.initialize_project()

    def _explode(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("startup step exploded")

    monkeypatch.setattr(daemon, "_request_compose", _explode)
    monkeypatch.setattr(daemon, "_reconcile_once", _explode)
    monkeypatch.setattr(service, "reconcile_git_identity", lambda: None)

    async def _run_startup_inline(func: Any, *args: Any, **kwargs: Any) -> Any:
        return func(*args, **kwargs)

    monkeypatch.setattr(daemon.asyncio, "to_thread", _run_startup_inline)

    app = create_app(service=service)
    async with app.router.lifespan_context(app):
        await app.state.startup_task
        assert app.state.reconcile_task is not None
        assert app.state.transcript_task is not None

    failures = [
        record["message"]
        for record in read_log_records(service.paths)
        if record["event"] == "reconcile_loop_failed"
    ]
    assert sorted(failures) == [
        "Startup derivation priming failed.",
        "Startup skill composition failed.",
    ], "both failures are on the record, not swallowed and not deduped together"

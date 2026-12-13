from __future__ import annotations

import asyncio
import io
import json
import os
from datetime import UTC, datetime
from multiprocessing import get_context
from pathlib import Path

import pytest

from openphysics.capabilities.mathematica import MathematicaCapability
from openphysics.daemon import create_app
from openphysics.logging import ProjectLogger, read_log_records
from openphysics.project import ProjectPaths
from openphysics.providers.base import (
    ChangeAttribution,
    ObservedSession,
    ObservedTurn,
    ProviderAdapter,
    ProviderCapabilities,
    SetupActionResult,
    TranscriptSource,
    TranscriptDiscovery,
)
from openphysics.service import BackendService
from openphysics.transcripts import TranscriptWatcher


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def _codex_compute_only_rows(
    *, session_id: str, turn_id: str, timestamp: str, cwd: str
) -> list[dict]:
    return [
        {
            "timestamp": timestamp,
            "type": "session_meta",
            "payload": {
                "id": session_id,
                "timestamp": timestamp,
                "cwd": cwd,
                "model": "gpt-5.4",
            },
        },
        {
            "timestamp": timestamp,
            "type": "event_msg",
            "payload": {"type": "task_started", "turn_id": turn_id},
        },
        {
            "timestamp": "2026-04-23T18:00:01Z",
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "mcp__openphysics__evaluate_wolfram",
                "arguments": json.dumps({"expression": "Integrate[x^2, x]"}),
                "call_id": "compute-a",
            },
        },
        {
            "timestamp": "2026-04-23T18:00:02Z",
            "type": "response_item",
            "payload": {
                "type": "function_call_output",
                "call_id": "compute-a",
                "output": json.dumps({"output": "x^3/3", "backend": "mathematica"}),
            },
        },
        {
            "timestamp": "2026-04-23T18:00:03Z",
            "type": "event_msg",
            "payload": {"type": "task_complete", "turn_id": turn_id},
        },
    ]


def _emit_from_process(project_root: str, prefix: str, count: int) -> None:
    logger = ProjectLogger(ProjectPaths(Path(project_root)), process="mcp")
    for index in range(count):
        logger.info(
            "contract",
            "concurrent_emit",
            "Concurrent emit.",
            context={"prefix": prefix, "index": index},
        )


class MissingSourceAdapter(ProviderAdapter):
    provider_name = "stub"

    def __init__(self, source_path: Path) -> None:
        self.source_path = source_path

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            skills="unsupported",
            native_delegation="unsupported",
            transcript_observation="unsupported",
        )

    def discover_transcripts(self, project_root: Path | None = None) -> TranscriptDiscovery:
        if project_root is None:
            return TranscriptDiscovery(complete=False)
        return TranscriptDiscovery(sources=[TranscriptSource(
            provider=self.provider_name,
            source_id="missing",
            path=self.source_path,
            session_id="session-recovered",
            project_root=project_root.resolve(),
            membership_status="member",
            membership_reason="test_fixture",
        )])

    def parse_transcript(self, path_or_source_id: str | Path) -> ObservedSession:
        path = Path(path_or_source_id)
        return ObservedSession(
            session_id="session-recovered",
            provider=self.provider_name,
            transcript_path=path,
            transcript_source_id=path.stem,
            started_at=datetime.now(tz=UTC),
            updated_at=datetime.now(tz=UTC),
            turns=[ObservedTurn(turn_id="turn-1", status="completed")],
        )

    def readiness_checks(self, project_root: Path):
        return []

    def setup_actions(self):
        return []

    def run_setup_action(self, action_id: str, project_root: Path) -> SetupActionResult:
        raise ValueError(action_id)

    def match_change_attribution(self, change_rows, observed_sessions):
        return [
            ChangeAttribution(change_id=str(row.get("change_id") or ""), status="unattributed", explanation="stub")
            for row in change_rows
        ]


def test_logging_defaults_and_paths_live_under_private_project_state(project_root: Path) -> None:
    paths = ProjectPaths(project_root)
    paths.ensure_dirs()
    config = paths.load_config()

    assert config["logging"]["profile"] == "diagnostic"
    assert config["logging"]["max_file_mb"] == 10
    assert config["logging"]["keep_archives"] == 5
    assert paths.log_path == project_root / ".openphysics" / "logs" / "openphysics.jsonl"
    assert paths.log_lock_path == project_root / ".openphysics" / "logs" / "openphysics.lock"


def test_logger_writes_jsonl_records_with_required_fields(project_root: Path) -> None:
    paths = ProjectPaths(project_root)
    logger = ProjectLogger(paths, process="daemon")

    assert logger.warning("transcripts", "change_unattributed", "No match.", context={"change_id": 1}) is True

    records = read_log_records(paths)
    assert len(records) == 1
    record = records[0]
    assert set(record) == {"ts", "level", "process", "component", "event", "message", "context"}
    assert record["level"] == "warning"
    assert record["process"] == "daemon"
    assert record["component"] == "transcripts"
    assert record["event"] == "change_unattributed"
    assert record["context"]["change_id"] == 1


def test_verbose_profile_gates_verbose_only_events(project_root: Path) -> None:
    paths = ProjectPaths(project_root)
    logger = ProjectLogger(paths, process="daemon")

    assert logger.info("transcripts", "transcript_sync_summary", "Summary.", profile="verbose") is False
    assert read_log_records(paths) == []

    config = paths.load_config()
    config["logging"]["profile"] = "verbose"
    paths.save_config(config)

    assert logger.info("transcripts", "transcript_sync_summary", "Summary.", profile="verbose") is True
    assert read_log_records(paths)[0]["event"] == "transcript_sync_summary"


def test_logger_dedupes_degraded_events_and_emits_recovery(project_root: Path) -> None:
    paths = ProjectPaths(project_root)
    logger = ProjectLogger(paths, process="daemon")

    assert logger.degraded(
        "warning",
        "transcripts",
        "transcript_source_missing",
        "Source missing.",
        dedupe_key={"path": "a"},
    )
    assert not logger.degraded(
        "warning",
        "transcripts",
        "transcript_source_missing",
        "Source missing.",
        dedupe_key={"path": "a"},
    )
    assert logger.recovered(
        "transcripts",
        "transcript_source_recovered",
        "Recovered.",
        dedupe_key={"path": "a"},
    )
    assert not logger.recovered(
        "transcripts",
        "transcript_source_recovered",
        "Recovered.",
        dedupe_key={"path": "a"},
    )

    records = read_log_records(paths)
    assert [record["event"] for record in records] == [
        "transcript_source_missing",
        "transcript_source_recovered",
    ]


def test_logger_rotation_and_retention_are_bounded(project_root: Path, monkeypatch) -> None:
    paths = ProjectPaths(project_root)
    config = paths.load_config()
    config["logging"]["keep_archives"] = 1
    paths.save_config(config)

    logger = ProjectLogger(paths, process="daemon")
    monkeypatch.setattr(ProjectLogger, "_max_file_mb", lambda self: 1)
    blob = "x" * 700_000
    for index in range(4):
        assert logger.warning("contract", "rotation_probe", "Rotate.", context={"index": index, "blob": blob})

    archives = sorted(paths.logs_dir.glob("openphysics-*.jsonl"))
    assert len(archives) <= 1
    assert paths.log_path.exists()


@pytest.mark.skipif(os.name == "nt", reason="lock-contention test uses Unix flock directly")
def test_logger_lock_timeout_drops_emit_and_falls_back_to_stderr(project_root: Path) -> None:
    import fcntl

    paths = ProjectPaths(project_root)
    config = paths.load_config()
    config["logging"]["lock_timeout_ms"] = 20
    config["logging"]["stderr_cooldown_seconds"] = 0
    paths.save_config(config)

    stderr = io.StringIO()
    logger = ProjectLogger(paths, process="daemon", stderr=stderr)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    with paths.log_lock_path.open("a+b") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            assert logger.warning("contract", "lock_timeout_probe", "Blocked.") is False
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    assert "failed to write lock_timeout_probe" in stderr.getvalue()
    assert read_log_records(paths) == []


def test_read_log_records_tolerates_trailing_partial_line(project_root: Path) -> None:
    paths = ProjectPaths(project_root)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    paths.log_path.write_text(
        json.dumps(
            {
                "ts": "2026-04-23T00:00:00Z",
                "level": "warning",
                "process": "daemon",
                "component": "contract",
                "event": "ok",
                "message": "valid",
                "context": {},
            }
        )
        + "\n"
        + '{"ts":"2026-04-23T00:00:01Z"',
        encoding="utf-8",
    )

    records = read_log_records(paths)
    assert len(records) == 1
    assert records[0]["event"] == "ok"


def test_logger_handles_concurrent_process_writes_without_json_corruption(project_root: Path) -> None:
    ctx = get_context("spawn")
    processes = [
        ctx.Process(target=_emit_from_process, args=(str(project_root), f"worker-{index}", 25))
        for index in range(4)
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join(timeout=10)
        assert process.exitcode == 0

    records = read_log_records(ProjectPaths(project_root))
    assert len(records) == 100
    assert len({(record["context"]["prefix"], record["context"]["index"]) for record in records}) == 100


def test_transcript_watcher_logs_missing_source_and_recovery(project_root: Path) -> None:
    paths = ProjectPaths(project_root)
    logger = ProjectLogger(paths, process="daemon")
    source_path = project_root / "external" / "missing.jsonl"
    watcher = TranscriptWatcher(MissingSourceAdapter(source_path), project_root, logger=logger)

    first = watcher.poll()
    assert first.changed_sources == []
    assert any(record["event"] == "transcript_source_missing" for record in read_log_records(paths))

    source_path.parent.mkdir(parents=True, exist_ok=True)
    _write_jsonl(source_path, [{"timestamp": "2026-04-23T18:00:00Z", "type": "session_meta", "payload": {"id": "s"}}])
    second = watcher.poll()

    assert second.changed_sources == [source_path]
    events = [record["event"] for record in read_log_records(paths)]
    assert "transcript_source_missing" in events
    assert "transcript_source_recovered" in events


def test_sync_transcripts_logs_unattributed_changes_and_provenance_gaps(project_root: Path, monkeypatch) -> None:
    codex_home = project_root.parent / ".codex"
    transcript_path = codex_home / "sessions" / "2026" / "04" / "23" / "rollout-session-a.jsonl"
    _write_jsonl(
        transcript_path,
        _codex_compute_only_rows(
            session_id="session-a",
            turn_id="turn-a",
            timestamp="2026-04-23T18:00:00Z",
            cwd=str(project_root),
        ),
    )

    monkeypatch.setattr("openphysics.store.utc_now", lambda: "2026-04-23T21:00:03Z")

    service = BackendService(project_root, process="daemon")
    service.initialize_project()
    service.store.store_node(
        label="NODE_A",
        description="Node A",
        content=r"\frac{x^3}{3}",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="agent",
    )

    from openphysics.providers.codex import CodexAdapter
    from openphysics.transcripts import TranscriptWatcher

    adapter = CodexAdapter(codex_home=codex_home, logger=service.logger)
    service._provider = adapter
    service._transcripts = TranscriptWatcher(adapter, project_root, logger=service.logger)

    service.sync_transcripts()

    events = [record["event"] for record in read_log_records(service.paths)]
    assert "change_unattributed" in events
    assert "passive_provenance_no_matching_write" in events


def test_capability_execution_failures_are_logged(project_root: Path, monkeypatch) -> None:
    paths = ProjectPaths(project_root)
    paths.ensure_dirs()
    paths.save_config(paths.load_config())
    logger = ProjectLogger(paths, process="daemon")
    capability = MathematicaCapability(paths, logger=logger)

    monkeypatch.setattr(capability.backend, "resolve_executable", lambda: None)

    result = asyncio.run(capability.evaluate("1 + 1"))

    assert result.success is False
    events = [record["event"] for record in read_log_records(paths)]
    assert "capability_executable_missing" in events


def test_capability_sandbox_blocks_are_logged(project_root: Path, monkeypatch) -> None:
    # Both sandbox-deny layers must be auditable. Layer 1 is the static pre-scan,
    # which denies a restricted symbol before launch; layer 2 is the in-kernel
    # symbol rebinding, where the kernel returns the block marker. Each emits
    # ``capability_sandbox_blocked`` — a silent deny on either path is a gap.
    class FakeStream:
        """One read yields the payload, the next signals EOF. The backend drains
        its child's streams incrementally rather than calling ``communicate``,
        so that a timeout keeps the partial output (DR-15)."""

        def __init__(self, payload: bytes) -> None:
            self._payload = payload

        async def read(self, _size: int = -1) -> bytes:
            payload, self._payload = self._payload, b""
            return payload

    class FakeProcess:
        returncode = 0

        def __init__(self) -> None:
            self.stdout = FakeStream(b"__OPENPHYSICS_SANDBOX_BLOCKED__:Run")
            self.stderr = FakeStream(b"")
            self.stdin = None

        async def wait(self) -> int:
            return self.returncode

        async def communicate(self, _input=None):
            return (b"__OPENPHYSICS_SANDBOX_BLOCKED__:Run", b"")

    paths = ProjectPaths(project_root)
    paths.ensure_dirs()
    logger = ProjectLogger(paths, process="daemon")
    capability = MathematicaCapability(paths, logger=logger)
    monkeypatch.setattr(capability.backend, "resolve_executable", lambda: "/usr/bin/wolframscript")

    spawned = {"n": 0}

    async def fake_create_subprocess_exec(*args, **kwargs):
        spawned["n"] += 1
        return FakeProcess()

    monkeypatch.setattr(
        "openphysics.capabilities.mathematica.asyncio.create_subprocess_exec",
        fake_create_subprocess_exec,
    )

    # Layer 1 — the pre-scan denies "Run" before any kernel launch.
    prescan = asyncio.run(capability.evaluate('Run["echo hi"]'))
    assert prescan.success is False
    assert "pre-scan" in (prescan.error or "")
    assert spawned["n"] == 0  # blocked before the kernel was ever spawned
    assert "capability_sandbox_blocked" in [r["event"] for r in read_log_records(paths)]

    # Layer 2 — an input the pre-scan does not flag still reaches the kernel, whose
    # rebinding returns the block marker; that path logs the deny too.
    in_kernel = asyncio.run(capability.evaluate("1 + 1"))
    assert in_kernel.success is False
    assert spawned["n"] == 1  # this one reached the (fake) kernel
    assert "Blocked by OpenPhysics sandbox" in (in_kernel.error or "")
    assert "pre-scan" not in (in_kernel.error or "")


def test_daemon_lifecycle_logs_start_and_stop(project_root: Path) -> None:
    app = create_app(project_root=project_root)

    async def run_lifespan() -> None:
        async with app.router.lifespan_context(app):
            return None

    asyncio.run(run_lifespan())

    events = [record["event"] for record in read_log_records(ProjectPaths(project_root))]
    assert "daemon_started" in events
    assert "daemon_stopped" in events


def test_initialize_project_logs_preinit_promotion(project_root: Path) -> None:
    service = BackendService(project_root, process="daemon")

    service.initialize_project()

    events = [record["event"] for record in read_log_records(service.paths)]
    assert "daemon_initialized_project" in events


def test_provider_setup_action_logs_verbose_attempt_and_completion(project_root: Path) -> None:
    from openphysics.providers.codex import CodexAdapter

    service = BackendService(project_root, process="daemon")
    service.initialize_project()
    config = service.get_settings()
    config["logging"]["profile"] = "verbose"
    service.store.save_config(config)

    codex_home = project_root.parent / ".codex"
    service._provider = CodexAdapter(codex_home=codex_home, logger=service.logger)

    service.run_provider_setup_action(action_id="fix_mcp_routing")

    events = [record["event"] for record in read_log_records(service.paths)]
    assert "provider_setup_action_started" in events
    assert "provider_setup_action_completed" in events

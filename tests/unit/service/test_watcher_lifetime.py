"""The service's transcript watcher lives as long as its adapter's class.

A settings write drops the watcher with the provider and capability
components. Where the configured provider still resolves to an adapter of the
class the dropped watcher's adapter has, the next reader gets that watcher
back — its sessions and its adapter's parse state with it — so no source is
read again; a switch to another provider builds a new one. Either way the
watcher's adapter is the service's provider: one instance, so what the
provider reports on (OpenCode's session database) is what the watcher reads.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import pytest

from openphysics.providers.claude_code.adapter import ClaudeCodeAdapter
from openphysics.providers.claude_code_paths import project_transcript_dir
from openphysics.providers.codex import CodexAdapter
from openphysics.providers.opencode import probe
from openphysics.providers.opencode.adapter import OpenCodeAdapter
from openphysics.providers.opencode.v2.adapter import OpenCode2Adapter
from openphysics.service import BackendService

_SESSION = "55555555-5555-4555-8555-555555555555"


def _claude_rows() -> list[dict]:
    def envelope(kind: str, at: str, message: dict) -> dict:
        return {
            "type": kind,
            "message": message,
            "promptId": "p-1",
            "uuid": f"{kind}-{at}",
            "timestamp": at,
            "sessionId": _SESSION,
        }

    return [
        envelope("user", "2026-11-03T08:00:00Z", {"role": "user", "content": "store a node"}),
        envelope(
            "assistant",
            "2026-11-03T08:00:01Z",
            {
                "model": "claude-opus-4-6",
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "toolu_store",
                        "name": "mcp__openphysics__graph_store_node",
                        "input": {"label": "NODE_Q", "content": "q"},
                    }
                ],
            },
        ),
        envelope(
            "user",
            "2026-11-03T08:00:02Z",
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_store", "content": "ok"}]},
        ),
        envelope(
            "assistant",
            "2026-11-03T08:00:03Z",
            {
                "model": "claude-opus-4-6",
                "role": "assistant",
                "content": [{"type": "text", "text": "Stored."}],
                "stop_reason": "end_turn",
            },
        ),
    ]


@pytest.fixture()
def service(project_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> BackendService:
    """An initialized Claude Code project with one quiet session, read once,
    under a private home the service's own adapter discovers it in."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    transcript = project_transcript_dir(ClaudeCodeAdapter().claude_paths, project_root) / f"{_SESSION}.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("".join(json.dumps(row) + "\n" for row in _claude_rows()), encoding="utf-8")
    service = BackendService(project_root)
    service.initialize_project()
    assert [session.session_id for session in service.transcripts.observe_sessions()] == [_SESSION]
    return service


@pytest.fixture()
def parses(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every transcript parse any Claude Code adapter instance is asked for."""
    seen: list[str] = []
    original = ClaudeCodeAdapter.parse_transcript_incrementally

    def counted(self, path_or_source_id, **kwargs):
        seen.append(Path(path_or_source_id).name)
        return original(self, path_or_source_id, **kwargs)

    monkeypatch.setattr(ClaudeCodeAdapter, "parse_transcript_incrementally", counted)
    return seen


def _toggle_capability(service: BackendService) -> None:
    service.patch_config_setting(path="capabilities.literature.enabled", value=False, actor="human")


def _write_capabilities(service: BackendService) -> None:
    service.patch_config_setting(
        path="capabilities", value={"mathematica": {"enabled": False}}
    )


_KEEPING: dict[str, Callable[[BackendService], Any]] = {
    "a settings change seen from another process": lambda s: s.invalidate_external_settings_revision(),
    "a capability toggle": _toggle_capability,
    "a capability settings write": _write_capabilities,
    "a write of the provider it already has": lambda s: s.update_provider_setting("claude_code"),
    "a provider drop at project creation": lambda s: s.invalidate_runtime_state("provider", "transcripts"),
}


@pytest.mark.parametrize("change", list(_KEEPING), ids=list(_KEEPING))
def test_a_settings_change_that_keeps_the_provider_keeps_the_watcher(
    service: BackendService, parses: list[str], change: str
) -> None:
    watcher = service.transcripts
    [held] = watcher.observe_sessions()

    _KEEPING[change](service)
    assert service._transcripts is None, "the change still drops the component"

    assert service.transcripts is watcher
    assert service._retired_transcripts is None
    assert service.transcripts.observe_sessions() == [held]
    assert parses == []
    assert type(service.provider) is type(watcher.adapter) is ClaudeCodeAdapter


def test_a_switch_to_another_provider_builds_a_new_watcher(
    service: BackendService, parses: list[str]
) -> None:
    watcher = service.transcripts

    service.update_provider_setting("codex")

    rebuilt = service.transcripts
    assert rebuilt is not watcher
    assert type(rebuilt.adapter) is CodexAdapter
    assert service._retired_transcripts is None


def test_a_drop_while_the_rebuild_runs_is_honoured(
    service: BackendService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rebuild runs outside the components' lock, behind its generation
    check: a drop landing during it discards the candidate, and the retry
    decides again with the dropped watcher still held."""
    watcher = service.transcripts
    service.invalidate_external_settings_revision()
    original = service._rebuilt_transcripts
    calls: list[Any] = []

    def rebuild_under_a_drop(retired: Any) -> Any:
        assert not service._runtime_components_lock.locked(), "the rebuild runs outside the lock"
        calls.append(retired)
        if len(calls) == 1:
            service.invalidate_external_settings_revision()
        return original(retired)

    monkeypatch.setattr(service, "_rebuilt_transcripts", rebuild_under_a_drop)

    assert service.transcripts is watcher
    assert calls == [watcher, watcher]
    assert service._retired_transcripts is None


def test_a_dropped_watcher_is_held_only_until_the_next_build(service: BackendService) -> None:
    watcher = service.transcripts

    service.invalidate_external_settings_revision()
    assert service._retired_transcripts is watcher

    assert service.transcripts is watcher
    assert service._retired_transcripts is None


@pytest.mark.parametrize("change", list(_KEEPING), ids=list(_KEEPING))
def test_a_kept_watcher_s_adapter_is_the_service_s_provider(service: BackendService, change: str) -> None:
    watcher = service.transcripts
    assert watcher.adapter is service.provider

    _KEEPING[change](service)

    assert service.transcripts is watcher
    assert service.transcripts.adapter is service.provider


def test_after_a_switch_the_new_watcher_s_adapter_is_the_service_s_provider(
    service: BackendService,
) -> None:
    watcher = service.transcripts
    provider = service.provider

    service.update_provider_setting("codex")

    rebuilt = service.transcripts
    assert rebuilt is not watcher and service.provider is not provider
    assert rebuilt.adapter is service.provider
    assert type(service.provider) is CodexAdapter


def test_a_provider_of_another_class_lets_the_dropped_watcher_go(service: BackendService) -> None:
    """A switch another process wrote, read through the provider alone: no
    rebuild could take the dropped watcher back, so the provider's publish
    lets it go."""
    watcher = service.transcripts
    service.paths.update_config(lambda config: {**config, "provider": "codex"})
    service.invalidate_external_settings_revision()
    assert service._retired_transcripts is watcher

    assert type(service.provider) is CodexAdapter
    assert service._retired_transcripts is None


# --- OpenCode ----------------------------------------------------------------


@pytest.fixture()
def opencode_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The OpenCode homes under the test's own directory."""
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / "data"))
    monkeypatch.delenv("OPENCODE_DB", raising=False)
    return home


def test_opencode_s_database_row_after_a_kept_rebuild_reports_on_what_the_watcher_reads(
    project_root: Path, opencode_home: Path, opencode_stub
) -> None:
    """The adapter asks the binary for its database once; when the binary's
    answer changes afterwards, the row warns, naming the database the kept
    watcher reads."""
    read = opencode_home / "data" / "opencode.db"
    stub = opencode_stub(1, database=read)
    service = BackendService(project_root)
    service.initialize_project()
    service.update_provider_setting("opencode")
    watcher = service.transcripts
    watcher.poll()
    assert watcher.adapter.opencode_paths.database == read

    stub.database = opencode_home / "data" / "opencode-other.db"
    service.invalidate_external_settings_revision()

    assert service.transcripts is watcher
    [row] = [check for check in service.provider.readiness_checks(project_root) if check.id == "opencode_database"]
    assert row.status == "warning"
    assert f"reads {read}," in row.message
    assert str(stub.database) in row.message


def test_the_kept_watcher_follows_the_opencode_major_exactly(
    project_root: Path, opencode_home: Path
) -> None:
    """``OpenCode2Adapter`` subclasses ``OpenCodeAdapter``; a watcher is kept
    only under a provider of exactly its adapter's class, in both directions —
    the second reached through the provider accessor's own drop, with no
    settings write."""
    probe.reset_version_memo()
    probe.seed_version_memo(None, (1, 18, 26), evidence="test")
    service = BackendService(project_root)
    service.initialize_project()
    service.update_provider_setting("opencode")
    first = service.transcripts
    assert type(first.adapter) is OpenCodeAdapter

    probe.seed_version_memo(None, (2, 1, 2), evidence="test")
    service.invalidate_external_settings_revision()
    second = service.transcripts
    assert second is not first
    assert type(second.adapter) is OpenCode2Adapter

    probe.seed_version_memo(None, (1, 18, 26), evidence="test")
    assert type(service.provider) is OpenCodeAdapter
    third = service.transcripts
    assert third is not second
    assert type(third.adapter) is OpenCodeAdapter
    assert third.adapter is service.provider

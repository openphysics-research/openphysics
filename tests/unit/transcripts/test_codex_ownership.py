from __future__ import annotations

import json
from pathlib import Path

from openphysics.logging import read_log_records
from openphysics.project import ProjectPaths
from openphysics.providers.codex import CodexAdapter
from openphysics.service import BackendService
from openphysics.transcripts import TranscriptWatcher


def _write_rows(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(row) + "\n" for row in rows),
        encoding="utf-8",
    )


def _meta(
    session_id: str,
    cwd: Path | str | None,
    *,
    parent: str | None = None,
) -> dict:
    payload: dict[str, object] = {
        "id": session_id,
        "timestamp": "2026-08-03T10:00:00Z",
        "model": "gpt-5.4",
    }
    if cwd is not None:
        payload["cwd"] = str(cwd)
    if parent is not None:
        payload["parent_thread_id"] = parent
    return {
        "timestamp": "2026-08-03T10:00:00Z",
        "type": "session_meta",
        "payload": payload,
    }


def _status_map(adapter: CodexAdapter, project_root: Path) -> dict[str, str]:
    discovery = adapter.discover_transcripts(project_root)
    return {
        str(source.session_id): source.membership_status
        for source in [*discovery.sources, *discovery.classifications]
    }


def _projects(tmp_path: Path) -> tuple[Path, Path, Path]:
    project_a = tmp_path / "project-a"
    project_b = tmp_path / "project-b"
    outside = tmp_path / "outside"
    for root in (project_a, project_b, outside):
        root.mkdir()
        (root / ".git").mkdir()
    return project_a, project_b, outside


def test_codex_root_ownership_is_exact_between_two_projects(tmp_path: Path) -> None:
    project_a, project_b, _ = _projects(tmp_path)
    codex_home = tmp_path / ".codex"
    transcript = codex_home / "sessions" / "2026" / "08" / "03" / "rollout-a.jsonl"
    _write_rows(transcript, [_meta("session-a", project_a)])
    adapter = CodexAdapter(codex_home=codex_home)

    assert _status_map(adapter, project_a)["session-a"] == "member"
    assert _status_map(adapter, project_b)["session-a"] == "foreign"


def test_first_cwd_controls_ownership_across_later_cwd_changes(tmp_path: Path) -> None:
    project_a, _, outside = _projects(tmp_path)
    codex_home = tmp_path / ".codex"
    sessions = codex_home / "sessions" / "2026" / "08" / "03"
    _write_rows(
        sessions / "rollout-outside.jsonl",
        [
            _meta("outside-to-a", outside),
            {"type": "turn_context", "payload": {"cwd": str(project_a)}},
        ],
    )
    _write_rows(
        sessions / "rollout-a.jsonl",
        [
            _meta("a-to-outside", project_a),
            _meta("a-to-outside", outside),
            {"type": "turn_context", "payload": {"cwd": str(outside)}},
        ],
    )
    adapter = CodexAdapter(codex_home=codex_home)

    statuses = _status_map(adapter, project_a)
    assert statuses["outside-to-a"] == "foreign"
    assert statuses["a-to-outside"] == "member"
    accepted = next(
        source
        for source in adapter.discover_transcripts(project_a).sources
        if source.session_id == "a-to-outside"
    )
    parsed = adapter.parse_transcript(accepted.path)
    assert parsed.initial_cwd == str(project_a)
    assert parsed.cwd == str(outside)
    assert parsed.observed_cwds == [str(project_a), str(outside)]


def test_codex_children_inherit_parent_before_their_own_cwd(tmp_path: Path) -> None:
    project_a, project_b, _ = _projects(tmp_path)
    codex_home = tmp_path / ".codex"
    sessions = codex_home / "sessions" / "2026" / "08" / "03"
    _write_rows(sessions / "rollout-parent-a.jsonl", [_meta("parent-a", project_a)])
    _write_rows(
        sessions / "rollout-child-a.jsonl",
        [_meta("child-a", project_b, parent="parent-a")],
    )
    _write_rows(sessions / "rollout-parent-b.jsonl", [_meta("parent-b", project_b)])
    _write_rows(
        sessions / "rollout-child-b.jsonl",
        [_meta("child-b", project_a, parent="parent-b")],
    )
    adapter = CodexAdapter(codex_home=codex_home)

    statuses = _status_map(adapter, project_a)
    assert statuses["parent-a"] == "member"
    assert statuses["child-a"] == "member"
    assert statuses["parent-b"] == "foreign"
    assert statuses["child-b"] == "foreign"


def test_deferred_child_is_reconsidered_when_parent_appears(tmp_path: Path) -> None:
    project_a, project_b, _ = _projects(tmp_path)
    codex_home = tmp_path / ".codex"
    sessions = codex_home / "sessions" / "2026" / "08" / "03"
    child = sessions / "rollout-child.jsonl"
    _write_rows(child, [_meta("child", project_b, parent="parent")])
    adapter = CodexAdapter(codex_home=codex_home)

    assert _status_map(adapter, project_a)["child"] == "deferred"
    child_mtime = child.stat().st_mtime_ns
    _write_rows(sessions / "rollout-parent.jsonl", [_meta("parent", project_a)])
    statuses = _status_map(adapter, project_a)
    assert statuses["parent"] == "member"
    assert statuses["child"] == "member"
    assert child.stat().st_mtime_ns == child_mtime


def test_duplicate_cycle_and_missing_origin_fail_closed(tmp_path: Path) -> None:
    project_a, _, _ = _projects(tmp_path)
    codex_home = tmp_path / ".codex"
    active = codex_home / "sessions" / "2026" / "08" / "03"
    archived = codex_home / "archived_sessions"
    _write_rows(active / "rollout-dup.jsonl", [_meta("duplicate", project_a)])
    _write_rows(archived / "rollout-dup.jsonl", [_meta("duplicate", tmp_path / "outside")])
    _write_rows(active / "rollout-cycle-a.jsonl", [_meta("cycle-a", project_a, parent="cycle-b")])
    _write_rows(active / "rollout-cycle-b.jsonl", [_meta("cycle-b", project_a, parent="cycle-a")])
    _write_rows(active / "rollout-malformed.jsonl", [_meta("bad-origin", None)])
    adapter = CodexAdapter(codex_home=codex_home)

    discovery = adapter.discover_transcripts(project_a)
    classified = [*discovery.sources, *discovery.classifications]
    by_id: dict[str, set[str]] = {}
    for source in classified:
        by_id.setdefault(str(source.session_id), set()).add(source.membership_status)
    assert by_id["duplicate"] == {"conflicting"}
    assert by_id["cycle-a"] == {"conflicting"}
    assert by_id["cycle-b"] == {"conflicting"}
    assert by_id["bad-origin"] == {"malformed"}


def test_equivalent_active_and_archived_copy_is_deduplicated(tmp_path: Path) -> None:
    project_a, _, _ = _projects(tmp_path)
    codex_home = tmp_path / ".codex"
    _write_rows(
        codex_home / "sessions" / "2026" / "08" / "03" / "rollout-same.jsonl",
        [_meta("same-session", project_a)],
    )
    _write_rows(
        codex_home / "archived_sessions" / "rollout-same.jsonl",
        [_meta("same-session", project_a)],
    )
    discovery = CodexAdapter(codex_home=codex_home).discover_transcripts(project_a)

    assert [source.session_id for source in discovery.sources] == ["same-session"]
    assert "archived_sessions" not in str(discovery.sources[0].path)
    redundant = [
        source
        for source in discovery.classifications
        if source.session_id == "same-session"
    ]
    assert len(redundant) == 1
    assert redundant[0].membership_status == "deferred"
    assert redundant[0].membership_reason == "duplicate_equivalent_source"


def test_later_metadata_cannot_repair_missing_first_origin(tmp_path: Path) -> None:
    project_a, _, _ = _projects(tmp_path)
    codex_home = tmp_path / ".codex"
    transcript = codex_home / "sessions" / "2026" / "08" / "03" / "rollout-bad.jsonl"
    _write_rows(
        transcript,
        [
            _meta("bad-first-origin", None),
            _meta("bad-first-origin", project_a),
            {"type": "turn_context", "payload": {"cwd": str(project_a)}},
        ],
    )
    adapter = CodexAdapter(codex_home=codex_home)

    discovery = adapter.discover_transcripts(project_a)
    classified = discovery.classifications[0]
    assert classified.membership_status == "malformed"
    assert classified.membership_reason == "origin_cwd_invalid"
    parsed = adapter.parse_transcript(transcript)
    assert parsed.initial_metadata_seen is True
    assert parsed.initial_cwd is None
    assert parsed.cwd == str(project_a)


def test_marker_files_custom_markers_and_symlinks_use_codex_root_semantics(
    tmp_path: Path,
) -> None:
    project_a, _, _ = _projects(tmp_path)
    codex_home = tmp_path / ".codex"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        'project_root_markers = [".git", ".openphysics", "workspace.marker"]\n',
        encoding="utf-8",
    )
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    (worktree / ".git").write_text("gitdir: ../repo/.git/worktrees/w\n", encoding="utf-8")
    nested = project_a / "nested"
    (nested / "subdir").mkdir(parents=True)
    (nested / "workspace.marker").write_text("", encoding="utf-8")
    linked = tmp_path / "project-a-link"
    linked.symlink_to(project_a, target_is_directory=True)
    sessions = codex_home / "sessions" / "2026" / "08" / "03"
    _write_rows(sessions / "rollout-worktree.jsonl", [_meta("worktree", worktree)])
    _write_rows(
        sessions / "rollout-nested.jsonl",
        [_meta("nested-custom-root", nested / "subdir")],
    )
    _write_rows(
        sessions / "rollout-symlink.jsonl",
        [_meta("symlink-root", linked)],
    )
    adapter = CodexAdapter(codex_home=codex_home)

    project_statuses = _status_map(adapter, project_a)
    assert project_statuses["nested-custom-root"] == "foreign"
    assert project_statuses["symlink-root"] == "member"
    assert _status_map(adapter, worktree)["worktree"] == "member"


def test_legacy_cursor_cannot_admit_a_foreign_source(tmp_path: Path) -> None:
    project_a, project_b, _ = _projects(tmp_path)
    codex_home = tmp_path / ".codex"
    transcript = codex_home / "sessions" / "2026" / "08" / "03" / "rollout-b.jsonl"
    _write_rows(transcript, [_meta("session-b", project_b)])
    stat = transcript.stat()
    legacy_cursor = {
        str(transcript): {
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "offset": stat.st_size,
            "pending_text": "foreign partial text",
        }
    }
    watcher = TranscriptWatcher(
        CodexAdapter(codex_home=codex_home),
        project_a,
        cursor_state=legacy_cursor,
    )

    result = watcher.poll()
    assert result.sessions == []
    assert watcher.observe_sessions() == []
    exported = watcher.export_state()
    assert exported["schema"] == 2
    assert exported["ownership_policy"] == 1
    assert exported["sources"] == {}
    assert "foreign partial text" not in json.dumps(exported)
    logged = json.dumps(read_log_records(ProjectPaths(project_a)))
    assert str(transcript) not in logged
    assert "session-b" not in logged


def test_observe_sessions_refreshes_a_changed_cached_source(tmp_path: Path) -> None:
    project_a, _, _ = _projects(tmp_path)
    codex_home = tmp_path / ".codex"
    transcript = (
        codex_home / "sessions" / "2026" / "08" / "03" / "rollout-a.jsonl"
    )
    _write_rows(transcript, [_meta("session-a", project_a)])
    watcher = TranscriptWatcher(CodexAdapter(codex_home=codex_home), project_a)

    assert watcher.observe_sessions()[0].turns == []
    with transcript.open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {
                    "timestamp": "2026-08-03T10:01:00Z",
                    "type": "event_msg",
                    "payload": {"type": "task_started", "turn_id": "turn-new"},
                }
            )
            + "\n"
        )

    refreshed = watcher.observe_sessions()

    assert [turn.turn_id for turn in refreshed[0].turns] == ["turn-new"]


def test_corrupt_versioned_cursor_entry_is_discarded(tmp_path: Path) -> None:
    project_a, _, _ = _projects(tmp_path)
    codex_home = tmp_path / ".codex"
    transcript = (
        codex_home / "sessions" / "2026" / "08" / "03" / "rollout-a.jsonl"
    )
    _write_rows(transcript, [_meta("session-a", project_a)])
    watcher = TranscriptWatcher(
        CodexAdapter(codex_home=codex_home),
        project_a,
        cursor_state={
            "schema": 2,
            "ownership_policy": 1,
            "sources": {
                str(transcript): {
                    "size": "not-an-integer",
                    "mtime_ns": 0,
                    "offset": 0,
                }
            },
        },
    )

    result = watcher.poll()

    assert [session.session_id for session in result.sessions] == ["session-a"]
    exported = watcher.export_state()["sources"][str(transcript)]
    assert isinstance(exported["size"], int)
    assert exported["session_id"] == "session-a"


def test_transcript_consent_gates_accepted_read_surfaces(tmp_path: Path) -> None:
    project_a, _, _ = _projects(tmp_path)
    service = BackendService(project_a)
    service.initialize_project()
    service.paths.update_config(
        lambda config: {
            **config,
            "integration": {
                **(config.get("integration") or {}),
                "transcript_reading": False,
            },
        }
    )

    class _Boom:
        def poll(self):
            raise RuntimeError("poll must not run when transcript reading is off")

        def observe_sessions(self):
            raise RuntimeError("observe must not run when transcript reading is off")

    service._transcripts = _Boom()

    assert service.list_sessions() == []
    assert service.list_session_turns("unobserved") == []
    assert service.list_session_delegations("unobserved") == []


def test_a_stored_session_now_classified_foreign_keeps_everything_stored(
    tmp_path: Path,
) -> None:
    """Discovery decides what is read, never what is kept: sessions an earlier
    release stored for this project and discovery now classifies `foreign`
    keep their rows, turns, delegations, change attribution and provenance,
    and nothing more is read from them."""
    project_a, project_b, _ = _projects(tmp_path)
    codex_home = tmp_path / ".codex"
    sessions = codex_home / "sessions" / "2026" / "08" / "03"
    pure_path = sessions / "rollout-foreign-pure.jsonl"
    mixed_path = sessions / "rollout-foreign-mixed.jsonl"
    _write_rows(pure_path, [_meta("foreign-pure", project_b)])
    _write_rows(mixed_path, [_meta("foreign-mixed", project_b)])

    service = BackendService(project_a)
    service.initialize_project()
    service.store.store_node(
        label="KEPT_NODE",
        description="attributed to a stored session",
        content="x",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="agent",
    )
    for session_id, transcript_path in (
        ("foreign-pure", pure_path),
        ("foreign-mixed", mixed_path),
    ):
        service.store.upsert_session_record(
            {
                "session_id": session_id,
                "session_kind": "subagent",
                "staffing_snapshot": [],
                "role_attribution": "calculator",
                "role_attribution_confidence": "probable",
                "provider": "codex",
                "model": "gpt-5.4",
                "transcript_path": str(transcript_path),
                "started_at": "2026-08-03T10:00:00Z",
            }
        )
    service.store.bind_main_session_role(
        session_id="foreign-mixed",
        role_set="orchestrator",
        started_at="2026-08-03T10:00:00Z",
    )
    service.store.upsert_turn_records(
        "foreign-pure",
        [
            {
                "turn_id": "foreign-turn",
                "turn_index": 0,
                "started_at": "2026-08-03T10:00:01Z",
                "tool_calls": 1,
                "openphysics_writes": 1,
            }
        ],
    )
    change = service.store.get_change_log(limit=1)[0]
    service.store.apply_change_attributions(
        [
            {
                "change_id": change.change_id,
                "status": "certain",
                "session_id": "foreign-pure",
                "turn_id": "foreign-turn",
                "explanation": "attributed while the session was the project's",
            }
        ]
    )
    service.store.record_provenance(
        label="KEPT_NODE",
        backend="mathematica",
        input_text="x",
        output_text="x",
        session_id="foreign-pure",
    )
    service.store.upsert_delegation_events(
        [
            {
                "delegation_event_id": "foreign-delegation",
                "provider": "codex",
                "parent_session_id": "foreign-pure",
                "child_session_id": "foreign-child-placeholder",
                "observed_at": "2026-08-03T10:00:02Z",
            }
        ]
    )
    stored_before = {
        row["session_id"]: row for row in service.store.list_sessions(limit=None)
    }

    adapter = CodexAdapter(codex_home=codex_home)
    service._provider = adapter
    service._transcripts = TranscriptWatcher(adapter, project_a, logger=service.logger)
    assert _status_map(adapter, project_a) == {
        "foreign-pure": "foreign",
        "foreign-mixed": "foreign",
    }
    late_path = sessions / "rollout-foreign-late.jsonl"

    for tick in range(3):
        summary = service.sync_transcripts()
        assert summary.get("sessions", 0) == 0, tick
        if tick == 0:
            # A session discovered foreign after its row was stored, within
            # the same daemon lifetime, is kept the same way.
            _write_rows(late_path, [_meta("foreign-late", project_b)])
            service.store.upsert_session_record(
                {
                    "session_id": "foreign-late",
                    "session_kind": "main",
                    "staffing_snapshot": [],
                    "provider": "codex",
                    "model": "gpt-5.4",
                    "transcript_path": str(late_path),
                    "started_at": "2026-08-03T11:00:00Z",
                }
            )

    stored = {row["session_id"]: row for row in service.store.list_sessions(limit=None)}
    assert set(stored) == {*stored_before, "foreign-late"}
    for session_id, row in stored_before.items():
        assert stored[session_id] == row, session_id
    assert stored["foreign-late"]["transcript_path"] == str(late_path)
    assert [turn["turn_id"] for turn in service.store.list_session_turns("foreign-pure")] == [
        "foreign-turn"
    ]
    assert [
        event["delegation_event_id"]
        for event in service.store.list_session_delegations("foreign-pure")
    ] == ["foreign-delegation"]
    kept_change = service.store.get_change_log(limit=1)[0]
    assert (kept_change.session_id, kept_change.turn_id, kept_change.attribution_status) == (
        "foreign-pure",
        "foreign-turn",
        "certain",
    )
    detail = service.store.get_node_full("KEPT_NODE")
    assert [record.session_id for record in detail.provenance] == ["foreign-pure"]
    assert service.paths.load_transcript_cursors()["sources"] == {}


def test_incomplete_discovery_never_cleans_stored_observations(tmp_path: Path) -> None:
    project_a, project_b, _ = _projects(tmp_path)
    codex_home = tmp_path / ".codex"
    transcript = codex_home / "sessions" / "2026" / "08" / "03" / "rollout-b.jsonl"
    _write_rows(transcript, [_meta("foreign-session", project_b)])
    service = BackendService(project_a)
    service.initialize_project()
    service.store.upsert_session_record(
        {
            "session_id": "foreign-session",
            "session_kind": "subagent",
            "staffing_snapshot": [],
            "provider": "codex",
            "model": "gpt-5.4",
            "transcript_path": str(transcript),
            "started_at": "2026-08-03T10:00:00Z",
        }
    )
    codex_home.mkdir(parents=True, exist_ok=True)
    (codex_home / "config.toml").write_text("project_root_markers = [\n", encoding="utf-8")
    adapter = CodexAdapter(codex_home=codex_home)
    service._provider = adapter
    service._transcripts = TranscriptWatcher(adapter, project_a, logger=service.logger)

    marker_check = next(
        check
        for check in adapter.readiness_checks(project_a)
        if check.id == "project_root_markers"
    )
    assert marker_check.status == "warning"
    assert "fails closed" in marker_check.message

    service.sync_transcripts()

    stored = {row["session_id"]: row for row in service.store.list_sessions(limit=20)}
    assert stored["foreign-session"]["transcript_path"] == str(transcript)
    assert service.list_sessions(limit=20) == []

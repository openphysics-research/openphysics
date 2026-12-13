"""`get_changes` carries the per-session burst hint over its returned rows.

`counts_by_session` counts attributed rows only — an unattributed row carries
no session and is not a burst signal — over the same post-limit rows the
groups summarize, so the render's header, groups, and session counts can
never disagree about the window.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def test_counts_by_session_covers_attributed_rows_only(project_root: Path) -> None:
    service = _service(project_root)
    for label in ("A", "B", "C"):
        service.store.target_create(label=label, deliverables=["d"])
    service.store.upsert_session_record(
        {"session_id": "sess-1", "session_kind": "main", "provider": "codex",
         "transcript_path": "/tmp/sess-1.jsonl", "staffing_snapshot": "[]"}
    )
    rows = service.store.get_change_log(limit=None)
    session_rows = [entry.change_id for entry in rows][:2]
    service.store.apply_change_attributions(
        [
            {"change_id": cid, "session_id": "sess-1",
             "status": "certain"}
            for cid in session_rows
        ]
    )

    result = service.get_changes()

    assert result["counts_by_session"] == {"sess-1": 2}
    attributed = [r for r in result["changes"] if r.get("session_id")]
    assert len(attributed) == 2


def test_counts_run_over_the_returned_window_not_the_whole_log(
    project_root: Path,
) -> None:
    service = _service(project_root)
    for label in ("A", "B"):
        service.store.target_create(label=label, deliverables=["d"])
    service.store.upsert_session_record(
        {"session_id": "sess-1", "session_kind": "main", "provider": "codex",
         "transcript_path": "/tmp/sess-1.jsonl", "staffing_snapshot": "[]"}
    )
    rows = service.store.get_change_log(limit=None)
    service.store.apply_change_attributions(
        [
            {"change_id": entry.change_id, "session_id": "sess-1", "status": "certain"}
            for entry in rows
        ]
    )

    result = service.get_changes(limit=1)

    assert len(result["changes"]) == 1
    # The same post-limit rows the groups summarize — never the whole log.
    assert result["counts_by_session"] == {"sess-1": 1}


def test_fully_unattributed_window_carries_no_session_counts(project_root: Path) -> None:
    service = _service(project_root)
    service.store.target_create(label="A", deliverables=["d"])

    result = service.get_changes()

    assert result["counts_by_session"] == {}

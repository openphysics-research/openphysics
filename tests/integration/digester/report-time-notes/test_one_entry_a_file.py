"""A report lists a written file once, however many records name it.

The write hook records every file-tool write, so a file written three times is
three records; the report's ``artifacts`` hold it once, by the first record.
Each write of a note keeps its own ``paper_notes`` row, the table being the
note's write history.
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from openphysics.hooks import log_write
from openphysics.logging import read_log_records
from openphysics.mcp import comm_tools
from openphysics.service import BackendService
from openphysics.store import ensure_project

from tests.conftest import compose_staffing


def _dispatch(backend: BackendService, session: str) -> dict:
    target = backend.store.target_create(label="Digest")
    brief = backend.store.upsert_communication(
        kind="brief", role_set="digester", target_id=target["id"],
        revision=target["revision"], round=0,
        payload={"success_criteria": ["digested"], "failure_modes": ["DO NOT guess"]},
    )
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id=session)
    return brief


def _write_report(backend: BackendService, brief: dict, session: str) -> str:
    pinned = backend.store.get_communication(brief["id"])["payload"]
    return comm_tools.write_report(
        backend,
        payload={
            "summary": "done",
            "success_criteria": [
                {"text": text, "checked": True} for text in pinned["resolved_success_criteria"]
            ],
            "failure_modes": [
                {"text": text, "checked": True} for text in pinned["resolved_failure_modes"]
            ],
        },
        subagent_session_id=session,
    )


def _report(backend: BackendService, brief: dict, session: str) -> list[dict]:
    _write_report(backend, brief, session)
    (report,) = [
        row for row in backend.store.list_communications(kind="report", limit=100)
        if row.get("brief_id") == brief["id"]
    ]
    return [entry for entry in report["payload"]["artifacts"] if entry["kind"] == "file"]


def _hook_write(monkeypatch: pytest.MonkeyPatch, project_root: Path, path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(json.dumps({
            "hook_event_name": "PostToolUse",
            "tool_name": "Write",
            "tool_input": {"file_path": str(path)},
            "agent_id": "digester",
            "session_id": "parent",
        })),
    )
    assert log_write.main(["--harness", "claude_code"]) == 0


def test_a_note_written_three_times_is_one_entry_and_keeps_three_rows(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "digester")
    paper = backend.store.upsert_paper_metadata(
        {"inspire_texkey": "Weinberg:1967tq", "title": "A Model of Leptons"}
    )
    monkeypatch.setenv("OPENPHYSICS_PROJECT_ROOT", str(project_root))
    brief = _dispatch(backend, "digester")
    note = f"literature/{paper['folder']}/digest.md"
    for body in ("first", "second", "third"):
        _hook_write(monkeypatch, project_root, project_root / note, body)
    assert len(backend.store.list_session_artifacts("digester")) == 3

    entries = _report(backend, brief, "digester")

    assert [entry["ref"] for entry in entries] == [note]
    assert [row["file_path"] for row in backend.store.list_paper_notes(limit=None)] == [
        note, note, note,
    ]


def test_records_of_one_file_in_several_spellings_are_one_entry_at_the_first(
    project_root: Path,
) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "digester")
    brief = _dispatch(backend, "digester")
    for relative in ("scratch/a.md", "scratch/b.md"):
        (project_root / relative).parent.mkdir(parents=True, exist_ok=True)
        (project_root / relative).write_text(relative, encoding="utf-8")
    for ref in (
        "scratch/a.md",
        str(project_root / "scratch" / "b.md"),
        str(project_root / "scratch" / "a.md"),
        "scratch/./a.md",
        "scratch/b.md",
    ):
        backend.store.record_session_artifact(
            subagent_session_id="digester", artifact_kind="file", artifact_ref=ref
        )

    entries = _report(backend, brief, "digester")

    assert [entry["ref"] for entry in entries] == ["scratch/a.md", "scratch/b.md"]
    assert all(entry["hash"] for entry in entries)
    assert backend.store.list_session_artifacts("digester") == []


def test_the_list_keeps_each_files_first_entry_and_hashes_it_once(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "digester")
    brief = _dispatch(backend, "digester")
    for relative in ("scratch/a.md", "scratch/b.md"):
        (project_root / relative).parent.mkdir(parents=True, exist_ok=True)
        (project_root / relative).write_text(relative, encoding="utf-8")
    for ref in ("scratch/a.md", "scratch/b.md", "scratch/a.md", "scratch/a.md"):
        backend.store.record_session_artifact(
            subagent_session_id="digester", artifact_kind="file", artifact_ref=ref
        )
    hashed: list[str] = []
    # The report's write hashes through the form that raises, so it can name
    # the reason a file cannot be read.
    checked_file_hash = comm_tools.product_hash.checked_file_hash

    def counted(path):
        hashed.append(Path(path).name)
        return checked_file_hash(path)

    monkeypatch.setattr(comm_tools.product_hash, "checked_file_hash", counted)

    entries = _report(backend, brief, "digester")

    assert [entry["ref"] for entry in entries] == ["scratch/a.md", "scratch/b.md"]
    assert sorted(name for name in hashed if name in {"a.md", "b.md"}) == ["a.md", "b.md"]


def test_a_dropped_file_is_noted_and_logged_once_however_many_records_name_it(
    project_root: Path,
) -> None:
    """A file recorded three times and gone at report time, and one recorded
    three times outside the project, are each one note in the response and
    one line in the log."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "digester")
    brief = _dispatch(backend, "digester")
    gone = "scratch/gone.md"
    outside = str(project_root.parent / "outside.md")
    (project_root.parent / "outside.md").write_text("x", encoding="utf-8")
    for ref in (gone, outside, gone, outside, gone, outside):
        backend.store.record_session_artifact(
            subagent_session_id="digester", artifact_kind="file", artifact_ref=ref
        )

    response = _write_report(backend, brief, "digester")

    assert response.count(repr(gone)) == 1
    assert response.count(repr(outside)) == 1
    dropped = [
        record["context"]
        for record in read_log_records(backend.store.paths)
        if record.get("event") == "artifact_dropped"
    ]
    assert [(line["index"], line["ref"]) for line in dropped] == [(1, gone), (2, outside)]
    assert backend.store.list_session_artifacts("digester") == []

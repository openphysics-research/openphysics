"""The report-time scan passes over what the process cannot read.

A catalogued paper folder that cannot be listed or searched, and a note or a
file in a dispatch's own directory that cannot be read, cannot be hashed or
judged: the report is written without them, and lists everything else it
would have listed.

Driven through the real MCP surface against a real store. Each test changes the
mode of a path under its own temporary directory and gives the mode back before
it ends; the modes mean nothing to the superuser and on Windows, where the tests
are skipped.
"""

from __future__ import annotations

import os
import stat
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import pytest


from openphysics.mcp import comm_tools
from openphysics.service import BackendService
from openphysics.store import ensure_project

from tests.conftest import compose_staffing


pytestmark = [
    pytest.mark.skipif(os.name == "nt", reason="POSIX file modes"),
    pytest.mark.skipif(
        hasattr(os, "geteuid") and os.geteuid() == 0,
        reason="the superuser reads every file whatever its mode",
    ),
]


def _backend(project_root: Path, *roles: str) -> BackendService:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, *roles)
    return backend


def _paper(backend: BackendService, texkey: str) -> dict:
    return backend.store.upsert_paper_metadata(
        {"inspire_texkey": texkey, "title": "A paper"}
    )


def _brief(backend: BackendService, target: dict, *, role_set: str, **payload) -> dict:
    return backend.store.upsert_communication(
        kind="brief",
        role_set=role_set,
        target_id=target["id"],
        revision=target["revision"],
        round=0,
        payload={
            "success_criteria": ["did the work"],
            "failure_modes": ["DO NOT overstate a source"],
            **payload,
        },
    )


def _covering(backend: BackendService, brief_id: str) -> dict:
    payload = backend.store.get_communication(brief_id)["payload"]
    return {
        "summary": "round done",
        "success_criteria": [
            {"text": text, "checked": True}
            for text in payload.get("resolved_success_criteria") or ["did the work"]
        ],
        "failure_modes": [
            {"text": text, "checked": True}
            for text in payload.get("resolved_failure_modes")
            or ["I DID NOT overstate a source"]
        ],
    }


def _write(project_root: Path, relative: str, body: str = "a note") -> Path:
    path = project_root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def _report(backend: BackendService, brief: dict, session: str) -> str:
    return comm_tools.write_report(
        backend,
        payload=_covering(backend, brief["id"]),
        subagent_session_id=session,
    )


def _reported_files(backend: BackendService, brief: dict) -> list[str]:
    (report,) = [
        row
        for row in backend.store.list_communications(kind="report", limit=1000)
        if row.get("brief_id") == brief["id"]
    ]
    return [
        entry["ref"]
        for entry in report["payload"].get("artifacts") or []
        if entry.get("kind") == "file"
    ]


@contextmanager
def _modes(*changes: tuple[Path, int]) -> Iterator[None]:
    """Give each path its mode for the block, and its own mode back after it."""
    kept = [(path, stat.S_IMODE(path.stat().st_mode)) for path, _ in changes]
    try:
        for path, mode in changes:
            path.chmod(mode)
        yield
    finally:
        for path, mode in reversed(kept):
            path.chmod(mode)


@pytest.mark.parametrize(
    "folder_mode", [0o000, 0o444], ids=["cannot-be-listed", "cannot-be-searched"]
)
def test_a_folder_and_a_note_the_process_cannot_read_are_passed_over(
    project_root: Path, folder_mode: int
) -> None:
    backend = _backend(project_root, "digester")
    good = _paper(backend, "Good:2000aa")
    closed = _paper(backend, "Closed:2001bb")
    target = backend.store.target_create(label="Digest")
    brief = _brief(backend, target, role_set="digester")
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="digester")
    note = f"literature/{good['folder']}/digest.md"
    _write(project_root, note)
    locked = _write(project_root, f"literature/{good['folder']}/locked.md")
    _write(project_root, f"literature/{closed['folder']}/digest.md")
    folder = project_root / "literature" / closed["folder"]

    with _modes((locked, 0o000), (folder, folder_mode)):
        text = _report(backend, brief, "digester")

    assert "Report written" in text
    assert _reported_files(backend, brief) == [note]
    assert [row["file_path"] for row in backend.store.list_paper_notes(limit=None)] == [
        note
    ]


def test_a_file_in_the_dispatchs_own_directory_it_cannot_read_is_passed_over(
    project_root: Path,
) -> None:
    backend = _backend(project_root, "writer")
    target = backend.store.target_create(label="Write the introduction")
    brief = _brief(backend, target, role_set="writer", write_up_directory="write-up")
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="writer")
    _write(project_root, "write-up/section-1.md", "the introduction")
    locked = _write(project_root, "write-up/section-2.md", "the setting")

    with _modes((locked, 0o000)):
        text = _report(backend, brief, "writer")

    assert "Report written" in text
    assert _reported_files(backend, brief) == ["write-up/section-1.md"]

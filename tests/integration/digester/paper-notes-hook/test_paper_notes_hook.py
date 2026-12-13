"""Digester paper-notes PostToolUse hook.

Invokes ``log_write.py`` as a subprocess with a Claude-Code-shaped
envelope simulating a Write to ``literature/<folder>/<note>.md``.
Assertions follow the contract in ``hooks-and-scripts.md`` §"v0.1 Hook
Registry":

- Enabled toggle + known folder → a ``paper_notes`` row appears.
- Disabled toggle → no row even when the path matches.
- Unknown folder → no row + a daemon-log diagnostic.
- Every invocation also records a ``session_artifact_records`` row.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


from openphysics.logging import read_log_records
from openphysics.store import ensure_project


def _seed_paper(store, *, folder: str = "weinberg-1973") -> int:
    import sqlite3

    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute(
            """
            INSERT INTO papers (
                inspire_texkey, folder, title, authors_json, abstract,
                publication_year, bibtex, tier, added_at, updated_at
            ) VALUES (
                'weinberg.1973', ?, 'Mixing Angle', '["Weinberg"]', '',
                1973, '', 1, '2026-04-01T00:00:00Z', '2026-04-01T00:00:00Z'
            )
            """,
            (folder,),
        )
        return int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def _enable_digester_notes(store) -> None:
    config = store.paths.load_config()
    config.setdefault("digester", {})["notes_enabled"] = True
    store.paths.save_config(config)


def _disable_digester_notes(store) -> None:
    config = store.paths.load_config()
    config.setdefault("digester", {})["notes_enabled"] = False
    store.paths.save_config(config)


def _envelope(file_path: str) -> dict:
    return {
        "hook_event_name": "PostToolUse",
        "tool_name": "Write",
        "tool_input": {"file_path": file_path},
        "agent_id": "agent-A",
        "session_id": "parent",
    }


def _invoke_hook(envelope: dict, project_root: Path) -> subprocess.CompletedProcess:
    env = {
        "PYTHONPATH": str(Path(__file__).resolve().parents[4] / "src"),
        "OPENPHYSICS_PROJECT_ROOT": str(project_root),
        "PATH": "/usr/bin:/bin",
    }
    return subprocess.run(
        [sys.executable, "-m", "openphysics.hooks.log_write", "--harness", "claude_code"],
        input=json.dumps(envelope),
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def test_paper_notes_hook_inserts_row_when_enabled_and_folder_known(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    paper_id = _seed_paper(store)
    _enable_digester_notes(store)

    rel = "literature/weinberg-1973/initial-read.md"
    (project_root / rel).parent.mkdir(parents=True, exist_ok=True)
    (project_root / rel).write_text("note", encoding="utf-8")

    result = _invoke_hook(_envelope(rel), project_root)
    assert result.returncode == 0, result.stderr

    notes = store.list_paper_notes(paper_id=paper_id)
    assert len(notes) == 1
    assert notes[0]["file_path"] == rel
    assert notes[0]["author_role"] == "digester"


def test_paper_notes_hook_skips_when_toggle_disabled(project_root: Path) -> None:
    store = ensure_project(project_root)
    paper_id = _seed_paper(store)
    _disable_digester_notes(store)

    rel = "literature/weinberg-1973/another.md"
    (project_root / rel).parent.mkdir(parents=True, exist_ok=True)
    (project_root / rel).write_text("note", encoding="utf-8")

    result = _invoke_hook(_envelope(rel), project_root)
    assert result.returncode == 0

    assert store.list_paper_notes(paper_id=paper_id) == []


def test_paper_notes_hook_skips_when_folder_unknown(project_root: Path) -> None:
    store = ensure_project(project_root)
    _seed_paper(store)
    _enable_digester_notes(store)

    rel = "literature/unknown-folder/foo.md"
    (project_root / rel).parent.mkdir(parents=True, exist_ok=True)
    (project_root / rel).write_text("note", encoding="utf-8")

    result = _invoke_hook(_envelope(rel), project_root)
    assert result.returncode == 0

    assert store.list_paper_notes() == []

    recs = read_log_records(store.paths)
    assert any(
        r.get("event") == "digester_paper_note_unknown_folder"
        and r.get("context", {}).get("folder") == "unknown-folder"
        for r in recs
    )


def test_paper_notes_hook_always_records_session_file_artifact(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)

    rel = "notes/derivation.md"
    (project_root / rel).parent.mkdir(parents=True, exist_ok=True)
    (project_root / rel).write_text("note", encoding="utf-8")

    result = _invoke_hook(_envelope(rel), project_root)
    assert result.returncode == 0

    assert [
        {"kind": row["kind"], "ref": row["ref"]}
        for row in store.list_session_artifacts("agent-A")
    ] == [{"kind": "file", "ref": rel}]

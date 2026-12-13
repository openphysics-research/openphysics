"""A Digester's note is recorded where it is, whichever tool wrote it.

The write hook sees only the harness's file tool, so a note landed through a
shell reaches the record through the report-time scan: for an author's report
whose role set holds the Digester, while ``digester.notes_enabled`` is on, the
scan covers ``literature/<folder>/<note>.md`` of the catalogued papers under the
write-up directory's two rules (modified at or after the brief's creation, not
listed by another target's author report). A note so listed that has no
``paper_notes`` row written since the brief's creation gets one once the
report's row is written.

Driven through the real MCP surface against a real store: the claims are about
what the report's artifact list holds, what the completion gate reads back and
what ``paper_notes`` holds.
"""

from __future__ import annotations

import io
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest


from openphysics.mcp import comm_tools
from openphysics.service import BackendService
from openphysics.store import ensure_project

from tests.conftest import compose_staffing


AUTHOR = "digester"
CRITIC = "digester-critic"


def _backend(project_root: Path, *roles: str) -> BackendService:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, *(roles or (AUTHOR,)))
    return backend


def _paper(backend: BackendService, texkey: str = "Weinberg:1967tq") -> dict:
    return backend.store.upsert_paper_metadata(
        {"inspire_texkey": texkey, "title": "A Model of Leptons"}
    )


def _set_notes(backend: BackendService, enabled: bool) -> None:
    config = backend.store.load_config()
    config.setdefault("digester", {})["notes_enabled"] = enabled
    backend.store.save_config(config)


def _brief(
    backend: BackendService, target: dict | None, *, role_set: str = AUTHOR,
    round_: int | None = 0,
) -> dict:
    return backend.store.upsert_communication(
        kind="brief",
        role_set=role_set,
        target_id=target["id"] if target else None,
        revision=target["revision"] if target else None,
        round=round_,
        payload={
            "success_criteria": ["digested the paper"],
            "failure_modes": ["DO NOT overstate a source"],
        },
    )


def _covering(backend: BackendService, brief_id: str, *, incomplete: bool = False) -> dict:
    payload = backend.store.get_communication(brief_id)["payload"]
    success = [
        {"text": text, "checked": True}
        for text in payload.get("resolved_success_criteria") or ["digested the paper"]
    ]
    if incomplete:
        success[0] = {**success[0], "checked": False, "reason": "left for the next round"}
    return {
        "summary": "round done",
        "success_criteria": success,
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


def _dispatch(backend: BackendService, brief: dict, session: str) -> None:
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id=session)


def _report(
    backend: BackendService, brief: dict, session: str, *, incomplete: bool = False
) -> str:
    return comm_tools.write_report(
        backend,
        payload=_covering(backend, brief["id"], incomplete=incomplete),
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


def _rows(backend: BackendService) -> list[dict]:
    return backend.store.list_paper_notes(limit=None)


def _brief_instant(brief: dict) -> float:
    moment = datetime.strptime(brief["created_at"], "%Y-%m-%dT%H:%M:%SZ")
    return moment.replace(tzinfo=timezone.utc).timestamp()


# ---- what the scan lists ----------------------------------------------------


def test_a_note_written_without_the_file_tool_is_a_product_of_the_report(
    project_root: Path,
) -> None:
    """No hook record: the note reached its folder through a shell."""
    backend = _backend(project_root)
    paper = _paper(backend)
    target = backend.store.target_create(label="Digest the model of leptons")
    brief = _brief(backend, target)
    _dispatch(backend, brief, "digester")
    note = f"literature/{paper['folder']}/digest.md"
    _write(project_root, note)
    _report(backend, brief, "digester")

    assert _reported_files(backend, brief) == [note]
    assert note in backend.unapproved_products(target["id"], CRITIC)


def test_a_note_older_than_the_brief_is_not_listed(project_root: Path) -> None:
    backend = _backend(project_root)
    paper = _paper(backend)
    target = backend.store.target_create(label="Digest")
    brief = _brief(backend, target)
    _dispatch(backend, brief, "digester")
    path = _write(project_root, f"literature/{paper['folder']}/earlier.md")
    before = _brief_instant(brief) - 3600
    os.utime(path, (before, before))
    _report(backend, brief, "digester")

    assert _reported_files(backend, brief) == []
    assert _rows(backend) == []


def test_a_note_another_targets_report_lists_is_not_listed(project_root: Path) -> None:
    """Two Digester loops on one paper: the note goes to the loop that reports
    first, as a section of the shared write-up directory does."""
    backend = _backend(project_root)
    paper = _paper(backend)
    note = f"literature/{paper['folder']}/digest.md"
    first = backend.store.target_create(label="First digest")
    first_brief = _brief(backend, first)
    _dispatch(backend, first_brief, "digester-1")
    _write(project_root, note, "first")
    _report(backend, first_brief, "digester-1")
    second = backend.store.target_create(label="Second digest")
    second_brief = _brief(backend, second)
    _dispatch(backend, second_brief, "digester-2")
    _write(project_root, note, "second")
    _report(backend, second_brief, "digester-2")

    assert _reported_files(backend, first_brief) == [note]
    assert _reported_files(backend, second_brief) == []


@pytest.mark.parametrize(
    "relative",
    [
        "literature/{folder}/source/main.md",
        "literature/{folder}/cite.bib",
        "literature/no-such-paper/digest.md",
        "literature/digest.md",
    ],
    ids=["under-source", "not-markdown", "folder-of-no-paper", "no-folder"],
)
def test_a_file_that_is_no_note_of_a_catalogued_paper_is_not_listed(
    project_root: Path, relative: str
) -> None:
    backend = _backend(project_root)
    paper = _paper(backend)
    target = backend.store.target_create(label="Digest")
    brief = _brief(backend, target)
    _dispatch(backend, brief, "digester")
    _write(project_root, relative.format(folder=paper["folder"]))
    _report(backend, brief, "digester")

    assert _reported_files(backend, brief) == []
    assert _rows(backend) == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
def test_a_note_that_is_a_link_is_not_listed(project_root: Path) -> None:
    backend = _backend(project_root)
    paper = _paper(backend)
    target = backend.store.target_create(label="Digest")
    brief = _brief(backend, target)
    _dispatch(backend, brief, "digester")
    real = _write(project_root, "scratch/digest.md")
    link = project_root / "literature" / paper["folder"] / "digest.md"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(real)
    _report(backend, brief, "digester")

    assert _reported_files(backend, brief) == []
    assert _rows(backend) == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
def test_a_catalogued_folder_that_is_a_link_is_not_listed(project_root: Path) -> None:
    backend = _backend(project_root)
    paper = _paper(backend)
    target = backend.store.target_create(label="Digest")
    brief = _brief(backend, target)
    _dispatch(backend, brief, "digester")
    elsewhere = project_root / "scratch" / "notes"
    _write(project_root, "scratch/notes/digest.md")
    folder = project_root / "literature" / paper["folder"]
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.symlink_to(elsewhere, target_is_directory=True)
    _report(backend, brief, "digester")

    assert _reported_files(backend, brief) == []
    assert _rows(backend) == []


# ---- when the scan covers notes ---------------------------------------------


def test_with_notes_off_no_note_is_listed(project_root: Path) -> None:
    backend = _backend(project_root)
    paper = _paper(backend)
    _set_notes(backend, False)
    target = backend.store.target_create(label="Digest")
    brief = _brief(backend, target)
    _dispatch(backend, brief, "digester")
    _write(project_root, f"literature/{paper['folder']}/digest.md")
    _report(backend, brief, "digester")

    assert _reported_files(backend, brief) == []
    assert _rows(backend) == []


def test_a_role_set_without_the_digester_lists_no_note(project_root: Path) -> None:
    backend = _backend(project_root, AUTHOR, "calculator")
    paper = _paper(backend)
    target = backend.store.target_create(label="Compute")
    brief = _brief(backend, target, role_set="calculator")
    _dispatch(backend, brief, "calculator")
    _write(project_root, f"literature/{paper['folder']}/digest.md")
    _report(backend, brief, "calculator")

    assert _reported_files(backend, brief) == []
    assert _rows(backend) == []


def test_a_digester_critics_report_lists_no_note(project_root: Path) -> None:
    """A critic's report carries no products, so it runs no scan."""
    backend = _backend(project_root)
    paper = _paper(backend)
    target = backend.store.target_create(label="Digest")
    brief = _brief(backend, target, role_set=CRITIC)
    _dispatch(backend, brief, "critic")
    _write(project_root, f"literature/{paper['folder']}/digest.md")
    _report(backend, brief, "critic", incomplete=True)

    assert _reported_files(backend, brief) == []
    assert _rows(backend) == []


def test_which_reports_cover_notes(project_root: Path) -> None:
    """An author's report whose role set holds the Digester, while notes are
    on; a role-set key that does not resolve covers none."""
    backend = _backend(project_root, AUTHOR, "calculator")

    def covers(role_set: str) -> bool:
        return comm_tools._report_covers_notes(backend, {"role_set": role_set})

    assert covers(AUTHOR) is True
    assert covers(CRITIC) is False
    assert covers("calculator") is False
    assert covers("no-such-role-set") is False
    _set_notes(backend, False)
    assert covers(AUTHOR) is False


# ---- the index ----------------------------------------------------------------


def test_the_note_gets_one_row_with_the_briefs_target(project_root: Path) -> None:
    backend = _backend(project_root)
    paper = _paper(backend)
    target = backend.store.target_create(label="Digest")
    brief = _brief(backend, target)
    _dispatch(backend, brief, "digester")
    note = f"literature/{paper['folder']}/digest.md"
    _write(project_root, note)
    _report(backend, brief, "digester")

    (row,) = _rows(backend)
    assert row["file_path"] == note
    assert row["paper_id"] == paper["paper_id"]
    assert row["author_role"] == "digester"
    assert row["target_id"] == target["id"]


def test_a_targetless_digest_gets_a_row_with_no_target(project_root: Path) -> None:
    backend = _backend(project_root)
    paper = _paper(backend)
    brief = _brief(backend, None, round_=None)
    _dispatch(backend, brief, "digester")
    note = f"literature/{paper['folder']}/digest.md"
    _write(project_root, note)
    _report(backend, brief, "digester")

    assert _reported_files(backend, brief) == [note]
    (row,) = _rows(backend)
    assert (row["file_path"], row["target_id"]) == (note, None)


def test_a_refused_report_then_a_good_one_leave_one_row(project_root: Path) -> None:
    backend = _backend(project_root)
    paper = _paper(backend)
    target = backend.store.target_create(label="Digest")
    brief = _brief(backend, target)
    _dispatch(backend, brief, "digester")
    _write(project_root, f"literature/{paper['folder']}/digest.md")
    refused = comm_tools.write_report(
        backend,
        payload={**_covering(backend, brief["id"]), "success_criteria": []},
        subagent_session_id="digester",
    )
    assert "rejected" in refused
    assert _rows(backend) == []
    _report(backend, brief, "digester")

    assert len(_rows(backend)) == 1


def test_the_same_report_twice_leaves_one_row(project_root: Path) -> None:
    backend = _backend(project_root)
    paper = _paper(backend)
    target = backend.store.target_create(label="Digest")
    brief = _brief(backend, target)
    _dispatch(backend, brief, "digester")
    note = f"literature/{paper['folder']}/digest.md"
    _write(project_root, note)
    _report(backend, brief, "digester")
    _report(backend, brief, "digester")

    assert _reported_files(backend, brief) == [note]
    assert len(_rows(backend)) == 1


def test_a_note_the_hook_indexed_has_one_row(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The harness's file tool wrote the note: the write hook recorded it and
    wrote its row, and the report adds none."""
    from openphysics.hooks import log_write

    backend = _backend(project_root)
    paper = _paper(backend)
    target = backend.store.target_create(label="Digest")
    brief = _brief(backend, target)
    _dispatch(backend, brief, "digester")
    note = f"literature/{paper['folder']}/digest.md"
    absolute = _write(project_root, note)
    monkeypatch.setenv("OPENPHYSICS_PROJECT_ROOT", str(project_root))
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(
            json.dumps({
                "hook_event_name": "PostToolUse",
                "tool_name": "Write",
                "tool_input": {"file_path": str(absolute)},
                "agent_id": "digester",
                "session_id": "parent",
            })
        ),
    )
    assert log_write.main(["--harness", "claude_code"]) == 0
    assert len(_rows(backend)) == 1
    _report(backend, brief, "digester")

    assert _reported_files(backend, brief) == [note]
    (row,) = _rows(backend)
    assert row["target_id"] is None


def test_a_note_rewritten_in_a_later_round_gets_that_rounds_row(
    project_root: Path,
) -> None:
    backend = _backend(project_root)
    paper = _paper(backend)
    target = backend.store.target_create(label="Digest")
    note = f"literature/{paper['folder']}/digest.md"
    first = _brief(backend, target, round_=0)
    _dispatch(backend, first, "digester-0")
    _write(project_root, note, "first reading")
    _report(backend, first, "digester-0")
    # Round 0's row an hour before round 1's brief: the two instants apart.
    with sqlite3.connect(backend.store.paths.db_path) as conn:
        conn.execute(
            "UPDATE paper_notes SET created_at = ?, updated_at = ?",
            ("2000-01-01T00:00:00Z", "2000-01-01T00:00:00Z"),
        )
    second = _brief(backend, target, round_=1)
    _dispatch(backend, second, "digester-1")
    _write(project_root, note, "second reading")
    _report(backend, second, "digester-1")

    assert _reported_files(backend, second) == [note]
    rows = _rows(backend)
    assert [row["file_path"] for row in rows] == [note, note]
    assert rows[1]["created_at"] >= second["created_at"]


def test_the_index_failing_leaves_the_report_written_with_its_artifacts(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The index's failure never reaches the caller: the report is written with
    every artifact the session's records and the scan held, the failure is
    logged, and a retried report indexes the note."""
    from openphysics.logging import read_log_records

    backend = _backend(project_root)
    paper = _paper(backend)
    target = backend.store.target_create(label="Digest")
    brief = _brief(backend, target)
    _dispatch(backend, brief, "digester")
    note = f"literature/{paper['folder']}/digest.md"
    _write(project_root, note)
    aside = "scratch/aside.md"
    _write(project_root, aside)
    backend.store.record_session_artifact(
        subagent_session_id="digester", artifact_kind="file", artifact_ref=aside
    )

    def fail(**_kwargs):
        raise RuntimeError("index unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(backend.store, "paper_note_recorded_since", fail)
        text = _report(backend, brief, "digester")
    assert "rejected" not in text
    assert sorted(_reported_files(backend, brief)) == sorted([aside, note])
    assert _rows(backend) == []
    assert any(
        record.get("event") == "paper_note_index_failed"
        for record in read_log_records(backend.store.paths)
    )

    _report(backend, brief, "digester")
    assert note in _reported_files(backend, brief)
    assert len(_rows(backend)) == 1


def test_a_note_that_cannot_be_indexed_leaves_the_others_indexed(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each note is indexed on its own: the one that fails is logged with its
    path, and the note after it gets its row."""
    from openphysics.logging import read_log_records

    backend = _backend(project_root)
    first = _paper(backend, "Alpha:2000aa")
    second = _paper(backend, "Beta:2001bb")
    target = backend.store.target_create(label="Digest")
    brief = _brief(backend, target)
    _dispatch(backend, brief, "digester")
    failing = f"literature/{first['folder']}/digest.md"
    indexed = f"literature/{second['folder']}/digest.md"
    _write(project_root, failing)
    _write(project_root, indexed)
    insert = backend.store.insert_paper_note

    def insert_or_fail(**kwargs):
        if kwargs["file_path"] == failing:
            raise RuntimeError("index unavailable")
        return insert(**kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(backend.store, "insert_paper_note", insert_or_fail)
        text = _report(backend, brief, "digester")

    assert "rejected" not in text
    assert _reported_files(backend, brief) == [failing, indexed]
    assert [row["file_path"] for row in _rows(backend)] == [indexed]
    assert [
        record["context"]["file_path"]
        for record in read_log_records(backend.store.paths)
        if record.get("event") == "paper_note_index_failed"
    ] == [failing]


def test_a_brief_whose_creation_time_cannot_be_read_scans_no_note(
    project_root: Path,
) -> None:
    """The index gives no note a row under such a brief, so the scan lists
    none; the write-up directory is still listed with no mtime test."""
    backend = _backend(project_root)
    paper = _paper(backend)
    _write(project_root, f"literature/{paper['folder']}/digest.md")
    _write(project_root, "write-up/section-1.md")
    brief = {
        "role_set": AUTHOR,
        "target_id": None,
        "created_at": "not a time",
        "payload": {"write_up_directory": "write-up"},
    }

    scanned = comm_tools._scan_dispatch_files(
        brief,
        backend,
        recorded=set(),
        note_folders=comm_tools._catalogued_note_folders(backend),
    )

    assert [entry["ref"] for entry in scanned] == ["write-up/section-1.md"]


def test_the_index_follows_the_reports_row(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A report whose row cannot be written indexes nothing; its retry does."""
    backend = _backend(project_root)
    paper = _paper(backend)
    target = backend.store.target_create(label="Digest")
    brief = _brief(backend, target)
    _dispatch(backend, brief, "digester")
    _write(project_root, f"literature/{paper['folder']}/digest.md")

    def fail(**_kwargs):
        raise RuntimeError("the report's row cannot be written")

    with monkeypatch.context() as patch:
        patch.setattr(backend.store, "upsert_communication", fail)
        with pytest.raises(RuntimeError):
            _report(backend, brief, "digester")
    assert _rows(backend) == []

    _report(backend, brief, "digester")
    assert len(_rows(backend)) == 1


def test_a_report_refused_at_its_artifacts_writes_no_row(project_root: Path) -> None:
    """The refusal comes after the scan has listed the note."""
    backend = _backend(project_root)
    paper = _paper(backend)
    target = backend.store.target_create(label="Digest")
    brief = _brief(backend, target)
    _dispatch(backend, brief, "digester")
    _write(project_root, f"literature/{paper['folder']}/digest.md")
    backend.store.record_session_artifact(
        subagent_session_id="digester",
        artifact_kind="prenode",
        artifact_ref="no-such-prenode",
    )

    text = _report(backend, brief, "digester")

    assert "rejected" in text
    assert _rows(backend) == []


def test_each_row_names_its_own_paper(project_root: Path) -> None:
    backend = _backend(project_root)
    _paper(backend, "First:2000aa")
    second = _paper(backend, "Second:2001bb")
    third = _paper(backend, "Third:2002cc")
    target = backend.store.target_create(label="Digest")
    brief = _brief(backend, target)
    _dispatch(backend, brief, "digester")
    two = f"literature/{second['folder']}/two.md"
    three = f"literature/{third['folder']}/three.md"
    _write(project_root, two)
    _write(project_root, three)
    _report(backend, brief, "digester")

    assert {row["file_path"]: row["paper_id"] for row in _rows(backend)} == {
        two: second["paper_id"],
        three: third["paper_id"],
    }


def test_a_recorded_note_of_a_folder_of_no_paper_is_passed_over(
    project_root: Path,
) -> None:
    """The hook recorded it and wrote no row; the index passes over it too, with
    nothing logged, and indexes the note after it."""
    from openphysics.logging import read_log_records

    backend = _backend(project_root)
    paper = _paper(backend)
    target = backend.store.target_create(label="Digest")
    brief = _brief(backend, target)
    _dispatch(backend, brief, "digester")
    stray = _write(project_root, "literature/no-such-paper/stray.md")
    backend.store.record_session_artifact(
        subagent_session_id="digester", artifact_kind="file", artifact_ref=str(stray)
    )
    note = f"literature/{paper['folder']}/digest.md"
    _write(project_root, note)
    _report(backend, brief, "digester")

    assert _reported_files(backend, brief) == ["literature/no-such-paper/stray.md", note]
    assert [row["file_path"] for row in _rows(backend)] == [note]
    assert not any(
        record.get("event") == "paper_note_index_failed"
        for record in read_log_records(backend.store.paths)
    )


def test_a_recorded_file_of_a_paper_folder_that_is_no_note_gets_no_row(
    project_root: Path,
) -> None:
    backend = _backend(project_root)
    paper = _paper(backend)
    target = backend.store.target_create(label="Digest")
    brief = _brief(backend, target)
    _dispatch(backend, brief, "digester")
    for relative in (
        f"literature/{paper['folder']}/cite.bib",
        f"literature/{paper['folder']}/source/main.md",
    ):
        backend.store.record_session_artifact(
            subagent_session_id="digester",
            artifact_kind="file",
            artifact_ref=str(_write(project_root, relative)),
        )
    _report(backend, brief, "digester")

    assert len(_reported_files(backend, brief)) == 2
    assert _rows(backend) == []


@pytest.mark.parametrize(
    ("path", "folder"),
    [
        ("literature/Weinberg_1967tq/digest.md", "Weinberg_1967tq"),
        ("literature/Weinberg_1967tq/source/main.md", None),
        ("literature/Weinberg_1967tq/cite.bib", None),
        ("literature/Weinberg_1967tq/digest.mdx", None),
        ("literature/Weinberg_1967tq/.md", None),
        ("literature/digest.md", None),
        ("write-up/Weinberg_1967tq/digest.md", None),
    ],
)
def test_the_note_pattern_takes_one_level_and_markdown_alone(
    path: str, folder: str | None
) -> None:
    from openphysics.common import LITERATURE_NOTE_PATTERN

    match = LITERATURE_NOTE_PATTERN.match(path)

    assert (match.group(1) if match else None) == folder


def test_a_composed_role_set_that_holds_the_digester_covers_notes(
    project_root: Path,
) -> None:
    """``calculator--digester`` lists and indexes the note as the Digester does;
    its composed Critic's report lists none."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    backend.update_staff_setting([
        {"uid": "test-main", "slot": "main", "enabled": True, "roles": ["orchestrator"]},
        {"uid": "test-sub-composed", "slot": "subagent", "enabled": True,
         "roles": ["calculator", "digester"]},
    ])
    backend.compose_skills()
    author, critic = "calculator--digester", "calculator-critic--digester-critic"
    paper = _paper(backend)
    target = backend.store.target_create(label="Digest and compute")
    brief = _brief(backend, target, role_set=author)
    _dispatch(backend, brief, "author")
    note = f"literature/{paper['folder']}/digest.md"
    _write(project_root, note)
    _report(backend, brief, "author")

    assert comm_tools._report_covers_notes(backend, {"role_set": author}) is True
    assert _reported_files(backend, brief) == [note]
    (row,) = _rows(backend)
    assert (row["file_path"], row["author_role"], row["target_id"]) == (
        note, "digester", target["id"],
    )

    critic_brief = _brief(backend, target, role_set=critic)
    _dispatch(backend, critic_brief, "critic")
    _write(project_root, f"literature/{paper['folder']}/review.md")
    _report(backend, critic_brief, "critic", incomplete=True)

    assert _reported_files(backend, critic_brief) == []
    assert len(_rows(backend)) == 1


# ---- the Digester's fragment --------------------------------------------------


_NOTES_TEXT = (
    "Review-shaped paper digests, each a file `literature/<folder>/<note>.md` "
    "written with your harness's file tool rather than through a shell "
    "(OpenPhysics records it as a `paper_notes` row and as a product of your "
    "report): a self-contained account, readable without the paper, of what the "
    "source claims, what it actually does, and what its argument establishes."
)


@pytest.mark.parametrize("harness", ["claude_code", "codex", "opencode"])
def test_the_digesters_bundle_sends_its_notes_through_the_harnesss_file_tool(
    harness: str,
) -> None:
    """The deliverable asks for the harness's file tool, whose record is the
    note's own, and names no harness's tool: it reads the same on every one."""
    from openphysics.skills import (
        ComposeState,
        compose_instruction_bundles,
        load_builtin_source_library,
    )

    result = compose_instruction_bundles(
        load_builtin_source_library(),
        [
            {"uid": "main", "slot": "main", "enabled": True, "roles": ["orchestrator"],
             "model": None, "effort": None},
            {"uid": "sub-digester", "slot": "subagent", "enabled": True,
             "roles": ["digester"], "model": None, "effort": None},
        ],
        {"literature": {"enabled": True}},
        compose_state=ComposeState(
            state={"state.digester_notes_enabled": True, "state.harness": harness}
        ),
    )
    (bundle,) = [
        bundle
        for bundle in result.bundles
        if bundle.bundle_kind == "staff" and bundle.role_id == "digester"
    ]

    assert _NOTES_TEXT in bundle.body
    assert "Write tool" not in bundle.body

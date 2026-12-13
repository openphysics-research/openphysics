"""Two loops at work at once, in the places every loop writes.

The report-time scan covers the note folders for a Digester's report and the
write-up directory for a Writer's, places every loop of that role writes. There
a file is passed over that the file tool of a dispatch on another brief
recorded, while that dispatch is at work (bound, not ended) and has not
reported. A file no tool recorded goes to the loop that reports first, as
before. Driven through the real MCP surface against a real store; the file
tool's records are written as the write hook writes them, an absolute path
under the calling session.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from openphysics.logging import read_log_records
from openphysics.mcp import comm_tools
from openphysics.service import BackendService
from openphysics.store import ensure_project
from openphysics.workflow.transitions import (
    draft_to_ready,
    inflight_to_ready,
    queued_to_inflight,
    ready_to_queued,
)

from tests.conftest import compose_staffing


DIGESTER, DIGESTER_CRITIC = "digester", "digester-critic"
WRITER, WRITER_CRITIC = "writer", "writer-critic"


@pytest.fixture()
def backend(project_root: Path) -> BackendService:
    ensure_project(project_root)
    service = BackendService(project_root, process="mcp")
    compose_staffing(service, DIGESTER, WRITER, "calculator")
    return service


def _paper(backend: BackendService, texkey: str) -> dict:
    return backend.store.upsert_paper_metadata({"inspire_texkey": texkey, "title": texkey})


def _loop(
    backend: BackendService, label: str, session: str, *, role_set: str = DIGESTER,
    payload: dict | None = None,
) -> tuple[dict, dict]:
    """A target, its round-0 brief, and the dispatch bound to it."""
    target = backend.store.target_create(label=label)
    brief = backend.store.upsert_communication(
        kind="brief",
        role_set=role_set,
        target_id=target["id"],
        revision=target["revision"],
        round=0,
        payload={
            "success_criteria": ["did the work"],
            "failure_modes": ["DO NOT overstate a source"],
            **(payload or {}),
        },
    )
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id=session)
    return target, brief


def _write(root: Path, relative: str, body: str = "text") -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def _file_tool(backend: BackendService, session: str, path: Path, kind: str = "file") -> None:
    """What the write hook records for one file-tool write."""
    backend.store.record_session_artifact(
        subagent_session_id=session, artifact_kind=kind, artifact_ref=str(path)
    )


def _report(backend: BackendService, brief: dict, session: str) -> str:
    payload = backend.store.get_communication(brief["id"])["payload"]
    return comm_tools.write_report(
        backend,
        payload={
            "summary": "round done",
            "success_criteria": [
                {"text": text, "checked": True}
                for text in payload["resolved_success_criteria"]
            ],
            "failure_modes": [
                {"text": text, "checked": True}
                for text in payload["resolved_failure_modes"]
            ],
        },
        subagent_session_id=session,
    )


def _files(backend: BackendService, brief: dict) -> list[str]:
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


def _two_notes(backend: BackendService) -> tuple[str, str]:
    first = _paper(backend, "Alpha:2000aa")
    second = _paper(backend, "Beta:2001bb")
    return (
        f"literature/{first['folder']}/digest.md",
        f"literature/{second['folder']}/digest.md",
    )


# ---- a file the other loop's file tool recorded --------------------------------


def test_each_digester_loop_lists_its_own_note_and_its_critic_judges_it(
    backend: BackendService, project_root: Path
) -> None:
    one, two = _two_notes(backend)
    first_target, first = _loop(backend, "First digest", "digester-1")
    second_target, second = _loop(backend, "Second digest", "digester-2")
    _file_tool(backend, "digester-1", _write(project_root, one))
    _file_tool(backend, "digester-2", _write(project_root, two))

    _report(backend, first, "digester-1")
    _report(backend, second, "digester-2")

    assert _files(backend, first) == [one]
    assert _files(backend, second) == [two]
    assert two not in backend.unapproved_products(first_target["id"], DIGESTER_CRITIC)
    assert one in backend.unapproved_products(first_target["id"], DIGESTER_CRITIC)
    assert two in backend.unapproved_products(second_target["id"], DIGESTER_CRITIC)
    assert one not in backend.unapproved_products(second_target["id"], DIGESTER_CRITIC)


def test_each_writer_loop_lists_its_own_section(
    backend: BackendService, project_root: Path
) -> None:
    shared = {"write_up_directory": "write-up"}
    first_target, first = _loop(backend, "Section one", "writer-1", role_set=WRITER, payload=shared)
    second_target, second = _loop(backend, "Section two", "writer-2", role_set=WRITER, payload=shared)
    _file_tool(backend, "writer-1", _write(project_root, "write-up/one.md"))
    _file_tool(backend, "writer-2", _write(project_root, "write-up/two.md"))

    _report(backend, first, "writer-1")
    _report(backend, second, "writer-2")

    assert _files(backend, first) == ["write-up/one.md"]
    assert _files(backend, second) == ["write-up/two.md"]
    first_owed = backend.unapproved_products(first_target["id"], WRITER_CRITIC)
    second_owed = backend.unapproved_products(second_target["id"], WRITER_CRITIC)
    assert "write-up/one.md" in first_owed and "write-up/two.md" not in first_owed
    assert "write-up/two.md" in second_owed and "write-up/one.md" not in second_owed


def test_a_file_passed_over_for_a_peer_is_logged_with_the_peers_session(
    backend: BackendService, project_root: Path
) -> None:
    _one, two = _two_notes(backend)
    _target, first = _loop(backend, "First digest", "digester-1")
    _loop(backend, "Second digest", "digester-2")
    _file_tool(backend, "digester-2", _write(project_root, two))

    _report(backend, first, "digester-1")

    lines = [
        record
        for record in read_log_records(backend.store.paths)
        if record.get("event") == "artifact_passed_over_for_peer"
    ]
    assert [(line["context"]["ref"], line["context"]["peer_session_id"]) for line in lines] == [
        (two, "digester-2")
    ]
    assert lines[0]["context"]["brief_id"] == first["id"]


def test_one_log_line_a_file_passed_over_and_none_for_a_file_listed(
    backend: BackendService, project_root: Path
) -> None:
    one, two = _two_notes(backend)
    _t1, first = _loop(backend, "First digest", "digester-1")
    _loop(backend, "Second digest", "digester-2")
    _file_tool(backend, "digester-2", _write(project_root, one))
    _write(project_root, two)

    _report(backend, first, "digester-1")

    assert _files(backend, first) == [two]
    assert [
        (record["context"]["ref"], record["context"]["peer_session_id"])
        for record in read_log_records(backend.store.paths)
        if record.get("event") == "artifact_passed_over_for_peer"
    ] == [(one, "digester-2")]


def test_a_report_that_passes_nothing_over_writes_no_such_line(
    backend: BackendService, project_root: Path
) -> None:
    one, two = _two_notes(backend)
    _t1, first = _loop(backend, "First digest", "digester-1")
    _loop(backend, "Second digest", "digester-2")
    _file_tool(backend, "digester-1", _write(project_root, one))
    _write(project_root, two)

    _report(backend, first, "digester-1")

    assert _files(backend, first) == [one, two]
    assert not any(
        record.get("event") == "artifact_passed_over_for_peer"
        for record in read_log_records(backend.store.paths)
    )


def test_a_critic_at_work_on_another_brief_shields_the_file_its_file_tool_recorded(
    backend: BackendService, project_root: Path
) -> None:
    one, _two = _two_notes(backend)
    _t1, first = _loop(backend, "First digest", "digester-1")
    _loop(backend, "Second digest", "critic-2", role_set=DIGESTER_CRITIC)
    _file_tool(backend, "critic-2", _write(project_root, one))

    _report(backend, first, "digester-1")

    assert _files(backend, first) == []


def test_of_two_peers_recording_a_file_the_log_names_the_first(
    backend: BackendService, project_root: Path
) -> None:
    one, _two = _two_notes(backend)
    _t1, first = _loop(backend, "First digest", "digester-1")
    _loop(backend, "Second digest", "digester-2")
    _loop(backend, "Third digest", "digester-3")
    path = _write(project_root, one)
    _file_tool(backend, "digester-2", path)
    _file_tool(backend, "digester-3", path)
    _file_tool(backend, "digester-3", Path(one))

    _report(backend, first, "digester-1")

    assert _files(backend, first) == []
    assert [
        record["context"]["peer_session_id"]
        for record in read_log_records(backend.store.paths)
        if record.get("event") == "artifact_passed_over_for_peer"
    ] == ["digester-2"]


def test_a_peers_records_of_one_file_are_resolved_once(
    backend: BackendService, project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each spelling a peer recorded is made project-relative once, against
    the project's root resolved once, however many records repeat it."""
    one, _two = _two_notes(backend)
    _t1, first = _loop(backend, "First digest", "digester-1")
    _loop(backend, "Second digest", "digester-2")
    path = _write(project_root, one)
    for _ in range(200):
        _file_tool(backend, "digester-2", path)
    _file_tool(backend, "digester-2", Path(one))
    brief = backend.store.get_communication(first["id"])
    resolved: list[str] = []
    realpath = os.path.realpath

    def counted(candidate, *args, **kwargs):
        resolved.append(os.fspath(candidate))
        return realpath(candidate, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os.path, "realpath", counted)
        peers = comm_tools._peer_file_records(backend, backend.paths.root, brief)

    assert peers == {one: "digester-2"}
    assert resolved == [str(backend.paths.root), str(path), str(path)]


def test_a_file_both_loops_wrote_with_the_file_tool_is_listed_by_both(
    backend: BackendService, project_root: Path
) -> None:
    one, _two = _two_notes(backend)
    _t1, first = _loop(backend, "First digest", "digester-1")
    _t2, second = _loop(backend, "Second digest", "digester-2")
    path = _write(project_root, one)
    _file_tool(backend, "digester-1", path)
    _file_tool(backend, "digester-2", path)

    _report(backend, first, "digester-1")
    _report(backend, second, "digester-2")

    assert _files(backend, first) == [one]
    assert _files(backend, second) == [one]


# ---- what shields nothing ------------------------------------------------------


def test_a_note_no_tool_recorded_goes_to_the_first_loop_to_report(
    backend: BackendService, project_root: Path
) -> None:
    one, _two = _two_notes(backend)
    _t1, first = _loop(backend, "First digest", "digester-1")
    _t2, second = _loop(backend, "Second digest", "digester-2")
    _write(project_root, one)

    _report(backend, first, "digester-1")
    _report(backend, second, "digester-2")

    assert _files(backend, first) == [one]
    assert _files(backend, second) == []


def test_a_peer_that_ended_without_a_report_shields_nothing(
    backend: BackendService, project_root: Path
) -> None:
    _one, two = _two_notes(backend)
    _t1, first = _loop(backend, "First digest", "digester-1")
    _loop(backend, "Second digest", "digester-2")
    _file_tool(backend, "digester-2", _write(project_root, two))
    assert backend.store.clear_active_brief(session_id="digester-2")

    _report(backend, first, "digester-1")

    assert _files(backend, first) == [two]


def test_a_peer_at_work_shields_until_its_binding_is_reaped(
    backend: BackendService, project_root: Path
) -> None:
    _one, two = _two_notes(backend)
    _t1, first = _loop(backend, "First digest", "digester-1")
    _loop(backend, "Second digest", "digester-2")
    _file_tool(backend, "digester-2", _write(project_root, two))

    _report(backend, first, "digester-1")
    assert _files(backend, first) == []

    assert backend.store.reap_binding(session_id="digester-2")
    _report(backend, first, "digester-1")
    assert _files(backend, first) == [two]


def test_a_peer_that_has_reported_shields_nothing_it_writes_afterwards(
    backend: BackendService, project_root: Path
) -> None:
    one, two = _two_notes(backend)
    _t1, first = _loop(backend, "First digest", "digester-1")
    _t2, second = _loop(backend, "Second digest", "digester-2")
    _file_tool(backend, "digester-2", _write(project_root, two))
    _report(backend, second, "digester-2")
    _file_tool(backend, "digester-2", _write(project_root, one))

    _report(backend, first, "digester-1")

    assert _files(backend, second) == [two]
    assert _files(backend, first) == [one]


def test_a_main_threads_record_shields_nothing(
    backend: BackendService, project_root: Path
) -> None:
    one, _two = _two_notes(backend)
    _t1, first = _loop(backend, "First digest", "digester-1")
    backend.store.bind_main_session_role(session_id="main-thread", role_set="orchestrator")
    _file_tool(backend, "main-thread", _write(project_root, one))

    _report(backend, first, "digester-1")

    assert _files(backend, first) == [one]


def test_records_under_a_thread_beside_the_id_less_slot_shield_nothing(
    backend: BackendService, project_root: Path
) -> None:
    """On the id-less slot the binding is keyed ``seq:``, and the hook records
    under the thread's own id."""
    one, _two = _two_notes(backend)
    _t1, first = _loop(backend, "First digest", "digester-1")
    peer_target = backend.store.target_create(label="Id-less digest")
    peer_brief = backend.store.upsert_communication(
        kind="brief", role_set=DIGESTER, target_id=peer_target["id"],
        revision=peer_target["revision"], round=0,
        payload={"success_criteria": ["x"], "failure_modes": ["DO NOT y"]},
    )
    assert backend.store.bind_idless_if_slot_empty(
        session_id="seq:peer", brief_id=peer_brief["id"], staffing_snapshot="[]"
    )
    _file_tool(backend, "thread-of-the-peer", _write(project_root, one))

    _report(backend, first, "digester-1")

    assert _files(backend, first) == [one]


@pytest.mark.parametrize("kind", ["prenode", "judgment"])
def test_a_peers_record_of_another_kind_shields_nothing(
    backend: BackendService, project_root: Path, kind: str
) -> None:
    one, _two = _two_notes(backend)
    _t1, first = _loop(backend, "First digest", "digester-1")
    _loop(backend, "Second digest", "digester-2")
    _file_tool(backend, "digester-2", _write(project_root, one), kind=kind)

    _report(backend, first, "digester-1")

    assert _files(backend, first) == [one]


def test_a_peers_record_under_the_reporting_dispatchs_own_directory_shields_nothing(
    backend: BackendService, project_root: Path
) -> None:
    _paper(backend, "Alpha:2000aa")
    own = {"shared_directory": "calculations/work.0"}
    _t1, first = _loop(backend, "Compute", "calculator-1", role_set="calculator", payload=own)
    _loop(backend, "Second digest", "digester-2")
    _file_tool(backend, "digester-2", _write(project_root, "calculations/work.0/result.md"))

    _report(backend, first, "calculator-1")

    assert _files(backend, first) == ["calculations/work.0/result.md"]


def test_a_second_session_on_the_same_brief_lists_the_first_sessions_note(
    backend: BackendService, project_root: Path
) -> None:
    """A failed dispatch is recovered by a fresh subagent on the same brief: the
    first attempt, whose end never arrived, shields nothing from it."""
    one, _two = _two_notes(backend)
    _target, brief = _loop(backend, "Digest", "attempt-1")
    _file_tool(backend, "attempt-1", _write(project_root, one))
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="attempt-2")

    _report(backend, brief, "attempt-2")

    assert _files(backend, brief) == [one]


def test_a_dispatch_declared_failed_shields_nothing_from_the_corrected_briefs_report(
    backend: BackendService, project_root: Path
) -> None:
    """The revert abandons the failed dispatch's brief and a corrected brief
    takes the slot; the first attempt, whose end never arrived, is no dispatch
    at work, so the note its file tool records goes to the recovery's report."""
    one, _two = _two_notes(backend)
    target = backend.store.target_create(
        label="Digest", deliverables=["d"], state="draft", active=False, actor="human"
    )
    draft_to_ready.apply(backend.store, target["id"], actor="human")
    ready_to_queued.apply(backend.store, target["id"], actor="system")
    queued_to_inflight.apply(backend.store, target["id"], actor="system")
    contract = {"success_criteria": ["did the work"], "failure_modes": ["DO NOT guess"]}
    failed = backend.store.upsert_communication(
        kind="brief", role_set=DIGESTER, target_id=target["id"],
        revision=target["revision"], round=0, payload=contract,
    )
    comm_tools.get_brief(backend, brief_id=failed["id"], subagent_session_id="attempt-1")
    inflight_to_ready.apply(backend.store, target["id"], actor="human")
    assert backend.store.brief_is_abandoned(failed["id"])
    ready_to_queued.apply(backend.store, target["id"], actor="system")
    queued_to_inflight.apply(backend.store, target["id"], actor="system")
    corrected = backend.store.upsert_communication(
        kind="brief", role_set=DIGESTER, target_id=target["id"],
        revision=target["revision"], round=0, payload=contract,
    )
    assert corrected["id"] != failed["id"]
    comm_tools.get_brief(backend, brief_id=corrected["id"], subagent_session_id="attempt-2")
    _file_tool(backend, "attempt-1", _write(project_root, one))

    _report(backend, corrected, "attempt-2")

    assert _files(backend, corrected) == [one]
    assert one in backend.unapproved_products(target["id"], DIGESTER_CRITIC)
    assert [
        record
        for record in read_log_records(backend.store.paths)
        if record.get("event") == "artifact_passed_over_for_peer"
    ] == []


def test_the_peers_records_are_read_only_where_a_shared_place_holds_a_candidate(
    backend: BackendService, project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    own = {"shared_directory": "calculations/work.0"}
    _t1, first = _loop(backend, "Compute", "calculator-1", role_set="calculator", payload=own)
    _write(project_root, "calculations/work.0/result.md")
    reads: list[str | None] = []
    read = backend.store.file_records_at_work_on_other_briefs

    def counted(**kwargs):
        reads.append(kwargs.get("brief_id"))
        return read(**kwargs)

    monkeypatch.setattr(backend.store, "file_records_at_work_on_other_briefs", counted)
    _report(backend, first, "calculator-1")

    assert _files(backend, first) == ["calculations/work.0/result.md"]
    assert reads == []


def test_the_peers_records_are_read_once_a_report(
    backend: BackendService, project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    one, two = _two_notes(backend)
    _t1, first = _loop(backend, "First digest", "digester-1")
    _write(project_root, one)
    _write(project_root, two)
    reads: list[str | None] = []
    read = backend.store.file_records_at_work_on_other_briefs

    def counted(**kwargs):
        reads.append(kwargs.get("brief_id"))
        return read(**kwargs)

    monkeypatch.setattr(backend.store, "file_records_at_work_on_other_briefs", counted)
    _report(backend, first, "digester-1")

    assert sorted(_files(backend, first)) == sorted([one, two])
    assert reads == [first["id"]]

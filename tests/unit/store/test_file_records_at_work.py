"""The ``file`` records of the dispatches at work on other briefs.

``file_records_at_work_on_other_briefs`` is the one read the report-time scan
makes to pass over a file another loop's file tool wrote: the records held under
a session bound to another brief, not ended, whose brief is not abandoned and
no report answers.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.store import ensure_project
from openphysics.workflow.transitions import (
    draft_to_ready,
    inflight_to_ready,
    queued_to_inflight,
    ready_to_queued,
)


def _brief(store, label: str) -> dict:
    target = store.target_create(label=label)
    return store.upsert_communication(
        kind="brief",
        role_set="digester",
        target_id=target["id"],
        revision=target["revision"],
        round=0,
        payload={"success_criteria": ["x"], "failure_modes": ["DO NOT y"]},
    )


def _bind(store, session: str, brief: dict) -> None:
    store.bind_active_brief(session_id=session, brief_id=brief["id"], staffing_snapshot="[]")


def _record(store, session: str, ref: str, kind: str = "file") -> None:
    store.record_session_artifact(
        subagent_session_id=session, artifact_kind=kind, artifact_ref=ref
    )


def test_the_records_of_every_other_brief_at_work_in_record_order(project_root: Path) -> None:
    store = ensure_project(project_root)
    own, peer, other = (_brief(store, label) for label in ("Own", "Peer", "Other"))
    _bind(store, "own", own)
    _bind(store, "peer", peer)
    _bind(store, "other", other)
    _record(store, "peer", "/p/b.md")
    _record(store, "own", "/p/own.md")
    _record(store, "other", "/p/c.md")
    _record(store, "peer", "/p/a.md")

    assert store.file_records_at_work_on_other_briefs(brief_id=own["id"]) == [
        {"session_id": "peer", "ref": "/p/b.md"},
        {"session_id": "other", "ref": "/p/c.md"},
        {"session_id": "peer", "ref": "/p/a.md"},
    ]
    assert len(store.list_session_artifacts("peer")) == 2


def test_a_session_on_the_same_brief_is_no_peer(project_root: Path) -> None:
    store = ensure_project(project_root)
    brief = _brief(store, "Own")
    _bind(store, "attempt-1", brief)
    _bind(store, "attempt-2", brief)
    _record(store, "attempt-1", "/p/a.md")

    assert store.file_records_at_work_on_other_briefs(brief_id=brief["id"]) == []


def test_what_is_not_at_work_contributes_nothing(project_root: Path) -> None:
    store = ensure_project(project_root)
    own, ended, reported = (_brief(store, label) for label in ("Own", "Ended", "Reported"))
    _bind(store, "ended", ended)
    _bind(store, "reported", reported)
    _record(store, "ended", "/p/ended.md")
    _record(store, "reported", "/p/reported.md")
    store.clear_active_brief(session_id="ended")
    store.upsert_communication(
        kind="report", role_set="digester", target_id=reported["target_id"],
        revision=reported["revision"], round=0, payload={"summary": "done"},
        brief_id=reported["id"],
    )
    store.bind_main_session_role(session_id="main", role_set="orchestrator")
    _record(store, "main", "/p/main.md")
    _record(store, "no-session-row", "/p/thread.md")

    assert store.file_records_at_work_on_other_briefs(brief_id=own["id"]) == []


def test_a_dispatch_on_an_abandoned_brief_is_not_at_work(project_root: Path) -> None:
    """The failed-dispatch revert abandons a workless revision's open brief;
    the dispatch bound to it, whose end never arrived, holds no peer's file."""
    store = ensure_project(project_root)
    own = _brief(store, "Own")
    target = store.target_create(
        label="Failed", deliverables=["d"], state="draft", active=False, actor="human"
    )
    draft_to_ready.apply(store, target["id"], actor="human")
    ready_to_queued.apply(store, target["id"], actor="system")
    queued_to_inflight.apply(store, target["id"], actor="system")
    failed = store.upsert_communication(
        kind="brief", role_set="digester", target_id=target["id"],
        revision=target["revision"], round=0,
        payload={"success_criteria": ["x"], "failure_modes": ["DO NOT y"]},
    )
    _bind(store, "attempt-1", failed)
    _record(store, "attempt-1", "/p/a.md")
    assert store.file_records_at_work_on_other_briefs(brief_id=own["id"]) == [
        {"session_id": "attempt-1", "ref": "/p/a.md"}
    ]

    inflight_to_ready.apply(store, target["id"], actor="human")

    assert store.brief_is_abandoned(failed["id"])
    assert store.file_records_at_work_on_other_briefs(brief_id=own["id"]) == []
    assert store.file_records_at_work_on_other_briefs(brief_id=None) == []
    assert len(store.list_session_artifacts("attempt-1")) == 1


def test_a_record_of_another_kind_is_no_file_record(project_root: Path) -> None:
    store = ensure_project(project_root)
    own, peer = _brief(store, "Own"), _brief(store, "Peer")
    _bind(store, "peer", peer)
    _record(store, "peer", "draft:x", kind="prenode")
    _record(store, "peer", "judgment-1", kind="judgment")

    assert store.file_records_at_work_on_other_briefs(brief_id=own["id"]) == []


def test_with_no_brief_every_dispatch_at_work_is_a_peer(project_root: Path) -> None:
    store = ensure_project(project_root)
    peer = _brief(store, "Peer")
    _bind(store, "peer", peer)
    _record(store, "peer", "/p/a.md")

    assert store.file_records_at_work_on_other_briefs(brief_id=None) == [
        {"session_id": "peer", "ref": "/p/a.md"}
    ]

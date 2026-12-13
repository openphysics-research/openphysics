"""The reads that decide from a revision's briefs and reports read it whole.

Whether a brief is open, which report answers a brief, whether a brief of the
revision is answered, and the loop's newest author or Critic report are
questions about the whole revision, and a revision may hold more than 200
briefs or reports: a loop with no Critic has no round cap, and an Analyst's
briefs count too. Each case puts the deciding row past the 200th. The rows the
cases do not look at are written in one transaction, in the form
``upsert_communication`` writes them, so a case stays quick.
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest

from openphysics.common import utc_now
from openphysics.errors import ConflictError
from openphysics.service import BackendService
from openphysics.store import ensure_project
from openphysics.workflow.transitions import (
    draft_to_ready,
    queued_to_inflight,
    ready_to_queued,
)


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    return service


def _inflight(service: BackendService, label: str = "T") -> str:
    target_id = service.store.target_create(
        label=label, deliverables=["the result"], state="draft", actor="human"
    )["id"]
    draft_to_ready.apply(service.store, target_id, actor="human")
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")
    return target_id


def _rows(
    store,
    target_id: str,
    role_set: str,
    count: int,
    *,
    answered: bool = True,
    report_role_set: str | None = None,
    report_payload: dict | None = None,
) -> None:
    """``count`` briefs of ``role_set`` on the target's current revision, each
    answered by a report unless ``answered`` is false."""
    revision = int(store.target_get(target_id)["revision"])
    now = utc_now()
    payload = json.dumps(report_payload or {"summary": "done"}, sort_keys=True)
    with store._write_transaction() as conn:
        for index in range(count):
            brief_id = f"comm-{uuid4().hex}"
            conn.execute(
                "INSERT INTO communications (id, kind, target_id, revision, round, "
                "role_set, payload_json, created_at) "
                "VALUES (?, 'brief', ?, ?, ?, ?, '{}', ?)",
                (brief_id, target_id, revision, index, role_set, now),
            )
            if answered:
                conn.execute(
                    "INSERT INTO communications (id, kind, target_id, revision, round, "
                    "role_set, payload_json, brief_id, created_at) "
                    "VALUES (?, 'report', ?, ?, ?, ?, ?, ?, ?)",
                    (
                        f"comm-{uuid4().hex}", target_id, revision, index,
                        report_role_set or role_set, payload, brief_id, now,
                    ),
                )


def _brief(store, target_id: str, role_set: str, round: int | None = 900) -> dict:
    return store.upsert_communication(
        kind="brief", role_set=role_set, target_id=target_id,
        revision=int(store.target_get(target_id)["revision"]), round=round,
        payload={"objective": role_set},
    )


def _report(store, brief: dict, *, role_set: str | None = None, **payload) -> dict:
    return store.upsert_communication(
        kind="report", role_set=role_set or brief["role_set"],
        target_id=brief["target_id"], revision=brief["revision"],
        round=brief["round"], brief_id=brief["id"],
        payload={"summary": "done", **payload},
    )


# --- an open brief past the 200th ----------------------------------------------


def test_an_open_brief_past_the_two_hundredth_is_open(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _inflight(service)
    _rows(service.store, target_id, "calculator", 200)
    _brief(service.store, target_id, "calculator")

    assert service.open_brief_role_sets(target_id) == {"calculator"}
    assert service._target_has_open_briefs(target_id, exclude=None) is True
    # The store's own read, behind the edit gate: a dispatch is in motion.
    assert (
        service.store.target_update_gate(target_id, deliverables=["reworked"])
        == "refuse"
    )


def test_a_curators_open_brief_past_the_two_hundredth_holds_the_bump(
    project_root: Path, make_curatable
) -> None:
    store = ensure_project(project_root)
    target = store.target_create(label="Curated")
    draft = store.store_prenode(
        label_stem="s_channel_integral", description="s-channel loop integral",
        content="I(s) at one loop", target=target["id"],
        revision=target["revision"], role_set="calculator",
    )
    make_curatable(store, draft.draft.draft_handle)
    _rows(store, target["id"], "curator", 200)
    _brief(store, target["id"], "curator", round=None)

    with pytest.raises(ConflictError, match="Curator dispatch is in flight"):
        store.target_update(target["id"], deliverables=["reworked deliverable"])


def test_an_abandoned_open_brief_past_the_two_hundredth_is_no_open_brief(
    project_root: Path,
) -> None:
    """A guard: it holds on the tree before the reads were made whole, where
    the brief past the 200th was not read at all."""
    service = _service(project_root)
    store = service.store
    target_id = _inflight(service)
    _rows(store, target_id, "calculator", 200)
    brief = _brief(store, target_id, "calculator")
    # The marker the failed-dispatch revert writes, on the one open brief; the
    # revert itself abandons nothing on a revision that produced work.
    with store._write_transaction() as conn:
        store.abandon_open_briefs_in_conn(
            conn, target_id, actor="human", reason="lost", now=utc_now()
        )
    assert store.brief_is_abandoned(brief["id"])

    assert service.open_brief_role_sets(target_id) == set()
    assert service._target_has_open_briefs(target_id, exclude=None) is False


# --- the reports across revisions ------------------------------------------------


def test_the_issues_run_reads_no_brief_open(project_root: Path) -> None:
    """100 answered rounds, a plan-changing edit, 150 answered rounds: the
    target's reports number 250, and the newest brief's report is among the
    last."""
    service = _service(project_root)
    store = service.store
    target_id = store.target_create(
        label="T", deliverables=["the result"], state="ready", actor="human"
    )["id"]
    _rows(store, target_id, "scout", 100)
    store.target_update(target_id, deliverables=["reworked"], actor="human")
    assert store.target_get(target_id)["revision"] == 1
    _rows(store, target_id, "scout", 149)
    newest = _brief(store, target_id, "scout")
    _report(store, newest)

    assert service._report_for_brief(newest)["brief_id"] == newest["id"]
    assert service.open_brief_role_sets(target_id) == set()
    assert service._target_has_open_briefs(target_id, exclude=None) is False


def test_a_brief_whose_report_is_the_201st_is_answered(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _inflight(service)
    _rows(service.store, target_id, "calculator", 200)
    brief = _brief(service.store, target_id, "calculator")
    report = _report(service.store, brief)

    assert service._report_for_brief(brief)["id"] == report["id"]


def test_the_one_answered_brief_past_the_two_hundredth_closes_the_revision(
    project_root: Path,
) -> None:
    """``_target_has_closed_brief``: 200 open briefs, then one answered."""
    service = _service(project_root)
    target_id = _inflight(service)
    _rows(service.store, target_id, "calculator", 200, answered=False)
    _report(service.store, _brief(service.store, target_id, "calculator"))

    assert service._target_has_closed_brief(target_id) is True


# --- the newest-first reads of the revision's reports -------------------------------


def test_the_completion_tag_finds_a_commit_older_than_the_newest_200_reports(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openphysics.capabilities import git

    service = _service(project_root)
    target_id = _inflight(service)
    _report(service.store, _brief(service.store, target_id, "calculator", round=0),
            git_commit="abc123")
    _rows(service.store, target_id, "calculator-critic", 200)
    tagged: list[str] = []
    monkeypatch.setattr(service, "_git_enabled", lambda: True)
    monkeypatch.setattr(git, "tag_commit", lambda _paths, *, tag, commit: tagged.append(commit))

    service._tag_completed_target(target_id)

    assert tagged == ["abc123"]


def test_a_critic_brief_finds_an_author_report_older_than_the_newest_200(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight(service)
    author = _report(service.store, _brief(service.store, target_id, "calculator", round=0))
    _rows(service.store, target_id, "calculator-critic", 200)

    assert service.resolve_author_report_id("calculator-critic", target_id) == author["id"]


def test_an_author_brief_finds_a_critic_report_older_than_the_newest_200(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight(service)
    critic = _report(
        service.store, _brief(service.store, target_id, "calculator-critic", round=0)
    )
    _rows(service.store, target_id, "calculator", 200)

    assert service.resolve_critic_report_id("calculator", target_id) == critic["id"]


def test_a_report_of_another_target_does_not_answer_the_brief(
    project_root: Path,
) -> None:
    """A report that names the brief but carries another target (a database
    edited by hand) answers it for none of the three reads."""
    service = _service(project_root)
    target_id = _inflight(service, "T")
    other_id = _inflight(service, "OTHER")
    brief = _brief(service.store, target_id, "calculator")
    with service.store._write_transaction() as conn:
        conn.execute(
            "INSERT INTO communications (id, kind, target_id, revision, round, "
            "role_set, payload_json, brief_id, created_at) "
            "VALUES (?, 'report', ?, 0, 900, 'calculator', '{}', ?, ?)",
            (f"comm-{uuid4().hex}", other_id, brief["id"], utc_now()),
        )

    assert service._report_for_brief(brief) is None
    assert service.open_brief_role_sets(target_id) == {"calculator"}
    assert service._target_has_closed_brief(target_id) is False


def test_current_target_revision_briefs_returns_the_whole_revision(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _inflight(service)
    _rows(service.store, target_id, "calculator", 201)

    assert [brief["round"] for brief in service.current_target_revision_briefs(target_id)] == list(range(201))

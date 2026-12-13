"""Resume: the human continues a blocked or completed target on its revision.

A settled target has two ways forward and they mean different things. A
substantive content edit bumps the target-revision because the plan changed;
resume does not, because it did not — the blocker was an answer the loop was
waiting on, or the plan stands and the user wants another pass. Every brief,
report, and judgment must stay linked to the revision the loop is still
running.

What must hold: resume writes its own audit row, no ``bump_revision`` row rides
along with it, it carries no bump guard (nothing is superseded), it rejoins the
target to the active set, and out of ``completed`` it retires the confirm-done
ack and leaves the loop naming a next dispatch.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.service import BackendService
from openphysics.workflow.transitions import (
    draft_to_ready,
    inflight_to_blocked,
    inflight_to_completed,
    queued_to_inflight,
    ready_to_queued,
    resume,
)


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def _blocked_target(service: BackendService, label: str = "Blocked target") -> str:
    target = service.store.target_create(
        label=label,
        deliverables=["thing"],
        state="draft",
        active=False,
        actor="human",
    )
    target_id = target["id"]
    draft_to_ready.apply(service.store, target_id, actor="human")
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")
    inflight_to_blocked.apply(service.store, target_id, actor="system")
    return target_id


_NODE_FIELDS = {
    "description": "curated",
    "content": "I(s) = 1",
    "variables_introduced": [],
    "variables_used": [],
    "assumptions": [],
}


def _blocked_target_with_curated_node(service: BackendService) -> str:
    """A blocked target already carrying a stable node curated from its prenode
    — the state the bump guard refuses."""
    store = service.store
    target = store.target_create(
        label="Curated blocked", deliverables=["d"], state="draft", actor="human"
    )
    draft = store.store_prenode(
        label_stem="s_channel_integral",
        description="s-channel loop integral",
        content="I(s) at one loop",
        target=target["id"],
        revision=target["revision"],
        role_set="calculator",
    )
    handle = draft.draft.draft_handle
    store.store_node(
        label="PROMOTED",
        draft_handle=handle,
        actor="human",
        override_review=True,
        **_NODE_FIELDS,
    )
    store.mark_draft_resolved(
        draft_handle=handle, resolution_state="resolved", note="curated"
    )
    for module, actor in (
        (draft_to_ready, "human"),
        (ready_to_queued, "system"),
        (queued_to_inflight, "system"),
        (inflight_to_blocked, "system"),
    ):
        module.apply(store, target["id"], actor=actor)
    return target["id"]


def _state_rows(service: BackendService, target_id: str) -> list:
    return [
        entry
        for entry in service.store.get_change_log(limit=50)
        if entry.target_id == target_id and entry.field == "state"
    ]


def test_resume_readies_the_target_without_bumping_the_revision(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _blocked_target(service)
    before = service.store.target_get(target_id)["revision"]

    result = service.resume_target(target_id, reason="round budget extended")

    assert result["state"] == "ready"
    assert result["revision"] == before
    # No supersede happened, so no warning about superseded work.
    assert "revision_warning" not in result


def test_resume_logs_its_own_operation_with_the_reason(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _blocked_target(service)

    service.resume_target(target_id, reason="kernel restarted")

    row = _state_rows(service, target_id)[0]
    assert row.operation == "resume"
    assert (row.old_value, row.new_value) == ("blocked", "ready")
    assert row.actor == "human"
    assert row.reason == "kernel restarted"


def test_resume_writes_no_bump_revision_row(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _blocked_target(service)

    service.resume_target(target_id, reason="question answered")

    operations = [
        entry.operation
        for entry in service.store.get_change_log(limit=50)
        if entry.target_id == target_id
    ]
    assert "resume" in operations
    assert "bump_revision" not in operations


def test_resume_bumps_the_targets_sse_cursor(project_root: Path) -> None:
    """Every target write moves the ``targets`` change cursor the SSE loop
    samples; resume goes through the shared apply, so it comes with it."""
    service = _service(project_root)
    target_id = _blocked_target(service)
    before = service.store.get_revision("targets")

    service.resume_target(target_id, reason="answered")

    assert service.store.get_revision("targets") > before


@pytest.mark.parametrize("state", ["draft", "ready"])
def test_resume_refuses_a_target_that_has_not_settled(
    project_root: Path, state: str
) -> None:
    service = _service(project_root)
    target = service.store.target_create(
        label=f"Not settled {state}",
        deliverables=["thing"],
        state="draft",
        active=False,
        actor="human",
    )
    target_id = target["id"]
    if state != "draft":
        draft_to_ready.apply(service.store, target_id, actor="human")

    with pytest.raises(
        ValidationError,
        match=(
            f"target 'Not settled {state}' cannot be resumed: the target is {state}; "
            "a resume continues a blocked or a completed target"
        ),
    ):
        service.resume_target(target_id, reason="x")
    assert service.store.target_get(target_id)["state"] == state


def test_resume_module_refuses_an_unsettled_source_state(project_root: Path) -> None:
    """The module's own ``from_state`` check, before the write transaction."""
    service = _service(project_root)
    target = service.store.target_create(
        label="Draft target", deliverables=["thing"], state="draft", actor="human"
    )

    with pytest.raises(ValidationError):
        resume.apply(
            service.store,
            target["id"],
            from_state="draft",
            actor="human",
            reason="x",
            answered_report_id=None,
        )


def test_resume_is_not_refused_by_the_bump_guard(project_root: Path) -> None:
    """No bump means nothing is superseded, so the guard has nothing to protect —
    a target carrying curated stable nodes resumes cleanly."""
    service = _service(project_root)
    target_id = _blocked_target_with_curated_node(service)

    result = service.resume_target(target_id, reason="the blocker was answered")

    assert result["state"] == "ready"
    assert result["revision"] == 0


def test_resume_is_not_in_the_per_edge_module_registry() -> None:
    """Resume is parameterized by its source state, so it has no per-edge entry;
    and no module serves ``blocked → ready`` at all, which is what keeps the edge
    off ``target.transition``."""
    from openphysics.workflow.transitions import _MODULE_BY_EDGE, _TRANSITION_MODULES

    assert resume not in _TRANSITION_MODULES
    assert ("blocked", "ready") not in _MODULE_BY_EDGE
    assert ("completed", "ready") not in _MODULE_BY_EDGE


def test_no_transition_bumps_the_revision(project_root: Path) -> None:
    """Neither resume nor the revert to draft bumps the revision: a bump rides
    a content edit alone."""
    service = _service(project_root)
    target_id = _blocked_target(service)
    before = service.store.target_get(target_id)["revision"]

    service.resume_target(target_id, reason="answered")
    service.target_transition(target_id, to_state="draft", actor="human")

    assert service.store.target_get(target_id)["revision"] == before


def test_resume_answers_the_blocked_report_on_every_surface(
    project_root: Path,
) -> None:
    """Resume keeps the revision, so the blocked closing report stays current —
    but the resume *is* its routing: the blocker slice, the serve-state key,
    and the dispatch row's blocked marker all stop reporting it until the
    loop writes a newer report."""
    service = _service(project_root)
    target_id = _blocked_target(service)
    service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target_id,
        revision=0,
        round=1,
        payload={"summary": "stuck", "blocked": True, "blocked_on": "a question"},
    )

    assert len(service.store.list_recent_blockers()) == 1
    state, _ = service._derive_serve_state(
        config=service.store.load_config(),
        role_set_key="orchestrator",
        session_id=None,
    )
    assert state["state.blocked_or_incomplete_target_active"] is True

    service.resume_target(target_id, reason="answered the question")

    assert service.store.list_recent_blockers() == []
    state, _ = service._derive_serve_state(
        config=service.store.load_config(),
        role_set_key="orchestrator",
        session_id=None,
    )
    assert state["state.blocked_or_incomplete_target_active"] is False


def test_a_fresh_blocker_after_a_resume_stands_on_its_own(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A blocked report the loop writes a second after a resume is an open
    blocker of its own: the store's blocker read holds it alone. The clock that
    stamps the reports and the resume's rows is pinned, and moved a second on
    before the new report; the test asserts the first report and the resume's
    two rows carry the pinned second and the new report the next one."""
    clock = [_PINNED_SECOND]
    _pin_the_clock(monkeypatch, lambda: clock[0])
    service = _service(project_root)
    target_id = _blocked_target(service)
    answered = service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target_id,
        revision=0,
        round=1,
        payload={"summary": "stuck", "blocked": True, "blocked_on": "a question"},
    )
    service.resume_target(target_id, reason="answered")
    assert service.store.list_recent_blockers() == []

    # The loop runs again and blocks again: the new report postdates the
    # resume and is an open blocker in its own right.
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")
    inflight_to_blocked.apply(service.store, target_id, actor="system")
    clock[0] = _NEXT_SECOND
    fresh = service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target_id,
        revision=0,
        round=2,
        payload={"summary": "stuck again", "blocked": True, "blocked_on": "b"},
    )

    assert (answered["created_at"], fresh["created_at"]) == (_PINNED_SECOND, _NEXT_SECOND)
    resume_rows = [
        entry
        for entry in service.store.get_change_log(limit=50)
        if entry.target_id == target_id and entry.operation == "resume"
    ]
    assert {entry.field for entry in resume_rows} == {"state", "answered_report"}
    assert {entry.created_at for entry in resume_rows} == {_PINNED_SECOND}
    blockers = service.store.list_recent_blockers()
    assert [row["summary"] for row in blockers] == ["stuck again"]


def _completed_target_with_a_closed_round(
    service: BackendService, label: str = "Completed target"
) -> str:
    """A target whose loop ran a clean critic round and completed on it."""
    target = service.store.target_create(
        label=label, deliverables=["thing"], state="draft", active=False, actor="human"
    )
    target_id = target["id"]
    draft_to_ready.apply(service.store, target_id, actor="human")
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")
    for role_set, summary in (
        ("calculator", "derivation"),
        ("calculator-critic", "clean"),
    ):
        brief = service.store.upsert_communication(
            kind="brief", role_set=role_set, target_id=target_id,
            revision=0, round=0, payload={"objective": summary},
        )
        service.store.upsert_communication(
            kind="report", role_set=role_set, target_id=target_id,
            revision=0, round=0, brief_id=brief["id"], payload={"summary": summary},
        )
    inflight_to_completed.apply(service.store, target_id, actor="system")
    return target_id


def test_resume_continues_a_completed_target_on_its_revision(
    project_root: Path,
) -> None:
    """The review-only continuation: no bump, so every approval and judgment the
    completed loop earned stays scoped to the live revision."""
    service = _service(project_root)
    target_id = _completed_target_with_a_closed_round(service)
    before = service.store.target_get(target_id)["revision"]

    result = service.resume_target(target_id, reason="one more review pass")

    assert result["state"] == "ready"
    assert result["revision"] == before
    row = _state_rows(service, target_id)[0]
    assert row.operation == "resume"
    assert (row.old_value, row.new_value) == ("completed", "ready")


def test_resume_rejoins_the_target_to_the_active_set(project_root: Path) -> None:
    """Completion clears ``active``; resume is the way back in, symmetric with
    ``draft → ready``. Without it the resumed target is invisible to the
    orchestrator's own dispatch view."""
    service = _service(project_root)
    target_id = _completed_target_with_a_closed_round(service)
    assert service.store.target_get(target_id)["active"] is False

    result = service.resume_target(target_id, reason="another round")

    assert result["active"] is True


def test_resume_from_completed_clears_the_confirm_done_ack(
    project_root: Path,
) -> None:
    """The ack is keyed to the target, not to one completion, so the next
    completion must re-raise the gate rather than inherit the old sign-off."""
    service = _service(project_root)
    target_id = _completed_target_with_a_closed_round(service)
    service.store.ack_attention_item(f"target_completed:{target_id}")

    service.resume_target(target_id, reason="review pass")

    assert f"target_completed:{target_id}" not in service.store.list_acked_attention_ids()


def test_dispatch_state_names_a_next_dispatch_after_a_resume(
    project_root: Path,
) -> None:
    """The settled closing report stays the revision's latest, and the resume is
    its routing: the verdict logic must stop re-deriving ``completed`` from it,
    or ``dispatch_state`` goes silent on exactly the target the user resumed."""
    service = _service(project_root)
    # The next-dispatch key is read off the running composition, so the loop's
    # role-set keys have to resolve for the row to name one.
    service.compose_skills()
    target_id = _completed_target_with_a_closed_round(service)

    service.resume_target(target_id, reason="another round")

    verdict, _reason, reads_closed = service._terminal_verdict_for_target(
        target_id, None
    )
    assert verdict is None
    assert reads_closed is False
    rows = service._dispatch_state_per_target([], verdict_threshold="WARNING")
    row = next(entry for entry in rows if entry["target_id"] == target_id)
    assert row["loop_closed"] is False
    assert row["next_dispatch"] is not None


def test_the_reconcilers_do_not_re_complete_a_resumed_target(
    project_root: Path,
) -> None:
    """Nothing new has been reported, so the target must stay ``ready`` until the
    continuation round lands."""
    service = _service(project_root)
    target_id = _completed_target_with_a_closed_round(service)
    service.resume_target(target_id, reason="another round")

    service._reconcile_inflight_targets()

    assert service.store.target_get(target_id)["state"] == "ready"


def _blocked_report(service: BackendService, target_id: str, round: int, what: str) -> dict:
    return service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target_id,
        revision=0,
        round=round,
        payload={"summary": what, "blocked": True, "blocked_on": what},
    )


#: The second the pinned-clock tests stamp with, in the past so no real stamp
#: can equal it.
_PINNED_SECOND = "2026-01-01T00:00:00Z"


#: The second after `_PINNED_SECOND`.
_NEXT_SECOND = "2026-01-01T00:00:01Z"


def _pin_the_clock(
    monkeypatch: pytest.MonkeyPatch, now: Callable[[], str] = lambda: _PINNED_SECOND
) -> None:
    """Stamp the reports (`store/communications.py`) and the resume's own
    change-log rows (`workflow/transitions/_apply.py`) with `now()`; by
    default every call answers `_PINNED_SECOND`."""
    monkeypatch.setattr("openphysics.store.communications.utc_now", now)
    monkeypatch.setattr("openphysics.workflow.transitions._apply.utc_now", now)


def _assert_one_second(
    service: BackendService, target_id: str, answered: dict, fresh: dict
) -> None:
    """The two reports and the resume's two rows carry the pinned second, so
    both pins took and the scenario is the same-second one."""
    assert answered["created_at"] == fresh["created_at"] == _PINNED_SECOND
    rows = [
        entry
        for entry in service.store.get_change_log(limit=50)
        if entry.target_id == target_id and entry.operation == "resume"
    ]
    assert {entry.field for entry in rows} == {"state", "answered_report"}
    assert {entry.created_at for entry in rows} == {_PINNED_SECOND}


def test_a_report_written_in_the_resumes_own_second_is_not_answered(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`created_at` is per-second on both sides, and the resume's audit row sits
    in a different table from the report — so no comparison of the two stamps can
    tell the report a resume settled from one the loop wrote a moment after it.
    Read the wrong way round, a fresh blocker disappears silently.

    The resume records *which* report it answered, so the question is identity,
    not ordering, and a report from the resume's own second is told apart by
    its id. The clock both
    stamps read is pinned to one second, so the report the resume answered, the
    resume's own rows and the report the loop writes after it all share it."""
    _pin_the_clock(monkeypatch)
    service = _service(project_root)
    target_id = _blocked_target(service)
    answered = _blocked_report(service, target_id, 0, "the original blocker")

    service.resume_target(target_id, reason="answered the question")
    fresh = _blocked_report(service, target_id, 1, "a new blocker")

    _assert_one_second(service, target_id, answered, fresh)
    assert service._resume_answered(target_id, answered) is True
    assert service._resume_answered(target_id, fresh) is False


def test_the_blocker_slice_keeps_a_report_from_the_resumes_own_second(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The SQL surfaces apply the same predicate, so they must break the tie the
    same way — otherwise the Act-now slice drops a live blocker."""
    _pin_the_clock(monkeypatch)
    service = _service(project_root)
    target_id = _blocked_target(service)
    answered = _blocked_report(service, target_id, 0, "the original blocker")

    service.resume_target(target_id, reason="answered the question")
    fresh = _blocked_report(service, target_id, 1, "a new blocker")

    _assert_one_second(service, target_id, answered, fresh)
    blockers = service.store.list_recent_blockers()
    assert [row["id"] for row in blockers] == [fresh["id"]]


def test_the_resume_records_the_report_it_answered(project_root: Path) -> None:
    """The companion audit row, beside the resume's own state row — the same
    two-rows-per-operation shape a bumping edit uses for `bump_revision`."""
    service = _service(project_root)
    target_id = _blocked_target(service)
    answered = _blocked_report(service, target_id, 0, "the original blocker")

    service.resume_target(target_id, reason="answered")

    assert service.store.resume_answered_report_ids(target_id) == {answered["id"]}
    rows = [
        entry
        for entry in service.store.get_change_log(limit=50)
        if entry.target_id == target_id and entry.operation == "resume"
    ]
    assert {entry.field for entry in rows} == {"state", "answered_report"}


def test_a_resume_with_no_report_to_answer_records_nothing(
    project_root: Path,
) -> None:
    """A hand-completed target carries no closing report, so there is nothing for
    the resume to settle — and nothing must read as answered."""
    service = _service(project_root)
    target_id = service.store.target_create(
        label="Hand completed", deliverables=["thing"], state="draft", actor="human"
    )["id"]
    draft_to_ready.apply(service.store, target_id, actor="human")
    service.complete_target(target_id, reason="done by hand")

    service.resume_target(target_id, reason="more work after all")

    assert service.store.resume_answered_report_ids(target_id) == set()

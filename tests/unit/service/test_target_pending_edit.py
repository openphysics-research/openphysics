"""Agent content edits gate on the user when the loop has work.

`service.target_update` with `actor="agent"` stages a substantive content edit
as the target's `pending_edit` whenever the current revision has work to
supersede; the patch applies only through `resolve_target_pending_edit` — the
user's accept — which runs the ordinary bump-and-warn path. Non-content edits
and no-work states keep their direct paths (the ready-state demote is covered
by `test_target_update_demotion.py`).

The staging fixture is a **blocked** target. A target with a dispatch in motion
does not stage: a subagent may be working the current revision, so the edit is
refused outright rather than offered to the user — those refusals are covered at
the bottom of this file. `blocked` is a state where staging still means
something: no running dispatch to orphan, and the edit is a legitimate recovery
from the blocker.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

from openphysics.errors import ConflictError, ValidationError
from openphysics.service import BackendService
from openphysics.workflow.transitions import (
    inflight_to_blocked,
    queued_to_inflight,
    ready_to_queued,
)


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def _inflight_target(service: BackendService, **create_kwargs) -> str:
    tid = service.store.target_create(
        label=create_kwargs.pop("label", "T"),
        deliverables=create_kwargs.pop("deliverables", ["a"]),
        state="ready",
        **create_kwargs,
    )["id"]
    ready_to_queued.apply(service.store, tid, actor="system")
    queued_to_inflight.apply(service.store, tid, actor="system")
    return tid


def _blocked_target(service: BackendService, **create_kwargs) -> str:
    """An `inflight` target the daemon then blocked on its closing report."""
    tid = _inflight_target(service, **create_kwargs)
    brief = service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=tid, revision=0,
        round=1, payload={},
    )
    service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=tid, revision=0,
        round=1, brief_id=brief["id"],
        payload={"blocked": True, "blocked_on": "an upstream result"},
    )
    inflight_to_blocked.apply(service.store, tid, actor="system")
    return tid


def test_agent_content_edit_on_blocked_target_stages(project_root: Path) -> None:
    service = _service(project_root)
    tid = _blocked_target(service)

    result = service.target_update(tid, actor="agent", deliverables=["a", "b"])

    assert result["staged_pending_edit"] is True
    stored = service.store.target_get(tid)
    # The row itself is untouched; the patch waits on the user.
    assert stored["deliverables"] == ["a"]
    assert stored["revision"] == 0
    assert stored["pending_edit"]["fields"] == {"deliverables": ["a", "b"]}
    assert stored["pending_edit"]["actor"] == "agent"


def test_accept_applies_bumps_and_clears(project_root: Path) -> None:
    service = _service(project_root)
    tid = _blocked_target(service)
    # Open work on the current revision: the bump's warning exists to name
    # exactly this.
    service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=tid, round=0,
        revision=0,  # the dispatch snapshot production stamps
        payload={"objective": "derive"},
    )
    service.target_update(tid, actor="agent", deliverables=["a", "b"])

    result = service.store.resolve_target_pending_edit(tid, accept=True)

    assert result["deliverables"] == ["a", "b"]
    assert result["revision"] == 1
    # The warning names the superseded work, nothing else.
    assert "Superseded now:" in result["revision_warning"]
    assert result["pending_edit"] is None


def test_reject_discards_without_applying(project_root: Path) -> None:
    service = _service(project_root)
    tid = _blocked_target(service)
    service.target_update(tid, actor="agent", deliverables=["a", "b"])

    result = service.store.resolve_target_pending_edit(tid, accept=False)

    assert result["deliverables"] == ["a"]
    assert result["revision"] == 0
    assert result["pending_edit"] is None


def test_resolve_without_pending_edit_rejects(project_root: Path) -> None:
    service = _service(project_root)
    tid = _blocked_target(service)
    with pytest.raises(ValidationError, match="no pending edit"):
        service.store.resolve_target_pending_edit(tid, accept=True)


def test_agent_noncontent_edit_on_inflight_target_applies(project_root: Path) -> None:
    """`suggested_nodes` is outside the content set — advisory hints apply
    directly, no staging, no bump."""
    service = _service(project_root)
    tid = _inflight_target(service)

    result = service.target_update(tid, actor="agent", suggested_nodes=["HINT"])

    assert "staged_pending_edit" not in result
    stored = service.store.target_get(tid)
    assert stored["suggested_nodes"] == ["HINT"]
    assert stored["revision"] == 0
    assert stored["pending_edit"] is None


def test_human_content_edit_on_a_worked_inflight_target_is_refused(
    project_root: Path,
) -> None:
    """A live subagent is what the refusal protects, so it holds for the human
    too — the loop is stopped first, by declaring the dispatch failed."""
    service = _service(project_root)
    tid = _inflight_target(service)
    service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=tid, revision=0,
        round=1, payload={"objective": "derive"},
    )

    with pytest.raises(ConflictError, match="dispatch in motion"):
        service.target_update(tid, actor="human", deliverables=["a", "b"])

    stored = service.store.target_get(tid)
    assert stored["deliverables"] == ["a"]
    assert stored["revision"] == 0


def test_a_workless_inflight_target_with_an_open_brief_refuses_both_actors(
    project_root: Path,
) -> None:
    """The produced-work test would wave this through — a fresh dispatch has
    produced nothing yet — which is exactly why the dispatch-in-motion refusal
    runs first on both actor paths. The open brief is what makes the dispatch
    real; the state alone does not (see the reported-round test below)."""
    service = _service(project_root)
    tid = _inflight_target(service)
    service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=tid, revision=0,
        round=1, payload={"objective": "derive"},
    )

    for actor in ("human", "agent"):
        with pytest.raises(ConflictError, match="dispatch in motion"):
            service.target_update(tid, actor=actor, deliverables=["a", "b"])

    stored = service.store.target_get(tid)
    assert stored["deliverables"] == ["a"]
    assert stored["state"] == "inflight"
    assert stored["pending_edit"] is None


def test_an_inflight_target_whose_round_has_fully_reported_takes_the_edit(
    project_root: Path,
) -> None:
    """Between the round's last report and the next brief the target is still
    `inflight`, but nothing is running: no brief is open. That is when the
    user reads the reports and decides to revise, so the edit takes the
    ordinary ladder — the agent's stages against the produced work, the
    human's applies and bumps — with no failed-dispatch transition."""
    service = _service(project_root)
    tid = _inflight_target(service)
    brief = service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=tid, revision=0,
        round=1, payload={"objective": "derive"},
    )
    service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=tid, revision=0,
        round=1, brief_id=brief["id"], payload={"summary": "done"},
    )

    staged = service.target_update(tid, actor="agent", deliverables=["a", "b"])
    stored = service.store.target_get(tid)
    assert stored["state"] == "inflight"
    assert stored["deliverables"] == ["a"]
    assert stored["pending_edit"] is not None
    assert stored["pending_edit"]["fields"] == {"deliverables": ["a", "b"]}
    assert staged["staged_pending_edit"] is True

    service.target_update(tid, actor="human", deliverables=["a", "c"])
    stored = service.store.target_get(tid)
    assert stored["deliverables"] == ["a", "c"]
    assert stored["revision"] == 1
    assert stored["state"] == "inflight"


def test_a_workless_queued_target_with_an_open_brief_refuses_a_human_edit(
    project_root: Path,
) -> None:
    """The reconcile-lag window: the brief is written and the daemon has not
    advanced the state yet. The dispatch is already real, so both actors are
    refused even though the revision has produced nothing."""
    service = _service(project_root)
    tid = _queued_target(service)
    service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=tid, revision=0,
        round=0, payload={"objective": "derive"},
    )

    for actor in ("human", "agent"):
        with pytest.raises(ConflictError, match="dispatch in motion"):
            service.target_update(tid, actor=actor, deliverables=["a", "b"])

    stored = service.store.target_get(tid)
    assert stored["deliverables"] == ["a"]
    assert stored["state"] == "queued"


def test_a_workless_queued_target_with_no_open_brief_takes_the_edit(
    project_root: Path,
) -> None:
    """Nothing is running: `queued` is derived off `active`, not off a dispatch.
    The human's edit applies in place; the agent's applies and demotes."""
    service = _service(project_root)
    human_tid = _queued_target(service, label="T-human")
    result = service.target_update(human_tid, actor="human", deliverables=["a", "b"])
    assert result["deliverables"] == ["a", "b"]
    assert result["state"] == "queued"
    assert result["revision"] == 0

    agent_tid = _queued_target(service, label="T-agent")
    result = service.target_update(agent_tid, actor="agent", deliverables=["a", "b"])
    assert result["deliverables"] == ["a", "b"]
    assert result["state"] == "draft"
    assert result["demoted_from"] == "queued"
    assert result["revision"] == 0


def test_a_queued_target_with_produced_work_stages_like_ready(
    project_root: Path,
) -> None:
    """With no open brief there is nothing running, so a work-bearing `queued`
    target is not a special case: the agent's edit stages, and the accept bumps."""
    service = _service(project_root)
    tid = _queued_target(service)
    brief = service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=tid, revision=0,
        round=0, payload={"objective": "derive"},
    )
    service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=tid, revision=0,
        round=0, brief_id=brief["id"], payload={"summary": "a round"},
    )

    staged = service.target_update(tid, actor="agent", deliverables=["a", "b"])
    assert staged["staged_pending_edit"] is True

    accepted = service.store.resolve_target_pending_edit(tid, accept=True)
    assert accepted["deliverables"] == ["a", "b"]
    assert accepted["revision"] == 1
    assert accepted["state"] == "queued"


def test_restaging_replaces_the_prior_pending_edit(project_root: Path) -> None:
    service = _service(project_root)
    tid = _blocked_target(service)
    service.target_update(tid, actor="agent", deliverables=["a", "b"])
    service.target_update(
        tid, actor="agent", suggested_stages=["rework the pole term"]
    )

    pending = service.store.target_get(tid)["pending_edit"]
    assert set(pending["fields"]) == {"suggested_stages"}


def test_accept_serializes_with_concurrent_restaging(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A restage that overlaps acceptance must land *after* the accepted patch;
    acceptance must not unconditionally clear the newly staged work.

    Events synchronize the actual transaction boundary: the accept thread holds
    ``BEGIN IMMEDIATE`` after applying patch A while the restage thread attempts
    its own write transaction. There are no sleep-based race assumptions.
    """
    service = _service(project_root)
    store = service.store
    tid = _blocked_target(service)
    service.target_update(tid, actor="agent", deliverables=["a", "accepted"])

    accepted_applied = threading.Event()
    restage_attempting = threading.Event()
    allow_accept_to_clear = threading.Event()
    original_update = store._target_update_in_conn
    original_transaction = store._write_transaction

    def paused_update(*args, **kwargs):
        result = original_update(*args, **kwargs)
        accepted_applied.set()
        assert restage_attempting.wait(timeout=5)
        assert allow_accept_to_clear.wait(timeout=5)
        return result

    @contextmanager
    def observed_transaction(**kwargs):
        if threading.current_thread().name == "restage":
            restage_attempting.set()
        with original_transaction(**kwargs) as conn:
            yield conn

    monkeypatch.setattr(store, "_target_update_in_conn", paused_update)
    monkeypatch.setattr(store, "_write_transaction", observed_transaction)
    errors: list[BaseException] = []

    def accept() -> None:
        try:
            store.resolve_target_pending_edit(tid, accept=True)
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    def restage() -> None:
        try:
            store.stage_target_pending_edit(
                tid,
                fields={"suggested_stages": ["new staged work"]},
                actor="agent",
            )
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    accept_thread = threading.Thread(target=accept, name="accept")
    restage_thread = threading.Thread(target=restage, name="restage")
    accept_thread.start()
    assert accepted_applied.wait(timeout=5)
    restage_thread.start()
    assert restage_attempting.wait(timeout=5)
    allow_accept_to_clear.set()
    accept_thread.join(timeout=5)
    restage_thread.join(timeout=5)

    assert not accept_thread.is_alive()
    assert not restage_thread.is_alive()
    assert errors == []
    stored = store.target_get(tid)
    assert stored["deliverables"] == ["a", "accepted"]
    assert stored["pending_edit"]["fields"] == {
        "suggested_stages": ["new staged work"]
    }


def test_failed_accept_rolls_back_content_pending_edit_and_audit(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failure after applying the staged fields must not leave a partial write."""
    service = _service(project_root)
    store = service.store
    tid = _blocked_target(service)
    service.target_update(tid, actor="agent", deliverables=["a", "accepted"])
    before = store.target_get(tid)
    before_change_ids = [entry.change_id for entry in store.get_change_log(limit=None)]
    before_domain_revisions = {
        key: store.get_revision(key) for key in ("targets", "changes")
    }
    original_update = store._target_update_in_conn

    def fail_after_apply(*args, **kwargs):
        original_update(*args, **kwargs)
        raise RuntimeError("injected failure after target writes")

    monkeypatch.setattr(store, "_target_update_in_conn", fail_after_apply)

    with pytest.raises(RuntimeError, match="injected failure"):
        store.resolve_target_pending_edit(tid, accept=True)

    after = store.target_get(tid)
    assert after["deliverables"] == before["deliverables"]
    assert after["revision"] == before["revision"]
    assert after["pending_edit"] == before["pending_edit"]
    assert [
        entry.change_id for entry in store.get_change_log(limit=None)
    ] == before_change_ids
    assert {
        key: store.get_revision(key) for key in ("targets", "changes")
    } == before_domain_revisions


def test_pending_edit_raises_attention_gate(project_root: Path) -> None:
    service = _service(project_root)
    tid = _blocked_target(service, label="Gated")
    service.target_update(tid, actor="agent", deliverables=["a", "b"])

    items = service.get_attention()["items"]
    pending_items = [i for i in items if i["type"] == "target_pending_edit"]
    assert len(pending_items) == 1
    assert "Gated" in pending_items[0]["title"]
    assert pending_items[0]["deep_link"] == {"kind": "target", "target_id": tid}


# --- a running loop is superseded by a reopen, never by an edit (C79) --------


def _queued_target(service: BackendService, **create_kwargs) -> str:
    tid = service.store.target_create(
        label=create_kwargs.pop("label", "T"),
        deliverables=create_kwargs.pop("deliverables", ["a"]),
        state="ready",
        **create_kwargs,
    )["id"]
    ready_to_queued.apply(service.store, tid, actor="system")
    return tid


@pytest.mark.parametrize("state", ["queued", "inflight"])
@pytest.mark.parametrize(
    "field", ["deliverables", "suggested_stages", "one_off_instructions"]
)
def test_agent_content_edit_on_a_live_dispatch_is_refused_not_staged(
    project_root: Path, state: str, field: str
) -> None:
    """Refused at edit time, with nothing staged.

    Staging it would put a proposal in the user's gate list that the accept
    could not apply — acceptance meets the same refusal. The error names the one
    recovery instead.
    """
    service = _service(project_root)
    tid = _queued_target(service) if state == "queued" else _inflight_target(service)
    service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=tid, revision=0,
        round=0, payload={"objective": "derive"},
    )

    with pytest.raises(ConflictError) as exc:
        service.target_update(tid, actor="agent", **{field: ["something new"]})

    message = str(exc.value)
    assert state in message
    assert "Wait for the loop to report" in message
    assert "reopen" not in message.lower()
    stored = service.store.target_get(tid)
    assert stored["pending_edit"] is None
    assert stored["revision"] == 0


@pytest.mark.parametrize("state", ["queued", "inflight"])
def test_no_actor_can_edit_through_a_live_dispatch(
    project_root: Path, state: str
) -> None:
    """The structural half: the edit does not exist on these states for anyone.

    ``_target_update_in_conn`` is the one path a direct agent edit, a direct
    human edit, and an accepted staged edit all apply through, so refusing
    there closes the whole class rather than one entry point.
    """
    service = _service(project_root)
    for actor in ("human", "agent"):
        tid = _queued_target(service, label=f"T-{actor}-{state}")
        if state == "inflight":
            queued_to_inflight.apply(service.store, tid, actor="system")
        service.store.upsert_communication(
            kind="brief", role_set="calculator", target_id=tid, revision=0,
            round=1, payload={"objective": "derive"},
        )

        with pytest.raises(ConflictError, match="dispatch in motion"):
            service.store.target_update(tid, actor=actor, deliverables=["bumped"])

        assert service.store.target_get(tid)["revision"] == 0


def test_accepting_a_staged_edit_cannot_supersede_a_loop_started_since(
    project_root: Path,
) -> None:
    """The second entry point: a patch staged while the target was quiescent,
    accepted after a dispatch started. It applies through the same path, so it
    meets the same refusal — and the staged edit survives, re-acceptable once
    the loop reports."""
    service = _service(project_root)
    tid = service.store.target_create(
        label="T", deliverables=["a"], state="ready"
    )["id"]
    brief = service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=tid, revision=0,
        round=1, payload={"objective": "derive"},
    )
    service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=tid, revision=0,
        round=1, brief_id=brief["id"], payload={"summary": "a closed round"},
    )
    staged = service.target_update(tid, actor="agent", deliverables=["a", "b"])
    assert staged["staged_pending_edit"] is True

    # The loop starts before the user gets to the gate item: a new round's
    # brief is written and its subagent is running.
    ready_to_queued.apply(service.store, tid, actor="system")
    queued_to_inflight.apply(service.store, tid, actor="system")
    service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=tid, revision=0,
        round=2, payload={"objective": "derive, round two"},
    )

    with pytest.raises(ConflictError, match="dispatch in motion"):
        service.store.resolve_target_pending_edit(tid, accept=True)

    stored = service.store.target_get(tid)
    assert stored["revision"] == 0
    assert stored["deliverables"] == ["a"]
    assert stored["pending_edit"]["fields"] == {"deliverables": ["a", "b"]}


def test_the_revert_stops_the_loop_and_the_edit_after_it_bumps_once(
    project_root: Path,
) -> None:
    """The sanctioned supersede, which the extension's confirm dialog performs:
    declare the dispatch failed, then edit. Exactly one bump — the edit's —
    because the revert leaves the revision alone."""
    service = _service(project_root)
    tid = _inflight_target(service)
    brief = service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=tid, revision=0,
        round=1, payload={"objective": "derive"},
    )
    service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=tid, revision=0,
        round=1, brief_id=brief["id"], payload={"summary": "a round"},
    )

    reverted = service.target_transition(tid, to_state="ready", actor="human")
    assert reverted["revision"] == 0
    assert "revision_warning" not in reverted

    edited = service.target_update(tid, actor="human", deliverables=["edited"])
    assert edited["deliverables"] == ["edited"]
    assert edited["revision"] == 1
    assert "revision_warning" in edited

    bumps = [
        entry
        for entry in service.store.get_change_log(limit=None)
        if entry.operation == "bump_revision" and entry.target_id == tid
    ]
    assert len(bumps) == 1


# ---- the re-ready that rides a bumping edit ---------------------------------


def _settled_with_work(service: BackendService, state: str, label: str) -> str:
    """A `blocked`/`completed` target whose revision produced a closed round."""
    from openphysics.workflow.transitions import inflight_to_completed

    tid = _inflight_target(service, label=label)
    brief = service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=tid, revision=0,
        round=0, payload={"objective": "derive"},
    )
    service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=tid, revision=0,
        round=0, brief_id=brief["id"], payload={"summary": "a closed round"},
    )
    module = inflight_to_blocked if state == "blocked" else inflight_to_completed
    module.apply(service.store, tid, actor="system")
    service.store.set_target_active(tid, active=False, actor="human")
    return tid


@pytest.mark.parametrize("state", ["blocked", "completed"])
def test_accepting_a_staged_edit_bumps_and_re_readies_atomically(
    project_root: Path, state: str
) -> None:
    """Bump and re-ready are one write. Separating them is the double-bump this
    model retired: the old sequence was edit-then-reopen, and each half bumped."""
    service = _service(project_root)
    tid = _settled_with_work(service, state, f"T-{state}")
    service.store.ack_attention_item(f"target_completed:{tid}")

    staged = service.target_update(tid, actor="agent", deliverables=["a", "b"])
    assert staged["staged_pending_edit"] is True
    assert service.store.target_get(tid)["state"] == state

    accepted = service.store.resolve_target_pending_edit(tid, accept=True)

    assert accepted["state"] == "ready"
    assert accepted["revision"] == 1
    assert accepted["active"] is True
    assert accepted["deliverables"] == ["a", "b"]
    rows = [
        entry
        for entry in service.store.get_change_log(limit=None)
        if entry.target_id == tid and entry.field == "state"
    ]
    assert rows[0].operation == "reready_on_edit"
    assert (rows[0].old_value, rows[0].new_value) == (state, "ready")
    bumps = [
        entry
        for entry in service.store.get_change_log(limit=None)
        if entry.operation == "bump_revision" and entry.target_id == tid
    ]
    assert len(bumps) == 1
    # A `completed` target's confirm-done gate re-raises with the next completion.
    if state == "completed":
        assert (
            f"target_completed:{tid}" not in service.store.list_acked_attention_ids()
        )


@pytest.mark.parametrize("state", ["blocked", "completed"])
def test_a_human_edit_with_work_bumps_and_re_readies_the_same_way(
    project_root: Path, state: str
) -> None:
    """The human path is the same single write — the staged accept applies
    through it, so a difference here would be a difference at accept time too."""
    service = _service(project_root)
    tid = _settled_with_work(service, state, f"T-{state}")

    result = service.target_update(tid, actor="human", deliverables=["a", "b"])

    assert result["state"] == "ready"
    assert result["revision"] == 1
    assert result["active"] is True
    assert "revision_warning" in result


def test_a_post_revert_ready_target_with_work_stages_and_bumps_on_accept(
    project_root: Path,
) -> None:
    """The failed-dispatch revert leaves the revision alone, so the work the
    earlier rounds produced is still current: the edit stages, not applies."""
    service = _service(project_root)
    tid = _inflight_target(service)
    brief = service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=tid, revision=0,
        round=0, payload={"objective": "derive"},
    )
    service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=tid, revision=0,
        round=0, brief_id=brief["id"], payload={"summary": "a closed round"},
    )
    service.target_transition(tid, to_state="ready", actor="human")

    staged = service.target_update(tid, actor="agent", deliverables=["a", "b"])
    assert staged["staged_pending_edit"] is True

    accepted = service.store.resolve_target_pending_edit(tid, accept=True)
    assert accepted["revision"] == 1
    assert accepted["state"] == "ready"


def test_a_dangling_failed_dispatch_brief_no_longer_forces_a_bump(
    project_root: Path,
) -> None:
    """DR-5's accepted consequence, pinned: a brief is the dispatch instruction,
    not produced work, so a revision carrying only one has nothing to supersede."""
    service = _service(project_root)
    tid = service.store.target_create(
        label="T", deliverables=["a"], state="ready"
    )["id"]
    service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=tid, revision=0,
        round=0, payload={"objective": "derive"},
    )

    result = service.target_update(tid, actor="human", deliverables=["a", "b"])

    assert result["revision"] == 0
    assert "revision_warning" not in result
    assert result["deliverables"] == ["a", "b"]

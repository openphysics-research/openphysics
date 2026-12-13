"""Curation, done or running, cannot be withdrawn behind a target edit.

A revision bump clears the approval of every prenode on the target, so the two
states where that approval is load-bearing — stable nodes already curated from
it, and a Curator mid-promotion — refuse the bump at its one site (the content
edit) and refuse to stage an agent's proposal that could only fail on accept.
No transition bumps, so no transition carries the guard. The delete guard closes
the third route: a target that produced graph nodes is their provenance anchor
and is not disposable.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ConflictError, NotFoundError
from openphysics.store import ensure_project
from openphysics.workflow.transitions import (
    draft_to_ready,
    inflight_to_blocked,
    inflight_to_ready,
    queued_to_inflight,
    queued_to_ready,
    ready_to_queued,
)


NODE_FIELDS = {
    "description": "curated",
    "content": "I(s) = 1",
    "variables_introduced": [],
    "variables_used": [],
    "assumptions": [],
}


def _completed_target_with_prenode(store, make_curatable, *, label="Completed target fixture"):
    """A completed target carrying one APPROVED, still-open prenode."""
    target = store.target_create(label=label)
    draft = store.store_prenode(
        label_stem="s_channel_integral",
        description="s-channel loop integral",
        content="I(s) at one loop",
        target=target["id"],
        revision=target["revision"],
        role_set="calculator",
    )
    handle = draft.draft.draft_handle
    make_curatable(store, handle)
    return target, handle


def _promote(store, handle, *, label="PROMOTED"):
    store.store_node(label=label, draft_handle=handle, **NODE_FIELDS)
    store.mark_draft_resolved(
        draft_handle=handle, resolution_state="resolved", note="curated"
    )


_FORWARD_PATH = {
    "draft": (),
    "ready": ((draft_to_ready, "human"),),
    "queued": ((draft_to_ready, "human"), (ready_to_queued, "system")),
    "inflight": (
        (draft_to_ready, "human"),
        (ready_to_queued, "system"),
        (queued_to_inflight, "system"),
    ),
    "blocked": (
        (draft_to_ready, "human"),
        (ready_to_queued, "system"),
        (queued_to_inflight, "system"),
        (inflight_to_blocked, "system"),
    ),
}


def _target_in_state_with_curated_node(store, state: str) -> str:
    """A target sitting in ``state`` that already carries a curated stable node.

    The node is promoted first, under the user's ``override_review`` — the one
    path that mints a stable node while the target is still mid-flow, which is
    what these cases need. The walk to ``state`` then uses the real edges, so
    the fixture cannot drift from the state machine.
    """
    target = store.target_create(
        label=f"Curated {state}", deliverables=["d"], state="draft", actor="human"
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
        label="PROMOTED", draft_handle=handle, actor="human",
        override_review=True, **NODE_FIELDS,
    )
    store.mark_draft_resolved(
        draft_handle=handle, resolution_state="resolved", note="curated"
    )
    for module, actor in _FORWARD_PATH[state]:
        module.apply(store, target["id"], actor=actor)
    assert store.target_get(target["id"])["state"] == state
    return target["id"]


def _dispatch_curator(store, target_id, *, role_set="curator"):
    """An open (unreported) Curator brief on the target's current revision."""
    return store.upsert_communication(
        kind="brief",
        role_set=role_set,
        target_id=target_id,
        revision=store.target_get(target_id)["revision"],
        payload={"objective": "curate the approved prenodes"},
    )


# ---- curated stable nodes (the permanent condition) -------------------------


def test_content_edit_cannot_bump_a_target_with_curated_nodes(
    project_root: Path, make_curatable
) -> None:
    """The `target_update` bump site: a content edit supersedes this revision's
    work, which is exactly the promoted nodes' provenance."""
    store = ensure_project(project_root)
    target, handle = _completed_target_with_prenode(store, make_curatable)
    _promote(store, handle)

    with pytest.raises(ConflictError, match="curated stable nodes"):
        store.target_update(target["id"], deliverables=["reworked deliverable"])


def test_the_refusal_points_at_a_new_target(
    project_root: Path, make_curatable
) -> None:
    """The condition is permanent — no lifecycle move clears it — so the refusal
    points at creating a new target rather than at any transition."""
    store = ensure_project(project_root)
    target, handle = _completed_target_with_prenode(store, make_curatable)
    _promote(store, handle)

    with pytest.raises(ConflictError) as excinfo:
        store.target_update(target["id"], deliverables=["reworked deliverable"])
    assert "reopen" not in str(excinfo.value).lower()
    assert "create a new target" in str(excinfo.value)


def test_uncurated_prenodes_do_not_freeze_a_completed_target(
    project_root: Path, make_curatable
) -> None:
    """Only promoted (non-prenode) nodes count. Counting prenodes too would make
    a target carrying uncurated drafts permanently un-editable."""
    store = ensure_project(project_root)
    target, _ = _completed_target_with_prenode(store, make_curatable)

    store.target_update(target["id"], deliverables=["reworked deliverable"])
    assert store.target_get(target["id"])["revision"] == target["revision"] + 1


@pytest.mark.parametrize(
    ("from_state", "module", "actor"),
    [
        ("draft", draft_to_ready, "human"),
        ("queued", queued_to_ready, "system"),
        ("inflight", inflight_to_ready, "system"),
    ],
)
def test_edges_into_ready_are_not_guarded(
    project_root: Path, from_state: str, module, actor: str
) -> None:
    """The guard belongs to the bump, and no transition bumps. Every edge into
    `ready` must therefore pass even with curated nodes present — otherwise a
    curated target could never be dispatched again."""
    store = ensure_project(project_root)
    target_id = _target_in_state_with_curated_node(store, from_state)
    revision = store.target_get(target_id)["revision"]

    module.apply(store, target_id, actor=actor)

    assert store.target_get(target_id)["state"] == "ready"
    assert store.target_get(target_id)["revision"] == revision


# ---- curation in flight (the transient condition) ---------------------------


def test_content_edit_refused_while_a_curator_dispatch_is_open(
    project_root: Path, make_curatable
) -> None:
    """Nothing is promoted yet, but the approvals the Curator is working from
    would vanish under the bump."""
    store = ensure_project(project_root)
    target, _ = _completed_target_with_prenode(store, make_curatable)
    _dispatch_curator(store, target["id"])

    with pytest.raises(ConflictError, match="Curator dispatch is in flight"):
        store.target_update(target["id"], deliverables=["reworked deliverable"])


def test_a_composed_curator_role_set_counts(
    project_root: Path, make_curatable
) -> None:
    """Staff keys are `--`-joined role sets; a composed member wearing curator
    is curating."""
    store = ensure_project(project_root)
    target, _ = _completed_target_with_prenode(store, make_curatable)
    _dispatch_curator(store, target["id"], role_set="curator--reviewer")

    with pytest.raises(ConflictError, match="Curator dispatch is in flight"):
        store.target_update(target["id"], deliverables=["reworked deliverable"])


def test_a_non_curator_open_brief_does_not_trip_the_guard(
    project_root: Path, make_curatable
) -> None:
    store = ensure_project(project_root)
    target, _ = _completed_target_with_prenode(store, make_curatable)
    _dispatch_curator(store, target["id"], role_set="calculator")

    store.target_update(target["id"], deliverables=["reworked deliverable"])
    assert store.target_get(target["id"])["revision"] == target["revision"] + 1


def test_a_reported_curator_brief_no_longer_holds_the_guard(
    project_root: Path, make_curatable
) -> None:
    """The condition is transient: it clears when the Curator reports."""
    store = ensure_project(project_root)
    target, _ = _completed_target_with_prenode(store, make_curatable)
    brief = _dispatch_curator(store, target["id"])
    store.upsert_communication(
        kind="report",
        role_set="curator",
        target_id=target["id"],
        revision=0,
        brief_id=brief["id"],
        payload={"summary": "nothing left to promote"},
    )

    store.target_update(target["id"], deliverables=["reworked deliverable"])
    assert store.target_get(target["id"])["revision"] == target["revision"] + 1


def test_a_curator_brief_with_nothing_approved_does_not_trip_the_guard(
    project_root: Path,
) -> None:
    """Both halves must hold: a Curator with no approved prenode to promote
    strands nothing."""
    store = ensure_project(project_root)
    target = store.target_create(label="No approvals", deliverables=["d"])
    store.store_prenode(
        label_stem="unjudged",
        description="d",
        content="c",
        target=target["id"],
        revision=target["revision"],
        role_set="calculator",
    )
    _dispatch_curator(store, target["id"])

    store.target_update(target["id"], deliverables=["reworked deliverable"])
    assert store.target_get(target["id"])["revision"] == target["revision"] + 1


def test_curated_nodes_win_the_message_when_both_conditions_hold(
    project_root: Path, make_curatable
) -> None:
    """One is permanent and one is a wait; telling the user to wait for a report
    that will not unblock them is the worse error."""
    store = ensure_project(project_root)
    target, handle = _completed_target_with_prenode(store, make_curatable)
    second = store.store_prenode(
        label_stem="second_integral",
        description="d",
        content="c",
        target=target["id"],
        revision=target["revision"],
        role_set="calculator",
    )
    make_curatable(store, second.draft.draft_handle)
    _promote(store, handle)
    _dispatch_curator(store, target["id"])

    with pytest.raises(ConflictError, match="curated stable nodes"):
        store.target_update(target["id"], deliverables=["reworked deliverable"])


# ---- the agent path: refuse, do not stage -----------------------------------


def test_an_agent_edit_under_the_guard_refuses_instead_of_staging(
    project_root: Path, make_curatable
) -> None:
    """Staging a proposal whose acceptance can only fail leaves the user a card
    they cannot resolve either way."""
    store = ensure_project(project_root)
    target, handle = _completed_target_with_prenode(store, make_curatable)
    _promote(store, handle)

    with pytest.raises(ConflictError, match="curated stable nodes"):
        store.target_update(
            target["id"],
            actor="agent",
            stage_when_gated=True,
            deliverables=["reworked deliverable"],
        )
    assert store.target_get(target["id"])["pending_edit"] is None


def test_an_agent_edit_outside_the_guard_still_stages(
    project_root: Path, make_curatable
) -> None:
    store = ensure_project(project_root)
    target, _ = _completed_target_with_prenode(store, make_curatable)

    result = store.target_update(
        target["id"],
        actor="agent",
        stage_when_gated=True,
        deliverables=["reworked deliverable"],
    )

    assert result["staged_pending_edit"] is True
    assert store.target_get(target["id"])["pending_edit"]["fields"] == {
        "deliverables": ["reworked deliverable"]
    }


def test_accepting_a_staged_edit_outside_the_guard_applies_and_bumps(
    project_root: Path, make_curatable
) -> None:
    """The other side of the fail-closed rule: where nothing is curated, the
    staged edit resolves exactly as a direct edit would."""
    store = ensure_project(project_root)
    target, _ = _completed_target_with_prenode(store, make_curatable)
    store.target_update(
        target["id"],
        actor="agent",
        stage_when_gated=True,
        deliverables=["reworked deliverable"],
    )

    result = store.resolve_target_pending_edit(target["id"], accept=True)

    assert result["pending_edit"] is None
    assert result["deliverables"] == ["reworked deliverable"]
    assert result["revision"] == target["revision"] + 1


def test_accepting_a_staged_edit_that_the_guard_now_refuses_fails_closed(
    project_root: Path, make_curatable
) -> None:
    """A legacy staged row (staged before the curation landed): Accept refuses
    with the guard's message, Reject still clears it."""
    store = ensure_project(project_root)
    target, handle = _completed_target_with_prenode(store, make_curatable)
    store.target_update(
        target["id"],
        actor="agent",
        stage_when_gated=True,
        deliverables=["reworked deliverable"],
    )
    _promote(store, handle)

    with pytest.raises(ConflictError, match="curated stable nodes"):
        store.resolve_target_pending_edit(target["id"], accept=True)
    assert store.target_get(target["id"])["pending_edit"] is not None

    store.resolve_target_pending_edit(target["id"], accept=False)
    assert store.target_get(target["id"])["pending_edit"] is None


# ---- delete ------------------------------------------------------------------


def test_delete_refuses_a_target_with_open_prenodes(
    project_root: Path, make_curatable
) -> None:
    """`nodes.target_id` is ON DELETE RESTRICT, so a target that still carries a
    prenode cannot go — and an orphan would have no target state left for the
    curation gate to read. Without this guard a delete would launder an approved
    prenode past the completed-target rule."""
    store = ensure_project(project_root)
    target, handle = _completed_target_with_prenode(store, make_curatable)

    with pytest.raises(ConflictError, match="still has an open prenode"):
        store.target_delete(target["id"])


def test_delete_refuses_a_target_whose_prenodes_were_promoted(
    project_root: Path, make_curatable
) -> None:
    """A target that produced graph nodes is their provenance anchor: the FK
    would take the back-link with it and leave the nodes with no recorded origin.
    Such a target is undeletable by design."""
    store = ensure_project(project_root)
    target, handle = _completed_target_with_prenode(store, make_curatable)
    _promote(store, handle)

    with pytest.raises(ConflictError, match="still carries stable graph work"):
        store.target_delete(target["id"])
    assert store.target_get(target["id"])["id"] == target["id"]


def test_delete_takes_a_target_left_with_only_abandoned_husks(
    project_root: Path, make_curatable
) -> None:
    """An abandoned draft launders nothing: the handle is closed for good, so the
    husk can never be curated past the completed-target rule (a re-emission and a
    resolution record are both refused on a closed draft). The delete therefore
    takes the husk and its Stage with the target (`data-model.md` §Targets)."""
    store = ensure_project(project_root)
    target, handle = _completed_target_with_prenode(store, make_curatable)
    store.mark_draft_resolved(
        draft_handle=handle, resolution_state="abandoned", note="dropped"
    )

    removed = store.target_delete(target["id"])

    assert [husk["label"] for husk in removed["removes"]["husks"]] == [handle]
    assert [stage["draft_handle"] for stage in removed["removes"]["stages"]] == [handle]
    with pytest.raises(NotFoundError):
        store.target_get(target["id"])


def test_delete_allows_a_target_with_only_briefs_and_reports(
    project_root: Path,
) -> None:
    """Paperwork is not provenance: only nodes anchor to the target."""
    store = ensure_project(project_root)
    target = store.target_create(label="Paperwork only", deliverables=["d"])
    brief = store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target["id"], revision=0,
        round=0, payload={"objective": "o"},
    )
    store.upsert_communication(
        kind="report", role_set="calculator", target_id=target["id"], revision=0,
        round=0, brief_id=brief["id"], payload={"summary": "s"},
    )

    store.target_delete(target["id"])

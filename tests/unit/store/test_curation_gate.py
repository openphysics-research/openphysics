"""Promotion is gated on Critic approval and on the target's loop concluding.

``store_node(draft_handle=...)`` is the moment a prenode becomes graph content.
The gate lives in the store rather than the MCP tool because promotion arrives
through four paths — ``graph.store_node``, ``graph.store_nodes_batch``, and the
daemon's ``POST /node`` and ``POST /nodes/batch`` — which all funnel through
``_store_node_internal``.

The gate binds an open Stage. A resolved Stage takes a product without it, and
an abandoned Stage takes none.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ConflictError, NotFoundError, ValidationError
from openphysics.store import ensure_project
from openphysics.workflow.transitions import resume


NODE_FIELDS = {
    "description": "curated",
    "content": "I(s) = 1",
    "variables_introduced": [],
    "variables_used": [],
    "assumptions": [],
}


def _seed(store):
    target = store.target_create(label="Curation gate fixture")
    draft = store.store_prenode(
        label_stem="s_channel_integral",
        description="s-channel loop integral",
        content="I(s) at one loop",
        target=target["id"],
        revision=target["revision"],
        role_set="calculator",
    )
    return target, draft.draft.draft_handle


def test_unapproved_prenode_cannot_be_promoted(project_root: Path) -> None:
    store = ensure_project(project_root)
    _, handle = _seed(store)

    with pytest.raises(ConflictError, match="not Critic-APPROVED"):
        store.store_node(label="PROMOTED", draft_handle=handle, **NODE_FIELDS)


def test_approved_prenode_on_a_running_target_waits_for_completion(
    project_root: Path, make_curatable
) -> None:
    """Invariant 1: a revision bump would withdraw this approval, so curation
    waits until the prenode set is final.

    A bumping content edit demonstrates the point rather than merely the state
    check: the bump clears the verdict, so the prenode is both unapproved *and*
    on a target whose loop runs again. That is exactly the outcome curating
    mid-loop would have baked into the graph."""
    store = ensure_project(project_root)
    target, handle = _seed(store)
    make_curatable(store, handle)
    # The prenode is produced work, so the edit bumps and the loop runs again.
    store.target_update(target["id"], deliverables=["a reworked deliverable"])
    assert store.target_get(target["id"])["revision"] == target["revision"] + 1

    with pytest.raises(ConflictError, match="not Critic-APPROVED"):
        store.store_node(label="PROMOTED", draft_handle=handle, **NODE_FIELDS)


def test_approved_prenode_on_a_completed_target_promotes(
    project_root: Path, make_curatable
) -> None:
    store = ensure_project(project_root)
    _, handle = _seed(store)
    make_curatable(store, handle)

    result = store.store_node(label="PROMOTED", draft_handle=handle, **NODE_FIELDS)
    assert result.node is not None


def test_batch_promotion_is_gated_too(project_root: Path) -> None:
    """``store_nodes_batch`` reaches the same chokepoint, so it cannot be used
    to slip an unapproved prenode past the single-node gate.

    The refusal is a per-item outcome, not a raise: the batch reports the item
    with the gate's own reason and the node is not written."""
    store = ensure_project(project_root)
    _, handle = _seed(store)

    result = store.store_nodes_batch(
        [{"label": "PROMOTED", "draft_handle": handle, **NODE_FIELDS}]
    )

    assert result.nodes == []
    assert [item.label for item in result.failed] == ["PROMOTED"]
    assert "not Critic-APPROVED" in result.failed[0].reason
    with pytest.raises(NotFoundError):
        store.get_node("PROMOTED")


def test_abandoning_a_prenode_needs_no_approval(project_root: Path) -> None:
    """Dropping a bad prenode is not promotion; requiring a verdict first would
    trap the author with work no Critic will bless."""
    store = ensure_project(project_root)
    _, handle = _seed(store)

    store.mark_draft_resolved(
        draft_handle=handle, resolution_state="abandoned", note="superseded"
    )
    assert store.get_node(handle).resolution_state == "abandoned"


def test_agent_cannot_set_the_override(project_root: Path) -> None:
    """An agent that could wave the gate away has no gate."""
    store = ensure_project(project_root)
    _, handle = _seed(store)

    with pytest.raises(ValidationError, match="cannot set it"):
        store.store_node(
            label="PROMOTED",
            draft_handle=handle,
            actor="agent",
            override_review=True,
            **NODE_FIELDS,
        )


def test_human_override_promotes_and_is_recorded(project_root: Path) -> None:
    """The PI arbitrates over a Critic's objection; the decision is auditable."""
    store = ensure_project(project_root)
    _, handle = _seed(store)

    store.store_node(
        label="PROMOTED",
        draft_handle=handle,
        actor="human",
        override_review=True,
        **NODE_FIELDS,
    )
    operations = [entry.operation for entry in store.get_change_log(limit=20)]
    assert "curate_review_override" in operations


def test_human_override_into_an_existing_node_is_recorded_too(
    project_root: Path,
) -> None:
    """Promoting into a node that already exists takes the update branch; the
    decision over the gate is the same and leaves the same audit row."""
    store = ensure_project(project_root)
    _, handle = _seed(store)
    store.store_node(label="PROMOTED", actor="human", **NODE_FIELDS)

    store.store_node(
        label="PROMOTED",
        draft_handle=handle,
        actor="human",
        override_review=True,
        content="I(s) = 1 with the resolved draft attached",
        may_update=True,
    )
    rows = [
        entry
        for entry in store.get_change_log(limit=30)
        if entry.operation == "curate_review_override"
    ]
    assert len(rows) == 1
    assert rows[0].new_value == handle


@pytest.mark.parametrize("value", ["false", "true", 1, 0, [], {"on": True}])
def test_store_node_refuses_an_override_review_that_is_not_a_boolean(
    project_root: Path, value: object
) -> None:
    """Both curation conditions test the flag for bare truthiness, so the string
    `"false"` — a caller's explicit *no* — would walk through a lenient check as
    permission to promote. Every non-bool is refused on shape instead, before
    the write is attempted."""
    store = ensure_project(project_root)
    _, handle = _seed(store)

    with pytest.raises(ValidationError) as excinfo:
        store.store_node(
            label="PROMOTED",
            draft_handle=handle,
            actor="human",
            override_review=value,
            **NODE_FIELDS,
        )

    assert str(excinfo.value) == "override_review must be a boolean."
    with pytest.raises(NotFoundError):
        store.get_node("PROMOTED")


def test_a_string_override_does_not_promote_an_unapproved_prenode(
    project_root: Path,
) -> None:
    """The reproduction the shape guard closes: an unapproved prenode on a
    target still running its loop, promoted by a body whose `override_review`
    reads as an explicit no, recording a `curate_review_override` the caller
    never expressed."""
    store = ensure_project(project_root)
    _, handle = _seed(store)

    with pytest.raises(ValidationError, match="must be a boolean"):
        store.store_node(
            label="PROMOTED",
            draft_handle=handle,
            actor="human",
            override_review="false",
            **NODE_FIELDS,
        )

    operations = [entry.operation for entry in store.get_change_log(limit=20)]
    assert "curate_review_override" not in operations


def test_refusal_names_the_override_only_for_the_human(project_root: Path) -> None:
    """The override is the user's to reach for. An agent must not read about it
    in an error it is going to put in its context."""
    store = ensure_project(project_root)
    _, handle = _seed(store)

    with pytest.raises(ConflictError) as agent_refusal:
        store.store_node(
            label="PROMOTED", draft_handle=handle, actor="agent", **NODE_FIELDS
        )
    assert "override_review" not in str(agent_refusal.value)

    with pytest.raises(ConflictError) as human_refusal:
        store.store_node(
            label="PROMOTED", draft_handle=handle, actor="human", **NODE_FIELDS
        )
    assert "override_review=true" in str(human_refusal.value)


def _curate(store, handle: str) -> None:
    """An agent's curation of the approved prenode on its completed target."""
    store.store_node(label="PROMOTED", draft_handle=handle, actor="agent", **NODE_FIELDS)
    store.mark_draft_resolved(draft_handle=handle, resolution_state="resolved")


@pytest.mark.parametrize("change", ["narrative_edited", "target_resumed"])
@pytest.mark.parametrize("resolution", ["open", "resolved"])
def test_the_gate_binds_an_open_stage_and_not_a_resolved_one(
    project_root: Path, make_curatable, resolution: str, change: str
) -> None:
    """After curation the narrative is edited (the hash its verdicts name moves)
    or the target is resumed (it is no longer completed). An open Stage is
    refused in the gate's words; a resolved Stage takes an agent's replacement,
    since its prenode is past curation."""
    store = ensure_project(project_root)
    target, handle = _seed(store)
    make_curatable(store, handle)
    if resolution == "resolved":
        _curate(store, handle)
    if change == "narrative_edited":
        store.update_prenode_text(
            draft_handle=handle, field="content", value="I(s) at one loop, revised"
        )
    else:
        resume.apply(
            store, target["id"], from_state="completed", actor="human",
            reason="one more Stage", answered_report_id=None,
        )

    if resolution == "open":
        words = "not Critic-APPROVED" if change == "narrative_edited" else "which is 'ready'"
        with pytest.raises(ConflictError, match=words):
            store.store_node(
                label="REPLACEMENT", draft_handle=handle, actor="agent", **NODE_FIELDS
            )
        with pytest.raises(NotFoundError):
            store.get_node("REPLACEMENT")
        return
    result = store.store_node(
        label="REPLACEMENT", draft_handle=handle, actor="agent", **NODE_FIELDS
    )
    assert result.operation == "create"
    assert store.get_prenode(handle).target_labels == ["PROMOTED", "REPLACEMENT"]


def test_an_agents_override_is_refused_on_a_resolved_stage_too(
    project_root: Path, make_curatable
) -> None:
    store = ensure_project(project_root)
    _, handle = _seed(store)
    make_curatable(store, handle)
    _curate(store, handle)

    with pytest.raises(ValidationError, match="cannot set it"):
        store.store_node(
            label="REPLACEMENT",
            draft_handle=handle,
            actor="agent",
            override_review=True,
            **NODE_FIELDS,
        )
    with pytest.raises(NotFoundError):
        store.get_node("REPLACEMENT")
    operations = [entry.operation for entry in store.get_change_log(limit=50)]
    assert "curate_review_override" not in operations


@pytest.mark.parametrize("approved", [False, True])
def test_an_abandoned_stage_refuses_a_product_in_the_recordings_words(
    project_root: Path, make_curatable, approved: bool
) -> None:
    """Whether or not its prenode was approved, an abandoned Stage takes no
    product, and says so in the one sentence the recording writes."""
    store = ensure_project(project_root)
    _, handle = _seed(store)
    if approved:
        make_curatable(store, handle)
    store.mark_draft_resolved(
        draft_handle=handle, resolution_state="abandoned", note="superseded"
    )

    with pytest.raises(ConflictError) as excinfo:
        store.store_node(
            label="PROMOTED", draft_handle=handle, actor="agent", **NODE_FIELDS
        )
    assert str(excinfo.value) == (
        f"Draft {handle} is already abandoned; cannot record a new resolution target."
    )
    with pytest.raises(NotFoundError):
        store.get_node("PROMOTED")

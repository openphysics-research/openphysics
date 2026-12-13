"""Curation while Critic review is off (``workflow.max_rounds`` 0).

One store method answers which open prenodes may be curated and on what basis:
``approved`` where some Critic's counting judgment clears the threshold, and,
while review is off, ``review_off`` for a prenode of its target's current
revision that carries no counting judgment. The curation gate, the three
counters and the queue's tag all read it, and a promotion on ``review_off``
writes a ``curate_review_off`` row on the node. No judgment is written.

Driven through the real store, service and MCP tools, because the claims are
about what the tools do to the record.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.errors import ConflictError
from openphysics.mcp import graph_tools
from openphysics.service import BackendService
from openphysics.skills.state_subscriptions import subscription_domains
from openphysics.workflow.transitions import (
    draft_to_ready,
    queued_to_inflight,
    ready_to_queued,
)

CRITIC = "calculator-critic"
THRESHOLD = "WARNING"
MAIN = "orchestrator--assistant"
NODE_FIELDS = {
    "description": "curated",
    "content": "I(s) = 1",
    "variables_introduced": [],
    "variables_used": [],
    "assumptions": [],
}


def _backend(project_root: Path, *, budget: int = 0) -> BackendService:
    backend = BackendService(project_root)
    backend.initialize_project()
    backend.compose_skills()
    _budget(backend, budget)
    return backend


def _budget(backend: BackendService, value: int) -> None:
    backend.set_config(values={"workflow.max_rounds": value}, actor="human")


def _target(backend: BackendService, label: str = "Review off fixture") -> dict:
    target = backend.store.target_create(
        label=label, deliverables=["the integral"], state="draft", actor="human"
    )
    draft_to_ready.apply(backend.store, target["id"], actor="human")
    backend.store.set_target_active(target["id"], active=True)
    ready_to_queued.apply(backend.store, target["id"], actor="system")
    queued_to_inflight.apply(backend.store, target["id"], actor="system")
    return backend.store.target_get(target["id"])


def _prenode(
    backend: BackendService, target: dict, stem: str, content: str = "I(s) at one loop"
) -> str:
    current = backend.store.target_get(target["id"])
    return backend.store.store_prenode(
        label_stem=stem,
        description=f"{stem} result",
        content=content,
        target=current["id"],
        revision=current["revision"],
        role_set="calculator",
    ).draft.draft_handle


def _judge(
    backend: BackendService,
    target: dict,
    handle: str,
    verdict: str,
    *,
    round: int = 0,
) -> None:
    """A Critic's closed round judging ``handle`` at ``verdict``."""
    revision = backend.store.target_get(target["id"])["revision"]
    backend.store.judge_product(
        product_kind="prenode",
        product_ref=handle,
        hash=backend.store.prenode_live_hash(handle),
        critic_role_set=CRITIC,
        verdict=verdict,
        feedback="checked",
        round=round,
        target_id=target["id"],
        revision=revision,
    )
    report = backend.store.upsert_communication(
        kind="report",
        role_set=CRITIC,
        target_id=target["id"],
        revision=revision,
        round=round,
        payload={"summary": f"round {round} closed"},
    )
    backend.store.close_round_judgments(
        critic_role_set=CRITIC,
        round=round,
        target_id=target["id"],
        revision=revision,
        report_id=report["id"],
    )


def _complete(backend: BackendService, target: dict) -> None:
    """The user's Mark completed."""
    backend.complete_target(target["id"], reason="done", actor="human")


def _count(backend: BackendService, target: dict, *, threshold: str = THRESHOLD) -> int:
    return backend.store.count_approved_pending_curation_for_target(
        target_id=target["id"], verdict_threshold=threshold
    )


def _project_count(backend: BackendService) -> int:
    return backend.store.count_approved_pending_curation(verdict_threshold=THRESHOLD)


def _prenode_state(backend: BackendService) -> int:
    return backend._prenode_state_counts(verdict_threshold=THRESHOLD)[
        "approved_pending_curation"
    ]


def _tags(backend: BackendService) -> dict[str, str | None]:
    """Each queue entry's tag, read off the rendered queue."""
    tags: dict[str, str | None] = {}
    for line in graph_tools.graph_get_prenode_queue(backend).splitlines():
        if not line.startswith("- draft:"):
            continue
        handle = line[2:].split(" ", 1)[0]
        if "[APPROVED]" in line:
            tags[handle] = "approved"
        elif "[REVIEW OFF]" in line:
            tags[handle] = "review_off"
        else:
            tags[handle] = None
    return tags


def _bases(backend: BackendService, handles: list[str]) -> dict[str, str | None]:
    found = backend.store.curation_bases(draft_handles=handles)
    return {handle: found.get(handle) for handle in handles}


def _store(backend: BackendService, handle: str, label: str, **extra) -> None:
    backend.store.store_node(label=label, draft_handle=handle, **NODE_FIELDS, **extra)


def _operations(backend: BackendService, label: str) -> list[tuple[str, str]]:
    """The node's change-log rows as ``(operation, actor)``, oldest first."""
    return [
        (row.operation, row.actor)
        for row in reversed(backend.store.get_change_log(limit=None))
        if row.target_kind == "node" and row.node_label_snapshot == label
    ]


def _review_off_rows(backend: BackendService, label: str) -> list[tuple[str, str]]:
    return [row for row in _operations(backend, label) if row[0] == "curate_review_off"]


# ---- never judged ----------------------------------------------------------


def test_before_completion_the_gate_refuses_on_the_target_and_the_queue_tags(
    project_root: Path,
) -> None:
    backend = _backend(project_root)
    target = _target(backend)
    handle = _prenode(backend, target, "alpha")

    with pytest.raises(ConflictError, match="Curation runs once the target is completed"):
        _store(backend, handle, "ALPHA_NODE")
    assert _tags(backend) == {handle: "review_off"}
    assert (_count(backend, target), _project_count(backend), _prenode_state(backend)) == (
        0, 0, 0,
    )


def test_after_mark_completed_each_unjudged_prenode_counts_and_curates(
    project_root: Path,
) -> None:
    backend = _backend(project_root)
    backend.set_config(
        values={"curator.poke_when_approved_prenodes_exceeds": 1}, actor="human"
    )
    target = _target(backend)
    handles = [_prenode(backend, target, stem) for stem in ("alpha", "beta", "gamma")]
    _complete(backend, target)

    assert (_count(backend, target), _project_count(backend), _prenode_state(backend)) == (
        3, 3, 3,
    )
    pokes = backend._smart_stat_pokes(
        config=backend.store.load_config(),
        prenode_state=backend._prenode_state_counts(verdict_threshold=THRESHOLD),
    )
    assert pokes["curator"]["count"] == 3

    # The MCP tool: the create branch, under the agent.
    text = graph_tools.graph_store_node(
        backend, label="ALPHA_NODE", draft_handle=handles[0], **NODE_FIELDS
    )
    assert "ALPHA_NODE" in text
    assert _review_off_rows(backend, "ALPHA_NODE") == [("curate_review_off", "agent")]
    # The update branch writes it again, as the override's row would be.
    _store(backend, handles[0], "ALPHA_NODE", may_update=True)
    assert _review_off_rows(backend, "ALPHA_NODE") == [
        ("curate_review_off", "agent"),
        ("curate_review_off", "agent"),
    ]
    assert backend.store.list_product_judgments() == []

    graph_tools.graph_mark_draft_resolved(
        backend, draft_handle=handles[0], resolution_state="resolved"
    )
    assert (_count(backend, target), _project_count(backend), _prenode_state(backend)) == (
        2, 2, 2,
    )


def test_a_persons_node_route_curates_with_the_row_under_human(
    project_root: Path,
) -> None:
    backend = _backend(project_root)
    target = _target(backend)
    handle = _prenode(backend, target, "alpha")
    _complete(backend, target)
    client = TestClient(create_app(service=backend))

    response = client.post(
        "/node", json={"label": "ALPHA_NODE", "draft_handle": handle, **NODE_FIELDS}
    )

    assert response.status_code == 200, response.text
    assert _review_off_rows(backend, "ALPHA_NODE") == [("curate_review_off", "human")]


def test_a_batch_that_curates_several_writes_one_row_a_product(
    project_root: Path,
) -> None:
    backend = _backend(project_root)
    target = _target(backend)
    alpha = _prenode(backend, target, "alpha")
    beta = _prenode(backend, target, "beta")
    _complete(backend, target)

    result = backend.store.store_nodes_batch(
        [
            {"label": "ALPHA_NODE", "draft_handle": alpha, **NODE_FIELDS},
            {"label": "BETA_NODE", "draft_handle": beta, **NODE_FIELDS},
            {"label": "BROKEN_NODE", "draft_handle": beta, "description": "no content"},
        ]
    )

    assert [item.label for item in result.failed] == ["BROKEN_NODE"]
    assert _review_off_rows(backend, "ALPHA_NODE") == [("curate_review_off", "agent")]
    assert _review_off_rows(backend, "BETA_NODE") == [("curate_review_off", "agent")]
    assert _operations(backend, "BROKEN_NODE") == []


def test_a_product_on_an_already_resolved_stage_writes_no_review_off_row(
    project_root: Path,
) -> None:
    backend = _backend(project_root)
    target = _target(backend)
    handle = _prenode(backend, target, "alpha")
    _complete(backend, target)
    _store(backend, handle, "ALPHA_NODE")
    backend.store.mark_draft_resolved(draft_handle=handle, resolution_state="resolved")

    _store(backend, handle, "ALPHA_REPLACEMENT")

    operations = [operation for operation, _ in _operations(backend, "ALPHA_REPLACEMENT")]
    assert "join_stage" in operations
    assert "curate_review_off" not in operations


# ---- by verdict --------------------------------------------------------------


@pytest.mark.parametrize(("threshold", "verdict"), [("WARNING", "SERIOUS"), ("NOISSUE", "MINOR")])
def test_a_counting_failing_verdict_is_refused_until_its_author_edits(
    project_root: Path, threshold: str, verdict: str
) -> None:
    backend = _backend(project_root)
    backend.patch_config_setting(path="workflow.verdict_threshold", value=threshold)
    target = _target(backend)
    handle = _prenode(backend, target, "alpha")
    _judge(backend, target, handle, verdict)
    _complete(backend, target)

    with pytest.raises(ConflictError, match="is not Critic-APPROVED"):
        _store(backend, handle, "ALPHA_NODE")
    assert _count(backend, target, threshold=threshold) == 0
    assert _tags(backend) == {handle: None}

    _prenode(backend, target, "alpha", content="I(s) corrected at one loop")
    assert _count(backend, target, threshold=threshold) == 1
    assert _tags(backend) == {handle: "review_off"}
    queue = graph_tools.graph_get_prenode_queue(backend)
    assert "changed since: content" in queue
    assert "awaits a fresh verdict" not in queue
    _store(backend, handle, "ALPHA_NODE")
    assert _review_off_rows(backend, "ALPHA_NODE") == [("curate_review_off", "agent")]


@pytest.mark.parametrize("threshold", ["WARNING", "NOISSUE"])
def test_a_counting_approving_verdict_curates_as_approved(
    project_root: Path, threshold: str
) -> None:
    backend = _backend(project_root)
    backend.patch_config_setting(path="workflow.verdict_threshold", value=threshold)
    target = _target(backend)
    handle = _prenode(backend, target, "alpha")
    _judge(backend, target, handle, "NOISSUE")
    _complete(backend, target)

    assert _tags(backend) == {handle: "approved"}
    _store(backend, handle, "ALPHA_NODE")
    assert _review_off_rows(backend, "ALPHA_NODE") == []


# ---- by revision -------------------------------------------------------------


def test_a_prenode_of_an_earlier_revision_has_no_review_off_basis(
    project_root: Path,
) -> None:
    backend = _backend(project_root)
    target = _target(backend)
    old = _prenode(backend, target, "old")
    keep = _prenode(backend, target, "keep")
    backend.store.target_update(target["id"], deliverables=["a reworked integral"])
    assert backend.store.target_get(target["id"])["revision"] == 1
    _prenode(backend, target, "keep")
    _complete(backend, target)

    assert _bases(backend, [old, keep]) == {old: None, keep: "review_off"}
    assert _count(backend, target) == 1
    assert _tags(backend) == {old: None, keep: "review_off"}
    with pytest.raises(ConflictError, match="is not Critic-APPROVED"):
        _store(backend, old, "OLD_NODE")
    _store(backend, keep, "KEEP_NODE")


@pytest.mark.parametrize("budget", [4, 0])
def test_an_earlier_revisions_prenode_a_current_critic_approved_stays_approved(
    project_root: Path, budget: int
) -> None:
    backend = _backend(project_root, budget=budget)
    target = _target(backend)
    old = _prenode(backend, target, "old")
    backend.store.target_update(target["id"], deliverables=["a reworked integral"])
    _judge(backend, target, old, "NOISSUE")
    _complete(backend, target)

    assert _bases(backend, [old]) == {old: "approved"}
    assert _count(backend, target) == 1
    assert _tags(backend) == {old: "approved"}
    _store(backend, old, "OLD_NODE")


# ---- the tag agrees with the method -----------------------------------------


def test_the_queue_tag_agrees_with_the_method_over_the_histories(
    project_root: Path,
) -> None:
    backend = _backend(project_root)
    target = _target(backend)
    never = _prenode(backend, target, "never")
    failing = _prenode(backend, target, "failing")
    approving = _prenode(backend, target, "approving")
    lapsed = _prenode(backend, target, "lapsed")
    for handle, verdict in ((failing, "SERIOUS"), (approving, "NOISSUE"), (lapsed, "NOISSUE")):
        _judge(backend, target, handle, verdict)
    _prenode(backend, target, "lapsed", content="I(s) rewritten")
    handles = [never, failing, approving, lapsed]

    def agree() -> dict[str, str | None]:
        bases = _bases(backend, handles)
        assert _tags(backend) == bases
        return bases

    assert agree() == {
        never: "review_off", failing: None, approving: "approved", lapsed: "review_off",
    }
    _complete(backend, target)
    agree()
    _budget(backend, 1)
    assert agree() == {never: None, failing: None, approving: "approved", lapsed: None}


# ---- the budget above 0 --------------------------------------------------


def test_with_the_budget_at_one_an_unjudged_prenode_is_refused(
    project_root: Path,
) -> None:
    backend = _backend(project_root, budget=1)
    target = _target(backend)
    handle = _prenode(backend, target, "alpha")
    _complete(backend, target)

    with pytest.raises(ConflictError, match="is not Critic-APPROVED"):
        _store(backend, handle, "ALPHA_NODE")
    assert (_count(backend, target), _project_count(backend), _prenode_state(backend)) == (
        0, 0, 0,
    )
    assert _tags(backend) == {handle: None}


def test_a_report_at_four_then_the_budget_at_zero_and_the_users_completion(
    project_root: Path,
) -> None:
    backend = _backend(project_root, budget=4)
    target = _target(backend)
    handle = _prenode(backend, target, "alpha")
    brief = backend.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target["id"],
        revision=0, round=0, payload={"objective": "the integral"},
    )
    backend.store.upsert_communication(
        kind="report", role_set="calculator", target_id=target["id"],
        revision=0, round=0, brief_id=brief["id"], payload={"summary": "done"},
    )
    _budget(backend, 0)
    _complete(backend, target)

    _store(backend, handle, "ALPHA_NODE")
    assert _review_off_rows(backend, "ALPHA_NODE") == [("curate_review_off", "agent")]


def test_back_at_four_the_uncurated_are_the_critics_to_judge(
    project_root: Path,
) -> None:
    backend = _backend(project_root)
    target = _target(backend)
    alpha = _prenode(backend, target, "alpha")
    beta = _prenode(backend, target, "beta")
    _complete(backend, target)
    _store(backend, alpha, "ALPHA_NODE")
    backend.store.mark_draft_resolved(draft_handle=alpha, resolution_state="resolved")

    _budget(backend, 4)

    with pytest.raises(ConflictError, match="is not Critic-APPROVED"):
        _store(backend, beta, "BETA_NODE")
    assert _count(backend, target) == 0
    assert beta in backend.unjudged_products(target["id"], CRITIC)
    # The node curated while review was off stays.
    backend.store.get_node("ALPHA_NODE")


# ---- the guard and the override -------------------------------------------


@pytest.mark.parametrize(("budget", "refused"), [(0, True), (4, False)])
def test_a_bump_is_refused_as_curation_in_flight_while_review_is_off(
    project_root: Path, budget: int, refused: bool
) -> None:
    backend = _backend(project_root, budget=budget)
    target = _target(backend)
    _prenode(backend, target, "alpha")
    _complete(backend, target)
    backend.store.upsert_communication(
        kind="brief", role_set="curator", target_id=target["id"],
        revision=0, round=0, payload={"objective": "curate"},
    )

    if refused:
        with pytest.raises(ConflictError, match="A Curator dispatch is in flight"):
            backend.store.target_update(target["id"], deliverables=["reworked"])
    else:
        backend.store.target_update(target["id"], deliverables=["reworked"])
        assert backend.store.target_get(target["id"])["revision"] == 1


@pytest.mark.parametrize("budget", [0, 4])
def test_the_users_override_writes_the_override_row_alone(
    project_root: Path, budget: int
) -> None:
    backend = _backend(project_root, budget=budget)
    target = _target(backend)
    handle = _prenode(backend, target, "alpha")
    _judge(backend, target, handle, "SERIOUS")
    _complete(backend, target)

    _store(backend, handle, "ALPHA_NODE", actor="human", override_review=True)

    operations = [operation for operation, _ in _operations(backend, "ALPHA_NODE")]
    assert "curate_review_override" in operations
    assert "curate_review_off" not in operations


# ---- what is served --------------------------------------------------------


def _serve(backend: BackendService) -> dict:
    return backend.get_workflow_status(role_set=MAIN, session_id="main-1")


def test_a_serve_after_the_budget_alone_changed_carries_the_count(
    project_root: Path,
) -> None:
    backend = _backend(project_root, budget=4)
    target = _target(backend)
    _prenode(backend, target, "alpha")
    _prenode(backend, target, "beta")
    _complete(backend, target)
    _serve(backend)

    _budget(backend, 0)
    served = _serve(backend)["subscriptions"]

    assert served["prenode_state"]["data"]["approved_pending_curation"] == 2


def test_a_serve_after_the_users_completion_carries_the_count_and_the_poke(
    project_root: Path,
) -> None:
    backend = _backend(project_root)
    backend.set_config(
        values={"curator.poke_when_approved_prenodes_exceeds": 1}, actor="human"
    )
    target = _target(backend)
    _prenode(backend, target, "alpha")
    _prenode(backend, target, "beta")
    _serve(backend)

    _complete(backend, target)
    served = _serve(backend)["subscriptions"]

    assert served["prenode_state"]["data"]["approved_pending_curation"] == 2
    assert served["pokes"]["data"]["pokes"]["curator"]["count"] == 2
    # The queue's ready/blocked line reads the target's state, so it is served
    # again with the completion too.
    assert "prenode_queue_summary" in served


def test_the_blocks_that_count_what_awaits_curation_follow_the_budget_and_the_targets() -> None:
    """A completion moves ``targets`` alone and a change of the budget
    ``settings`` alone; the curation count reads both."""
    domains = subscription_domains()
    assert {"settings", "targets"} <= set(domains["prenode_state"])
    assert "targets" in domains["pokes"]
    assert "targets" in domains["prenode_queue_summary"]

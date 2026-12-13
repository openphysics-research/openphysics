"""``POST /subagent/stop`` integration test."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService
from openphysics.store.product_judgments import Product
from openphysics.workflow.transitions import (
    draft_to_ready,
    queued_to_inflight,
    ready_to_queued,
)


def _walk_to_inflight(service: BackendService, target_id: str) -> None:
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")


def _init_with_inflight_brief(project_root: Path) -> tuple[BackendService, str, str]:
    service = BackendService(project_root)
    service.initialize_project()
    # The completion review gate resolves role-set keys against the
    # composed manifest, so the fixture composes once.
    service.compose_skills()
    target = service.store.target_create(label="T", deliverables=["thing"], state="draft", actor="human")
    target_id = target["id"]
    draft_to_ready.apply(service.store, target_id, actor="human")
    _walk_to_inflight(service, target_id)
    brief = service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target_id, revision=0, round=1
    )
    return service, target_id, brief["id"]


def _close_loop(
    service: BackendService,
    target_id: str,
    author_brief_id: str,
    *,
    round: int = 1,
    critic_payload: dict | None = None,
) -> str:
    """Conclude the loop in review: the author's closing report, then the
    critic's brief and closing report. Returns the critic's brief id."""
    service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=target_id, revision=0,
        round=round, brief_id=author_brief_id,
    )
    critic_brief = service.store.upsert_communication(
        kind="brief", role_set="calculator-critic", target_id=target_id,
        revision=0, round=round,
    )
    # A target completes only when the target-completion verdict counts and
    # passes, so the round that closes the loop casts it.
    service.store.judge_product(
        product_kind="target_completion",
        product_ref=target_id,
        hash=service.store.live_product_hash(
            Product(kind="target_completion", ref=target_id)
        ),
        critic_role_set="calculator-critic",
        verdict="NOISSUE",
        feedback="the deliverables are met",
        round=round,
        target_id=target_id,
        revision=0,
    )
    report = service.store.upsert_communication(
        kind="report", role_set="calculator-critic", target_id=target_id,
        revision=0, round=round, brief_id=critic_brief["id"],
        payload=critic_payload or {"summary": "reviewed"},
    )
    service.store.close_round_judgments(
        critic_role_set="calculator-critic", round=round,
        target_id=target_id, revision=0, report_id=report["id"],
    )
    return critic_brief["id"]


def test_post_subagent_stop_noop_without_attribution(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    client = TestClient(create_app(service=service))
    response = client.post("/subagent/stop", json={})
    assert response.status_code == 200
    body = response.json()
    assert body["transitioned"] is False
    assert "no target attribution" in body["reason"]


def test_post_subagent_stop_completes_target_when_report_landed(
    project_root: Path,
) -> None:
    service, target_id, brief_id = _init_with_inflight_brief(project_root)
    critic_brief_id = _close_loop(service, target_id, brief_id)
    client = TestClient(create_app(service=service))
    response = client.post(
        "/subagent/stop",
        json={"target_id": target_id, "brief_id": critic_brief_id},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["transitioned"] is True
    assert body["new_state"] == "completed"
    assert service.store.target_get(target_id)["state"] == "completed"


def test_post_subagent_stop_author_report_does_not_complete(
    project_root: Path,
) -> None:
    """Regression pin over HTTP: the author's own complete closing
    report leaves the target inflight — completion waits for the critic."""
    service, target_id, brief_id = _init_with_inflight_brief(project_root)
    service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=target_id, revision=0, round=1,
        brief_id=brief_id,
    )
    client = TestClient(create_app(service=service))
    response = client.post(
        "/subagent/stop",
        json={"target_id": target_id, "brief_id": brief_id},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["transitioned"] is False
    assert body["reason"] == "the closing report is the author's, not the Critic's"
    assert service.store.target_get(target_id)["state"] == "inflight"


def test_post_subagent_stop_incomplete_report_keeps_target_inflight(
    project_root: Path,
) -> None:
    """An incomplete report closes the run but does not auto-complete the
    target: it stays inflight for the orchestrator to accept / re-dispatch
    (daemon-api-contract.md POST /subagent/stop)."""
    service, target_id, brief_id = _init_with_inflight_brief(project_root)
    service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target_id,
        revision=0,
        round=1,
        payload={"summary": "partial", "incomplete": True},
        brief_id=brief_id,
    )
    client = TestClient(create_app(service=service))
    response = client.post(
        "/subagent/stop",
        json={"target_id": target_id, "brief_id": brief_id},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["transitioned"] is False
    assert "incomplete" in body["reason"]
    assert service.store.target_get(target_id)["state"] == "inflight"


def test_post_subagent_stop_complete_report_still_completes_target(
    project_root: Path,
) -> None:
    """Guard against over-gating: a critic report explicitly flagged complete
    (incomplete=False) auto-advances exactly as a flagless one does."""
    service, target_id, brief_id = _init_with_inflight_brief(project_root)
    critic_brief_id = _close_loop(
        service, target_id, brief_id,
        critic_payload={"summary": "done", "incomplete": False},
    )
    client = TestClient(create_app(service=service))
    response = client.post(
        "/subagent/stop",
        json={"target_id": target_id, "brief_id": critic_brief_id},
    )
    assert response.status_code == 200
    assert response.json()["transitioned"] is True
    assert service.store.target_get(target_id)["state"] == "completed"


def test_post_subagent_stop_preserves_state_when_report_missing(
    project_root: Path,
) -> None:
    service, target_id, brief_id = _init_with_inflight_brief(project_root)
    client = TestClient(create_app(service=service))
    response = client.post(
        "/subagent/stop",
        json={"target_id": target_id, "brief_id": brief_id},
    )
    assert response.status_code == 200
    assert response.json()["transitioned"] is False
    assert service.store.target_get(target_id)["state"] == "inflight"


def test_post_subagent_stop_target_id_with_role_and_round_completes_target(
    project_root: Path,
) -> None:
    """``daemon-api-contract.md`` §SubagentStop: ``target_id`` is a
    reliable attribution path. With ``role`` and ``round`` the daemon
    resolves the closing brief by composite key; with only ``target_id``
    it falls through to the open-brief gate.
    """
    service, target_id, brief_id = _init_with_inflight_brief(project_root)
    _close_loop(service, target_id, brief_id)
    client = TestClient(create_app(service=service))
    response = client.post(
        "/subagent/stop",
        json={"target_id": target_id, "role_set": "calculator-critic", "round": 1},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["transitioned"] is True
    assert body["new_state"] == "completed"
    assert service.store.target_get(target_id)["state"] == "completed"


def test_post_subagent_stop_target_id_only_completes_when_no_open_briefs(
    project_root: Path,
) -> None:
    """With ``target_id`` alone (no role/round/brief_id) the resolver
    cannot single out one brief, so the gate collapses to the
    contract's other condition: no open briefs remain.
    """
    service, target_id, brief_id = _init_with_inflight_brief(project_root)
    _close_loop(service, target_id, brief_id)
    client = TestClient(create_app(service=service))
    response = client.post(
        "/subagent/stop",
        json={"target_id": target_id},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["transitioned"] is True
    assert body["new_state"] == "completed"


def test_post_subagent_stop_target_id_only_uses_latest_report_not_stale_incomplete(
    project_root: Path,
) -> None:
    """On the brief-less (bare ``target_id``) path the gate reads the *most
    recent* report, not any report ever written. A stale incomplete report
    from an earlier round must not hold a target that was re-worked to a
    complete report in a later round."""
    service, target_id, brief_id = _init_with_inflight_brief(project_root)
    # Round 1: an incomplete report (the abandoned earlier attempt) on the
    # round-1 brief.
    service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=target_id, revision=0, round=1,
        payload={"summary": "first try", "incomplete": True},
        brief_id=brief_id,
    )
    # Round 2: the re-worked loop, concluded in review.
    brief2 = service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target_id, revision=0, round=2
    )
    _close_loop(service, target_id, brief2["id"], round=2)
    client = TestClient(create_app(service=service))
    response = client.post("/subagent/stop", json={"target_id": target_id})
    assert response.status_code == 200
    assert response.json()["transitioned"] is True
    assert service.store.target_get(target_id)["state"] == "completed"


def test_post_subagent_stop_target_id_only_preserves_state_when_open_briefs_remain(
    project_root: Path,
) -> None:
    service, target_id, brief_id = _init_with_inflight_brief(project_root)
    # Close the first brief with its report so the brief-has-report
    # gate passes; then add a second brief with no report so the
    # no-open-briefs gate must block.
    service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=target_id, revision=0, round=1,
        brief_id=brief_id,
    )
    service.store.upsert_communication(
        kind="brief", role_set="calculator-critic", target_id=target_id, revision=0, round=1
    )
    client = TestClient(create_app(service=service))
    response = client.post(
        "/subagent/stop",
        json={"target_id": target_id, "role_set": "calculator", "round": 1},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["transitioned"] is False
    assert body["reason"] == "another brief of the target is open"
    assert service.store.target_get(target_id)["state"] == "inflight"


def test_post_subagent_stop_target_id_only_preserves_state_when_no_briefs_exist(
    project_root: Path,
) -> None:
    """Regression: an ``inflight`` target with zero communications
    must NOT transition to ``completed`` on a ``target_id``-only stop.
    The contract requires positive evidence of at least one closing
    ``comm.write_report`` row; an empty brief list satisfies "no open briefs
    remain" vacuously without satisfying the closing-report half.
    """
    service = BackendService(project_root)
    service.initialize_project()
    target = service.store.target_create(label="T-empty", deliverables=["thing"], state="draft", actor="human")
    target_id = target["id"]
    draft_to_ready.apply(service.store, target_id, actor="human")
    _walk_to_inflight(service, target_id)

    client = TestClient(create_app(service=service))
    response = client.post("/subagent/stop", json={"target_id": target_id})
    assert response.status_code == 200
    body = response.json()
    assert body["transitioned"] is False
    assert body["reason"] == "no closing report"
    assert service.store.target_get(target_id)["state"] == "inflight"

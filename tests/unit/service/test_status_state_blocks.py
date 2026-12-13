"""The startup-state blocks a dispatched agent reads first: an absent
project-guidance set renders nothing, a brief's own target resolves as a
target rather than as a missing node, and the readiness summary names the
checks it counts."""

from __future__ import annotations

from pathlib import Path

from openphysics.formatting.subscriptions import render_subscription
from openphysics.service import BackendService


def _backend(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def test_project_guidance_block_is_silent_without_enabled_entries(tmp_path: Path) -> None:
    service = _backend(tmp_path / "proj")
    sub = service._subscription_project_guidance()
    assert sub["status"] == "empty"
    assert sub["data"]["entry_count"] == 0
    assert render_subscription(sub) == []


def test_project_guidance_block_renders_enabled_entries(tmp_path: Path) -> None:
    service = _backend(tmp_path / "proj")
    service.store.update_project_guidance(
        entries=[{"title": "Signature", "content": "Mostly plus.", "enabled": True}],
        actor="human",
    )
    sub = service._subscription_project_guidance()
    assert sub["status"] == "available"
    lines = render_subscription(sub)
    assert any("Mostly plus." in line for line in lines)


def test_target_state_resolves_a_target_label_as_a_target(tmp_path: Path) -> None:
    service = _backend(tmp_path / "proj")
    created = service.store.target_create(
        label="LIFT_COMPLEMENT_IDENTITY",
        type="essential",
        deliverables=["The identity."],
        actor="human",
    )
    sub = service._subscription_target_state(targets=[created["label"]])
    assert sub["status"] == "available"
    assert sub["warnings"] == []
    [row] = sub["data"]["targets"]
    assert row["kind"] == "target"
    assert row["exists"] is True
    assert row["state"] == created["state"]
    assert row["revision"] == 0
    rendered = "\n".join(render_subscription(sub))
    assert "LIFT_COMPLEMENT_IDENTITY [target:" in rendered
    assert "not found" not in rendered


def test_target_state_still_reports_a_missing_node(tmp_path: Path) -> None:
    service = _backend(tmp_path / "proj")
    sub = service._subscription_target_state(targets=["NO_SUCH_NODE"])
    assert sub["status"] == "degraded"
    [row] = sub["data"]["targets"]
    assert row["exists"] is False


def test_readiness_summary_names_the_failing_checks(tmp_path: Path, monkeypatch) -> None:
    service = _backend(tmp_path / "proj")
    monkeypatch.setattr(
        service,
        "readiness_for_agent",
        lambda: {
            "checks": [
                {"id": "capability_literature_arxiv_reachable", "label": "arXiv reachability", "status": "warning", "message": "arXiv is not reachable."},
                {"id": "capability_mathematica_kernel", "label": "Mathematica kernel", "status": "ready", "message": "ok"},
            ]
        },
    )
    sub = service._subscription_readiness_summary(subscription_id="readiness_summary")
    assert sub["summary"] == "1 provider/capability readiness issue(s): arXiv reachability [warning]."
    assert sub["status"] == "available"
    assert sub["warnings"] == ["arXiv is not reachable."]
    clean = lambda: {"checks": [{"id": "x", "label": "X", "status": "ready"}]}  # noqa: E731
    monkeypatch.setattr(service, "readiness_for_agent", clean)
    assert service._subscription_readiness_summary(subscription_id="readiness_summary")["summary"] == "0 provider/capability readiness issue(s)."

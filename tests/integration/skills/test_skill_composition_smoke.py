from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService


def test_default_composition_reports_contract_shape(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    # Pin an explicit two-bundle staff (main + one calculator subagent) so the
    # diagnostic-report shape is exercised on a known small set rather than the
    # full default roster.
    service.update_staff_setting(
        [
            {"uid": "main-1", "slot": "main", "enabled": True, "roles": ["orchestrator"]},
            {"uid": "sub-der", "slot": "subagent", "enabled": True, "roles": ["calculator"]},
        ]
    )

    result = service.compose_skills()

    assert result["ok"] is True
    bundle_ids = {b["bundle_id"] for b in result["bundles"]}
    assert "staff.orchestrator" in bundle_ids
    assert "staff.calculator" in bundle_ids

    reports_by_id = {
        report["bundle_id"]: report
        for report in result["diagnostic_report"]["bundles"]
    }
    orchestrator = reports_by_id["staff.orchestrator"]
    assert orchestrator["required_tokens_present"]["workflow.get_status"] is True
    assert orchestrator["section_weights"]
    assert "role.orchestrator" in orchestrator["source_block_ids"]
    calculator = reports_by_id["staff.calculator"]
    assert "role.calculator" in calculator["source_block_ids"]
    assert any(
        item["source"] == "visibility"
        for item in result["diagnostic_report"]["compatibility_degradations"]
    )


def test_salience_startup_token_keys_on_slot_not_role(project_root: Path) -> None:
    """The startup-token guard expects workflow.get_status for EVERY main-agent
    bundle (Assistant included, not only the Orchestrator) and comm.get_brief for
    subagents; standalone capability bundles are not checked at all.
    """
    service = BackendService(project_root)
    service.initialize_project()
    # Stage split-AO explicitly (the default is now joint-AO, one merged bundle)
    # so this test can assert on the separate orchestrator + assistant bundles.
    service.set_assistant_orchestrator("split")
    result = service.compose_skills()
    report = result["diagnostic_report"]
    reports_by_id = {r["bundle_id"]: r for r in report["bundles"]}

    # Both main personas guard on workflow.get_status (the Assistant is no longer
    # mis-treated as a brief-reading subagent).
    assert reports_by_id["staff.orchestrator"]["required_tokens_present"]["workflow.get_status"] is True
    assert reports_by_id["staff.assistant"]["required_tokens_present"]["workflow.get_status"] is True

    # Standalone capability bundles carry no startup-token requirement → no noise.
    cap_reports = [r for r in report["bundles"] if r["bundle_kind"] != "staff"]
    assert cap_reports, "expected at least one capability bundle"
    for cap in cap_reports:
        assert cap["required_tokens_present"] == {}
    assert not any("capability." in w for w in report["salience_risk_warnings"])


def test_delegated_workflow_composes_subagent_bundles(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.store.update_staff_setting(
        [
            {"uid": "main-1", "slot": "main", "enabled": True,
             "roles": ["orchestrator", "calculator"]},
            {"uid": "sub-cur", "slot": "subagent", "enabled": True, "roles": ["curator"]},
            {"uid": "sub-rev", "slot": "subagent", "enabled": True, "roles": ["reviewer"]},
        ]
    )

    composition = service.compose_skills()
    bundle_ids = {bundle["bundle_id"] for bundle in composition["bundles"]}
    assert {"staff.orchestrator--calculator", "staff.curator", "staff.reviewer"} <= bundle_ids
    for report in composition["diagnostic_report"]["bundles"]:
        if report["bundle_kind"] == "staff":
            # Main-agent bundles open with workflow.get_status; subagents open by
            # reading their brief via comm.get_brief (Model A).
            token = (
                "workflow.get_status"
                if report["bundle_id"] == "staff.orchestrator--calculator"
                else "comm.get_brief"
            )
            assert report["required_tokens_present"][token] is True

    startup = service.get_startup_brief("reviewer", targets=["TARGET"])
    assert "verification_frontier_summary" in startup["subscriptions"]
    assert "review_blockers_summary" in startup["subscriptions"]


def test_disabled_capability_excludes_capability_block(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.store.update_staff_setting(
        [
            {"uid": "main-1", "slot": "main", "enabled": True,
             "roles": ["orchestrator", "calculator"]},
        ]
    )
    service.store.patch_config("capabilities", {"mathematica": {"enabled": False}})

    result = service.compose_skills()

    bundle_ids = {bundle["bundle_id"] for bundle in result["bundles"]}
    assert "capability.mathematica" not in bundle_ids
    member = next(
        bundle for bundle in result["bundles"] if bundle["bundle_id"] == "staff.orchestrator--calculator"
    )
    assert "capability.mathematica" not in member["source_block_ids"]
    assert result["ok"] is True


def test_launch_startup_reports_status_updates(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    draft = service.store.store_prenode(
        label_stem="tmp smoke",
        description="Smoke-test draft",
        content="Placeholder smoke derivation.",
        dependencies=[],
    )
    # Staff a Curator so its staff-member bundle is composed (briefs key on the
    # staff member's role-set; an unstaffed role has no resolvable subscriptions).
    # Stage split-AO explicitly (separate orchestrator + assistant main members)
    # so role_set="orchestrator" resolves, independent of the seed roster's shape
    # (the default is now joint-AO, one merged member).
    config = service.store.load_config()
    config["staff"] = [
        {"uid": "main-o", "slot": "main", "enabled": True, "roles": ["orchestrator"]},
        {"uid": "main-a", "slot": "main", "enabled": True, "roles": ["assistant"]},
        {"uid": "sub-curator", "slot": "subagent", "enabled": True, "roles": ["curator"]},
    ]
    service.store.save_config(config)
    service.compose_skills()

    startup = service.get_startup_brief("curator", targets=[draft.draft.draft_handle])
    # Role-set-driven (#20/#58): the Orchestrator subscribes to prenode_queue_summary.
    status = service.get_workflow_status(role_set="orchestrator")

    assert startup["subscriptions"]["target_state"]["data"]["targets"][0]["exists"] is True
    assert status["subscriptions"]["prenode_queue_summary"]["data"]["counts"]["open"] == 1

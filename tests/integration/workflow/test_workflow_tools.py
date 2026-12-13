from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService


def _staff_curator(service: BackendService) -> None:
    """Add a Curator subagent so its staff-member bundle is composed."""
    config = service.store.load_config()
    config["staff"] = list(config.get("staff") or []) + [
        {"uid": "sub-curator", "slot": "subagent", "enabled": True, "roles": ["curator"]}
    ]
    service.store.save_config(config)
    service.compose_skills()


def test_startup_brief_uses_role_subscription_and_explicit_state(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    _staff_curator(service)
    draft = service.store.store_prenode(
        label_stem="tmp integral",
        description="Draft integral expansion",
        content="Expanded the scalar integral semantically.",
        dependencies=[],
    )

    # The brief's role is the staff member's role-set key (here a single role).
    startup = service.get_startup_brief("curator", targets=[draft.draft.draft_handle])

    assert startup["role_set"] == "curator"
    assert startup["targets"] == [draft.draft.draft_handle]
    assert set(startup["subscriptions"]) == {
        "project_guidance",
        "conventions",
        "target_state",
        "prenode_queue",
    }
    assert startup["subscriptions"]["target_state"]["data"]["targets"][0]["kind"] == "draft_handle"
    assert startup["subscriptions"]["prenode_queue"]["data"]["counts"]["ready"] == 1


def test_startup_brief_warns_on_unknown_role_set(project_root: Path) -> None:
    # Subscription resolution converges with workflow.get_status (#58): an
    # unknown/unstaffed role-set key yields empty subscriptions + an actionable
    # warning, not a raise. (write-time validation in comm.write_brief is the
    # hard gate; by read time the brief's role is already known-good.)
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()

    startup = service.get_startup_brief("unknown-role")
    assert startup["subscriptions"] == {}
    assert any("role-set key" in w for w in startup["warnings"])


def test_turn_status_returns_observed_session_when_present(
    project_root: Path, monkeypatch
) -> None:
    """End-to-end: when a Codex transcript has been observed, the
    ``workflow.get_turn_status`` MCP tool's backing service method
    returns real session data (not the legacy "not yet implemented"
    stub envelope).
    """
    import json as _json

    codex_home = project_root.parent / ".codex-turn-status"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    sessions_dir = codex_home / "sessions" / "2026" / "05" / "26"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    rollout = sessions_dir / "rollout-agent-X.jsonl"
    rollout.write_text(
        _json.dumps(
            {
                "timestamp": "2026-05-26T18:00:00Z",
                "type": "session_meta",
                "payload": {
                    "id": "agent-X",
                    "timestamp": "2026-05-26T18:00:00Z",
                        "cwd": str(project_root),
                    "originator": "codex_vscode",
                    "model": "gpt-5.4",
                },
            }
        )
        + "\n"
        + _json.dumps(
            {
                "timestamp": "2026-05-26T18:00:01Z",
                "type": "event_msg",
                "payload": {"type": "task_started", "turn_id": "turn-1"},
            }
        )
        + "\n"
        + _json.dumps(
            {
                "timestamp": "2026-05-26T18:00:02Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "report_write",
                    "namespace": "mcp__openphysics__",
                    "arguments": _json.dumps({"brief_id": "brief-1"}),
                    "call_id": "rw-1",
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )

    from openphysics.providers.codex import CodexAdapter
    from openphysics.transcripts import TranscriptWatcher

    service = BackendService(project_root)
    service.initialize_project()
    adapter = CodexAdapter(codex_home=codex_home)
    service._provider = adapter
    service._transcripts = TranscriptWatcher(adapter, project_root, logger=service.logger)

    status = service.get_turn_status(session_id="agent-X")
    assert status["ok"] is True
    assert status["session_id"] == "agent-X"
    assert status["provider"] == "codex"
    assert status["current_turn"] is not None
    assert status["current_turn"]["turn_id"] == "turn-1"
    assert status["current_turn"]["tool_call_count"] >= 1

    log = service.get_turn_log(session_id="agent-X")
    assert log["ok"] is True
    assert log["session_id"] == "agent-X"
    assert len(log["turns"]) >= 1
    assert log["turns"][0]["turn_id"] == "turn-1"
    # Codex emits the tool name as ``report_write`` under namespace
    # ``mcp__openphysics__``; the observation's ``tool_id`` is the
    # ``rsplit("__", 1)[-1]`` form. The exact wire form is what matters
    # for transcript-side identification, so check both surfaces.
    tool_calls = log["turns"][0]["tool_calls"]
    assert tool_calls, "Expected at least one tool call in the observed turn."
    assert any(
        "report" in (call.get("tool_id") or "").lower()
        or "report" in (call.get("name") or "").lower()
        for call in tool_calls
    ), f"No report-related tool call surfaced in {tool_calls!r}"


def test_turn_status_reports_missing_session(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    result = service.get_turn_status(session_id="does-not-exist")
    assert result["ok"] is False
    assert any("session_id" == err.get("field") for err in result["errors"])


def test_readiness_summary_uses_contract_status_enum(project_root: Path) -> None:
    """Regression: ``_fragment_readiness_summary`` previously compared
    ``status != "pass"`` and ``check.get("blocks")`` — both legacy after
    the readiness shape moved to the contract enum
    (``ready``/``warning``/``blocking``/``unknown``). Under the old code
    every contract-conformant row (``status="ready"``) was mis-flagged
    as an issue. Pin the contract invariant: every row in ``issues``
    must have a non-``ready`` status, and ``status="degraded"`` iff at
    least one row is ``blocking``.
    """
    service = BackendService(project_root)
    service.initialize_project()

    subscription = service._subscription_readiness_summary()

    issues = subscription["data"]["issues"]
    for issue in issues:
        assert issue["status"] != "ready", (
            f"Row {issue['id']!r} with status 'ready' must not be "
            f"counted as an issue (the old legacy `status != 'pass'` "
            f"comparison would have flagged every row)."
        )

    has_blocker = any(issue["status"] == "blocking" for issue in issues)
    assert subscription["status"] == ("degraded" if has_blocker else "available")


def test_workflow_status_is_factual_dashboard(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.store.store_node(
        label="ROOT",
        description="Root fact",
        content=r"\alpha",
        variables_introduced=["alpha"],
        variables_used=[],
        assumptions=[],
    )
    service.store.store_node(
        label="TARGET",
        description="Target fact",
        content=r"\beta",
        dependencies=["ROOT"],
        variables_introduced=["beta"],
        variables_used=["alpha"],
        assumptions=[],
    )
    service.store.flag_node(label="TARGET", flagged=True, reason="Needs repair")

    # Role-driven (#20): the caller passes its composed role set; the delivered
    # subscriptions are that bundle's declared set. Compose so a manifest exists
    # for the resolver to match against. The Orchestrator subscribes to the full
    # form `flagged` (no graph-read tool to drill down), so it surfaces under its role.
    # Stage split-AO so role_set="orchestrator" is a composed member (the default
    # is now joint-AO, keyed "orchestrator--assistant").
    service.set_assistant_orchestrator("split")
    service.compose_skills()
    status = service.get_workflow_status(role_set="orchestrator")

    assert status["subscriptions"]["flagged"]["data"]["total_flagged"] == 1
    assert "strategy" not in status


def test_get_status_returns_delta_since_baseline(project_root: Path) -> None:
    """`workflow.get_status` with a prior `state_revision_snapshot` as
    `baseline_token` returns a `delta_since_baseline` reflecting the change made
    since that baseline — the agent-facing incremental-refresh path."""
    service = BackendService(project_root)
    service.initialize_project()
    baseline = service.get_workflow_status()["subscriptions"][
        "state_revision_snapshot"
    ]["data"]

    service.patch_config_setting(
        path="research_question", value="What changed?", actor="human"
    )

    delta = service.get_workflow_status(baseline_token=baseline)["subscriptions"][
        "delta_since_baseline"
    ]["data"]["delta"]
    assert delta is not None
    assert delta["source"] == "explicit_revision_token"
    assert any(change["key"] == "settings" for change in delta["changes"])


def test_per_subscription_warnings_surface_top_level_and_render(project_root: Path) -> None:
    """A subscription's own warning must reach the agent. The renderer shows only
    the top-level ``warnings`` list, so get_status unions each subscription's
    warnings into it — else a per-block warning (here a baseline that fails to
    parse) would be silently dropped from the rendered output."""
    from openphysics.formatting.workflow import format_workflow_get_status

    service = BackendService(project_root)
    service.initialize_project()

    # The baseline protocol is the dashboard profile's (agent roles no longer
    # declare it); the warning-union mechanism under test is path-agnostic.
    status = service.get_workflow_status(baseline_token="@@not-json@@")
    # The delta producer emitted the warning inside its own result …
    assert any(
        "baseline unresolved" in w
        for w in status["subscriptions"]["delta_since_baseline"]["warnings"]
    )
    # … and get_status unioned it into the top-level list, so the render shows it.
    assert any("baseline unresolved" in w for w in status["warnings"])
    assert "baseline unresolved" in format_workflow_get_status(status)


def test_get_status_full_snapshot_true_first_then_false(project_root: Path) -> None:
    """`caller_needs_full_snapshot` (band 3, unstubbed): the first
    `workflow.get_status` for a given `session_id` reports a full snapshot;
    subsequent calls report incremental. A fresh thread (post-`/clear`, new
    `session_id`) is independently fresh."""
    service = BackendService(project_root)
    service.initialize_project()
    def full(status: dict) -> bool:
        return status["subscriptions"]["caller_needs_full_snapshot"]["data"][
            "caller_needs_full_snapshot"
        ]

    first = service.get_workflow_status(session_id="sess-1")
    second = service.get_workflow_status(session_id="sess-1")
    assert full(first) is True
    assert full(second) is False
    assert full(service.get_workflow_status(session_id="sess-2")) is True


def test_get_status_without_session_id_is_never_full_snapshot(project_root: Path) -> None:
    # The extension / human surface passes no session_id -> always incremental.
    service = BackendService(project_root)
    service.initialize_project()
    status = service.get_workflow_status()
    assert (
        status["subscriptions"]["caller_needs_full_snapshot"]["data"][
            "caller_needs_full_snapshot"
        ]
        is False
    )


def test_main_thread_identity_and_liveness_via_service(project_root: Path) -> None:
    """End-to-end through the service: turn-start lights liveness, get_status
    identity binds the role born-certain, turn-end clears liveness, identity
    persists across the turn boundary."""
    service = BackendService(project_root)
    service.initialize_project()

    service.on_turn_start(session_id="main-O")
    service.on_main_identity(session_id="main-O", role_set="orchestrator")
    running = next(s for s in service.store.list_sessions() if s["session_id"] == "main-O")
    assert running["session_kind"] == "main"
    assert running["role_attribution"] == "orchestrator"
    assert running["role_attribution_confidence"] == "certain"
    assert running["current_turn_started_at"] is not None

    service.on_turn_end(session_id="main-O")
    idle = next(s for s in service.store.list_sessions() if s["session_id"] == "main-O")
    assert idle["current_turn_started_at"] is None
    assert idle["role_attribution"] == "orchestrator"


def test_baseline_protocol_blocks_are_always_available(project_root: Path) -> None:
    """The three baseline-protocol blocks are exempt from drop-when-empty:
    `empty` is the agent-facing renderer's drop signal, and a dropped block is
    indistinguishable from an explicit `false`. `caller_needs_full_snapshot`
    was marked `empty` on its False branch, unlike its two siblings."""
    service = BackendService(project_root)
    service.initialize_project()

    def statuses(status: dict, names: tuple[str, ...]) -> dict[str, str]:
        return {name: status["subscriptions"][name]["status"] for name in names}

    protocol = ("state_revision_snapshot", "caller_needs_full_snapshot")
    first = service.get_workflow_status(session_id="sess-baseline")
    # The False branch — the one that used to drop — is the point of the test.
    second = service.get_workflow_status(session_id="sess-baseline")

    assert second["subscriptions"]["caller_needs_full_snapshot"]["data"][
        "caller_needs_full_snapshot"
    ] is False
    # The protocol blocks are exempt from both drop-when-empty and the serve
    # cursor's collapse; a revision-backed block collapses away on the second
    # (unchanged) serve.
    assert set(statuses(first, ("prenode_state", *protocol)).values()) == {"available"}
    assert set(statuses(second, protocol).values()) == {"available"}
    assert "prenode_state" not in second["subscriptions"]

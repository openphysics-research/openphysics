"""Daemon-computed attention summary (#88): derivation, ack-set, cache signature."""

from __future__ import annotations

import json
import time

from pathlib import Path

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService, attention_revision
from openphysics.workflow.transitions import (
    inflight_to_blocked,
    queued_to_inflight,
    ready_to_queued,
)


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def _block_target(service: BackendService, label: str) -> str:
    target = service.store.target_create(label=label, state="ready")  # ready
    tid = target["id"]
    ready_to_queued.apply(service.store, tid, actor="system")
    queued_to_inflight.apply(service.store, tid, actor="system")
    inflight_to_blocked.apply(service.store, tid, actor="system", reason="stuck")
    return tid


def test_first_run_onboarding_item_on_fresh_init(project_root: Path) -> None:
    """A freshly initialized, undispatched project shows exactly one tier-4
    onboarding nudge — the only item before any work begins."""
    service = _service(project_root)
    att = service.get_attention()
    assert att["total"] == 1
    item = att["items"][0]
    assert item["type"] == "first_run"
    assert item["id"] == "firstrun:next_steps"
    assert item["tier"] == 4
    assert item["ackable"] is True
    # The onboarding nudge carries expandable detail (the spec's "a one-liner that
    # expands"): the title is the glance line, the body the openphysics-… guidance.
    # The default is joint-AO (one merged thread), so the body points at the
    # Assistant skill plus help — not the split-AO Orchestrator skill — each
    # rendered with the active harness's skill prefix (a human-facing surface).
    assert item["body"]
    prefix = service.provider.skill_command_prefix
    assert prefix  # every registered provider declares one ("/", "$", "/")
    assert f"{prefix}openphysics-assistant" in item["body"]
    assert f"{prefix}openphysics-help" in item["body"]
    assert f"{prefix}openphysics-orchestrator" not in item["body"]


def test_inbox_is_empty_once_a_node_exists(project_root: Path) -> None:
    """The onboarding item auto-clears the instant work lands; an established
    project with nothing pending has a genuinely empty inbox."""
    service = _service(project_root)
    service.store.store_node(label="A", description="a", content=r"$a$",
                             variables_introduced=["a"], variables_used=[], assumptions=[])
    att = service.get_attention()
    assert att["total"] == 0
    assert att["top_tier"] is None
    assert att["items"] == []


def test_first_run_clears_on_dispatch(project_root: Path) -> None:
    """Dispatching a target (it leaves ``ready``) clears the nudge even before
    any node exists — the user has started."""
    service = _service(project_root)
    target = service.store.target_create(label="T", state="ready")  # ready
    ready_to_queued.apply(service.store, target["id"], actor="system")  # dispatched
    att = service.get_attention()
    assert not any(it["type"] == "first_run" for it in att["items"])


def test_first_run_dismiss_persists_across_respawn(project_root: Path) -> None:
    """The nudge is dismissible; the ack (the inbox's only durable state) keeps
    it dismissed on respawn even though the project is still fresh."""
    service = _service(project_root)
    assert any(it["type"] == "first_run" for it in service.get_attention()["items"])
    service.ack_attention_item("firstrun:next_steps")
    assert not any(it["type"] == "first_run" for it in service.get_attention()["items"])

    respawn = BackendService(project_root)
    assert not any(it["type"] == "first_run" for it in respawn.get_attention()["items"])


def test_first_run_clears_on_a_prenode(project_root: Path) -> None:
    """Any node clears the nudge — including a prenode candidate, which already
    means an agent has been dispatched and is curating."""
    service = _service(project_root)
    service.store.store_prenode(label_stem="P", description="d", content=r"$p$")
    assert not any(it["type"] == "first_run" for it in service.get_attention()["items"])


def test_signature_changes_when_first_run_clears(project_root: Path) -> None:
    """The nudge drives the attention signature like any item: when it auto-clears
    (a node lands), the signature flips so ``attention_changed`` fires."""
    service = _service(project_root)
    rev_fresh = attention_revision(service)  # the onboarding nudge is present
    service.store.store_node(label="A", description="a", content=r"$a$",
                             variables_introduced=["a"], variables_used=[], assumptions=[])
    assert attention_revision(service) != rev_fresh


def test_derives_all_tiers_sorted_by_tier(project_root: Path) -> None:
    service = _service(project_root)
    service.store.store_node(label="A", description="a", content=r"$a$",
                             variables_introduced=["a"], variables_used=[], assumptions=[])
    service.store.flag_node(label="A", reason="suspect", actor="human")  # tier 3
    _block_target(service, "Blocked One")  # tier 1
    service.store.target_propose(label="Proposed Two", deliverables=["x"])  # tier 2 draft

    att = service.get_attention()
    assert att["total"] == 3
    assert att["top_tier"] == 1
    # Tier order is primary.
    assert [it["tier"] for it in att["items"]] == [1, 2, 3]
    types = {it["type"] for it in att["items"]}
    assert types == {"target_blocked", "target_draft", "flag"}
    # Stable, derivation-based ids + deep-links.
    flag = next(it for it in att["items"] if it["type"] == "flag")
    assert flag["id"] == "flag:A"
    assert flag["deep_link"] == {"kind": "node", "label": "A"}
    assert flag["meta"]["downstream_affected"] == 0
    assert flag["meta"]["repair_pending"] is False
    assert flag["body"] is None  # ordinary items carry no expandable detail


def test_flag_inbox_item_carries_its_other_inherited_source(project_root: Path) -> None:
    service = _service(project_root)
    for label, inputs in (("T", []), ("B", ["T"])):
        service.store.store_node(
            label=label, description="d", content="c", dependencies=inputs,
            variables_introduced=[], variables_used=[], assumptions=[],
        )
        service.store.flag_node(label=label, reason=f"concern {label}", actor="human")
    item = next(item for item in service.get_attention()["items"] if item["id"] == "flag:B")
    assert "concern B" in item["title"]
    assert item["meta"]["flag_inherited_from"] == "T"


def test_repair_ready_flag_item_surfaces_sign_off(project_root: Path) -> None:
    """A re-reviewed repair edit surfaces as a 'ready for sign-off' flag item —
    still a tier-3 flag (non-ackable), resolved by the human's flag-clear. Drives
    the real Salvage flow (human flag + flag-repair-mode agent edit + agent
    re-pass)."""
    import json

    service = _service(project_root)
    service.store.store_node(label="R", description="r", content=r"$r$",
                             variables_introduced=["r"], variables_used=[], assumptions=[])
    service.store.judge_node(label="R", verdict="NOISSUE", feedback="checks out")  # -> verified
    service.store.flag_node(label="R", flagged=True, reason="suspect", actor="human")
    cfg = project_root / ".openphysics" / "config.json"
    conf = json.loads(cfg.read_text())
    conf.setdefault("workflow", {})["flag_repair_mode"] = True
    cfg.write_text(json.dumps(conf))
    service.store.store_node(label="R", content=r"$r + 1$", actor="agent", may_update=True)  # repair edit
    # Re-review: the pass lands on a direct-flagged node with agent clearing
    # disabled, so the flag stands and the review pass records under it.
    service.store.judge_node(label="R", verdict="NOISSUE", feedback="fix holds")

    flag = next(it for it in service.get_attention()["items"] if it["id"] == "flag:R")
    assert flag["type"] == "flag" and flag["tier"] == 3
    assert flag["meta"]["repair_pending"] is True
    assert "sign-off" in flag["title"].lower()
    assert flag["body"] and "clear its flag" in flag["body"].lower()
    assert flag["ackable"] is False  # resolves by the human clearing the flag


def test_completed_target_is_a_confirm_done_gate(project_root: Path) -> None:
    service = _service(project_root)
    tid = _block_target(service, "T")
    # Continue the blocked target and run it to completion through the real edges.
    from openphysics.workflow.transitions import queued_to_inflight, ready_to_queued
    from openphysics.workflow.transitions import inflight_to_completed
    service.resume_target(tid, reason="the blocker was answered")
    ready_to_queued.apply(service.store, tid, actor="system")
    queued_to_inflight.apply(service.store, tid, actor="system")
    inflight_to_completed.apply(service.store, tid, actor="system")

    att = service.get_attention()
    completed = [it for it in att["items"] if it["type"] == "target_completed"]
    assert len(completed) == 1
    assert completed[0]["tier"] == 2
    assert completed[0]["id"] == f"target_completed:{tid}"
    # Confirm-done resolves by dismissal (no "signed-off" state), so the gate is
    # ackable — unlike the other actionable items.
    assert completed[0]["ackable"] is True
    # No leftover approved results ⇒ no expandable detail.
    assert completed[0]["body"] is None


def test_confirm_done_card_counts_approved_results_awaiting_curation(
    project_root: Path,
) -> None:
    """Disposition (2026-07-19): completion leaves approved
    prenodes to the Curator's sweep, and the confirm-done card carries the
    count so the sign-off is informed."""
    service = _service(project_root)
    target = service.store.target_create(label="T", state="ready")
    tid = target["id"]
    draft = service.store.store_prenode(
        label_stem="s_channel_integral",
        description="s-channel loop integral",
        content="I(s) at one loop",
        target=tid,
        revision=target["revision"],
    )
    service.store.judge_product(
        product_kind="prenode",
        product_ref=draft.draft.draft_handle,
        hash=service.store.prenode_live_hash(draft.draft.draft_handle),
        critic_role_set="calculator-critic",
        verdict="NOISSUE",
        feedback="checks out",
        round=1,
        target_id=tid,
        revision=target["revision"],
    )
    report = service.store.upsert_communication(
        kind="report", role_set="calculator-critic", target_id=tid,
        revision=target["revision"], round=1,
    )
    service.store.close_round_judgments(
        critic_role_set="calculator-critic", round=1,
        target_id=tid, revision=target["revision"], report_id=report["id"],
    )
    from openphysics.workflow.transitions import queued_to_inflight, ready_to_queued
    from openphysics.workflow.transitions import inflight_to_completed
    ready_to_queued.apply(service.store, tid, actor="system")
    queued_to_inflight.apply(service.store, tid, actor="system")
    inflight_to_completed.apply(service.store, tid, actor="system")

    att = service.get_attention()
    card = next(it for it in att["items"] if it["type"] == "target_completed")
    assert card["body"] == (
        "1 result from this target still awaits curation into the graph."
    )


def test_confirm_done_dismisses_completed_gate_and_a_resume_reraises(
    project_root: Path,
) -> None:
    service = _service(project_root)
    tid = _block_target(service, "T")
    from openphysics.workflow.transitions import (
        inflight_to_completed,
        queued_to_inflight,
        ready_to_queued,
    )
    service.resume_target(tid, reason="the blocker was answered")
    ready_to_queued.apply(service.store, tid, actor="system")
    queued_to_inflight.apply(service.store, tid, actor="system")
    inflight_to_completed.apply(service.store, tid, actor="system")

    item_id = f"target_completed:{tid}"
    assert any(it["id"] == item_id for it in service.get_attention()["items"])

    # Confirm-done = ack: the gate clears and the card drops to the board's Done.
    service.ack_attention_item(item_id)
    assert not any(it["id"] == item_id for it in service.get_attention()["items"])

    # Leaving `completed` clears the sign-off so a later re-completion re-raises
    # the gate rather than inheriting the stale ack. The ack is keyed to the
    # target, not to one completion instance.
    service.resume_target(tid, reason="one more round")
    ready_to_queued.apply(service.store, tid, actor="system")
    queued_to_inflight.apply(service.store, tid, actor="system")
    inflight_to_completed.apply(service.store, tid, actor="system")
    assert any(it["id"] == item_id for it in service.get_attention()["items"])


def test_pending_agent_lesson_is_ackable_fyi_and_dismisses(project_root: Path) -> None:
    service = _service(project_root)
    service.store.propose_guidance_entries(
        [{"title": "Sign convention", "content": "c"}], actor="agent"
    )
    att = service.get_attention()
    lessons = [it for it in att["items"] if it["type"] == "lesson"]
    assert len(lessons) == 1
    assert lessons[0]["tier"] == 4
    assert lessons[0]["ackable"] is True

    rev_before = attention_revision(service)
    service.ack_attention_item(lessons[0]["id"])
    after = service.get_attention()
    assert not [it for it in after["items"] if it["type"] == "lesson"]
    assert attention_revision(service) != rev_before

    # Undo restores it.
    service.unack_attention_item(lessons[0]["id"])
    assert [it for it in service.get_attention()["items"] if it["type"] == "lesson"]


def test_actionable_items_are_not_dismissible(project_root: Path) -> None:
    """Acking an actionable (non-FYI) item is ignored — it resolves by action."""
    service = _service(project_root)
    service.store.store_node(label="A", description="a", content=r"$a$",
                             variables_introduced=["a"], variables_used=[], assumptions=[])
    service.store.flag_node(label="A", reason="x", actor="human")
    service.store.ack_attention_item("flag:A")
    att = service.get_attention()
    assert any(it["id"] == "flag:A" for it in att["items"])


def test_reconstructable_from_disk_with_persisted_ack(project_root: Path) -> None:
    service = _service(project_root)
    service.store.propose_guidance_entries([{"title": "L", "content": "c"}], actor="agent")
    lesson_id = next(
        it["id"] for it in service.get_attention()["items"] if it["type"] == "lesson"
    )
    service.ack_attention_item(lesson_id)

    # A fresh service over the same project recomputes the identical queue, and
    # the ack (the only durable state) keeps the lesson dismissed.
    respawn = BackendService(project_root)
    att = respawn.get_attention()
    assert not any(it["type"] == "lesson" for it in att["items"])


def test_signature_stable_under_unrelated_graph_churn(project_root: Path) -> None:
    """A productive session minting unflagged nodes bumps `graph` but must not
    change the inbox signature — no empty refetches under streaming."""
    service = _service(project_root)
    service.store.store_node(label="A", description="a", content=r"$a$",
                             variables_introduced=["a"], variables_used=[], assumptions=[])
    service.store.flag_node(label="A", reason="x", actor="human")
    rev = attention_revision(service)
    for i in range(5):
        service.store.store_node(label=f"N{i}", description="n", content=rf"$n_{i}$",
                                 variables_introduced=[f"n{i}"], variables_used=[], assumptions=[])
    assert attention_revision(service) == rev


def test_signature_changes_when_a_flag_lands(project_root: Path) -> None:
    service = _service(project_root)
    rev_before = attention_revision(service)
    service.store.store_node(label="A", description="a", content=r"$a$",
                             variables_introduced=["a"], variables_used=[], assumptions=[])
    service.store.flag_node(label="A", reason="x", actor="human")
    assert attention_revision(service) != rev_before


# --------------------------------------------------------------------------- #
# Stale-main-bundle warning (Task #10): a live main thread running a role      #
# bundle whose content has since been recomposed → tier-3, non-ackable.       #
# --------------------------------------------------------------------------- #


def _stale_items(service: BackendService) -> list[dict]:
    return [i for i in service.get_attention()["items"] if i["type"] == "stale_main_bundle"]


def _stale_ids(service: BackendService) -> list[str]:
    return [i["id"] for i in _stale_items(service)]


def _composed_service(project_root: Path) -> BackendService:
    service = _service(project_root)
    service.compose_skills()
    return service


#: The capability the stale-bundle tests toggle to move the (Assistant-attached)
#: main bundle body. Cartography is the lever because it is executable-less, so
#: the fresh-init host screen can never disable it: toggling a capability the
#: screen already turned off composes no change, and the warning under test
#: would not fire on a host lacking that toolchain. It ships off, so the tests
#: switch it on: the cluster-read group joins the main bundle.
_BUNDLE_LEVER = "capabilities.cartography.enabled"


def test_stale_bundle_no_warning_on_fresh_bind(project_root: Path) -> None:
    service = _composed_service(project_root)
    service.on_main_identity(session_id="m1", role_set="orchestrator--assistant")
    assert _stale_items(service) == []


def test_stale_bundle_warns_after_bundle_content_recompose(project_root: Path) -> None:
    """A capability toggle that moves the (Assistant-attached) main bundle body,
    with the session not rebound, raises exactly one tier-3 non-ackable item."""
    from openphysics.mcp import setting_tools

    service = _composed_service(project_root)
    service.on_main_identity(session_id="m1", role_set="orchestrator--assistant")
    setting_tools.setting_set_config(service, values={_BUNDLE_LEVER: True})
    service.compose_skills()

    items = _stale_items(service)
    assert len(items) == 1
    it = items[0]
    assert it["id"] == "stale_main_bundle:m1"
    assert it["tier"] == 3
    assert it["ackable"] is False
    assert it["body"], "the row must carry a body (it renders as an expandable row)"


def test_stale_bundle_no_warning_on_state_only_change(project_root: Path) -> None:
    """A project-guidance edit is Channel-1 state (get_status refreshes it); the
    main bundle body is unchanged, so no /clear warning."""
    service = _composed_service(project_root)
    service.on_main_identity(session_id="m1", role_set="orchestrator--assistant")
    service.store.propose_guidance_entries(
        [{"content": "a convention", "title": "C", "tags": []}], actor="agent"
    )
    service.compose_skills()
    assert _stale_items(service) == []


def test_stale_bundle_survives_same_thread_next_turn(project_root: Path) -> None:
    """BLOCKER regression: the stale thread's own next turn calls get_status (which
    re-binds the SAME session id). That must NOT re-baseline the origin hash — the
    warning has to survive, since the agent is still running the old role file."""
    from openphysics.mcp import setting_tools

    service = _composed_service(project_root)
    service.on_main_identity(session_id="m1", role_set="orchestrator--assistant")
    setting_tools.setting_set_config(service, values={_BUNDLE_LEVER: True})
    service.compose_skills()
    assert _stale_ids(service) == ["stale_main_bundle:m1"]
    # Same session id, next turn — must still warn.
    service.on_main_identity(session_id="m1", role_set="orchestrator--assistant")
    assert _stale_ids(service) == ["stale_main_bundle:m1"]


def test_stale_bundle_clears_on_clear_to_new_session(project_root: Path) -> None:
    """BLOCKER regression: a real /clear starts a FRESH thread with a NEW session
    id. Binding it supersedes (ends) the old same-role main, so the old row's
    warning retires — otherwise it would warn forever (main sessions get no
    ended_at from any other path)."""
    from openphysics.mcp import setting_tools

    service = _composed_service(project_root)
    service.on_main_identity(session_id="m1", role_set="orchestrator--assistant")
    setting_tools.setting_set_config(service, values={_BUNDLE_LEVER: True})
    service.compose_skills()
    assert _stale_ids(service) == ["stale_main_bundle:m1"]
    # /clear → a new session id binds the current composition and ends m1.
    service.on_main_identity(session_id="m2", role_set="orchestrator--assistant")
    assert _stale_items(service) == []
    m1 = next(s for s in service.store.list_sessions(limit=50) if s["session_id"] == "m1")
    assert m1["ended_at"] is not None  # the superseded thread is ended


def test_stale_bundle_ignores_subagent_ended_and_unattributed(project_root: Path) -> None:
    from openphysics.mcp import setting_tools

    service = _composed_service(project_root)
    # subagent with a (stale) hash must never warn
    service.store.upsert_session_record(
        {"session_id": "sub", "session_kind": "subagent",
         "role_attribution": "calculator", "role_attribution_confidence": "certain"}
    )
    # unattributed main must not warn (no certain role)
    service.store.upsert_session_record(
        {"session_id": "u", "session_kind": "main",
         "role_attribution": None, "role_attribution_confidence": "unattributed"}
    )
    # a genuinely ended main (with a certain role) must not warn
    service.store.upsert_session_record(
        {"session_id": "done", "session_kind": "main",
         "role_attribution": "orchestrator--assistant",
         "role_attribution_confidence": "certain", "ended_at": "2026-01-01T00:00:00Z"}
    )
    setting_tools.setting_set_config(service, values={_BUNDLE_LEVER: True})
    service.compose_skills()
    assert _stale_items(service) == []


def test_stale_bundle_warns_when_bundle_removed_by_ao_switch(project_root: Path) -> None:
    """A live thread whose bundle key is removed outright by an AO switch (bound
    to 'orchestrator', project switched to joint) warns with staffing-shape wording."""
    service = _service(project_root)
    service.set_assistant_orchestrator("split")
    service.compose_skills()
    service.on_main_identity(session_id="m1", role_set="orchestrator")
    assert _stale_items(service) == []
    service.set_assistant_orchestrator("joint")
    service.compose_skills()
    items = _stale_items(service)
    assert len(items) == 1
    assert "staffing shape" in items[0]["body"]


def test_stale_bundle_ignores_a_foreign_providers_manifest(project_root: Path) -> None:
    """A manifest recorded for a *different* harness must not raise the warning.

    Both ends of the comparison are provider-scoped: `current_bundle_hash` stamps
    the session from the configured provider's bundle map, and this derivation
    reads the current hashes from the same one. An unscoped read would take the
    newest manifest overall — here the foreign one, whose `bundle_hashes` has no
    entry for the session's role_set — and report the live thread as stale.
    """
    service = _composed_service(project_root)
    service.on_main_identity(session_id="m1", role_set="orchestrator--assistant")
    assert _stale_items(service) == []

    service.store.record_provider_artifact_manifest(
        provider="codex",
        provider_adapter_version="codex:0.1",
        staffing_snapshot={},
        settings_snapshot={},
        capability_snapshot={},
        source_inputs_hash="src",
        provider_inputs_hash="prov",
        stale_check_hash="stale",
        diagnostics=[],
        manifest={"composition": {"bundle_hashes": {"staff.someone-else": "x"}}},
    )

    assert _stale_items(service) == []


def test_stale_bundle_bind_bumps_attention_revision(project_root: Path) -> None:
    """The bind path bumps a contributing revision so the slot re-derives."""
    service = _composed_service(project_root)
    rev_before = attention_revision(service)
    from openphysics.mcp import setting_tools
    service.on_main_identity(session_id="m1", role_set="orchestrator--assistant")
    setting_tools.setting_set_config(service, values={_BUNDLE_LEVER: True})
    service.compose_skills()
    assert attention_revision(service) != rev_before


# --- blocking-readiness items (§K) ------------------------------------------
#
# The item derives from the readiness envelope the daemon last computed, so it
# raises for a blocking check on any provider and carries that check's own
# label, message and setup action. It is absent until an envelope exists.


def _readiness_items(service: BackendService) -> list[dict]:
    return [
        item
        for item in service.get_attention()["items"]
        if item["id"].startswith("readiness_blocking:")
    ]


def _opencode(service: BackendService, project_root: Path) -> BackendService:
    """Switch the project to OpenCode and compose its skill tree."""
    import json

    config_path = project_root / ".openphysics" / "config.json"
    config = json.loads(config_path.read_text())
    config["provider"] = "opencode"
    config_path.write_text(json.dumps(config))
    switched = BackendService(project_root)
    switched.compose_skills()
    return switched


def test_no_envelope_raises_no_item(project_root: Path) -> None:
    """The derivation reads the cached envelope and never computes one: a
    process that has not run readiness yet has nothing to report, and the
    dashboard's refresh path must not pay for a compose to find that out."""
    service = BackendService(project_root)
    service.initialize_project()

    assert service.cached_readiness_envelope() is None
    assert _readiness_items(service) == []


def test_a_blocking_claude_code_row_raises_the_item(project_root: Path) -> None:
    """Claude Code defines no cheap probe of its own, and used to raise nothing
    here: its blocking **MCP config** row reached the user only through the
    status bar."""
    service = BackendService(project_root)
    service.initialize_project()
    (project_root / ".mcp.json").unlink()
    service = BackendService(project_root)
    envelope = service.readiness()

    check = next(
        row for row in envelope["checks"] if row["id"] == "mcp_config"
    )
    assert check["status"] == "blocking"

    items = _readiness_items(service)
    assert len(items) == 1
    item = items[0]
    assert item["id"] == "readiness_blocking:mcp_config"
    assert item["tier"] == 1
    assert item["ackable"] is False  # resolves by action, not dismissal
    # Title and body come from the check, so neither invents a cause: one check
    # reports several distinct blocking causes and a hand-written title would
    # fit one and lie about the rest.
    assert item["title"] == "MCP config needs attention"
    assert item["body"] == check["message"]
    assert item["meta"]["setup_action_id"] == "claude_code.create_mcp_config"
    # Pins the deep link's shape (§K.2.3): `readinessLinkDestination` sends
    # anything that is not a hook check to the setup-action command, so a change
    # here would silently re-route the item to the attribution panel with both
    # suites still green.
    assert item["deep_link"] == {"kind": "readiness", "check_id": "mcp_config"}


def test_an_opencode_duplicate_skill_row_raises_it_with_its_setup_action(
    project_root: Path,
) -> None:
    """The other provider that raised nothing: OpenCode grades a skill-name
    collision blocking and attaches a setup action, and the item carries it."""
    service = BackendService(project_root)
    service.initialize_project()
    service = _opencode(service, project_root)
    collision = project_root / ".claude" / "skills" / "openphysics-assistant"
    collision.mkdir(parents=True, exist_ok=True)
    (collision / "SKILL.md").write_text(
        "---\nname: openphysics-assistant\ndescription: a copy\n---\nbody\n"
    )
    service = BackendService(project_root)
    service.readiness()

    items = _readiness_items(service)
    assert [item["id"] for item in items] == [
        "readiness_blocking:opencode_coexistence_skill_collision"
    ]
    assert items[0]["title"] == "Duplicate skill names needs attention"
    assert items[0]["meta"]["setup_action_id"] == "opencode.configure"


def test_the_item_clears_when_the_next_envelope_is_ready(project_root: Path) -> None:
    """The cache's (epoch, recorded-at) rides the attention key, so a readiness
    refresh re-derives the list rather than serving the cached one."""
    service = BackendService(project_root)
    service.initialize_project()
    mcp_config = project_root / ".mcp.json"
    contents = mcp_config.read_text()
    mcp_config.unlink()
    service = BackendService(project_root)
    service.readiness()
    assert [item["id"] for item in _readiness_items(service)] == [
        "readiness_blocking:mcp_config"
    ]

    mcp_config.write_text(contents)
    service.readiness()

    assert _readiness_items(service) == []


def test_staged_config_edit_raises_a_tier2_item_that_clears_on_resolve(project_root) -> None:
    """A staged agent config write gates on the user, so it belongs in the inbox
    beside the target-edit gate — and it must self-clear when resolved.

    The `settings` revision is a contributing channel for exactly this: without
    it the cached list would not re-derive after the staging write.
    """
    service = BackendService(project_root)
    service.initialize_project()
    # An agent's write to workflow.max_rounds always stages, here over the
    # user's own value.
    service.patch_config_setting(path="workflow.max_rounds", value=6, actor="human")
    service.set_config(values={"workflow.max_rounds": 9}, actor="agent")

    items = [
        item
        for item in service.get_attention()["items"]
        if item["type"] == "config_pending_edit"
    ]
    assert len(items) == 1
    assert items[0]["id"] == "config_pending_edit:workflow.max_rounds"
    assert items[0]["tier"] == 2
    assert items[0]["deep_link"] == {
        "kind": "settings",
        "path": "workflow.max_rounds",
    }

    service.resolve_pending_config_edit(accept=True)
    assert not [
        item
        for item in service.get_attention()["items"]
        if item["type"] == "config_pending_edit"
    ]
    assert service.get_settings()["workflow"]["max_rounds"] == 9


def _staged_titles(service: BackendService) -> dict[str, str]:
    return {
        item["id"].removeprefix("config_pending_edit:"): item["title"]
        for item in service.get_attention()["items"]
        if item["type"] == "config_pending_edit"
    }


def test_a_staged_setting_s_title_names_its_value(project_root: Path) -> None:
    """Each staged setting's row names the value an Accept writes, in the forms
    the digest of agent-applied settings writes one: a bare string as it is, a
    boolean in lower case, a number as written, a list as its items joined by
    " · ", a mapping as JSON."""
    service = _service(project_root)
    service.store.stage_config_edit(
        {
            "workflow.full_auto": True,
            "workflow.max_rounds": 9,
            "integration.uv_path": "/bin/sh",
            "capabilities.literature.user_agent": None,
            "capabilities.literature.citation_inter_page_delay_s": 0.75,
            "capabilities.mathematica.restricted_symbols": ["Run", "RunProcess"],
            "staff": {"calculator": {"model": "haiku", "effort": "low"}},
        },
        actor="agent",
    )

    assert _staged_titles(service) == {
        "workflow.full_auto": "Proposed setting change: workflow.full_auto → true",
        "workflow.max_rounds": "Proposed setting change: workflow.max_rounds → 9",
        "integration.uv_path": "Proposed setting change: integration.uv_path → /bin/sh",
        "capabilities.literature.user_agent": (
            "Proposed setting change: capabilities.literature.user_agent → unset"
        ),
        "capabilities.literature.citation_inter_page_delay_s": (
            "Proposed setting change: capabilities.literature.citation_inter_page_delay_s"
            " → 0.75"
        ),
        "capabilities.mathematica.restricted_symbols": (
            "Proposed setting change: capabilities.mathematica.restricted_symbols"
            " → Run · RunProcess"
        ),
        "staff": (
            "Proposed setting change: staff"
            ' → {"calculator": {"effort": "low", "model": "haiku"}}'
        ),
    }


def test_staged_strings_that_look_like_json_are_shown_as_written(project_root: Path) -> None:
    service = _service(project_root)
    values = ("1e2", "true", "null", "[1, 2]", '{"a": 1}', "True", "False")
    titles = {}
    for value in values:
        service.store.stage_config_edit({"research_question": value}, actor="agent")
        titles[value] = _staged_titles(service)["research_question"]

    assert titles == {
        value: f"Proposed setting change: research_question → {value}" for value in values
    }


def test_attention_serves_a_staged_string_with_a_literal_surrogate_escape(
    project_root: Path,
) -> None:
    service = _service(project_root)
    path = "research_question"
    value = r'["old\ud800value"]'
    service.patch_config_setting(path=path, value="What bounds the coupling?", actor="human")
    assert service.set_config(values={path: value}, actor="agent")["outcomes"] == [
        {"path": path, "status": "staged"},
    ]

    client = TestClient(create_app(service=service), raise_server_exceptions=False)
    response = client.get("/attention")
    assert response.status_code == 200, response.text
    [item] = [item for item in response.json()["items"] if item["type"] == "config_pending_edit"]
    assert item["title"] == f"Proposed setting change: {path} → {value}"


def test_attention_escapes_a_legacy_staged_lone_surrogate(project_root: Path) -> None:
    service = _service(project_root)
    service.store.set_state_value(
        "project.pending_config_edit",
        {
            "fields": {"research_question": "old\ud800value"},
            "proposed_at": "2026-12-07T10:00:00Z",
            "actor": "agent",
        },
    )

    client = TestClient(create_app(service=service))
    response = client.get("/attention")
    assert response.status_code == 200, response.text
    [item] = [item for item in response.json()["items"] if item["type"] == "config_pending_edit"]
    assert item["title"] == r"Proposed setting change: research_question → old\ud800value"


def test_a_staged_value_is_named_on_one_line_and_cut_at_80(project_root: Path) -> None:
    """A title is one line: a value of several lines is joined onto one, and a
    value past 80 characters is cut with the house's mark and its count."""
    service = _service(project_root)
    prefix = "Proposed setting change: research_question → "

    service.store.stage_config_edit(
        {"research_question": "What bounds the coupling?\nAt two loops."}, actor="agent"
    )
    assert _staged_titles(service) == {
        "research_question": prefix + "What bounds the coupling? At two loops."
    }

    service.store.stage_config_edit({"research_question": "q" * 80}, actor="agent")
    assert _staged_titles(service) == {"research_question": prefix + "q" * 80}

    service.store.stage_config_edit({"research_question": "q" * 81}, actor="agent")
    assert _staged_titles(service) == {
        "research_question": prefix + "q" * 80 + "… (+1 chars)"
    }


def test_a_long_staged_string_that_looks_like_a_list_is_cut_at_80(project_root: Path) -> None:
    service = _service(project_root)
    service.store.stage_config_edit(
        {"research_question": '["' + "q" * 81 + '"]'}, actor="agent"
    )

    assert _staged_titles(service) == {
        "research_question": 'Proposed setting change: research_question → ["'
        + "q" * 78 + "… (+5 chars)"
    }


def test_a_staged_list_reads_as_its_items(project_root: Path) -> None:
    """The Dashboard row joins a staged list's items with " · ", keeping strings
    as written (TeX's backslash single, a letter outside ASCII as itself) and
    rendering other items as JSON. An empty list is ``[]``. A mapping, the
    ``staff`` patch among them, stays JSON."""
    service = _service(project_root)
    service.store.stage_config_edit(
        {
            "conventions": [r"$\hbar = c = 1$", "métrique $(-,+,+,+)$"],
            "capabilities.mathematica.restricted_symbols": [1, True, None, {"k": "v"}],
            "capabilities.maple.trusted_library_dirs": [],
            "search_weights": {"b": 2, "a": 1},
            "staff": {"calculator": {"model": "haiku", "effort": "low"}},
        },
        actor="agent",
    )

    assert _staged_titles(service) == {
        "conventions": (
            r"Proposed setting change: conventions → $\hbar = c = 1$"
            " · métrique $(-,+,+,+)$"
        ),
        "capabilities.mathematica.restricted_symbols": (
            "Proposed setting change: capabilities.mathematica.restricted_symbols"
            ' → 1 · true · null · {"k": "v"}'
        ),
        "capabilities.maple.trusted_library_dirs": (
            "Proposed setting change: capabilities.maple.trusted_library_dirs → []"
        ),
        "search_weights": 'Proposed setting change: search_weights → {"a": 1, "b": 2}',
        "staff": (
            "Proposed setting change: staff"
            ' → {"calculator": {"effort": "low", "model": "haiku"}}'
        ),
    }


def test_a_list_of_one_item_reads_as_that_item(project_root: Path) -> None:
    """A list of one item is written as that item on a staged row's title, as
    the digest of settings an agent applied writes it (the test below)."""
    service = _service(project_root)
    service.store.stage_config_edit(
        {"conventions": ["signature (-,+,+,+)"]}, actor="agent"
    )
    assert _staged_titles(service) == {
        "conventions": "Proposed setting change: conventions → signature (-,+,+,+)"
    }


def test_the_digest_writes_an_applied_list_of_one_item_as_that_item(
    project_root: Path,
) -> None:
    service = _worked_project(project_root)
    service.set_config(values={"conventions": ["first"]}, actor="agent")
    [item] = _digest_items(service)
    assert item["body"] == "conventions: [] → first"

def test_the_digest_writes_an_applied_list_as_its_items(project_root: Path) -> None:
    """The digest of settings an agent applied writes a list as a staged row's
    title does."""
    service = _worked_project(project_root)
    outcomes = service.set_config(
        values={"conventions": [r"$\hbar = c = 1$", "metric $(-,+,+,+)$"]},
        actor="agent",
    )["outcomes"]
    assert [outcome["status"] for outcome in outcomes] == ["applied"]

    [item] = _digest_items(service)
    assert item["body"] == (
        r"conventions: [] → $\hbar = c = 1$ · metric $(-,+,+,+)$"
    )


def test_the_digest_puts_a_list_item_s_line_breaks_on_one_line(
    project_root: Path,
) -> None:
    """A digest line is one path, so a list item's line break and tab are put on
    one line as a title's are. No settings write lets such an item through, so
    the change-log row is written here."""
    service = _worked_project(project_root)
    with service.store._write_transaction() as conn:
        service.store._log_config_change(
            conn,
            path="conventions",
            operation="update",
            actor="agent",
            old_value=None,
            new_value=json.dumps(["first\nsecond\tthird", "fourth"], sort_keys=True),
        )

    [item] = _digest_items(service)
    assert item["body"] == "conventions: unset → first second third · fourth"


def _digest_items(service: BackendService) -> list[dict]:
    return [
        item
        for item in service.get_attention()["items"]
        if item["type"] == "config_agent_applied"
    ]


def _worked_project(project_root: Path) -> BackendService:
    """An initialized project with work in it, so the inbox holds only what the
    test puts there — the first-run nudge is itself a tier-4 ackable item."""
    service = _service(project_root)
    service.store.store_node(label="A", description="a", content=r"$a$",
                             variables_introduced=["a"], variables_used=[], assumptions=[])
    return service


def test_agent_applied_config_raises_one_batched_fyi(project_root: Path) -> None:
    """An agent write to a path the user has never set, outside the settings
    that always stage, applies straight away — the staging gate covers the
    paths they already own and the settings that always stage. Those applied
    writes batch into one FYI card, so the change is found in the inbox rather
    than by reading Settings for what moved."""
    service = _worked_project(project_root)
    outcomes = service.set_config(
        values={
            "curator.poke_when_approved_prenodes_exceeds": 6,
            "digester.emit_prenodes": False,
        },
        actor="agent",
    )["outcomes"]
    assert [outcome["status"] for outcome in outcomes] == ["applied", "applied"]

    att = service.get_attention()
    assert att["total"] == 1
    item = att["items"][0]
    assert item["type"] == "config_agent_applied"
    assert item["tier"] == 4
    assert item["ackable"] is True
    assert item["meta"] == {
        "paths": [
            "curator.poke_when_approved_prenodes_exceeds",
            "digester.emit_prenodes",
        ],
        "change_count": 2,
    }
    # A batch has no single Settings row to open, so it carries no `path`.
    assert item["deep_link"] == {"kind": "settings"}
    assert "curator.poke_when_approved_prenodes_exceeds: 10 → 6" in item["body"]
    assert "digester.emit_prenodes: true → false" in item["body"]


def test_agent_config_digest_dismisses_and_stays_dismissed(project_root: Path) -> None:
    """The digest is an FYI: dismissing it is the resolution, and the ack (the
    inbox's only durable state) keeps it gone across a respawn."""
    service = _worked_project(project_root)
    service.set_config(
        values={"curator.poke_when_approved_prenodes_exceeds": 6}, actor="agent"
    )
    [item] = _digest_items(service)

    service.ack_attention_item(item["id"])
    assert _digest_items(service) == []
    assert _digest_items(BackendService(project_root)) == []


def test_a_new_agent_change_resurfaces_a_fresh_digest(project_root: Path) -> None:
    """The dismissal is a watermark over change_ids, not a permanent mute: a
    later apply mints a fresh id whose card lists only what came after the mark."""
    service = _worked_project(project_root)
    service.set_config(
        values={"curator.poke_when_approved_prenodes_exceeds": 6}, actor="agent"
    )
    [first] = _digest_items(service)
    service.ack_attention_item(first["id"])

    service.set_config(values={"digester.notes_enabled": False}, actor="agent")
    [second] = _digest_items(service)
    assert second["id"] != first["id"]
    assert second["meta"]["paths"] == ["digester.notes_enabled"]
    assert second["body"] == "digester.notes_enabled: true → false"
    # A lone path deep-links to its own Settings row.
    assert second["deep_link"] == {"kind": "settings", "path": "digester.notes_enabled"}


def test_human_and_staged_config_writes_are_not_in_the_digest(project_root: Path) -> None:
    """The digest is the *applied by an agent* lane only. The user's own writes
    are not news to them, and a staged edit has not taken effect — it belongs to
    the tier-2 gate, which still raises it."""
    service = _worked_project(project_root)
    service.patch_config_setting(path="workflow.max_rounds", value=6, actor="human")
    outcomes = service.set_config(
        values={"workflow.max_rounds": 9}, actor="agent"
    )["outcomes"]
    assert [outcome["status"] for outcome in outcomes] == ["staged"]

    assert _digest_items(service) == []
    staged = [
        item
        for item in service.get_attention()["items"]
        if item["type"] == "config_pending_edit"
    ]
    assert [item["id"] for item in staged] == ["config_pending_edit:workflow.max_rounds"]


def test_accepting_a_staged_edit_does_not_raise_the_agent_digest(project_root: Path) -> None:
    """Accept re-applies each staged path as the human, so the value the user
    just approved does not come back at them as an agent change."""
    service = _worked_project(project_root)
    service.patch_config_setting(path="workflow.max_rounds", value=6, actor="human")
    service.set_config(values={"workflow.max_rounds": 9}, actor="agent")
    assert service.resolve_pending_config_edit(accept=True)["ok"] is True

    assert service.get_settings()["workflow"]["max_rounds"] == 9
    assert _digest_items(service) == []


def test_repeated_writes_to_one_path_collapse_to_one_line(project_root: Path) -> None:
    """A knob walked 10 → 6 → 9 is one change to the reader: the digest folds a
    path's run of writes into the value it started from and the value it landed
    on."""
    service = _worked_project(project_root)
    assert service.get_settings()["curator"]["poke_when_approved_prenodes_exceeds"] == 10
    service.set_config(
        values={"curator.poke_when_approved_prenodes_exceeds": 6}, actor="agent"
    )
    # The agent's own write leaves an override behind, which would gate the next
    # one. Clearing it as the agent reopens the path — a *human* clear would not,
    # since the gate reads a human write to the path as a decision whether or not
    # it left an override behind. The clear is itself an agent write to the same
    # path, so it folds into this run rather than adding a line.
    service.store.reset_config(
        "curator.poke_when_approved_prenodes_exceeds", actor="agent"
    )
    service.set_config(
        values={"curator.poke_when_approved_prenodes_exceeds": 9}, actor="agent"
    )

    [item] = _digest_items(service)
    assert item["body"] == "curator.poke_when_approved_prenodes_exceeds: 10 → 9"
    assert item["title"] == "An agent changed 1 setting"
    assert item["meta"] == {
        "paths": ["curator.poke_when_approved_prenodes_exceeds"],
        "change_count": 1,
    }


def test_agent_config_digest_moves_the_attention_signature(project_root: Path) -> None:
    """The digest drives ``attention_changed`` like any item — on the apply that
    raises it and again on the dismissal that clears it."""
    service = _worked_project(project_root)
    quiet = attention_revision(service)
    service.set_config(
        values={"curator.poke_when_approved_prenodes_exceeds": 6}, actor="agent"
    )
    raised = attention_revision(service)
    assert raised != quiet

    [item] = _digest_items(service)
    service.ack_attention_item(item["id"])
    assert attention_revision(service) != raised


def test_watermark_prune_keeps_one_ack_row(project_root: Path) -> None:
    """Successive dismissals do not accrue ack rows: a newer watermark subsumes
    every lower-numbered sibling, so the ack-set holds exactly one."""
    service = _worked_project(project_root)
    service.set_config(
        values={"curator.poke_when_approved_prenodes_exceeds": 6}, actor="agent"
    )
    [first] = _digest_items(service)
    service.ack_attention_item(first["id"])

    service.set_config(values={"digester.notes_enabled": False}, actor="agent")
    [second] = _digest_items(service)
    service.ack_attention_item(second["id"])

    marks = [
        item_id
        for item_id in service.store.list_acked_attention_ids()
        if item_id.startswith("config_agent_applied:")
    ]
    assert marks == [second["id"]]
    assert _digest_items(service) == []


# ---- CAS license failures --------------------------------------------------


def _cas_service(project_root: Path) -> BackendService:
    """A service on a host where both CAS installs resolve.

    Fresh init runs the host screen, which disables every capability it cannot
    locate; on a machine with neither CAS on PATH that gate alone would empty
    the inbox, and these tests would assert against whichever CAS the developer
    happens to have installed. Screening the two in models a definite host, so
    the derivation below is the only thing under test.
    """
    from unittest.mock import patch

    service = BackendService(project_root)
    screen = service._capability_availability

    def _cas_present(settings: dict) -> dict:
        records = screen(settings)
        for capability_id in ("maple", "mathematica"):
            record = records.get(capability_id)
            if record is not None:
                records[capability_id] = {**record, "available": True}
        return records

    with patch.object(service, "_capability_availability", _cas_present):
        service.initialize_project()
    return service


def _record_license_error(
    service: BackendService,
    capability_id: str,
    *,
    detail: str,
    checked_at: str = "2026-07-26T10:00:00Z",
) -> None:
    """Park a live license-failure verdict on a capability's backend, the way a
    call refused by the licensing subsystem does."""
    from openphysics.capabilities.maple import LicenseVerdict as MapleVerdict
    from openphysics.capabilities.mathematica import LicenseVerdict as WolframVerdict

    verdict_cls = MapleVerdict if capability_id == "maple" else WolframVerdict
    capability = service.capabilities.get(capability_id)
    backend = capability.backend
    # Both CAS verdicts are keyed on the configuration and route they were taken
    # under (DR-13), so a hand-built one carries the stamps the recording path
    # would — otherwise it retires on its first read and reports nothing.
    backend._license_verdict = verdict_cls(
        status="license_error",
        detail=detail,
        checked_at=checked_at,
        recorded_monotonic=time.monotonic(),
        route_key=backend._license_route_key(),
        config_key=backend._license_config_key(),
    )


def _license_items(service: BackendService) -> list[dict]:
    return [it for it in service.get_attention()["items"] if it["type"] == "cas_license"]


def test_cas_license_failure_raises_a_tier1_item(project_root: Path) -> None:
    """An unlicensed CAS blocks every call to it, so it belongs in the inbox as
    a tier-1 item the user resolves by action (outside OpenPhysics)."""
    service = _cas_service(project_root)
    _record_license_error(
        service, "maple", detail="Maple initialization error, Feature has expired."
    )

    [item] = _license_items(service)
    assert item["id"] == "cas_license:maple"
    assert item["tier"] == 1
    assert item["ackable"] is False  # resolves by action, not dismissal
    assert item["title"] == "Maple is not licensed on this machine"
    assert "Maple initialization error, Feature has expired." in item["body"]
    assert item["body"].endswith("Every Maple call fails until the license is fixed.")
    # One body for every CAS in the loop. Mathematica keeps running calls on a
    # standing verdict and Maple still refuses them, so it claims nothing about
    # what retrying does.
    assert "retrying" not in item["body"]
    # Settings hosts the capability's panel; `kind:"readiness"` would route the
    # row to the provider's setup action instead.
    assert item["deep_link"] == {
        "kind": "settings",
        "path": "capabilities.maple.enabled",
    }
    assert item["created_at"] == "2026-07-26T10:00:00Z"


def test_cas_license_items_are_one_per_capability(project_root: Path) -> None:
    service = _cas_service(project_root)
    _record_license_error(service, "maple", detail="Feature has expired.")
    _record_license_error(
        service, "mathematica", detail="Your Wolfram product is not activated."
    )

    assert sorted(it["id"] for it in _license_items(service)) == [
        "cas_license:maple",
        "cas_license:mathematica",
    ]


def test_cas_license_body_takes_the_first_line_of_the_detail(project_root: Path) -> None:
    """Only the summary line is quoted: the lines that follow it in a licensing
    block name the installation rather than the fault."""
    service = _cas_service(project_root)
    _record_license_error(
        service,
        "maple",
        detail="Maple initialization error, Feature has expired.\nSN=H34QJ2WJ8M56R9RR",
    )

    [item] = _license_items(service)
    assert "SN=" not in item["body"]
    assert item["body"].startswith("Maple initialization error, Feature has expired.")


def test_cas_license_item_clears_when_the_verdict_ages_out(project_root: Path) -> None:
    """The verdict is TTL'd, so the item auto-clears when it expires — and the
    attention signature moves in both directions, or the inbox would never
    refetch."""
    service = _cas_service(project_root)
    quiet = attention_revision(service)
    _record_license_error(service, "maple", detail="Feature has expired.")
    raised = attention_revision(service)
    assert raised != quiet

    capability = service.capabilities.get("maple")
    stale = capability.backend._license_verdict
    capability.backend._license_verdict = type(stale)(
        status=stale.status,
        detail=stale.detail,
        checked_at=stale.checked_at,
        recorded_monotonic=stale.recorded_monotonic - 10_000,
        # Keys carried through, so age is the only reason this one retires.
        route_key=stale.route_key,
        config_key=stale.config_key,
    )

    assert _license_items(service) == []
    assert attention_revision(service) == quiet


def test_cas_license_item_needs_the_capability_enabled(project_root: Path) -> None:
    """A capability the project turned off is not a blocker, whatever its last
    verdict said."""
    service = _cas_service(project_root)
    _record_license_error(service, "maple", detail="Feature has expired.")
    assert _license_items(service)

    service.patch_config_setting(
        path="capabilities.maple.enabled", value=False, actor="human"
    )
    assert _license_items(service) == []


def test_the_inbox_reads_the_license_verdict_without_a_per_tick_query(
    project_root: Path,
) -> None:
    """The verdict is no longer this process's memory — it is a
    ``project_state_values`` record the compute process leaves for this one
    (DR-14), so the inbox does build the capability registry to read it, which
    it deliberately did not before.

    What has to stay off the hot path is the SQLite read behind that record: the
    attention cache key is recomputed on every SSE tick of every connected
    client, so a bare store read there would be a connection per tick. The
    registry itself is built once and cached; the record read is coalesced into
    a poll window."""
    service = _service(project_root)

    service.get_attention()
    assert service._capabilities is not None

    reads: list[str] = []
    original_value = service.store.get_state_value
    original_revision = service.store.get_revision

    def counting_get_state_value(key: str):
        reads.append(key)
        return original_value(key)

    def counting_get_revision(key: str):
        # The verdict's settings-revision check is the same class of cost as the
        # record read it qualifies, so it has to share the coalescing window.
        reads.append(f"revision:{key}")
        return original_revision(key)

    service.store.get_state_value = counting_get_state_value  # type: ignore[method-assign]
    service.store.get_revision = counting_get_revision  # type: ignore[method-assign]
    for _ in range(50):
        attention_revision(service)

    licence_reads = [key for key in reads if key.startswith("cas_license_verdict:")]
    assert len(licence_reads) <= 2  # at most one per capability, not per tick
    # The revision read rides the same window, and only a record worth honouring
    # pays for it at all — with no verdict recorded there is none.
    assert [key for key in reads if key.startswith("revision:")] == []


import pytest  # noqa: E402

from openphysics.providers.opencode import probe as opencode_probe  # noqa: E402


@pytest.mark.parametrize(
    ("version", "prefix"), [((1, 18, 26), "/"), ((2, 1, 2), "@")]
)
def test_the_first_run_item_spells_the_installed_opencode_s_prefix(
    project_root: Path, version: tuple[int, int, int], prefix: str
) -> None:
    """The onboarding text names skills with the active adapter's own prefix:
    ``/`` on OpenCode 1, the ``@`` mention on OpenCode 2."""
    opencode_probe.seed_version_memo(None, version)
    service = _service(project_root)
    service.update_provider_setting("opencode")
    item = next(
        it for it in service.get_attention()["items"] if it["type"] == "first_run"
    )
    assert f"{prefix}openphysics-help" in item["body"]
    assert f"{prefix}openphysics-new-user" in item["body"]
    for other in {"/", "@"} - {prefix}:
        assert f"{other}openphysics-help" not in item["body"]

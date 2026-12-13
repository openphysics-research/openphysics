"""The daemon-held get_status serve cursor (get-status-overhaul-v2 §1).

The custody flip: the daemon stores each session's last-served revision
vector and settings leaves on ``agent_sessions`` and diffs against them on
the next serve. First serve / unknown session / ``full=True`` serve
everything; a delta serve skips every subscription whose declared revision
domains are all unchanged. The relay handoff inlines on first serves only
(no consumed-marking — the latest relay serves every new session), and the
settings delta renders changed leaves old → new.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService


def _backend(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    # Role-set subscription resolution reads the composition manifest.
    service.compose_skills()
    return service


_MAIN_KEY = "orchestrator--assistant"  # the default joint-AO composed main


def _status(service: BackendService, **kwargs):
    return service.get_workflow_status(role_set=_MAIN_KEY, **kwargs)


def test_first_serve_is_full_and_writes_the_cursor(project_root: Path) -> None:
    service = _backend(project_root)
    result = _status(service, session_id="s1")
    assert result["serve"]["mode"] == "full"
    assert result["serve"]["first_serve"] is True
    assert "dispatch_state" in result["subscriptions"]
    cursor = service.store.load_serve_cursor("s1")
    assert cursor is not None
    assert cursor["revisions"]
    assert "workflow.max_rounds" in cursor["settings"]


def test_second_serve_collapses_unchanged_domains(project_root: Path) -> None:
    service = _backend(project_root)
    _status(service, session_id="s1")
    result = _status(service, session_id="s1")
    assert result["serve"]["mode"] == "delta"
    assert result["serve"]["first_serve"] is False
    # Domain-bound subscriptions are skipped outright when nothing moved.
    assert "dispatch_state" not in result["subscriptions"]
    assert "project_guidance" not in result["subscriptions"]
    assert "workflow_knobs" not in result["subscriptions"]


def test_unknown_session_and_no_session_serve_full(project_root: Path) -> None:
    service = _backend(project_root)
    assert _status(service)["serve"]["mode"] == "full"
    assert _status(service, session_id="never-seen")["serve"]["mode"] == "full"


def test_full_true_re_baselines(project_root: Path) -> None:
    service = _backend(project_root)
    _status(service, session_id="s1")
    result = _status(service, session_id="s1", full=True)
    assert result["serve"]["mode"] == "full"
    assert "dispatch_state" in result["subscriptions"]


def test_changed_domain_re_renders_its_subscriptions(project_root: Path) -> None:
    service = _backend(project_root)
    _status(service, session_id="s1")
    service.store.target_create(label="T", deliverables=["x"], actor="human", state="ready")
    result = _status(service, session_id="s1")
    assert result["serve"]["mode"] == "delta"
    assert "targets" in (result["serve"]["changed_domains"] or [])
    assert "dispatch_state" in result["subscriptions"]
    # An untouched domain stays collapsed in the same serve.
    assert "project_guidance" not in result["subscriptions"]


def test_sessions_are_independent(project_root: Path) -> None:
    service = _backend(project_root)
    _status(service, session_id="s1")
    result = _status(service, session_id="s2")
    assert result["serve"]["mode"] == "full"
    assert result["serve"]["first_serve"] is True


def test_relay_inlines_on_first_serve_of_every_new_session(project_root: Path) -> None:
    service = _backend(project_root)
    service.store.insert_relay(
        role_set="orchestrator",
        payload={
            "summary": "Closed round 2; sunset blocked on a convention.",
            "next_actions": ["Surface the blocker."],
            "unresolved_blockers": ["Convention ambiguity."],
        },
    )
    first = _status(service, session_id="s1")
    relay = first["subscriptions"]["relay_handoff"]
    assert relay["status"] == "available"
    assert relay["data"]["mode"] == "handoff"
    assert "Handoff from the previous orchestrator thread" in relay["summary"]
    # Second serve of the same session: briefs unchanged -> collapsed away.
    second = _status(service, session_id="s1")
    assert "relay_handoff" not in second["subscriptions"]
    # A brand-new session gets the same latest relay again (no consumed flag).
    third = _status(service, session_id="s2")
    assert third["subscriptions"]["relay_handoff"]["data"]["mode"] == "handoff"


def test_mid_session_relay_surfaces_as_notice(project_root: Path) -> None:
    service = _backend(project_root)
    _status(service, session_id="s1")
    service.store.insert_relay(
        role_set="orchestrator", payload={"summary": "Parallel thread wrapped up."}
    )
    result = _status(service, session_id="s1")
    relay = result["subscriptions"]["relay_handoff"]
    assert relay["data"]["mode"] == "notice"
    assert "comm.get_latest_relay" in relay["summary"]


def test_unresolved_key_serve_keeps_the_first_serve_edge(project_root: Path) -> None:
    """A key naming no composed staff member is answered with the warning and
    nothing else, so the serve commits no cursor: the session's first serve —
    and the relay handoff that rides it — is still ahead of it."""
    service = _backend(project_root)
    service.store.insert_relay(
        role_set="orchestrator", payload={"summary": "Closed round 2."}
    )

    failed = service.get_workflow_status(role_set="assistant", session_id="s1")
    assert any("role-set key 'assistant'" in w for w in failed["warnings"])
    assert all(
        (block or {}).get("status") == "empty"
        for block in failed["subscriptions"].values()
    )
    assert service.store.load_serve_cursor("s1") is None

    # The next call carries the right key and is this session's first serve.
    first = _status(service, session_id="s1")
    assert first["serve"]["first_serve"] is True
    assert first["subscriptions"]["relay_handoff"]["data"]["mode"] == "handoff"
    assert service.store.load_serve_cursor("s1") is not None

    # And the ordinary sequence past it is unchanged.
    second = _status(service, session_id="s1")
    assert second["serve"]["mode"] == "delta"
    assert second["serve"]["first_serve"] is False
    assert "relay_handoff" not in second["subscriptions"]


def _serve_state(service: BackendService, **kwargs):
    """Serve, returning ``(payload, derived serve-time state keys)``.

    The derived keys are the ``status_instruction`` evaluator's own view; the
    serve payload does not carry them, so they are read off the derivation.
    """
    captured: dict = {}
    original = service._derive_serve_state

    def spy(**kw):
        state, details = original(**kw)
        captured.update(state)
        return state, details

    service._derive_serve_state = spy  # type: ignore[method-assign]
    try:
        result = _status(service, **kwargs)
    finally:
        del service._derive_serve_state  # type: ignore[attr-defined]
    return result, captured


_QUEUED_LABEL = "Two-loop sunset counterterm"
# The opening clause of ``status_instruction.first_serve``'s body.
_FIRST_SERVE_INSTRUCTION = "New session: present where the work stands"


def _seed_relay_and_queued_target(service: BackendService) -> None:
    service.store.insert_relay(
        role_set=_MAIN_KEY,
        payload={
            "summary": "Closed round 2 on the sunset counterterm.",
            "next_actions": ["Dispatch the author on the sunset counterterm."],
        },
    )
    target = service.store.target_create(label=_QUEUED_LABEL, actor="human", state="ready")
    service.store.set_target_active(target["id"], active=True)


def test_genuine_first_serve_asks_for_direction_on_a_queued_row(
    project_root: Path,
) -> None:
    """A session's genuine first serve carries ``state.first_serve`` and reads
    its queued dispatch row as an ask, not an imperative: the relay's next
    action is the previous thread's, and the user has not spoken yet.

    ``state.first_serve`` is the session's own edge, so it is distinct from the
    ``first_serve`` serve-meta flag that a mid-session ``full=True`` serve
    raises to re-inline the relay handoff — both are pinned here.
    """
    service = _backend(project_root)
    _seed_relay_and_queued_target(service)

    first, first_state = _serve_state(service, session_id="s1")
    assert first["serve"]["session_first_serve"] is True
    assert first_state["state.first_serve"] is True
    assert first["subscriptions"]["relay_handoff"]["data"]["mode"] == "handoff"
    first_text = service.formatting.format_workflow_get_status(first)
    assert (
        f"- {_QUEUED_LABEL} [queued]: author r0 / critic r0 — "
        "next: take the user's direction."
        in first_text
    )
    # The owner's instruction rides the same edge: shipped in full on the
    # session's first serve, under the dispatch block it attaches to.
    assert _FIRST_SERVE_INSTRUCTION in first_text

    # Second serve of the same session. A second target moves the ``targets``
    # domain so the dispatch block re-renders on the delta.
    service.store.target_create(label="Sunset scheme note", actor="human", state="ready")
    second, second_state = _serve_state(service, session_id="s1")
    assert second["serve"]["mode"] == "delta"
    assert second["serve"]["session_first_serve"] is False
    assert second_state["state.first_serve"] is False
    second_text = service.formatting.format_workflow_get_status(second)
    assert (
        f"- {_QUEUED_LABEL} [queued]: author r0 / critic r0 — "
        "next: dispatch author."
        in second_text
    )
    assert _FIRST_SERVE_INSTRUCTION not in second_text
    assert "new session awaiting the user's direction" not in second_text

    # Mid-session ``full=True``: the relay handoff re-inlines (serve-meta
    # ``first_serve``) while the session's own first serve is long past.
    refreshed, refreshed_state = _serve_state(service, session_id="s1", full=True)
    assert refreshed["serve"]["first_serve"] is True
    assert refreshed["subscriptions"]["relay_handoff"]["data"]["mode"] == "handoff"
    assert refreshed["serve"]["session_first_serve"] is False
    assert refreshed_state["state.first_serve"] is False
    refreshed_text = service.formatting.format_workflow_get_status(refreshed)
    assert (
        f"- {_QUEUED_LABEL} [queued]: author r0 / critic r0 — "
        "next: dispatch author."
        in refreshed_text
    )
    assert _FIRST_SERVE_INSTRUCTION not in refreshed_text


def test_a_sessionless_serve_is_not_a_first_serve(project_root: Path) -> None:
    """No session id, no session edge to be first on: the key reads False so a
    status instruction gating on it never fires for a caller the daemon cannot
    track."""
    service = _backend(project_root)
    _seed_relay_and_queued_target(service)

    result, state = _serve_state(service)
    assert result["serve"]["session_first_serve"] is False
    assert state["state.first_serve"] is False
    assert (
        f"- {_QUEUED_LABEL} [queued]: author r0 / critic r0 — next: dispatch author."
        in service.formatting.format_workflow_get_status(result)
    )


def test_wind_down_serve_still_commits_its_cursor(project_root: Path) -> None:
    """The other unresolved-key serve. A thread whose role set a staffing change
    removed is served the ``composition_state`` block in its place, so it was
    served — and its cursor is what collapses that block on the next call."""
    service = _backend(project_root)
    service.store.bind_main_session_role(session_id="s1", role_set=_MAIN_KEY)
    service.set_assistant_orchestrator("split")
    service.compose_skills()

    result = _status(service, session_id="s1")
    assert result["subscriptions"]["composition_state"]["status"] == "available"
    assert service.store.load_serve_cursor("s1") is not None


def test_relay_lineage_filter(project_root: Path) -> None:
    service = _backend(project_root)
    # A relay whose author role shares no role with the caller is not served.
    service.store.insert_relay(role_set="scout", payload={"summary": "x"})
    result = _status(service, session_id="a1")
    relay = result["subscriptions"].get("relay_handoff")
    assert relay is not None and relay["status"] == "empty"
    # One role in common (orchestrator ∈ orchestrator--assistant) serves.
    service.store.insert_relay(role_set="orchestrator", payload={"summary": "y"})
    merged = _status(service, session_id="m1")
    assert merged["subscriptions"]["relay_handoff"]["status"] == "available"


def _split_ao(service: BackendService) -> None:
    """Two main members, so ``orchestrator`` and ``assistant`` are separate
    composed keys (the staff rewrite is the daemon's, not the test's)."""
    service.set_assistant_orchestrator("split")
    service.compose_skills()


def test_split_ao_successor_serves_its_own_lineage_relay(project_root: Path) -> None:
    """Both mains write relays, so the newest relay overall belongs to one
    lineage. A successor's first serve inlines its own predecessor's relay, not
    whichever relay happens to be newest."""
    service = _backend(project_root)
    _split_ao(service)
    service.store.insert_relay(role_set="assistant", payload={"summary": "A held."})
    service.store.insert_relay(role_set="orchestrator", payload={"summary": "O held."})

    # The Assistant's relay is older than the Orchestrator's, and is still hers.
    assistant = service.get_workflow_status(role_set="assistant", session_id="a1")
    relay = assistant["subscriptions"]["relay_handoff"]
    assert relay["status"] == "available"
    assert relay["data"]["role_set"] == "assistant"
    assert relay["data"]["summary"] == "A held."

    orchestrator = service.get_workflow_status(
        role_set="orchestrator", session_id="o1"
    )
    relay = orchestrator["subscriptions"]["relay_handoff"]
    assert relay["status"] == "available"
    assert relay["data"]["role_set"] == "orchestrator"
    assert relay["data"]["summary"] == "O held."

    # And the mirror: a newer Assistant relay does not shadow the Orchestrator's.
    service.store.insert_relay(role_set="assistant", payload={"summary": "A again."})
    later = service.get_workflow_status(role_set="orchestrator", session_id="o2")
    assert later["subscriptions"]["relay_handoff"]["data"]["summary"] == "O held."
    fresh = service.get_workflow_status(role_set="assistant", session_id="a2")
    assert fresh["subscriptions"]["relay_handoff"]["data"]["summary"] == "A again."


def test_settings_delta_renders_changed_leaves(project_root: Path) -> None:
    service = _backend(project_root)
    first = _status(service, session_id="s1")
    assert first["subscriptions"]["settings_delta"]["status"] == "empty"
    assert first["subscriptions"]["workflow_knobs"]["status"] == "available"
    service.patch_config_setting(path="workflow.max_rounds", value=6, actor="human")
    result = _status(service, session_id="s1")
    delta = result["subscriptions"]["settings_delta"]
    assert delta["status"] == "available"
    changes = {c["path"]: c for c in delta["data"]["changes"]}
    assert changes["workflow.max_rounds"]["old"] == 4
    assert changes["workflow.max_rounds"]["new"] == 6
    # The knobs block re-renders on the settings change too.
    assert result["subscriptions"]["workflow_knobs"]["status"] == "available"


def test_quiet_delta_render_says_so(project_root: Path) -> None:
    service = _backend(project_root)
    _status(service, session_id="s1")
    rendered = service.formatting.format_workflow_get_status(
        _status(service, session_id="s1")
    )
    assert "Nothing changed since your last workflow.get_status." in rendered


# --- readiness change edge (C104) ------------------------------------------
#
# Readiness has no revision domain to collapse on — no key bumps when a kernel
# disappears — so the blocks used to render on full serves only, and a
# mid-session change was invisible until the next one. They now collapse on the
# serve digest's readiness diff instead: a changed failing set renders once.


def _with_extra_check(service: BackendService, check: dict):
    """Patch the cached readiness envelope with one extra check."""
    from unittest.mock import patch

    envelope = dict(service.readiness_for_agent())
    envelope["checks"] = list(envelope["checks"]) + [check]
    return patch.object(BackendService, "readiness_for_agent", return_value=envelope)


_BROKEN = {
    "id": "capability_mathematica_executable",
    "status": "blocking",
    "severity": "error",
    "message": "wolframscript not found.",
}


def test_readiness_collapses_on_an_unchanged_failing_set(project_root: Path) -> None:
    service = _backend(project_root)
    assert "readiness" in _status(service, session_id="s1")["subscriptions"]
    # Second serve: host state did not move, so the block collapses — readiness
    # never nags, and the standing failures were already reported.
    assert "readiness" not in _status(service, session_id="s1")["subscriptions"]


def test_first_serve_baselines_the_failing_set(project_root: Path) -> None:
    service = _backend(project_root)
    result = _status(service, session_id="s1")
    # No baseline to diff against on a full serve, so no edge; the full serve's
    # own failing-only render already carries the state.
    assert "readiness_edge" not in result["serve"]
    # The baseline is written even when empty: a healthy project must still have
    # something to regress from.
    assert "readiness" in service.store.load_serve_cursor("s1")["digest"]


def test_regression_fires_the_edge_and_re_renders_readiness(project_root: Path) -> None:
    service = _backend(project_root)
    _status(service, session_id="s1")
    _status(service, session_id="s1")
    with _with_extra_check(service, _BROKEN):
        result = _status(service, session_id="s1")
    edge = result["serve"]["readiness_edge"]
    assert edge["regressed"] == [
        {
            "check_id": "capability_mathematica_executable",
            "status": "blocking",
            "was": None,
        }
    ]
    assert "recovered" not in edge
    # The edge un-collapses the block so the regression's own row is present.
    assert "readiness" in result["subscriptions"]


def test_a_standing_regression_collapses_again(project_root: Path) -> None:
    """One-time notice: the digest already carries the new failing set, so the
    next serve reads it as standing."""
    service = _backend(project_root)
    _status(service, session_id="s1")
    with _with_extra_check(service, _BROKEN):
        _status(service, session_id="s1")
        result = _status(service, session_id="s1")
    assert "readiness_edge" not in result["serve"]
    assert "readiness" not in result["subscriptions"]


def test_recovery_fires_the_edge_as_an_all_clear(project_root: Path) -> None:
    service = _backend(project_root)
    _status(service, session_id="s1")
    with _with_extra_check(service, _BROKEN):
        _status(service, session_id="s1")
    result = _status(service, session_id="s1")
    edge = result["serve"]["readiness_edge"]
    assert edge["recovered"] == ["capability_mathematica_executable"]
    assert "regressed" not in edge


def test_a_hardening_status_is_a_regression(project_root: Path) -> None:
    """A per-check status map, not a bare id set: warning → blocking moved."""
    service = _backend(project_root)
    _status(service, session_id="s1")
    with _with_extra_check(service, {**_BROKEN, "status": "warning"}):
        _status(service, session_id="s1")
    with _with_extra_check(service, _BROKEN):
        result = _status(service, session_id="s1")
    assert result["serve"]["readiness_edge"]["regressed"] == [
        {
            "check_id": "capability_mathematica_executable",
            "status": "blocking",
            "was": "warning",
        }
    ]


def test_full_serve_keeps_the_failing_only_render_and_no_edge(
    project_root: Path,
) -> None:
    service = _backend(project_root)
    _status(service, session_id="s1")
    with _with_extra_check(service, _BROKEN):
        result = _status(service, session_id="s1", full=True)
    assert "readiness_edge" not in result["serve"]
    assert "readiness" in result["subscriptions"]


def test_regression_renders_as_act_now(project_root: Path) -> None:
    service = _backend(project_root)
    _status(service, session_id="s1")
    _status(service, session_id="s1")
    with _with_extra_check(service, _BROKEN):
        rendered = service.formatting.format_workflow_get_status(
            _status(service, session_id="s1")
        )
    assert "Environment changed — these checks are newly failing:" in rendered
    assert "capability_mathematica_executable [blocking]" in rendered
    assert "fail at the point of use" in rendered
    # The failing rows themselves ride the un-collapsed readiness block.
    assert "wolframscript not found." in rendered


def test_recovery_renders_one_line_and_no_standing_rows(project_root: Path) -> None:
    """The all-clear is the whole notice: re-showing the failures the session
    was already told about would be the nagging this design refuses."""
    service = _backend(project_root)
    _status(service, session_id="s1")
    with _with_extra_check(service, _BROKEN):
        _status(service, session_id="s1")
    rendered = service.formatting.format_workflow_get_status(
        _status(service, session_id="s1")
    )
    assert (
        "Environment recovered: capability_mathematica_executable now passing."
        in rendered
    )
    assert "Failing environment checks:" not in rendered


def test_the_edge_is_per_session(project_root: Path) -> None:
    service = _backend(project_root)
    _status(service, session_id="s1")
    _status(service, session_id="s1")
    with _with_extra_check(service, _BROKEN):
        assert "readiness_edge" in _status(service, session_id="s1")["serve"]
        # A session that never saw the healthy baseline gets a full serve, not
        # an edge — it is being told the state for the first time.
        assert "readiness_edge" not in _status(service, session_id="s2")["serve"]


# --- the serve's own byte budget -------------------------------------------
#
# get_status has no narrowing knob, so the MCP layer's generic reply cap could
# only cut it — and it cut after the cursor had already advanced over the cut
# content, so the next serve reported nothing changed. The serve bounds its own
# render instead: whole tiers are shed, named, and left uncommitted.


def _budget(monkeypatch, value: int) -> None:
    import openphysics.service as service_module

    monkeypatch.setattr(service_module, "STATUS_RENDER_BUDGET_BYTES", value)


def _heads(monkeypatch, summary: int = 1200, short: int = 240, blocked_on: int = 1200) -> None:
    """Turn the act-now render knobs down from their held-open shipped values
    so the degrade lever has depth to give up: the report-row heads, the
    checklist heads, and the relay-handoff caps."""
    import openphysics.formatting.subscriptions as subscriptions_module

    for name, value in {
        "_REPORT_SUMMARY_CHARS": summary,
        "_REPORT_SUMMARY_SHORT_CHARS": short,
        "_REPORT_BLOCKED_ON_CHARS": blocked_on,
        "_CHECKLIST_TEXT_CHARS": 120,
        "_CHECKLIST_REASON_CHARS": 200,
        "_RELAY_SUMMARY_CHARS": 2000,
        "_RELAY_NEXT_ACTIONS": 6,
        "_RELAY_NEXT_ACTION_CHARS": 500,
        "_RELAY_BLOCKERS": 4,
        "_RELAY_BLOCKER_CHARS": 450,
    }.items():
        monkeypatch.setattr(subscriptions_module, name, value)


def _loaded(service: BackendService) -> dict:
    """Content in two tiers: an act-now blocker, and a context description and
    knob deviation. Returns the target the report hangs off."""
    service.patch_config_setting(
        path="research_question", value="Two-loop sunset. " * 20, actor="human"
    )
    service.patch_config_setting(path="workflow.max_rounds", value=6, actor="human")
    target = service.store.target_create(
        label="Two-loop sunset counterterm", deliverables=["x"], actor="human", state="ready"
    )
    service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=target["id"], round=1,
        revision=target["revision"],
        payload={"summary": "Could not extract the tadpole pole.", "blocked": True,
                 "blocked_on": "convention choice",
                 "success_criteria": [
                     {"text": "Extract the 1/eps pole", "checked": False,
                      "reason": "the convention is unfixed", "blocked": True},
                     {"text": "Cross-check the residue", "checked": True}]},
    )
    return target


def test_over_budget_serve_sheds_whole_tiers_and_names_them(
    project_root: Path, monkeypatch
) -> None:
    service = _backend(project_root)
    _loaded(service)
    _budget(monkeypatch, 500)

    result = _status(service, session_id="s1")
    assert result["serve"]["dropped"] == ["project_description", "workflow_knobs"]
    # Whole blocks, not a cut: what is shed leaves the payload entirely, and
    # the act-now signals the serve exists to deliver are never what goes.
    assert "project_description" not in result["subscriptions"]
    assert "recent_blockers" in result["subscriptions"]
    rendered = service.formatting.format_workflow_get_status(result)
    assert (
        "Dropped to fit the reply budget: project_description, workflow_knobs."
        in rendered
    )
    assert "BLOCKED Two-loop sunset counterterm" in rendered
    # Nothing is cut mid-render, so the generic reply cap has nothing to fire on.
    from openphysics.mcp.server import _MAX_TOOL_REPLY_BYTES

    assert len(rendered.encode("utf-8")) < _MAX_TOOL_REPLY_BYTES


def test_shed_blocks_are_not_marked_served(project_root: Path, monkeypatch) -> None:
    """The cursor covers what the reply carried and no more: the next serve
    re-offers the shed blocks though nothing in the project moved."""
    service = _backend(project_root)
    _loaded(service)
    _budget(monkeypatch, 500)
    shed = set(_status(service, session_id="s1")["serve"]["dropped"])
    assert shed == {"project_description", "workflow_knobs"}

    _budget(monkeypatch, 32 * 1024)
    second = _status(service, session_id="s1")
    assert second["serve"]["mode"] == "delta"
    assert shed <= set(second["subscriptions"])
    rendered = service.formatting.format_workflow_get_status(second)
    assert "Workflow knobs: max_rounds 6." in rendered
    # The blocker the first serve did deliver stays delivered.
    assert "recent_blockers" not in second["subscriptions"]


def test_the_serve_budget_sits_under_the_generic_reply_cap() -> None:
    """The catch-all's remedy — narrow the query — is one get_status has no
    knob for, so a bounded serve must never reach it."""
    from openphysics.mcp.server import _MAX_TOOL_REPLY_BYTES
    from openphysics.service import STATUS_RENDER_BUDGET_BYTES

    assert STATUS_RENDER_BUDGET_BYTES < _MAX_TOOL_REPLY_BYTES


def test_a_serve_within_budget_sheds_nothing(project_root: Path) -> None:
    service = _backend(project_root)
    _loaded(service)
    assert "dropped" not in _status(service, session_id="s1")["serve"]


# --- the act-now tier's own bound -------------------------------------------
#
# The tier the budget never sheds can be over the budget by itself: report-field
# heads are pathology bounds set generously, and five blockers plus five
# incomplete warnings all spending them, under a relay handoff and a promoted
# dispatch block, is a legitimate serve. With nothing left to shed the rows give
# up depth instead — the one thing that is not a signal the agent needs.


def _report_row(index: int, *, blocked: bool) -> dict:
    """A report row spending every field head the formatter serves."""
    row = {
        "id": f"comm-{index}",
        "target_id": f"tgt-{index}",
        "target_label": f"Two-loop sunset counterterm {index}",
        "role_set": "calculator",
        "round": 3,
        # Ascending index is ascending age's opposite: index 0 is the oldest.
        "created_at": f"2026-08-{index + 1:02d}T00:00:00Z",
        "summary": "The sunset integral is partial. " * 120,
        "checklist_total": 6,
        "checklist_unchecked": 3,
        "first_unchecked": {
            "text": "Extract the 1/eps pole. " * 20,
            "reason": "The convention is unfixed. " * 20,
        },
    }
    if blocked:
        row["blocked_on"] = "A convention choice on the epsilon scheme. " * 60
    return row


def _act_now_serve() -> dict:
    """A serve whose every block is act-now, each at the caps its render allows."""
    return {
        "scope": "project",
        "serve": {"mode": "full", "first_serve": True},
        "subscriptions": {
            "recent_blockers": {
                "subscription_id": "recent_blockers",
                "status": "available",
                "summary": "5 recent blocker(s).",
                "data": {
                    "recent_blockers": [
                        _report_row(index, blocked=True) for index in range(5)
                    ]
                },
            },
            "recent_incomplete_warnings": {
                "subscription_id": "recent_incomplete_warnings",
                "status": "available",
                "summary": "5 recent incomplete-warning(s).",
                "data": {
                    "recent_incomplete_warnings": [
                        _report_row(10 + index, blocked=False) for index in range(5)
                    ]
                },
            },
            "relay_handoff": {
                "subscription_id": "relay_handoff",
                "status": "available",
                "summary": "Handoff from the previous orchestrator thread (2h ago).",
                "data": {
                    "mode": "handoff",
                    "summary": "Where the previous thread left off. " * 100,
                    "next_actions": ["Dispatch the critic. " * 40] * 8,
                    "unresolved_blockers": ["The scheme is unfixed. " * 40] * 6,
                },
            },
            # An attached instruction promotes its block to act-now.
            "dispatch_state": {
                "subscription_id": "dispatch_state",
                "status": "available",
                "summary": "Dispatch state for 6 active target(s).",
                "data": {
                    "dispatch_state": [
                        {
                            "label": f"Two-loop sunset counterterm {index}",
                            "state": "in_progress",
                            "latest_author_round": 3,
                            "latest_critic_round": 2,
                            "awaiting": "critic",
                            "mid_dispatch": True,
                        }
                        for index in range(6)
                    ]
                },
                "instructions": [
                    {
                        "fragment_id": "status_instruction.reopened_target",
                        "body": "Re-read the prior revision's report before dispatching.",
                    }
                ],
            },
        },
        "warnings": [],
    }


def test_an_act_now_only_serve_degrades_its_rows_instead_of_overflowing(
    project_root: Path, monkeypatch
) -> None:
    """The verifier's scenario with the knobs turned down (budget 30 KB, heads
    1200/240): nothing to shed, and the render still has to fit both bounds —
    the serve's own budget and the reply cap under it."""
    _budget(monkeypatch, 30 * 1024)
    _heads(monkeypatch)
    from openphysics.mcp.server import _MAX_TOOL_REPLY_BYTES
    from openphysics.service import STATUS_RENDER_BUDGET_BYTES

    service = _backend(project_root)
    served = _act_now_serve()
    render = service.formatting.format_workflow_get_status
    assert len(render(served).encode("utf-8")) > STATUS_RENDER_BUDGET_BYTES

    dropped = service._bound_status_render(served)

    rendered = render(served)
    assert len(rendered.encode("utf-8")) <= STATUS_RENDER_BUDGET_BYTES
    assert len(rendered.encode("utf-8")) < _MAX_TOOL_REPLY_BYTES
    # Degraded, never dropped: every act-now row the serve produced is still on
    # the render, and no block left the payload.
    assert dropped == {}
    assert "dropped" not in served["serve"]
    assert rendered.count("- BLOCKED ") == 5
    assert rendered.count("- INCOMPLETE ") == 5
    assert "Handoff from the previous orchestrator thread" in rendered


def test_rows_degrade_oldest_first_and_say_what_stayed_behind(
    project_root: Path, monkeypatch
) -> None:
    """Depth is given up from the oldest row inwards, so the freshest blocker is
    the last to lose it, and the head's own marker names the remainder. Knobs
    turned down as above."""
    _budget(monkeypatch, 30 * 1024)
    _heads(monkeypatch)
    service = _backend(project_root)
    served = _act_now_serve()
    service._bound_status_render(served)

    rows = served["subscriptions"]["recent_blockers"]["data"]["recent_blockers"]
    short = [row["id"] for row in rows if row.get("short_form")]
    assert short  # the lever had to be used at all
    assert rows[-1]["id"] not in short  # the newest row keeps its full head
    # Oldest first: a degraded row is never newer than an untouched one.
    assert max(row["created_at"] for row in rows if row.get("short_form")) < min(
        row["created_at"] for row in rows if not row.get("short_form")
    )

    rendered = service.formatting.format_workflow_get_status(served)
    summary = " ".join(("The sunset integral is partial. " * 120).split())
    assert f'summary: "{summary[:240]}… (+{len(summary) - 240} chars)"' in rendered
    # The rest of the row is untouched by the degrade: the obstruction a reader
    # has to act on still arrives at its own head.
    assert "blocked on: A convention choice on the epsilon scheme." in rendered


def test_the_serve_path_degrades_the_rows_its_own_producer_emitted(
    project_root: Path, monkeypatch
) -> None:
    """The wiring end to end: a real serve, a budget it cannot meet by shedding,
    and the rows the blocker producer emitted are the rows that give up depth."""
    service = _backend(project_root)
    _loaded(service)
    # A second target, so each blocked report is its own loop's closing report.
    second_target = service.store.target_create(
        label="Two-loop sunset residue", deliverables=["x"], actor="human", state="ready"
    )
    service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=second_target["id"],
        revision=second_target["revision"],
        round=2,
        payload={
            "summary": "The sunset integral is partial. " * 200,
            "blocked": True,
            "blocked_on": "the convention choice is still open",
            "success_criteria": [
                {
                    "text": "Extract the 1/eps pole",
                    "checked": False,
                    "reason": "the convention is unfixed",
                    "blocked": True,
                }
            ],
        },
    )
    _budget(monkeypatch, 2000)
    _heads(monkeypatch)

    result = _status(service, session_id="s1")

    rows = result["subscriptions"]["recent_blockers"]["data"]["recent_blockers"]
    assert len(rows) == 2
    assert all(row.get("short_form") for row in rows)
    rendered = service.formatting.format_workflow_get_status(result)
    assert rendered.count("- BLOCKED ") == 2
    summary = " ".join(("The sunset integral is partial. " * 200).split())
    assert f'summary: "{summary[:240]}… (+{len(summary) - 240} chars)"' in rendered


def test_a_serve_inside_the_budget_renders_byte_for_byte_the_same(
    project_root: Path,
) -> None:
    """The lever is the pathological case's, not the ordinary serve's."""
    service = _backend(project_root)
    served = _act_now_serve()
    served["subscriptions"].pop("relay_handoff")
    served["subscriptions"]["recent_incomplete_warnings"]["data"][
        "recent_incomplete_warnings"
    ] = []
    render = service.formatting.format_workflow_get_status
    before = render(served)

    assert service._bound_status_render(served) == {}

    assert render(served) == before
    assert not any(
        row.get("short_form")
        for row in served["subscriptions"]["recent_blockers"]["data"]["recent_blockers"]
    )


# --- per-item report delta --------------------------------------------------
#
# A report block re-renders whenever any communication lands, so its unchanged
# rows were re-serving their whole summary behind every new one.


def test_an_already_served_report_row_stubs_to_one_line(project_root: Path) -> None:
    service = _backend(project_root)
    _loaded(service)
    first = service.formatting.format_workflow_get_status(
        _status(service, session_id="s1")
    )
    # The whole served row: the store's derived checklist facts, then the head.
    assert (
        "- BLOCKED Two-loop sunset counterterm — calculator r1: 1 unchecked of 2; "
        'first unchecked: "Extract the 1/eps pole"; reason: "the convention is '
        'unfixed"; summary: "Could not extract the tadpole pole."; blocked on: '
        "convention choice. Report: comm.get_report." in first
    )

    # A second target, so the Writer's report is its own loop's closing report
    # and the blocker stays the first target's.
    write_up = service.store.target_create(
        label="Sunset write-up", deliverables=["x"], actor="human", state="ready"
    )
    service.store.upsert_communication(
        kind="report", role_set="writer", target_id=write_up["id"],
        revision=write_up["revision"], round=2,
        payload={"summary": "section 3 partial", "incomplete": True,
                 "success_criteria": [
                     {"text": "Write section three", "checked": False,
                      "reason": "the scheme is unchosen"}]},
    )
    second = service.formatting.format_workflow_get_status(
        _status(service, session_id="s1")
    )
    # The stub replaces the whole checklist/summary segment; identity stays.
    assert (
        "- BLOCKED Two-loop sunset counterterm — calculator r1: unchanged. "
        "Report: comm.get_report." in second
    )
    assert "Could not extract the tadpole pole." not in second
    assert "1 unchecked of 2" not in second
    # The row that is new to this session is not stubbed.
    assert (
        "- INCOMPLETE Sunset write-up — writer r2: 1 unchecked of 1; "
        'first unchecked: "Write section three"; reason: "the scheme is '
        'unchosen"; summary: "section 3 partial". Report: comm.get_report.'
        in second
    )


def test_full_serve_expands_a_stubbed_row_again(project_root: Path) -> None:
    service = _backend(project_root)
    target = _loaded(service)
    _status(service, session_id="s1")
    service.store.upsert_communication(
        kind="report", role_set="analyst", target_id=target["id"], round=2,
        revision=target["revision"],
        payload={"summary": "section 3 partial", "incomplete": True},
    )
    _status(service, session_id="s1")
    rendered = service.formatting.format_workflow_get_status(
        _status(service, session_id="s1", full=True)
    )
    assert "Could not extract the tadpole pole." in rendered

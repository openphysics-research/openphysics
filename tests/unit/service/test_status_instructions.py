"""Serve-time ``status_instruction`` delivery (get-status-overhaul-v2 §4).

The receivable set rides the composition manifest (declaration-site
compose-time overrides applied); each fragment's own predicate evaluates per
serve against the derived serve keys. An instruction always renders with its
signal block, so it renders whenever that block is in the serve; the empty
``dispatch_state`` case renders its absence datum instead of eliding. A serve
carrying none of an instruction's blocks collapses an ``on_entry`` fragment
to a one-line standing reminder and forces a ``while_active`` one's block
open (hard stops). The cursor's stored active set carries the rising edge for
a fragment neither rule reaches.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService


_MAIN_KEY = "orchestrator--assistant"


def _backend(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    return service


def _lower_curator_threshold(service: BackendService, threshold: int) -> None:
    config = service.store.load_config()
    config.setdefault("curator", {})["poke_when_approved_prenodes_exceeds"] = threshold
    service.store.save_config(config)


def _approve_prenode(
    service: BackendService, *, target_id: str, stem: str, round_: int
) -> None:
    service.store.store_prenode(
        label_stem=stem,
        description=stem,
        content=stem,
        target=target_id,
        revision=0,
    )
    report = service.store.upsert_communication(
        kind="report",
        role_set="calculator-critic",
        target_id=target_id,
        revision=0,
        round=round_,
        payload={"summary": f"round {round_}"},
    )
    service.store.judge_product(
        product_kind="prenode",
        product_ref=f"draft:{stem.upper()}",
        hash=service.store.prenode_live_hash(f"draft:{stem.upper()}"),
        critic_role_set="calculator-critic",
        verdict="NOISSUE",
        feedback="lgtm",
        target_id=target_id,
        revision=0,
        round=round_,
        report_id=report["id"],
    )


def _instructions(result: dict, subscription_id: str) -> list[dict]:
    block = result["subscriptions"].get(subscription_id) or {}
    return block.get("instructions") or []


def _standing(result: dict) -> list[dict]:
    return result["serve"].get("standing") or []


def test_receivable_sets_ride_the_manifest(project_root: Path) -> None:
    service = _backend(project_root)
    entries = {
        str(e.get("key")): list(e.get("status_instructions") or [])
        for e in service._bundle_subscription_entries()
    }
    merged = entries[_MAIN_KEY]
    # Union of both mains' declarations — minus reopened_target, whose
    # declaration-site override ({state.merged_main: false}) gates it out of
    # the merged composition at compose time.
    assert "status_instruction.curator_pending_promotion" in merged
    assert "status_instruction.blocked_or_incomplete_target" in merged
    assert "status_instruction.stale_composition_persona" in merged
    assert "status_instruction.stale_composition_thread_pinned" in merged
    assert "status_instruction.reopened_target" not in merged
    # Subagents declare none.
    assert entries["calculator"] == []

    service.set_assistant_orchestrator("split")
    service.compose_skills()
    split_entries = {
        str(e.get("key")): list(e.get("status_instructions") or [])
        for e in service._bundle_subscription_entries()
    }
    assert "status_instruction.reopened_target" in split_entries["orchestrator"]
    assert "status_instruction.blocked_or_incomplete_target" in split_entries[
        "assistant"
    ]


def _seed_curator_poke(service: BackendService) -> None:
    # A completed target: the poke counts the prenodes the Curator may actually
    # promote, and promotion runs once the loop concludes.
    _lower_curator_threshold(service, 2)
    target = service.store.target_create(label="T1", state="completed")
    for i in range(3):
        _approve_prenode(service, target_id=target["id"], stem=f"p{i}", round_=i)


def test_curator_instruction_rides_its_block(project_root: Path) -> None:
    service = _backend(project_root)
    _seed_curator_poke(service)

    first = service.get_workflow_status(role_set=_MAIN_KEY, session_id="s1")
    poke_instructions = _instructions(first, "pokes")
    assert [i["fragment_id"] for i in poke_instructions] == [
        "status_instruction.curator_pending_promotion"
    ]
    assert poke_instructions[0]["body"].startswith("Dispatch the Curator.")
    assert not _standing(first)

    # Held edge on a quiet delta serve: one standing clause with the datum
    # detail, no re-shipped body, and the pokes block itself collapsed.
    second = service.get_workflow_status(role_set=_MAIN_KEY, session_id="s1")
    assert "pokes" not in second["subscriptions"]
    standing = _standing(second)
    assert len(standing) == 1
    assert standing[0]["fragment_id"] == "status_instruction.curator_pending_promotion"
    assert standing[0]["label"] == "curator poke active"
    assert standing[0]["detail"] == "3 awaiting"

    # The signal is back in the serve, so the instruction that reads it is
    # back with it — no standing clause standing in for a body the serve is
    # already carrying the datum for.
    refreshed = service.get_workflow_status(
        role_set=_MAIN_KEY, session_id="s1", full=True
    )
    assert "pokes" in refreshed["subscriptions"]
    assert [i["fragment_id"] for i in _instructions(refreshed, "pokes")] == [
        "status_instruction.curator_pending_promotion"
    ]
    assert not _standing(refreshed)

    # A new session is the re-baseline gesture for the edge (post-/clear):
    # no cursor, so the predicate reads newly active and the body ships.
    fresh_thread = service.get_workflow_status(role_set=_MAIN_KEY, session_id="s2")
    assert [i["fragment_id"] for i in _instructions(fresh_thread, "pokes")] == [
        "status_instruction.curator_pending_promotion"
    ]
    assert not _standing(fresh_thread)


def test_on_entry_body_reships_while_the_condition_holds(
    project_root: Path,
) -> None:
    """A serve that carries the signal carries the instruction that reads it:
    an orchestrator resuming mid-condition is told what to do about it, not
    that it was told once."""
    service = _backend(project_root)
    _seed_curator_poke(service)

    bodies = []
    for _ in range(3):
        result = service.get_workflow_status(
            role_set=_MAIN_KEY, session_id="s1", full=True
        )
        bodies.append(bool(_instructions(result, "pokes")))
    assert bodies == [True, True, True]


def test_full_serve_does_not_disturb_the_delta_base(project_root: Path) -> None:
    """Reading the served-instruction list on a full serve must not widen the
    delta base: serve mode, first_serve (which drives relay-handoff inlining)
    and the collapse all stay on the delta cursor alone."""
    service = _backend(project_root)
    _seed_curator_poke(service)
    service.get_workflow_status(role_set=_MAIN_KEY, session_id="s1")

    refreshed = service.get_workflow_status(
        role_set=_MAIN_KEY, session_id="s1", full=True
    )
    assert refreshed["serve"]["mode"] == "full"
    assert refreshed["serve"]["first_serve"] is True
    assert refreshed["serve"]["changed_domains"] is None
    assert "project_guidance" in refreshed["subscriptions"]

    following = service.get_workflow_status(role_set=_MAIN_KEY, session_id="s1")
    assert following["serve"]["mode"] == "delta"
    assert following["serve"]["first_serve"] is False
    assert "project_guidance" not in following["subscriptions"]


def _standing_cycle(service: BackendService) -> None:
    """A -> B -> A, closed the only way the write path allows: the closing node
    is minted first and rewritten last. A standing cycle is the live
    ``while_active`` instruction's signal (nodes on it cannot be promoted)."""
    for label, dependencies in (("B", []), ("A", ["B"]), ("B", ["A"])):
        service.store.store_node(
            label=label,
            description="d",
            content="c",
            variables_introduced=[],
            variables_used=[],
            assumptions=[],
            dependencies=dependencies,
            may_update=True,
        )


def test_while_active_ships_every_serve_including_full(project_root: Path) -> None:
    service = _backend(project_root)
    _standing_cycle(service)

    for _index, kwargs in enumerate(({}, {}, {"full": True})):
        result = service.get_workflow_status(
            role_set=_MAIN_KEY, session_id="s1", **kwargs
        )
        # while_active ships the full body every serve, full included, and
        # never downgrades to a standing reminder.
        assert [
            i["fragment_id"] for i in _instructions(result, "dependency_cycles")
        ] == ["status_instruction.dependency_cycle"]
        assert not _standing(result)


def test_session_less_caller_ships_the_body_every_serve(project_root: Path) -> None:
    """No session id, no cursor custody: there is no edge to hold, so every
    serve is a rising edge."""
    service = _backend(project_root)
    _seed_curator_poke(service)

    for _ in range(2):
        result = service.get_workflow_status(role_set=_MAIN_KEY)
        assert [i["fragment_id"] for i in _instructions(result, "pokes")] == [
            "status_instruction.curator_pending_promotion"
        ]
        assert not _standing(result)


def test_below_threshold_is_data_only(project_root: Path) -> None:
    service = _backend(project_root)
    _lower_curator_threshold(service, 2)
    target = service.store.target_create(label="T1", state="ready")
    _approve_prenode(service, target_id=target["id"], stem="only", round_=0)
    result = service.get_workflow_status(role_set=_MAIN_KEY, session_id="s1")
    assert not _instructions(result, "pokes")
    assert not _standing(result)


def test_an_instruction_forces_its_empty_signal_block_open(
    project_root: Path,
) -> None:
    """The datum contract on the absence case: an instruction attached to a
    block the serve produced as ``empty`` still ships, and the block renders
    its absence datum instead of eliding — otherwise the imperative would
    arrive with no signal behind it.

    Driven with ``stale_user_context`` (``dispatch_state``, ``while_active``)
    on a project with no active target, so the block is empty.
    """
    from datetime import UTC, datetime, timedelta

    def _iso(delta: timedelta) -> str:
        return (datetime.now(tz=UTC) - delta).strftime("%Y-%m-%dT%H:%M:%S") + "Z"

    service = _backend(project_root)
    old = _iso(timedelta(days=5))
    service.store.bind_main_session_role(
        session_id="S1", role_set=_MAIN_KEY, started_at=old
    )
    service.store.upsert_turn_records(
        "S1", [{"turn_id": "S1-t1", "turn_index": 1, "started_at": old}]
    )
    service.store.bind_main_session_role(session_id="S2", role_set=_MAIN_KEY)
    service.store.mark_turn_running(session_id="S2")

    result = service.get_workflow_status(role_set=_MAIN_KEY, session_id="S2")

    block = result["subscriptions"]["dispatch_state"]
    assert block["status"] == "empty"
    assert "status_instruction.stale_user_context" in [
        i["fragment_id"] for i in block["instructions"]
    ]
    rendered = service.formatting.format_workflow_get_status(result)
    assert "No active target." in rendered


def test_reopened_target_row_and_instruction(project_root: Path) -> None:
    service = _backend(project_root)
    service.set_assistant_orchestrator("split")
    service.compose_skills()

    # target_create seeds state='ready' at revision 0.
    target = service.store.target_create(label="Reopened loop", state="ready")
    target_id = target["id"]
    service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target_id,
        revision=0,
        round=1,
        payload={"summary": "partial", "incomplete": True},
    )
    service.complete_target(target_id, reason="good enough", actor="human")
    # The plan changes: the bumping edit starts a fresh revision and re-readies
    # the target; the prior round's report stays on the earlier revision.
    service.target_update(target_id, actor="human", deliverables=["a reworked one"])
    service.store.set_target_active(target_id, active=True, actor="human")

    result = service.get_workflow_status(role_set="orchestrator", session_id="s-orch")
    rows = result["subscriptions"]["dispatch_state"]["data"]["dispatch_state"]
    assert [row["reopened"] for row in rows] == [True]
    assert [i["fragment_id"] for i in _instructions(result, "dispatch_state")] == [
        "status_instruction.first_serve",  # the session's opening serve
        "status_instruction.reopened_target",
    ]

    # The continuation round's report clears the marker and the predicate.
    service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target_id,
        revision=1,
        round=1,
        payload={"summary": "continuation"},
    )
    cleared = service.get_workflow_status(role_set="orchestrator", session_id="s-orch")
    rows = cleared["subscriptions"]["dispatch_state"]["data"]["dispatch_state"]
    assert [row["reopened"] for row in rows] == [False]
    assert not _instructions(cleared, "dispatch_state")
    assert not _standing(cleared)


def test_blocked_report_fires_the_assistant_menu(project_root: Path) -> None:
    service = _backend(project_root)
    service.set_assistant_orchestrator("split")
    service.compose_skills()

    target = service.store.target_create(label="Blocked loop", state="ready")
    service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target["id"],
        revision=0,
        round=1,
        payload={"summary": "stuck", "blocked": True, "blocked_on": "kernel"},
    )
    result = service.get_workflow_status(role_set="assistant", session_id="s-asst")
    menu = _instructions(result, "recent_blockers")
    assert [i["fragment_id"] for i in menu] == [
        "status_instruction.blocked_or_incomplete_target"
    ]
    assert (
        "The decision is theirs to commit in the dashboard; under the effective "
        "`workflow.auto_target` you commit it, on their word or, while you run "
        "toward a goal they stated, by your own judgment:"
    ) in menu[0]["body"]


def test_incomplete_only_menu_attaches_to_the_live_signal_block(
    project_root: Path,
) -> None:
    """An incomplete-shaped (not blocked) situation must compose the menu
    with the INCOMPLETE row, not with the empty blockers block — the
    attachment prefers the first signal block with live data."""
    service = _backend(project_root)
    service.set_assistant_orchestrator("split")
    service.compose_skills()
    target = service.store.target_create(label="Partial loop", state="ready")
    service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target["id"],
        revision=0,
        round=1,
        payload={"summary": "partial", "incomplete": True},
    )
    result = service.get_workflow_status(role_set="assistant", session_id="s-asst")
    assert not _instructions(result, "recent_blockers")
    menu = _instructions(result, "recent_incomplete_warnings")
    assert [i["fragment_id"] for i in menu] == [
        "status_instruction.blocked_or_incomplete_target"
    ]


def test_the_split_orchestrator_is_served_no_instruction_on_an_incomplete_row(
    project_root: Path,
) -> None:
    """The row of an incomplete report names its next round or what would
    settle it; the split Orchestrator's serve attaches nothing beside it."""
    service = _backend(project_root)
    service.set_assistant_orchestrator("split")
    service.compose_skills()
    target = service.store.target_create(label="Partial loop", state="ready")
    service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=target["id"],
        revision=0,
        round=1,
        payload={"summary": "partial", "incomplete": True},
    )
    service.store.set_target_active(target["id"], active=True, actor="human")
    served = service.get_workflow_status(role_set="orchestrator", session_id="s-o2")
    assert [i["fragment_id"] for i in _instructions(served, "dispatch_state")] == [
        "status_instruction.first_serve",  # the session's opening serve
    ]


def test_zombie_thread_receives_the_thread_pinned_remedy(project_root: Path) -> None:
    service = _backend(project_root)
    service.store.bind_main_session_role(session_id="s1", role_set=_MAIN_KEY)
    service.set_assistant_orchestrator("split")
    service.compose_skills()

    result = service.get_workflow_status(role_set=_MAIN_KEY, session_id="s1")
    assert list(result["subscriptions"]) == ["composition_state"]
    remedies = _instructions(result, "composition_state")
    assert [i["fragment_id"] for i in remedies] == [
        "status_instruction.stale_composition_thread_pinned"
    ]
    assert "fresh thread" in remedies[0]["body"]


def test_persona_stale_edge_full_then_standing(project_root: Path) -> None:
    service = _backend(project_root)
    service.store.bind_main_session_role(session_id="s1", role_set=_MAIN_KEY)
    service.update_provider_setting("codex")
    service.compose_skills()

    first = service.get_workflow_status(role_set=_MAIN_KEY, session_id="s1")
    remedies = _instructions(first, "composition_state")
    assert [i["fragment_id"] for i in remedies] == [
        "status_instruction.stale_composition_persona"
    ]
    assert remedies[0]["body"] == "Invoke your persona skill again before your next step."

    held = service.get_workflow_status(role_set=_MAIN_KEY, session_id="s1")
    standing = _standing(held)
    assert [s["label"] for s in standing] == ["composition stale"]
    assert [s["detail"] for s in standing] == ["persona"]


def test_decision_block_re_serves_while_its_row_stubs(project_root: Path) -> None:
    """The delta the right way round. A report block re-renders whenever any
    communication lands: the row this session already read costs one line, and
    the decision it still has to make comes with it."""
    service = _backend(project_root)
    target = service.store.target_create(label="Two-loop sunset counterterm", state="ready")
    service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=target["id"], round=1,
        revision=target["revision"],
        payload={"summary": "Could not extract the tadpole pole.", "blocked": True,
                 "blocked_on": "convention choice"},
    )
    first = service.get_workflow_status(role_set=_MAIN_KEY, session_id="s1")
    assert [i["fragment_id"] for i in _instructions(first, "recent_blockers")] == [
        "status_instruction.blocked_or_incomplete_target"
    ]

    service.store.upsert_communication(
        kind="report", role_set="analyst", target_id=target["id"], round=2,
        revision=target["revision"],
        payload={"summary": "section 3 partial", "incomplete": True},
    )
    second = service.get_workflow_status(role_set=_MAIN_KEY, session_id="s1")
    assert [i["fragment_id"] for i in _instructions(second, "recent_blockers")] == [
        "status_instruction.blocked_or_incomplete_target"
    ]
    assert not _standing(second)
    rendered = service.formatting.format_workflow_get_status(second)
    assert "- BLOCKED Two-loop sunset counterterm — calculator r1: unchanged." in rendered
    assert "Could not extract the tadpole pole." not in rendered
    assert "(a) Close it as accepted." in rendered


def test_cursor_records_the_active_instruction_set(project_root: Path) -> None:
    service = _backend(project_root)
    service.store.target_create(label="T1", state="ready")
    service.get_workflow_status(role_set=_MAIN_KEY, session_id="s1")
    cursor = service.store.load_serve_cursor("s1")
    # The cursor holds the active set sorted, not in render order.
    assert cursor["instructions"] == ["status_instruction.first_serve"]

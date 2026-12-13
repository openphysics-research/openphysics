"""With ``workflow.max_rounds`` at 0 Critic review is off.

A target then reads and settles as one that a loop with no Critic worked: it
never completes on its own, its row reads ``no critic`` and names the author's
next round, an author's next brief carries its own previous report, and no
lapsed-approval card is raised. Which reports are the loop's is read from the
roles' declarations as at any budget. The fixture composes skills so the
role-set keys resolve against the manifest.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.common import review_is_off
from openphysics.mcp import comm_tools
from openphysics.service import (
    AUTHOR_CLOSING,
    REPORT_INCOMPLETE,
    ROLE_SET_UNRESOLVED,
    BackendService,
)
from openphysics.store.product_judgments import Product
from openphysics.workflow.transitions import (
    draft_to_ready,
    queued_to_inflight,
    ready_to_queued,
)

LABEL = "Phi4 one-loop beta"
CRITIC = "calculator-critic"
COUNTLESS = {"count": None, "delta": None, "since_round": None}


def _service(
    project_root: Path, *, budget: int = 0, auto_target: bool = False
) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    _budget(service, budget)
    if auto_target:
        service.set_config(values={"workflow.auto_target": True}, actor="human")
    return service


def _budget(service: BackendService, value: int) -> None:
    service.set_config(values={"workflow.max_rounds": value}, actor="human")


def _inflight_target(service: BackendService, label: str = LABEL) -> str:
    target_id = service.store.target_create(
        label=label, deliverables=["beta function"], state="draft", actor="human"
    )["id"]
    draft_to_ready.apply(service.store, target_id, actor="human")
    service.store.set_target_active(target_id, active=True)
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")
    return target_id


def _round(
    service: BackendService,
    target_id: str,
    role_set: str,
    round: int = 0,
    **flags: object,
) -> str:
    """A brief and the report that closes it; returns the report's id."""
    brief_id = service.store.upsert_communication(
        kind="brief", role_set=role_set, target_id=target_id,
        revision=0, round=round, payload={"objective": role_set},
    )["id"]
    return service.store.upsert_communication(
        kind="report", role_set=role_set, target_id=target_id,
        revision=0, round=round, brief_id=brief_id,
        payload={"summary": f"{role_set} done", **flags},
    )["id"]


def _critic_round(
    service: BackendService, target_id: str, *, round: int = 0, verdict: str
) -> str:
    """The Critic's round: one open prenode and the target completion judged at
    ``verdict``. Returns the report's id."""
    handle = service.store.store_prenode(
        label_stem="s_channel_integral",
        description="s-channel loop integral",
        content="I(s) at one loop",
        target=target_id,
        revision=0,
    ).draft.draft_handle
    service.store.judge_product(
        product_kind="prenode", product_ref=handle,
        hash=service.store.prenode_live_hash(handle),
        critic_role_set=CRITIC, verdict=verdict,
        feedback="checked", round=round, target_id=target_id, revision=0,
    )
    service.store.judge_product(
        product_kind="target_completion", product_ref=target_id,
        hash=service.store.live_product_hash(
            Product(kind="target_completion", ref=target_id)
        ),
        critic_role_set=CRITIC, verdict=verdict,
        feedback="checked", round=round, target_id=target_id, revision=0,
    )
    report_id = _round(service, target_id, CRITIC, round)
    service.store.close_round_judgments(
        critic_role_set=CRITIC, round=round,
        target_id=target_id, revision=0, report_id=report_id,
    )
    return report_id


def _row(service: BackendService, target_id: str) -> dict:
    rows = service._dispatch_state_per_target([])
    return next(row for row in rows if row["target_id"] == target_id)


def _brief_payload(service: BackendService, role_set: str, round: int) -> dict:
    """A brief written through ``comm.write_brief``, as the Orchestrator writes
    it; returns its stored payload."""
    comm_tools.write_brief(
        service,
        role_set=role_set,
        target_label=LABEL,
        round=round,
        payload={
            "success_criteria": ["the next round is done"],
            "failure_modes": ["DO NOT skip a step"],
        },
    )
    brief = next(
        row
        for row in service.store.list_communications(kind="brief")
        if row["role_set"] == role_set and row["round"] == round
        and row["payload"].get("success_criteria") == ["the next round is done"]
    )
    return brief["payload"]


def _judgment_rows(service: BackendService) -> int:
    with service.store._connect() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM product_judgments").fetchone()[0])


# --- The one reading of the setting ----------------------------------------


@pytest.mark.parametrize(
    ("value", "off"),
    [(0, True), (4, False), (1, False), (False, False), ("0", False), (0.0, False), (None, False)],
)
def test_review_is_off_for_the_integer_zero_alone(value: object, off: bool) -> None:
    assert review_is_off({"workflow": {"max_rounds": value}}) is off


def test_review_is_off_reads_nothing_into_a_missing_setting() -> None:
    assert review_is_off({}) is False
    assert review_is_off(None) is False
    assert review_is_off({"workflow": "0"}) is False


# --- A loop with no report ------------------------------------------------


@pytest.mark.parametrize("budget", [4, 0])
def test_a_loop_with_no_report_reads_alike_at_any_budget(
    project_root: Path, budget: int
) -> None:
    """Before its first report a loop is not read as critic-less: the row
    awaits the author's round 0 whether review is on or off."""
    service = _service(project_root, budget=budget)
    target_id = _inflight_target(service)

    row = _row(service, target_id)
    assert row["no_critic"] is False
    assert (row["awaiting"], row["next_round"]) == ("author", 0)
    assert row["next_dispatch"] is None


# --- An author's report while review is off --------------------------------


def test_an_authors_complete_report_reads_as_a_loop_with_no_critic(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    report_id = _round(service, target_id, "calculator", 0)

    conditions = service._completion_conditions(target_id)
    assert conditions.unmet == ()
    assert conditions.has_critic is False
    assert service._terminal_verdict_for_target(target_id, None)[:2] == (
        None, "the loop has no Critic",
    )
    row = _row(service, target_id)
    assert row["no_critic"] is True
    assert (row["awaiting"], row["next_round"]) == ("author", 1)
    assert row["next_dispatch"] == {"role_set": "calculator", "round": 1}
    assert row["completes_by"] == "user"
    assert row["open_unapproved"] == COUNTLESS

    service.on_subagent_stop(target_id=target_id)
    service._reconcile_inflight_targets()
    assert service.store.target_get(target_id)["state"] == "inflight"
    assert _judgment_rows(service) == 0

    payload = _brief_payload(service, "calculator", 1)
    assert payload["prior_report_id"] == report_id
    assert "critic_report_id" not in payload


def test_the_same_record_with_review_on_awaits_the_critic(project_root: Path) -> None:
    service = _service(project_root, budget=4)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0)

    assert AUTHOR_CLOSING in service._completion_conditions(target_id).codes
    row = _row(service, target_id)
    assert row["no_critic"] is False
    assert (row["awaiting"], row["next_round"]) == ("critic", 0)
    assert row["open_unapproved"]["count"] is not None

    _budget(service, 0)
    row = _row(service, target_id)
    assert row["no_critic"] is True
    assert (row["awaiting"], row["next_round"]) == ("author", 1)


def test_an_incomplete_report_offers_the_acceptance(project_root: Path) -> None:
    service = _service(project_root, auto_target=True)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0, incomplete=True)

    assert service._completion_conditions(target_id).codes == {REPORT_INCOMPLETE}
    assert _row(service, target_id)["completes_by"] == "target.accept_incomplete"
    service.accept_incomplete_report(target_id, reason="good enough", actor="agent")
    assert service.store.target_get(target_id)["state"] == "completed"


def test_a_blocked_report_blocks_the_target(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0, blocked=True, blocked_on="a question")

    assert service._terminal_verdict_for_target(target_id, None)[0] == "blocked"
    service._reconcile_inflight_targets()
    assert service.store.target_get(target_id)["state"] == "blocked"


def test_a_composed_author_reads_as_the_single_author_does(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.update_staff_setting(
        [
            {"uid": "main", "slot": "main", "enabled": True, "roles": ["orchestrator"]},
            {"uid": "calc-code", "slot": "subagent", "enabled": True,
             "roles": ["calculator", "coder"]},
        ]
    )
    service.compose_skills()
    _budget(service, 0)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator--coder", 0)

    assert service._terminal_verdict_for_target(target_id, None)[:2] == (
        None, "the loop has no Critic",
    )
    row = _row(service, target_id)
    assert row["no_critic"] is True
    assert row["next_dispatch"] == {"role_set": "calculator--coder", "round": 1}
    assert row["completes_by"] == "user"
    assert row["open_unapproved"] == COUNTLESS


# --- A Critic's round, and keys -------------------------------------------


def test_a_critics_failing_round_at_four_then_zero_holds_nothing(
    project_root: Path,
) -> None:
    service = _service(project_root, budget=4)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0)
    critic_report = _critic_round(service, target_id, verdict="SERIOUS")
    assert service._completion_conditions(target_id).unmet != ()

    _budget(service, 0)
    conditions = service._completion_conditions(target_id)
    assert conditions.unmet == ()
    assert conditions.has_critic is False
    assert service._terminal_verdict_for_target(target_id, None)[0] is None
    row = _row(service, target_id)
    assert row["no_critic"] is True
    assert row["next_dispatch"] == {"role_set": "calculator", "round": 1}
    assert row["completes_by"] == "user"
    assert row["completion_blocked_reason"] is None

    payload = _brief_payload(service, "calculator", 1)
    assert payload["critic_report_id"] == critic_report
    assert payload["prior_report_id"]


def test_a_critics_first_brief_after_review_resumes_carries_no_prior_report(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    author_report = _round(service, target_id, "calculator", 0)
    off = _brief_payload(service, "calculator", 1)
    assert off["prior_report_id"] == author_report
    assert "critic_report_id" not in off
    author_report = _round(service, target_id, "calculator", 1)
    _budget(service, 4)

    payload = _brief_payload(service, CRITIC, 1)
    assert payload["author_report_id"] == author_report
    assert "prior_report_id" not in payload


def test_a_key_no_manifest_resolves_is_answered_nothing(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _inflight_target(service)
    assert service.resolve_prior_report_id("calculator@retired", target_id) is None


@pytest.mark.parametrize("budget", [4, 0])
def test_a_role_set_that_does_not_resolve_is_unmet_at_any_budget(
    project_root: Path, budget: int
) -> None:
    service = _service(project_root, budget=budget)
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator@retired", 0)

    conditions = service._completion_conditions(target_id)
    assert ROLE_SET_UNRESOLVED in conditions.codes
    row = _row(service, target_id)
    assert row["no_critic"] is False
    assert row["completes_by"] is None


# --- The lapsed-approval card ---------------------------------------------


def _completed_target_with_a_lapsed_approval(service: BackendService) -> str:
    target_id = _inflight_target(service)
    _round(service, target_id, "calculator", 0)
    _critic_round(service, target_id, verdict="NOISSUE")
    service.complete_target(target_id, reason="done", actor="human")
    service.store.store_prenode(
        label_stem="s_channel_integral",
        description="s-channel loop integral",
        content="I(s) corrected at one loop",
        target=target_id,
        revision=0,
    )
    return target_id


def test_no_lapsed_approval_card_while_review_is_off(project_root: Path) -> None:
    service = _service(project_root, budget=4)
    target_id = _completed_target_with_a_lapsed_approval(service)
    assert [card["target_id"] for card in service._lapsed_approval_targets()] == [
        target_id
    ]

    _budget(service, 0)
    assert service._lapsed_approval_targets() == []

    _budget(service, 4)
    assert [card["target_id"] for card in service._lapsed_approval_targets()] == [
        target_id
    ]

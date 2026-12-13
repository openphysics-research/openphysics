"""The next action a dispatch row proposes.

Rounds are 0-based, so ``latest_author_round`` alone cannot tell "no author
report" from "the author closed r0" — the two call for opposite next actions.
``awaiting`` / ``next_round`` are read from which sides have *reported*, and
``next_dispatch`` names the role-set key to brief. The fixture composes skills
so ``calculator`` / ``calculator-critic`` resolve as role-set keys.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService
from openphysics.store.product_judgments import Product
from openphysics.workflow.transitions import (
    draft_to_ready,
    queued_to_inflight,
    ready_to_queued,
)


def _service_with_active_target(project_root: Path) -> tuple[BackendService, str]:
    """A composed service with one active ``inflight`` target and no reports yet."""
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    target = service.store.target_create(
        label="T", deliverables=["thing"], state="draft", actor="human"
    )
    target_id = target["id"]
    draft_to_ready.apply(service.store, target_id, actor="human")
    service.store.set_target_active(target_id, active=True)
    ready_to_queued.apply(service.store, target_id, actor="system")
    queued_to_inflight.apply(service.store, target_id, actor="system")
    return service, target_id


def _round(
    service: BackendService,
    target_id: str,
    role_set: str,
    round: int,
    *,
    close_judgments: bool = False,
) -> str:
    """One brief/report pair for ``role_set`` at ``round``. Returns the report id."""
    brief = service.store.upsert_communication(
        kind="brief", role_set=role_set, target_id=target_id,
        revision=0, round=round, payload={"objective": "x"},
    )
    if close_judgments:
        # A loop closes on the Critic's whole-work verdict as well as on its
        # product verdicts, so the round that closes casts it.
        service.store.judge_product(
            product_kind="target_completion",
            product_ref=target_id,
            hash=service.store.live_product_hash(
                Product(kind="target_completion", ref=target_id)
            ),
            critic_role_set=role_set,
            verdict="NOISSUE",
            feedback="the deliverables are met",
            round=round,
            target_id=target_id,
            revision=0,
        )
    report = service.store.upsert_communication(
        kind="report", role_set=role_set, target_id=target_id,
        revision=0, round=round, payload={"summary": "done"}, brief_id=brief["id"],
    )
    if close_judgments:
        service.store.close_round_judgments(
            critic_role_set=role_set, round=round,
            target_id=target_id, revision=0, report_id=report["id"],
        )
    return report["id"]


def _row(service: BackendService, target_id: str) -> dict:
    rows = service._dispatch_state_per_target([])
    return next(row for row in rows if row["target_id"] == target_id)


def test_author_reported_awaits_the_critic_of_the_same_round(
    project_root: Path,
) -> None:
    """The author closed r0 and no critic has reported: the loop awaits the
    critic's review *of that round*, not a second author round.

    The critic has no report to be named from, so the running composition names
    it — the staff member paired with this author.
    """
    service, target_id = _service_with_active_target(project_root)
    _round(service, target_id, "calculator", 0)

    row = _row(service, target_id)
    assert row["awaiting"] == "critic"
    assert row["next_round"] == 0
    assert row["next_dispatch"] == {"role_set": "calculator-critic", "round": 0}
    # The stored round columns are unchanged by the presence read.
    assert row["latest_author_round"] == 0
    assert row["latest_critic_round"] == 0


def test_fresh_loop_awaits_author_round_zero(project_root: Path) -> None:
    """Nothing has reported: the loop opens at author r0, and the row proposes
    nothing — which author opens a loop is the orchestrator's choice."""
    service, target_id = _service_with_active_target(project_root)

    row = _row(service, target_id)
    assert row["awaiting"] == "author"
    assert row["next_round"] == 0
    assert row["next_dispatch"] is None
    assert row["loop_closed"] is False


def test_closed_round_proposes_the_author_fix_round(project_root: Path) -> None:
    """Author r0 answered by critic r0: the next action is the author's fix
    round at r1, named from the history's own author key."""
    service, target_id = _service_with_active_target(project_root)
    _round(service, target_id, "calculator", 0)
    _round(service, target_id, "calculator-critic", 0)
    # An open prenode keeps the loop from reading as closed.
    service.store.store_prenode(
        label_stem="s_channel_integral",
        description="s-channel loop integral",
        content="I(s) at one loop",
        target=target_id,
        revision=0,
    )

    row = _row(service, target_id)
    assert row["awaiting"] == "author"
    assert row["next_round"] == 1
    assert row["next_dispatch"] == {"role_set": "calculator", "round": 1}


def test_an_author_with_no_critic_awaits_itself_and_names_no_critic(
    project_root: Path,
) -> None:
    """An author no Critic reviews awaits its own next round, and no critic key
    is guessed for it.

    ``scout`` is a composed author with no induced Critic, so the pairing search
    finds none. A key no retained manifest resolves is the other way the search
    comes up empty.
    """
    service, target_id = _service_with_active_target(project_root)
    _round(service, target_id, "scout", 0)

    row = _row(service, target_id)
    assert row["no_critic"] is True
    assert row["awaiting"] == "author"
    assert row["next_round"] == 1
    assert row["next_dispatch"] == {"role_set": "scout", "round": 1}

    assert service._critic_role_set_for_author("scout") is None
    assert service._critic_role_set_for_author("retired-staffing-key") is None
    assert service._critic_role_set_for_author("calculator") == "calculator-critic"


def test_loop_closed_row_proposes_nothing(project_root: Path) -> None:
    """A loop whose record already carries the completion verdict awaits
    nothing: no ``awaiting``, no ``next_round``, no proposal."""
    service, target_id = _service_with_active_target(project_root)
    _round(service, target_id, "calculator", 0)
    _round(service, target_id, "calculator-critic", 0, close_judgments=True)

    row = _row(service, target_id)
    assert row["loop_closed"] is True
    assert row["awaiting"] is None
    assert row["next_round"] is None
    assert row["next_dispatch"] is None


def test_active_targets_clause_uses_next_round_and_names_closed_loops() -> None:
    """The headline clause reads the round off the row instead of re-deriving
    it, and a closed loop is an active target named as such."""
    rows = [
        {"label": "FRESH", "awaiting": "author", "next_round": 0,
         "latest_author_round": 0, "loop_closed": False},
        {"label": "REVIEWING", "awaiting": "critic", "next_round": 2,
         "latest_author_round": 2, "loop_closed": False},
        {"label": "DONE", "awaiting": None, "next_round": None,
         "latest_author_round": 3, "loop_closed": True},
    ]

    clause = BackendService._active_targets_clause(rows)

    # A fresh loop opens at r0; the old re-derivation read it as author r1.
    assert clause == (
        "3 active targets: 'FRESH' (awaiting author r0), "
        "'REVIEWING' (awaiting critic r2), 'DONE' (loop closed)"
    )
    assert BackendService._active_targets_clause([rows[2]]) == (
        "1 active target: 'DONE' (loop closed)"
    )


def test_a_ghost_key_report_is_never_proposed_as_the_author(
    project_root: Path,
) -> None:
    """An unresolvable role-set key is dropped from the split entirely; it
    must not re-enter through the proposal sets and instruct the orchestrator
    to brief a staff member that does not exist."""
    service, target_id = _service_with_active_target(project_root)
    _round(service, target_id, "ghost-role-that-does-not-exist", 0)

    warnings: list[str] = []
    rows = service._dispatch_state_per_target(warnings)
    row = next(r for r in rows if r["target_id"] == target_id)
    assert any("ghost-role-that-does-not-exist" in w for w in warnings)
    # With no resolvable report the loop reads fresh: author r0, nothing to name.
    assert row["awaiting"] == "author"
    assert row["next_round"] == 0
    assert row["next_dispatch"] is None


def test_an_analyst_report_does_not_open_or_advance_the_loop(
    project_root: Path,
) -> None:
    """An Analyst asking about a target is not a loop in flight on it: its
    report drives neither the awaiting state nor the proposal sets."""
    service, target_id = _service_with_active_target(project_root)
    analyst_keys = service._analyst_role_set_keys()
    if not analyst_keys:
        import pytest

        pytest.skip("no analyst role in the default composition")
    _round(service, target_id, sorted(analyst_keys)[0], 0)

    row = _row(service, target_id)
    assert row["awaiting"] == "author"
    assert row["next_round"] == 0
    assert row["next_dispatch"] is None

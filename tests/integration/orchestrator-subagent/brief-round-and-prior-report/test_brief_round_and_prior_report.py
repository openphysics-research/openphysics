"""Every brief that names a target carries a round; an author with no Critic
reads its own previous report.

The target's dispatch row counts a loop's rounds by its reports' rounds, so
`comm.write_brief` refuses a brief that names a target and carries no round,
an Analyst's apart. In a loop whose author holds no role a Critic reviews, the
author's round after its own carries `prior_report_id`, its own previous
report, and the brief's render names it. The five roles with no Critic hold
`comm.get_report` to read it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.mcp import comm_tools
from openphysics.service import BackendService
from openphysics.skills import load_builtin_source_library
from openphysics.store import ensure_project

from tests.conftest import compose_staffing

_PAYLOAD = {
    "success_criteria": ["did the work"],
    "failure_modes": ["DO NOT skip a step"],
}

LABEL = "Soft theorem survey"

REFUSAL = (
    "a brief that names a target (role_set 'scout') must carry a non-negative "
    "integer `round`: the target's row counts the loop's rounds by it."
)


def _backend(project_root: Path) -> tuple[BackendService, str]:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "scout", "calculator", "analyst")
    target_id = backend.store.target_create(
        label=LABEL, deliverables=["the survey"], state="ready", actor="human"
    )["id"]
    backend.store.set_target_active(target_id, active=True)
    return backend, target_id


def _brief_id(backend: BackendService, target_id: str, role_set: str, round: int) -> str:
    rows = backend.store.list_communications(
        kind="brief", target_id=target_id, limit=200
    )
    return next(
        row["id"] for row in rows if row["role_set"] == role_set and row["round"] == round
    )


def _report(backend: BackendService, target_id: str, role_set: str, round: int) -> str:
    return backend.store.upsert_communication(
        kind="report", role_set=role_set, target_id=target_id, revision=0,
        round=round, brief_id=_brief_id(backend, target_id, role_set, round),
        payload={"summary": f"{role_set} r{round} done"},
    )["id"]


def _payload(backend: BackendService, target_id: str, role_set: str, round: int) -> dict:
    brief_id = _brief_id(backend, target_id, role_set, round)
    return backend.store.get_communication(brief_id)["payload"]


def test_a_scouts_brief_naming_a_target_with_no_round_is_refused(
    project_root: Path,
) -> None:
    backend, _ = _backend(project_root)

    text = comm_tools.write_brief(
        backend, role_set="scout", payload=_PAYLOAD, target_label=LABEL
    )

    assert "comm.write_brief rejected" in text
    assert REFUSAL in " ".join(text.split())


def test_a_scouts_brief_naming_a_target_with_a_negative_round_is_refused(
    project_root: Path,
) -> None:
    backend, target_id = _backend(project_root)

    text = comm_tools.write_brief(
        backend, role_set="scout", payload=_PAYLOAD, target_label=LABEL, round=-1
    )

    assert "comm.write_brief rejected" in text
    assert REFUSAL in " ".join(text.split())
    assert backend.store.list_communications(kind="brief", target_id=target_id) == []


def test_a_boolean_round_reads_as_the_review_loops_rule_reads_it(
    project_root: Path,
) -> None:
    """The review loops' rule takes ``True`` as round 1 (a bool is an int), and
    the rule for any other brief that names a target reads it the same way."""
    backend, target_id = _backend(project_root)
    other = backend.store.target_create(
        label="Loop integral", deliverables=["the integral"], state="ready", actor="human"
    )["id"]

    scout = comm_tools.write_brief(
        backend, role_set="scout", payload=_PAYLOAD, target_label=LABEL, round=True
    )
    backend.store.upsert_communication(
        kind="report", role_set="calculator-critic", target_id=other, revision=0,
        round=0, payload={"summary": "First review"},
    )
    calculator = comm_tools.write_brief(
        backend, role_set="calculator", payload=_PAYLOAD,
        target_label="Loop integral", round=True,
    )

    assert "rejected" not in calculator
    assert "rejected" not in scout
    stored = {
        row["role_set"]: row["round"]
        for tid in (target_id, other)
        for row in backend.store.list_communications(kind="brief", target_id=tid)
    }
    assert stored == {"scout": 1, "calculator": 1}


def test_an_analysts_and_a_targetless_scouts_brief_need_no_round(
    project_root: Path,
) -> None:
    backend, _ = _backend(project_root)

    analyst = comm_tools.write_brief(
        backend, role_set="analyst", payload=_PAYLOAD, target_label=LABEL
    )
    targetless = comm_tools.write_brief(backend, role_set="scout", payload=_PAYLOAD)

    assert "rejected" not in analyst
    assert "rejected" not in targetless


def test_a_scouts_round_after_its_own_carries_its_previous_report(
    project_root: Path,
) -> None:
    backend, target_id = _backend(project_root)
    comm_tools.write_brief(
        backend, role_set="scout", payload=_PAYLOAD, target_label=LABEL, round=0
    )
    assert "prior_report_id" not in _payload(backend, target_id, "scout", 0)
    r0 = _report(backend, target_id, "scout", 0)

    comm_tools.write_brief(
        backend, role_set="scout", payload=_PAYLOAD, target_label=LABEL, round=1
    )
    assert _payload(backend, target_id, "scout", 1)["prior_report_id"] == r0
    r1 = _report(backend, target_id, "scout", 1)

    comm_tools.write_brief(
        backend, role_set="scout", payload=_PAYLOAD, target_label=LABEL, round=2
    )
    assert _payload(backend, target_id, "scout", 2)["prior_report_id"] == r1

    rendered = comm_tools.get_brief(
        backend, brief_id=_brief_id(backend, target_id, "scout", 2)
    )
    assert (
        f'Your prior round\'s report: read comm.get_report("{r1}", full=true) '
        "before resuming."
    ) in rendered


def _scout_brief(backend: BackendService, round: int) -> dict:
    """Write a Scout brief naming the target; returns its row."""
    before = {row["id"] for row in backend.store.list_communications(kind="brief", limit=200)}
    text = comm_tools.write_brief(
        backend, role_set="scout", payload=_PAYLOAD, target_label=LABEL, round=round
    )
    assert "rejected" not in text, text
    (new,) = [
        row["id"]
        for row in backend.store.list_communications(kind="brief", limit=200)
        if row["id"] not in before
    ]
    return backend.store.get_communication(new)


def _answer(backend: BackendService, target_id: str, brief: dict) -> str:
    """The report that closes ``brief``, on the brief's own revision."""
    return backend.store.upsert_communication(
        kind="report", role_set=brief["role_set"], target_id=target_id,
        revision=brief["revision"], round=brief["round"], brief_id=brief["id"],
        payload={"summary": f"{brief['role_set']} r{brief['round']} done"},
    )["id"]


def test_a_revision_bump_leaves_the_scout_no_previous_report(
    project_root: Path,
) -> None:
    backend, target_id = _backend(project_root)
    _answer(backend, target_id, _scout_brief(backend, 0))
    backend.target_update(target_id, actor="human", deliverables=["a reworked survey"])
    assert backend.store.target_get(target_id)["revision"] == 1

    assert backend.resolve_prior_report_id("scout", target_id) is None
    brief = _scout_brief(backend, 0)
    assert brief["revision"] == 1
    assert "prior_report_id" not in brief["payload"]


def test_an_abandoned_dispatchs_late_report_is_no_previous_report(
    project_root: Path,
) -> None:
    backend, target_id = _backend(project_root)
    abandoned = _scout_brief(backend, 0)
    backend.target_transition(
        target_id, to_state="ready", actor="agent", reason="session lost"
    )
    corrected = _scout_brief(backend, 0)
    assert corrected["id"] != abandoned["id"]
    real = _answer(backend, target_id, corrected)
    _answer(backend, target_id, abandoned)

    assert backend.resolve_prior_report_id("scout", target_id) == real
    assert _scout_brief(backend, 1)["payload"]["prior_report_id"] == real


def test_a_composed_author_with_no_critic_reads_its_previous_report(
    project_root: Path,
) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    backend.update_staff_setting([
        {"uid": "main", "slot": "main", "enabled": True, "roles": ["orchestrator"]},
        {"uid": "sub", "slot": "subagent", "enabled": True,
         "roles": ["curator", "scout"]},
    ])
    backend.compose_skills()
    key = next(k for k in backend.composed_role_set_keys() if "scout" in k)
    assert "--" in key
    target_id = backend.store.target_create(
        label=LABEL, deliverables=["the survey"], state="ready", actor="human"
    )["id"]
    comm_tools.write_brief(
        backend, role_set=key, payload=_PAYLOAD, target_label=LABEL, round=0
    )
    r0 = _report(backend, target_id, key, 0)

    comm_tools.write_brief(
        backend, role_set=key, payload=_PAYLOAD, target_label=LABEL, round=1
    )

    assert _payload(backend, target_id, key, 1)["prior_report_id"] == r0


def test_a_caller_supplied_prior_report_id_is_refused(project_root: Path) -> None:
    backend, _ = _backend(project_root)

    text = comm_tools.write_brief(
        backend, role_set="scout", payload={**_PAYLOAD, "prior_report_id": "x"},
        target_label=LABEL, round=0,
    )

    assert "'prior_report_id' is backend-filled" in text


def test_a_critics_an_ordinary_authors_and_an_analysts_brief_carry_none(
    project_root: Path,
) -> None:
    backend, target_id = _backend(project_root)
    assert backend.resolve_prior_report_id("analyst", target_id) is None
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_PAYLOAD, target_label=LABEL, round=0
    )
    _report(backend, target_id, "calculator", 0)
    comm_tools.write_brief(
        backend, role_set="calculator-critic", payload=_PAYLOAD,
        target_label=LABEL, round=0,
    )
    _report(backend, target_id, "calculator-critic", 0)
    comm_tools.write_brief(
        backend, role_set="calculator", payload=_PAYLOAD, target_label=LABEL, round=1
    )

    assert "prior_report_id" not in _payload(backend, target_id, "calculator-critic", 0)
    author = _payload(backend, target_id, "calculator", 1)
    assert "prior_report_id" not in author
    assert "critic_report_id" in author
    assert backend.resolve_prior_report_id("calculator", target_id) is None
    assert backend.resolve_prior_report_id("calculator-critic", target_id) is None
    # A role set with no Critic on a target a reviewed loop works reads nothing,
    # its own report there being no part of the loop's.
    backend.store.upsert_communication(
        kind="brief", role_set="scout", target_id=target_id, revision=0, round=1,
        payload={"objective": "a survey"},
    )
    _report(backend, target_id, "scout", 1)
    assert backend.resolve_prior_report_id("scout", target_id) is None


def test_the_description_names_the_new_field_and_the_round_rule() -> None:
    from openphysics.mcp.registry import collect_registry

    description = " ".join(
        collect_registry([comm_tools])["comm.write_brief"][0].description.split()
    )
    assert "`critic_report_id`, `prior_report_id`," in description
    assert (
        "a brief of any other role that names a target carries one too, an "
        "Analyst's apart; omit it for a targetless brief."
    ) in description


@pytest.mark.parametrize(
    "role", ["scout", "curator", "reviewer", "editor", "cartographer"]
)
def test_each_role_with_no_critic_holds_get_report(role: str) -> None:
    library = load_builtin_source_library()
    assert "comm.get_report" in library.get_role_metadata(role).primary_tools

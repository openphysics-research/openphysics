"""``target.list_targets``: every target, one line each, a page at a time.

The rows come in label order whatever the letter case, filtered by state, by the
active flag or by a query matched against labels and deliverables; the heading
and the next call carry the filters the caller passed. The tool is the split
Assistant's alone: the Orchestrator, the joint main and every subagent hold no
list of the targets.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.mcp import target_tools
from openphysics.mcp.registry import collect_registry
from openphysics.providers._attribution import CHANGE_NON_WRITE_TOOL_IDS
from openphysics.service import BackendService
from openphysics.workflow.transitions import (
    inflight_to_blocked,
    queued_to_inflight,
    ready_to_queued,
)

TOOL = "target.list_targets"


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def _target(
    service: BackendService,
    label: str,
    deliverables: list[str] | None = None,
    *,
    state: str = "draft",
    active: bool = False,
) -> str:
    target_id = service.store.target_create(
        label=label,
        deliverables=deliverables if deliverables is not None else [f"{label} result"],
        state="ready" if state == "ready" else "draft",
        actor="human",
    )["id"]
    if active:
        service.store.set_target_active(target_id, active=True)
    return target_id


def _list(service: BackendService, **kwargs: object) -> str:
    return target_tools.target_list_targets(service, **kwargs)


def _page_size(service: BackendService, size: int) -> None:
    service.set_config(values={"summaries.nodes_by_status_page_size": size}, actor="human")


def test_every_state_in_label_order_whatever_the_case(project_root: Path) -> None:
    service = _service(project_root)
    _target(service, "Soft theorem", ["The subleading soft factor for a massive scalar"])
    _target(
        service, "adler zero check", ["The Adler zero of the two-pion amplitude"],
        state="ready", active=True,
    )
    _target(service, "Beta function", [])

    assert _list(service) == (
        "Targets\n"
        "- `adler zero check` [ready, active]: The Adler zero of the two-pion amplitude\n"
        "- `Beta function` [draft]\n"
        "- `Soft theorem` [draft]: The subleading soft factor for a massive scalar"
    )


def test_a_target_in_each_of_the_six_states_is_listed(project_root: Path) -> None:
    service = _service(project_root)
    _target(service, "Draft one")
    _target(service, "Ready one", state="ready")
    queued = _target(service, "Queued one", state="ready")
    ready_to_queued.apply(service.store, queued, actor="system")
    inflight = _target(service, "Inflight one", state="ready")
    ready_to_queued.apply(service.store, inflight, actor="system")
    queued_to_inflight.apply(service.store, inflight, actor="system")
    blocked = _target(service, "Blocked one", state="ready")
    ready_to_queued.apply(service.store, blocked, actor="system")
    queued_to_inflight.apply(service.store, blocked, actor="system")
    inflight_to_blocked.apply(service.store, blocked, actor="system")
    completed = _target(service, "Completed one")
    service.complete_target(completed, reason="done by hand", actor="human")

    assert _list(service) == (
        "Targets\n"
        "- `Blocked one` [blocked]: Blocked one result\n"
        "- `Completed one` [completed]: Completed one result\n"
        "- `Draft one` [draft]: Draft one result\n"
        "- `Inflight one` [inflight]: Inflight one result\n"
        "- `Queued one` [queued]: Queued one result\n"
        "- `Ready one` [ready]: Ready one result"
    )


def test_each_filter_alone_and_together(project_root: Path) -> None:
    service = _service(project_root)
    _target(service, "Soft theorem", state="ready", active=True)
    _target(service, "Soft limit", state="ready")
    _target(service, "Hard scattering")

    assert _list(service, state="ready") == (
        "Targets (ready)\n"
        "- `Soft limit` [ready]: Soft limit result\n"
        "- `Soft theorem` [ready, active]: Soft theorem result"
    )
    assert _list(service, active=False) == (
        "Targets (inactive)\n"
        "- `Hard scattering` [draft]: Hard scattering result\n"
        "- `Soft limit` [ready]: Soft limit result"
    )
    assert _list(service, query="SOFT", active=True, state="ready") == (
        "Targets (ready, active, query='SOFT')\n"
        "- `Soft theorem` [ready, active]: Soft theorem result"
    )


def test_a_query_matches_a_label_or_any_deliverable_in_another_case(
    project_root: Path,
) -> None:
    service = _service(project_root)
    _target(service, "Pion amplitude", ["the Adler ZERO", "a second check"])
    _target(service, "Adler zero", ["unrelated"])
    _target(service, "Other", ["one", "Adler zero again, second deliverable"])
    _target(service, "Unrelated", ["nothing"])

    assert _list(service, query="adler zero") == (
        "Targets (query='adler zero')\n"
        "- `Adler zero` [draft]: unrelated\n"
        "- `Other` [draft]: one\n"
        "- `Pion amplitude` [draft]: the Adler ZERO"
    )


def test_a_query_of_blanks_is_no_filter(project_root: Path) -> None:
    service = _service(project_root)
    _target(service, "A")

    assert _list(service, query="   ") == "Targets\n- `A` [draft]: A result"


def test_an_unknown_state_is_refused_as_the_targets_route_refuses_it(
    project_root: Path,
) -> None:
    service = _service(project_root)

    with pytest.raises(ValidationError) as listed:
        _list(service, state="finished")
    with pytest.raises(ValidationError) as routed:
        service.list_targets(state="finished")

    assert str(listed.value) == str(routed.value)


def test_paging_names_the_next_call_with_its_filters(project_root: Path) -> None:
    service = _service(project_root)
    _page_size(service, 2)
    for label in ("soft c", "soft a", "Soft b", "hard"):
        _target(service, label)

    first = _list(service, query="soft", active=False)
    assert first == (
        "Targets (inactive, query='soft'): 3 total, showing 1–2 (label order)\n"
        "- `soft a` [draft]: soft a result\n"
        "- `Soft b` [draft]: Soft b result\n"
        "Next page: target.list_targets(active=False, query='soft', offset=2)"
    )
    assert _list(service, query="soft", active=False, offset=2) == (
        "Targets (inactive, query='soft'): 3 total, showing 3–3 (label order)\n"
        "- `soft c` [draft]: soft c result\n"
        "End of list"
    )
    assert _list(service, query="soft", offset=9) == (
        "Targets (query='soft'): 3 total (label order)\nEnd of list"
    )


def test_paging_with_every_filter_names_each_in_the_next_call(
    project_root: Path,
) -> None:
    service = _service(project_root)
    _page_size(service, 2)
    for label in ("soft c", "soft a", "Soft b"):
        _target(service, label, state="ready", active=True)
    _target(service, "soft d", state="ready")
    _target(service, "hard", state="ready", active=True)

    assert _list(service, state="ready", active=True, query="soft") == (
        "Targets (ready, active, query='soft'): 3 total, showing 1–2 (label order)\n"
        "- `soft a` [ready, active]: soft a result\n"
        "- `Soft b` [ready, active]: Soft b result\n"
        "Next page: target.list_targets(state='ready', active=True, query='soft', "
        "offset=2)"
    )


def test_a_query_with_an_apostrophe_is_written_between_double_quotes(
    project_root: Path,
) -> None:
    service = _service(project_root)
    _page_size(service, 1)
    _target(service, "Adler's zero")
    _target(service, "Adler's theorem")

    assert _list(service, query="adler's") == (
        "Targets (query=\"adler's\"): 2 total, showing 1–1 (label order)\n"
        "- `Adler's theorem` [draft]: Adler's theorem result\n"
        "Next page: target.list_targets(query=\"adler's\", offset=1)"
    )


def test_a_long_deliverable_is_cut_and_marked(project_root: Path) -> None:
    service = _service(project_root)
    _target(service, "Long", ["x" * 150])

    line = _list(service).splitlines()[1]
    assert line == f"- `Long` [draft]: {'x' * 120}… (+30 chars)"


def test_nothing_listed(project_root: Path) -> None:
    service = _service(project_root)
    assert _list(service) == "Targets: none."
    _target(service, "A")
    assert _list(service, state="completed") == "Targets (completed): none."
    assert _list(service, query="zzz") == "Targets (query='zzz'): none."


def test_an_offset_must_be_a_non_negative_integer(project_root: Path) -> None:
    service = _service(project_root)
    with pytest.raises(ValidationError):
        _list(service, offset=-1)


def test_the_acceptance_says_a_mid_loop_report_needs_none() -> None:
    metadata, _ = collect_registry([target_tools])["target.accept_incomplete"]
    assert (
        "An incomplete report in the middle of a loop needs no acceptance: the "
        "next round is briefed. Available only while the effective "
        "``workflow.auto_target`` setting is on; otherwise the dashboard's Mark "
        "completed is the route — put the remainder to the user. Returns"
    ) in metadata.description


def test_the_description_names_each_argument() -> None:
    metadata, _ = collect_registry([target_tools])[TOOL]
    description = metadata.description
    assert (
        "Arguments, all optional: `state` (`draft`, `ready`, `queued`, `inflight`, "
        "`blocked` or `completed`) keeps the targets in that state; `active` "
        "(`true` or `false`) keeps the active or the inactive ones; `query` keeps "
        "the targets whose label or a deliverable contains the text, in any letter "
        "case; `offset` (default 0) starts the page at that row."
    ) in description
    for argument in ("state", "active", "query", "offset"):
        assert f"`{argument}`" in description, argument


def test_it_is_a_target_tool_and_a_read() -> None:
    metadata, _ = collect_registry([target_tools])[TOOL]
    assert metadata.classification == "target"
    assert metadata.namespace == "target"
    assert TOOL in CHANGE_NON_WRITE_TOOL_IDS

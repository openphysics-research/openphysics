"""The pulse's window: with `collapse_cascades`, `get_changes` answers at most
`limit` entries, read from the newest `5 × limit` rows; where no filter is
given, a run among them counts every judgment of its dispatch, the older ones
read with their transactions.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from openphysics import common
from openphysics.service import BackendService
from tests.conftest import bind_brief

FIELDS = {"variables_introduced": [], "variables_used": [], "assumptions": []}


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def _node(service: BackendService, label: str, *deps: str) -> None:
    service.store.store_node(
        label=label,
        description=label.lower(),
        content=f"${label.lower()}$",
        dependencies=list(deps),
        **FIELDS,
    )


def _dispatch(service: BackendService, session: str) -> None:
    target = service.store.target_create(label=f"Loop {session}", deliverables=["d"])
    bind_brief(service.store, session_id=session, target_id=target["id"], role_set="reviewer")


def _judge(service: BackendService, label: str, verdict: str = "NOISSUE", **kwargs: Any) -> None:
    service.store.judge_node(label=label, verdict=verdict, feedback="f", **kwargs)


def _pulse(service: BackendService, **kwargs: Any) -> list[dict[str, Any]]:
    return service.get_changes(collapse_cascades=True, **kwargs)["changes"]


def _run(entries: list[dict[str, Any]], session: str = "sess-r") -> dict[str, Any]:
    (run,) = [
        entry for entry in entries
        if entry["operation"] == "judgment_run" and entry["run_session"] == session
    ]
    return run


def _effects(run: dict[str, Any]) -> dict[str, str]:
    return {item["label"]: item["effect"] for item in run["run_items"]}


def test_the_limit_counts_entries(project_root: Path) -> None:
    service = _service(project_root)
    _dispatch(service, "sess-r")
    for label in ("A", "B", "C", "D"):
        _node(service, label)
    for label in ("A", "B", "C", "D"):
        _judge(service, label, session_id="sess-r")

    entries = _pulse(service, limit=5)
    assert [entry["operation"] for entry in entries] == ["judgment_run"] + ["create"] * 4
    assert [entry["node_label_snapshot"] for entry in entries[1:]] == ["D", "C", "B", "A"]
    assert len(_run(entries)["run_items"]) == 4


def _long_run(service: BackendService) -> None:
    """A run of 12 judgments over 37 rows: its oldest two flag a node and
    promote a dependent another party reviewed; ten root passes follow."""
    _node(service, "F")
    _node(service, "FD", "F")
    _node(service, "P")
    _node(service, "PD", "P")
    roots = [f"R{index}" for index in range(1, 11)]
    for label in roots:
        _node(service, label)
    _judge(service, "PD", actor="human")  # pending closure on P
    _dispatch(service, "sess-r")
    _judge(service, "F", "WARNING", session_id="sess-r")
    _judge(service, "P", session_id="sess-r")
    for label in roots:
        _judge(service, label, session_id="sess-r")


def test_a_run_longer_than_the_window_counts_all_its_judgments(project_root: Path) -> None:
    service = _service(project_root)
    _long_run(service)
    window = service.get_changes(limit=25)["changes"]
    assert sum(row["operation"] == "judge_node" for row in window) < 12

    entries = _pulse(service, limit=5)
    run = _run(entries)
    assert len(run["run_items"]) == 12
    assert _effects(run)["F"] == "flagged"
    assert _effects(run)["P"] == "verified"
    assert run["run_verified_downstream"] == 1
    operations = {entry["operation"] for entry in entries}
    assert not {"review_pass", "verify", "flag", "flag_cascade", "cascade"} & operations


def test_a_window_cut_through_a_promotion_shows_no_row_twice(project_root: Path) -> None:
    service = _service(project_root)
    _node(service, "P")
    _node(service, "PD1", "P")
    _node(service, "PD2", "P")
    roots = [f"R{index}" for index in range(1, 9)]
    for label in roots:
        _node(service, label)
    _judge(service, "PD1", actor="human")
    _judge(service, "PD2", actor="human")
    _dispatch(service, "sess-r")
    _judge(service, "P", session_id="sess-r")  # judge, review pass, three verifies
    for label in roots:  # 24 rows after the promotion
        _judge(service, label, session_id="sess-r")
    window = service.get_changes(limit=25)["changes"]
    oldest = window[-1]
    assert (oldest["operation"], oldest["cascade_anchor_label"]) == ("verify", "P")

    entries = _pulse(service, limit=5)
    run = _run(entries)
    assert len(run["run_items"]) == 9
    assert _effects(run)["P"] == "verified"
    assert run["run_verified_downstream"] == 2
    assert not any(entry["operation"] in {"cascade", "verify"} for entry in entries)
    ids = [entry["change_id"] for entry in entries]
    assert len(ids) == len(set(ids))


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 30, 12, 0, 0, tzinfo=UTC)

    def tick(self, seconds: int = 1) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture()
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    """Hold the clock `utc_now` reads; `tick()` moves it on."""
    held = _Clock()

    class _Held(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[override]
            return held.now if tz is not None else held.now.replace(tzinfo=None)

    monkeypatch.setattr(common, "datetime", _Held)
    return held


def test_a_run_made_whole_takes_its_older_judgments_and_their_rows_alone(
    project_root: Path, clock: _Clock
) -> None:
    """The second of the run's oldest judgment, beyond the window, also holds a
    person's judgment, that person's flag of the judged node, and a node the
    dispatch created: none of them joins the run, and none comes back as a
    line of its own beneath it."""
    service = _service(project_root)
    roots = [f"R{index}" for index in range(1, 11)]
    for label in (*roots, "X"):
        _node(service, label)
    _dispatch(service, "sess-r")
    clock.tick()
    _judge(service, "R1", session_id="sess-r")
    _judge(service, "X", actor="human")
    service.store.flag_node(label="R1", reason="suspect", actor="human")
    _node(service, "OWN")
    own = service.store.get_change_log(limit=1)[0]
    assert own.operation == "create"
    service.store.apply_change_attributions(
        [{"change_id": own.change_id, "session_id": "sess-r", "status": "certain"}]
    )
    for label in roots[1:]:
        clock.tick()
        _judge(service, label, session_id="sess-r")
    window = service.get_changes(limit=25)["changes"]
    held = [row["node_label_snapshot"] for row in window if row["operation"] == "judge_node"]
    assert held == list(reversed(roots[2:]))

    entries = _pulse(service, limit=5)
    assert [entry["operation"] for entry in entries] == ["judgment_run"]
    run = _run(entries)
    assert [item["label"] for item in run["run_items"]] == roots
    assert set(_effects(run).values()) == {"verified"}


@pytest.mark.parametrize(
    "filters",
    [
        {"since": "2000-01-01T00:00:00Z"},
        {"until": "2999-01-01T00:00:00Z"},
        {"operations": "all"},
        {"target_kinds": ["node", "target", "paper", "config"]},
        {"actors": ["human", "agent", "system"]},
    ],
    ids=["since", "until", "operations", "target_kinds", "actors"],
)
def test_under_a_filter_a_run_is_what_the_window_holds(
    project_root: Path, filters: dict[str, Any]
) -> None:
    service = _service(project_root)
    _long_run(service)
    if filters.get("operations") == "all":
        filters = {"operations": service.store.list_change_operations()}
    window = service.get_changes(limit=25, **filters)["changes"]
    held = [
        row["node_label_snapshot"] for row in window
        if row["operation"] == "judge_node" and row["session_id"] == "sess-r"
    ]
    assert 0 < len(held) < 12

    run = _run(_pulse(service, limit=5, **filters))
    assert [item["label"] for item in run["run_items"]] == list(reversed(held))


def test_a_run_made_whole_answers_no_more_than_the_limit(project_root: Path) -> None:
    service = _service(project_root)
    labels = ["A", "B", "C", "D", "E"]
    for label in labels:
        _node(service, label)
    _dispatch(service, "sess-r")
    for label in labels[:4]:
        _judge(service, label, session_id="sess-r")
    for index in range(1, 6):
        _node(service, f"X{index}")
    _judge(service, "E", session_id="sess-r")

    entries = _pulse(service, limit=2)
    assert len(entries) == 2
    assert entries[0]["operation"] == "judgment_run"
    assert len(entries[0]["run_items"]) == 5
    assert entries[1]["node_label_snapshot"] == "X5"


def _statements_for_a_run_of(project_root: Path, count: int) -> int:
    service = _service(project_root)
    labels = [f"N{index}" for index in range(count)]
    for label in labels:
        _node(service, label)
    _dispatch(service, "sess-r")
    for label in labels:
        _judge(service, label, session_id="sess-r")
    store = service.store
    statements: list[str] = []
    real_connect = store._connect

    def traced(*args: Any, **kwargs: Any):
        conn = real_connect(*args, **kwargs)
        conn.set_trace_callback(statements.append)
        return conn

    store._connect = traced
    try:
        entries = _pulse(service, limit=1)
    finally:
        del store._connect
    assert len(_run(entries)["run_items"]) == count
    return len(statements)


def test_the_made_whole_read_does_not_grow_with_the_judgments(tmp_path: Path) -> None:
    small, large = tmp_path / "small", tmp_path / "large"
    for root in (small, large):
        root.mkdir()
        (root / ".git").mkdir()
    assert _statements_for_a_run_of(small, 3) == _statements_for_a_run_of(large, 30)


@pytest.mark.parametrize("limit", [0, -1])
def test_a_limit_of_zero_or_below_reads_and_answers_nothing(
    project_root: Path, limit: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root)
    _node(service, "A")

    def refuse(**kwargs: Any) -> None:
        raise AssertionError("the change log was read")

    monkeypatch.setattr(service.store, "get_change_log", refuse)
    result = service.get_changes(collapse_cascades=True, limit=limit)
    assert result["changes"] == []
    assert result["counts_by_session"] == {}


def test_a_limit_the_log_does_not_fill_answers_what_there_is(project_root: Path) -> None:
    service = _service(project_root)
    _dispatch(service, "sess-r")
    for label in ("A", "B"):
        _node(service, label)
        _judge(service, label, session_id="sess-r")

    assert _pulse(service, limit=1000) == _pulse(service, limit=None)
    assert len(_run(_pulse(service, limit=1000))["run_items"]) == 2


def test_without_collapse_cascades_the_limit_counts_rows(project_root: Path) -> None:
    service = _service(project_root)
    _dispatch(service, "sess-r")
    for label in ("A", "B", "C"):
        _node(service, label)
        _judge(service, label, session_id="sess-r")

    rows = service.get_changes(limit=5)["changes"]
    assert [row["change_id"] for row in rows] == [
        entry.change_id for entry in service.store.get_change_log(limit=5)
    ]
    assert [row["operation"] for row in rows] == [
        "verify", "review_pass", "judge_node", "create", "verify",
    ]

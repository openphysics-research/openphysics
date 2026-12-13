"""The pulse's judgment fold: `get_changes(collapse_cascades=True)` answers the
judgments one dispatch wrote as one `judgment_run` entry, and any other
judgment as an entry of its own, each taking in the rows its transaction wrote.

A dispatch is a session a brief is bound to. A judgment's transaction is the
rows that follow its row id by id with its `created_at`, in the order a
judgment writes them (`store.changelog.judgment_transaction`); the clock is
held where a test needs two writes in one second, and moved on where it needs
them apart.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openphysics import common
from openphysics.daemon import create_app
from openphysics.service import BackendService
from openphysics.store.changelog import judgment_transaction
from openphysics.store.product_judgments import Product
from tests.conftest import bind_brief

FIELDS = {"variables_introduced": [], "variables_used": [], "assumptions": []}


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


def _dispatch(service: BackendService, session: str, role_set: str = "reviewer") -> str:
    target = service.store.target_create(label=f"Loop {session}", deliverables=["d"])
    bind_brief(service.store, session_id=session, target_id=target["id"], role_set=role_set)
    return target["id"]


def _judge(service: BackendService, label: str, verdict: str = "NOISSUE", **kwargs: Any) -> None:
    service.store.judge_node(label=label, verdict=verdict, feedback="f", **kwargs)


def _pulse(service: BackendService, **kwargs: Any) -> list[dict[str, Any]]:
    return service.get_changes(collapse_cascades=True, **kwargs)["changes"]


def _runs(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [entry for entry in entries if entry["operation"] == "judgment_run"]


def _only_run(entries: list[dict[str, Any]], session: str) -> dict[str, Any]:
    (run,) = [entry for entry in _runs(entries) if entry["run_session"] == session]
    return run


def _lone(entries: list[dict[str, Any]], label: str) -> dict[str, Any]:
    (entry,) = [
        entry for entry in _runs(entries)
        if entry["run_session"] is None and entry["run_items"][0]["label"] == label
    ]
    return entry


def _item(entry: dict[str, Any], label: str) -> dict[str, Any]:
    (item,) = [item for item in entry["run_items"] if item["label"] == label]
    return item


def _raw(service: BackendService) -> list[dict[str, Any]]:
    return service.get_changes(limit=None)["changes"]


def _judgment_ids(service: BackendService, label: str) -> list[int]:
    return sorted(
        row["change_id"] for row in _raw(service)
        if row["operation"] == "judge_node" and row["node_label_snapshot"] == label
    )


# --- a dispatch's run ------------------------------------------------------------


def test_a_dispatchs_judgments_are_one_entry_in_the_slot_of_the_newest(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    for label in ("A", "B", "C"):
        _node(service, label)
    _dispatch(service, "sess-r")
    clock.tick()
    _judge(service, "A", session_id="sess-r")
    clock.tick()
    _judge(service, "B", session_id="sess-r")
    clock.tick()
    _node(service, "X")  # a person's row between the run's judgments
    clock.tick()
    _judge(service, "C", session_id="sess-r")
    newest_at = clock.now.isoformat().replace("+00:00", "Z")
    # The oldest judgment's attribution sharpened apart from the newest's.
    first = _judgment_ids(service, "A")[0]
    service.store.apply_change_attributions(
        [{"change_id": first, "session_id": "sess-r", "status": "probable"}]
    )

    entries = _pulse(service)
    run = _only_run(entries, "sess-r")
    operations = [entry["operation"] for entry in entries]
    assert operations[:2] == ["judgment_run", "create"]
    assert entries[1]["node_label_snapshot"] == "X"
    assert run["change_id"] == first
    assert run["created_at"] == newest_at
    assert (run["actor"], run["attribution_status"], run["session_id"]) == (
        "agent", "certain", "sess-r",
    )
    for key in (
        "target_id", "node_id", "node_label_snapshot", "target_label_snapshot",
        "turn_id", "cascade_id", "cascade_anchor_label",
        "field", "old_value", "new_value", "reason",
    ):
        assert run[key] is None, key
    assert run["target_kind"] == "node"
    assert run["run_items"] == [
        {"kind": "node", "label": label, "ref": label, "verdict": "NOISSUE",
         "effect": "verified", "cleared_flag": False}
        for label in ("A", "B", "C")
    ]
    assert run["run_verified_downstream"] == 0
    assert not {"review_pass", "verify", "judge_node"} & set(operations)


def test_a_run_that_judges_two_pending_nodes_and_then_their_upstream_verifies_all_three(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    _node(service, "A")
    _node(service, "B", "A")
    _node(service, "C", "A")
    _dispatch(service, "sess-r")
    for label in ("B", "C", "A"):
        clock.tick()
        _judge(service, label, session_id="sess-r")

    entries = _pulse(service)
    run = _only_run(entries, "sess-r")
    assert [(item["label"], item["effect"]) for item in run["run_items"]] == [
        ("B", "verified"), ("C", "verified"), ("A", "verified"),
    ]
    assert run["run_verified_downstream"] == 0
    assert not any(entry["operation"] == "cascade" for entry in entries)


def test_a_pass_that_promotes_two_dependents_counts_them_downstream(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    _node(service, "A")
    _node(service, "B", "A")
    _node(service, "C", "A")
    clock.tick()
    _judge(service, "B", actor="human")
    clock.tick()
    _judge(service, "C", actor="human")
    _dispatch(service, "sess-r")
    clock.tick()
    _judge(service, "A", session_id="sess-r")

    entries = _pulse(service)
    run = _only_run(entries, "sess-r")
    assert run["run_items"][0]["effect"] == "verified"
    assert run["run_verified_downstream"] == 2
    assert not any(entry["operation"] == "cascade" for entry in entries)
    assert not any(entry["operation"] == "verify" for entry in entries)


def test_a_dependent_the_run_judged_is_not_counted_downstream(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    _node(service, "A")
    _node(service, "B", "A")
    _node(service, "C", "A")
    clock.tick()
    _judge(service, "C", actor="human")
    _dispatch(service, "sess-r")
    clock.tick()
    _judge(service, "B", session_id="sess-r")
    clock.tick()
    _judge(service, "A", session_id="sess-r")

    run = _only_run(_pulse(service), "sess-r")
    assert [(item["label"], item["effect"]) for item in run["run_items"]] == [
        ("B", "verified"), ("A", "verified"),
    ]
    assert run["run_verified_downstream"] == 1


def test_a_blocking_verdict_takes_its_flag_and_the_flags_cascade(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    _node(service, "A")
    _node(service, "B", "A")
    _dispatch(service, "sess-r")
    clock.tick()
    _judge(service, "A", "WARNING", session_id="sess-r")
    assert {"flag", "flag_cascade"} <= {row["operation"] for row in _raw(service)}

    entries = _pulse(service)
    run = _only_run(entries, "sess-r")
    assert run["run_items"][0]["verdict"] == "WARNING"
    assert run["run_items"][0]["effect"] == "flagged"
    operations = {entry["operation"] for entry in entries}
    assert not {"flag", "flag_cascade", "cascade"} & operations


def test_a_verdict_row_keeps_its_identity_out_of_the_previous_value(project_root):
    service = _service(project_root)
    _node(service, "A")
    result = service.store.judge_node(label="A", actor="human", verdict="NOISSUE", feedback="checked")
    changes = service.get_changes(operations=["judge_node"])
    (row,) = changes["changes"]
    assert row["old_value"] is None
    assert result["judgment_id"] in row["cascade_id"]
    rendered = service.formatting.format_workflow_get_changes(changes)
    assert "[verdict: unset→NOISSUE]" in rendered
    assert result["judgment_id"] not in rendered


@pytest.mark.parametrize("operations", [["flag"], ["flag", "flag_cascade"]])
def test_flag_feedback_cannot_classify_activity_as_delete(project_root, clock, operations):
    service = _service(project_root)
    _node(service, "A")
    _node(service, "B", "A")
    clock.tick()
    service.store.judge_node(
        label="A", actor="human", verdict="WARNING", feedback="upstream deleted: missing premise",
    )
    (cascade,) = _pulse(service, operations=operations)
    assert cascade["operation"] == "cascade"
    assert cascade["cascade_kind"] == "flag"


def test_a_pass_that_clears_a_direct_flag_counts_what_its_clearing_promoted(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    _node(service, "X")
    _node(service, "Y", "X")
    _node(service, "Z", "X")
    clock.tick()
    _judge(service, "X", actor="human")
    clock.tick()
    service.store.flag_node(label="X", reason="suspect", actor="human")
    clock.tick()
    _judge(service, "Y", actor="human")  # held by the inherited flag
    # A clearing that only releases.
    _node(service, "P")
    _node(service, "Q", "P")
    clock.tick()
    _judge(service, "P", actor="human")
    clock.tick()
    service.store.flag_node(label="P", reason="suspect", actor="human")
    clock.tick()
    _judge(service, "X", actor="human")  # clears X: promotes Y, releases Z
    clock.tick()
    _judge(service, "P", actor="human")  # clears P: releases Q

    entries = _pulse(service)
    cleared_x = [entry for entry in _runs(entries) if entry["run_items"][0]["label"] == "X"][0]
    assert cleared_x["run_items"][0]["cleared_flag"] is True
    assert cleared_x["run_items"][0]["effect"] == "recorded"
    assert cleared_x["run_verified_downstream"] == 1
    cleared_p = [entry for entry in _runs(entries) if entry["run_items"][0]["label"] == "P"][0]
    assert cleared_p["run_items"][0]["cleared_flag"] is True
    assert cleared_p["run_verified_downstream"] == 0
    assert not {"unflag", "unflag_cascade"} & {entry["operation"] for entry in entries}


def test_reviewed_and_recorded(project_root: Path, clock: _Clock) -> None:
    service = _service(project_root)
    _node(service, "A")
    _node(service, "B", "A")
    _node(service, "V")
    clock.tick()
    _judge(service, "V", actor="human")
    _dispatch(service, "sess-r")
    clock.tick()
    _judge(service, "B", session_id="sess-r")  # pending closure
    clock.tick()
    _judge(service, "A", "MINOR", origin="incidental", session_id="sess-r")
    clock.tick()
    _judge(service, "V", session_id="sess-r")  # already verified

    run = _only_run(_pulse(service), "sess-r")
    assert [(item["label"], item["effect"]) for item in run["run_items"]] == [
        ("B", "reviewed"), ("A", "recorded"), ("V", "recorded"),
    ]


def test_a_node_judged_twice_in_one_second_is_one_item_the_later_judgment_decides(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    service.store.update_agent_flag_clearing(True)
    _node(service, "N")
    _node(service, "U")
    _node(service, "M", "U")  # pending closure on U: a pass reviews it, verifies nothing
    _dispatch(service, "sess-r")
    clock.tick()
    _judge(service, "N", "WARNING", session_id="sess-r")
    _judge(service, "N", "NOISSUE", session_id="sess-r")
    _judge(service, "M", "NOISSUE", session_id="sess-r")
    _judge(service, "M", "SERIOUS", session_id="sess-r")

    run = _only_run(_pulse(service), "sess-r")
    assert run["run_items"] == [
        {"kind": "node", "label": "N", "ref": "N", "verdict": "NOISSUE",
         "effect": "verified", "cleared_flag": True},
        {"kind": "node", "label": "M", "ref": "M", "verdict": "SERIOUS",
         "effect": "flagged", "cleared_flag": False},
    ]


# --- what an item's judgments left of it, read over all of them -------------------


def test_a_pass_that_verifies_and_then_a_blocking_verdict_leave_the_node_flagged(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    _node(service, "N")
    _node(service, "D1", "N")
    _node(service, "D2", "N")
    clock.tick()
    _judge(service, "D1", actor="human")
    _judge(service, "D2", actor="human")
    _dispatch(service, "sess-r")
    clock.tick()
    _judge(service, "N", session_id="sess-r")  # verifies N, promotes D1 and D2
    _judge(service, "N", "SERIOUS", session_id="sess-r")

    run = _only_run(_pulse(service), "sess-r")
    assert run["run_items"] == [
        {"kind": "node", "label": "N", "ref": "N", "verdict": "SERIOUS",
         "effect": "flagged", "cleared_flag": False},
    ]
    assert run["run_verified_downstream"] == 2


def test_a_node_a_later_judgment_promoted_and_then_blocked_reads_flagged(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    _node(service, "U")
    _node(service, "M", "U")
    _dispatch(service, "sess-r")
    clock.tick()
    _judge(service, "M", session_id="sess-r")  # pending closure on U
    _judge(service, "U", session_id="sess-r")  # verifies U, promotes M
    _judge(service, "M", "SERIOUS", session_id="sess-r")

    run = _only_run(_pulse(service), "sess-r")
    assert run["run_items"] == [
        {"kind": "node", "label": "M", "ref": "M", "verdict": "SERIOUS",
         "effect": "flagged", "cleared_flag": False},
        {"kind": "node", "label": "U", "ref": "U", "verdict": "NOISSUE",
         "effect": "verified", "cleared_flag": False},
    ]
    assert run["run_verified_downstream"] == 0


def test_a_flag_the_run_raised_stands_through_a_later_verdict_that_clears_nothing(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    assert not service.store._agent_flag_clearing_enabled()
    _node(service, "P")  # then a pass an agent may not clear the flag with
    _node(service, "Q")  # then an incidental notice below the threshold
    _dispatch(service, "sess-r")
    clock.tick()
    _judge(service, "P", "SERIOUS", session_id="sess-r")
    _judge(service, "P", "NOISSUE", session_id="sess-r")
    _judge(service, "Q", "SERIOUS", session_id="sess-r")
    _judge(service, "Q", "MINOR", origin="incidental", session_id="sess-r")
    assert service.store.get_node("P").node.flagged
    assert service.store.get_node("Q").node.flagged

    run = _only_run(_pulse(service), "sess-r")
    assert run["run_items"] == [
        {"kind": "node", "label": "P", "ref": "P", "verdict": "NOISSUE",
         "effect": "flagged", "cleared_flag": False},
        {"kind": "node", "label": "Q", "ref": "Q", "verdict": "MINOR",
         "effect": "flagged", "cleared_flag": False},
    ]


def test_a_review_pass_stands_through_a_later_verdict_that_records(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    _node(service, "U")
    _node(service, "R", "U")  # pending closure on U
    _node(service, "S", "U")
    _dispatch(service, "sess-r")
    clock.tick()
    _judge(service, "R", session_id="sess-r")
    _judge(service, "R", "MINOR", origin="incidental", session_id="sess-r")
    _judge(service, "S", session_id="sess-r")
    _judge(service, "S", session_id="sess-r")  # the same pass again records

    run = _only_run(_pulse(service), "sess-r")
    assert run["run_items"] == [
        {"kind": "node", "label": "R", "ref": "R", "verdict": "MINOR",
         "effect": "reviewed", "cleared_flag": False},
        {"kind": "node", "label": "S", "ref": "S", "verdict": "NOISSUE",
         "effect": "reviewed", "cleared_flag": False},
    ]


def test_a_blocking_verdict_and_then_a_pass_that_clears_read_the_flag_cleared(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    service.store.update_agent_flag_clearing(True)
    _node(service, "N")
    _node(service, "K")  # cleared, then flagged again
    _dispatch(service, "sess-r")
    clock.tick()
    _judge(service, "N", "SERIOUS", session_id="sess-r")
    _judge(service, "N", "NOISSUE", session_id="sess-r")  # clears, reviews, verifies
    _judge(service, "K", "SERIOUS", session_id="sess-r")
    _judge(service, "K", "NOISSUE", session_id="sess-r")
    _judge(service, "K", "WARNING", session_id="sess-r")

    run = _only_run(_pulse(service), "sess-r")
    assert run["run_items"] == [
        {"kind": "node", "label": "N", "ref": "N", "verdict": "NOISSUE",
         "effect": "verified", "cleared_flag": True},
        {"kind": "node", "label": "K", "ref": "K", "verdict": "WARNING",
         "effect": "flagged", "cleared_flag": False},
    ]


def test_a_second_judgment_that_records_keeps_what_the_first_verified(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    _node(service, "N")
    _node(service, "D1", "N")
    _node(service, "D2", "N")
    clock.tick()
    _judge(service, "D1", actor="human")
    _judge(service, "D2", actor="human")
    _dispatch(service, "sess-r")
    clock.tick()
    _judge(service, "N", session_id="sess-r")  # verifies N, promotes D1 and D2
    _judge(service, "N", session_id="sess-r")  # records: N is verified

    run = _only_run(_pulse(service), "sess-r")
    assert run["run_items"] == [
        {"kind": "node", "label": "N", "ref": "N", "verdict": "NOISSUE",
         "effect": "verified", "cleared_flag": False},
    ]
    assert run["run_verified_downstream"] == 2


# --- what follows a judgment in its own second -------------------------------------


def test_an_edit_in_the_judgments_second_keeps_its_own_entries(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    _node(service, "A")
    _node(service, "B", "A")
    clock.tick()
    _judge(service, "B", actor="human")
    _dispatch(service, "sess-r")
    clock.tick()
    _judge(service, "A", session_id="sess-r")  # verifies A, promotes B
    service.store.store_node(label="A", content="$a = 1$", actor="human", may_update=True)

    entries = _pulse(service)
    run = _only_run(entries, "sess-r")
    assert run["run_items"][0]["effect"] == "verified"
    assert run["run_verified_downstream"] == 1
    assert any(
        entry["operation"] == "update" and entry["node_label_snapshot"] == "A"
        for entry in entries
    )
    assert any(
        entry["operation"] == "cascade" and entry["cascade_kind"] == "modify"
        for entry in entries
    )
    assert any(
        entry["operation"] == "unverify" and entry["node_label_snapshot"] == "A"
        for entry in entries
    )


def test_an_unlock_in_the_judgments_second_keeps_its_own_entries(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    _node(service, "L")
    clock.tick()
    _judge(service, "L", actor="human")
    service.store.lock_node(label="L", actor="human")
    _dispatch(service, "sess-r")
    clock.tick()
    _judge(service, "L", session_id="sess-r")  # recorded: L is locked
    service.store.unlock_node(label="L", actor="human")  # unlock + verify of L

    entries = _pulse(service)
    run = _only_run(entries, "sess-r")
    assert run["run_items"][0]["effect"] == "recorded"
    operations = [entry["operation"] for entry in entries]
    assert operations[:3] == ["verify", "unlock", "judgment_run"]


def test_a_persons_flag_in_an_agents_judgment_second_keeps_its_own_entries(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    _node(service, "A")
    _node(service, "B", "A")
    _dispatch(service, "sess-r")
    clock.tick()
    _judge(service, "A", session_id="sess-r")
    service.store.flag_node(label="A", reason="suspect", actor="human")

    entries = _pulse(service)
    run = _only_run(entries, "sess-r")
    assert run["run_items"][0]["effect"] == "verified"
    assert any(
        entry["operation"] == "flag" and entry["actor"] == "human" for entry in entries
    )
    assert any(
        entry["operation"] == "cascade" and entry["cascade_kind"] == "flag"
        for entry in entries
    )


def test_an_act_a_second_after_the_judgment_keeps_its_own_entry(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    service.store.update_agent_flag_clearing(True)
    _node(service, "A")
    _node(service, "G")
    # A person's judgment, then that person's flag, then that person's clearing.
    clock.tick()
    _judge(service, "A", actor="human")
    clock.tick()
    service.store.flag_node(label="A", reason="suspect", actor="human")
    clock.tick()
    service.store.flag_node(label="A", flagged=False, actor="human")
    # An agent's blocking verdict, then its own clearing.
    _dispatch(service, "sess-r")
    clock.tick()
    _judge(service, "G", "SERIOUS", session_id="sess-r")
    clock.tick()
    service.store.flag_node(label="G", flagged=False, actor="agent")

    entries = _pulse(service)
    person = _lone(entries, "A")
    assert person["run_items"][0]["effect"] == "verified"
    assert any(
        entry["operation"] == "flag" and entry["node_label_snapshot"] == "A"
        for entry in entries
    )
    unflags = [entry["node_label_snapshot"] for entry in entries if entry["operation"] == "unflag"]
    assert sorted(unflags) == ["A", "G"]
    run = _only_run(entries, "sess-r")
    assert (run["run_items"][0]["effect"], run["run_items"][0]["cleared_flag"]) == (
        "flagged", False,
    )


def test_a_repair_delete_in_the_judgments_second_keeps_its_cascade(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    _node(service, "C")
    _node(service, "D", "C")
    _dispatch(service, "sess-r")
    clock.tick()
    _judge(service, "C", session_id="sess-r")
    service.store.delete_node(label="C", actor="human", repair=True)

    entries = _pulse(service)
    run = _only_run(entries, "sess-r")
    assert run["run_items"][0]["label"] == "C"
    assert run["run_items"][0]["effect"] == "verified"
    deletes = [
        entry for entry in entries
        if entry["operation"] == "cascade" and entry["cascade_kind"] == "delete"
    ]
    assert len(deletes) == 1
    assert deletes[0]["cascade_affected"] == ["D"]


@pytest.mark.parametrize("legacy", [False, True])
def test_a_draft_only_repair_delete_is_classified_as_a_deletion(
    project_root: Path, legacy: bool,
) -> None:
    service = _service(project_root)
    _node(service, "BASE")
    target = service.store.target_create(label="Draft target")
    service.store.store_prenode(
        label_stem="live", description="draft", content="draft",
        dependencies=["BASE"], target=target["id"],
    )
    service.store.delete_node(label="BASE", actor="human", repair=True)
    if legacy:
        rows = service.get_changes()["changes"]
        (edge_update,) = [row for row in rows if row["field"] == "dependencies"]
        edge_update["reason"] = None
        rows = service._collapse_propagation_cascades(rows)
    else:
        rows = _pulse(service)

    (cascade,) = [row for row in rows if row["operation"] == "cascade"]
    assert (cascade["cascade_kind"], cascade["node_label_snapshot"], cascade["cascade_affected"]) == (
        "delete", "BASE", ["draft:LIVE"],
    )
    if not legacy:
        (edge_update,) = [row for row in service.get_changes()["changes"] if row["field"] == "dependencies"]
        assert edge_update["reason"] == "upstream deleted: BASE"


def test_rows_out_of_their_transactions_order_fold_without_standing_twice(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    _node(service, "A")
    _node(service, "B", "A")
    clock.tick()
    _judge(service, "B", actor="human")
    _dispatch(service, "sess-r")
    clock.tick()
    _judge(service, "A", "NOISSUE", session_id="sess-r")
    clock.tick()
    _judge(service, "B", "WARNING", session_id="sess-r")
    # Copy the log's rows back in reverse, as an install writes rows of other
    # transactions among each other.
    db = service.store.paths.db_path
    with sqlite3.connect(db) as conn:
        columns = [
            row[1] for row in conn.execute("PRAGMA table_info(change_log)").fetchall()
            if row[1] not in {"id", "uid"}
        ]
        rows = conn.execute(
            f"SELECT {', '.join(columns)} FROM change_log ORDER BY id DESC"
        ).fetchall()
        for index, row in enumerate(rows):
            conn.execute(
                f"INSERT INTO change_log (uid, {', '.join(columns)}) "
                f"VALUES (?, {', '.join('?' for _ in columns)})",
                (f"chg-copy-{index}", *row),
            )

    entries = _pulse(service, limit=None)
    ids = [entry["change_id"] for entry in entries]
    assert len(ids) == len(set(ids))
    assert _runs(entries)


# --- the walk ---------------------------------------------------------------------


def _row(change_id: int, operation: str, **fields: Any) -> dict[str, Any]:
    return {
        "change_id": change_id,
        "operation": operation,
        "target_id": fields.pop("target_id", "7"),
        "actor": fields.pop("actor", "agent"),
        "created_at": fields.pop("created_at", "2026-11-30T12:00:00Z"),
        "node_label_snapshot": fields.pop("label", "A"),
        "cascade_id": fields.pop("cascade_id", None),
        "cascade_anchor_label": fields.pop("anchor", None),
        **fields,
    }


def _walk(judgment: dict[str, Any], *rows: dict[str, Any]) -> list[int]:
    by_id = {row["change_id"]: row for row in (judgment, *rows)}
    return [row["change_id"] for row in judgment_transaction(judgment, by_id)]


def test_the_walk_takes_each_row_a_judgment_writes() -> None:
    judgment = _row(10, "judge_node")
    assert _walk(judgment, _row(11, "review_pass"), _row(12, "verify", actor="system")) == [11, 12]
    assert _walk(judgment, _row(11, "unflag"), _row(12, "review_pass")) == [11, 12]
    assert _walk(judgment, _row(11, "flag")) == [11]
    marked = {"cascade_id": "cascade-1", "anchor": "A"}
    assert _walk(
        judgment,
        _row(11, "flag", ),
        _row(12, "flag_cascade", actor="system", **marked),
    ) == [11, 12]
    assert _walk(
        judgment,
        _row(11, "unflag"),
        _row(12, "verify", actor="system", target_id="8", label="B", **marked),
        _row(13, "unflag_cascade", actor="system", **marked),
    ) == [11, 12, 13]


def test_the_walk_stops_at_the_first_row_a_judgment_does_not_write() -> None:
    judgment = _row(10, "judge_node")
    marked = {"cascade_id": "cascade-1", "anchor": "A"}
    # Another second.
    assert _walk(judgment, _row(11, "review_pass", created_at="2026-11-30T12:00:01Z")) == []
    # A gap in the ids.
    assert _walk(judgment, _row(12, "review_pass")) == []
    # Another actor's flag of the node.
    assert _walk(judgment, _row(11, "flag", actor="human")) == []
    # Another node's review pass.
    assert _walk(judgment, _row(11, "review_pass", target_id="8")) == []
    # A row of another operation under the node's mark.
    assert _walk(judgment, _row(11, "update", actor="human", target_id="8", **marked)) == []
    # A promotion under another node's mark.
    assert _walk(
        judgment,
        _row(11, "verify", actor="system", target_id="8",
             cascade_id="cascade-2", anchor="Z"),
    ) == []
    # A row with no subject names no judged node.
    assert _walk(judgment, _row(11, "verify", target_id=None)) == []
    # The next judgment.
    assert _walk(judgment, _row(11, "judge_node")) == []
    # A product judgment writes its row alone.
    assert _walk(_row(10, "judge_prenode"), _row(11, "review_pass")) == []


def test_the_walk_takes_a_row_only_where_the_judgment_can_have_written_it() -> None:
    judgment = _row(10, "judge_node")
    marked = {"cascade_id": "cascade-1", "anchor": "A", "actor": "system"}
    promotion = {"target_id": "8", "label": "B", **marked}
    # A flag or a clearing only directly after the judgment's row.
    assert _walk(judgment, _row(11, "review_pass"), _row(12, "flag")) == [11]
    assert _walk(
        judgment, _row(11, "review_pass"), _row(12, "verify", actor="system"), _row(13, "unflag"),
    ) == [11, 12]
    assert _walk(judgment, _row(11, "flag"), _row(12, "unflag")) == [11]
    assert _walk(
        judgment, _row(11, "flag"), _row(12, "flag_cascade", **marked), _row(13, "unflag"),
    ) == [11, 12]
    assert _walk(judgment, _row(11, "unflag"), _row(12, "flag")) == [11]
    # Each once.
    assert _walk(judgment, _row(11, "flag"), _row(12, "flag")) == [11]
    assert _walk(
        judgment,
        _row(11, "flag"), _row(12, "flag_cascade", **marked), _row(13, "flag_cascade", **marked),
    ) == [11, 12]
    assert _walk(
        judgment,
        _row(11, "unflag"), _row(12, "unflag_cascade", **marked),
        _row(13, "unflag_cascade", **marked),
    ) == [11, 12]
    assert _walk(judgment, _row(11, "review_pass"), _row(12, "review_pass")) == [11]
    assert _walk(
        judgment,
        _row(11, "verify", actor="system"), _row(12, "verify", actor="system"),
    ) == [11]
    # A cascade only after the act it follows.
    assert _walk(judgment, _row(11, "flag_cascade", **marked)) == []
    assert _walk(judgment, _row(11, "unflag_cascade", **marked)) == []
    assert _walk(judgment, _row(11, "flag"), _row(12, "unflag_cascade", **marked)) == [11]
    assert _walk(judgment, _row(11, "unflag"), _row(12, "flag_cascade", **marked)) == [11]
    assert _walk(judgment, _row(11, "verify", **promotion)) == []
    assert _walk(judgment, _row(11, "review_pass"), _row(12, "verify", **promotion)) == [11]
    assert _walk(judgment, _row(11, "flag"), _row(12, "verify", **promotion)) == [11]
    # A review pass not after the node's own promotion, which comes once.
    assert _walk(
        judgment, _row(11, "verify", actor="system"), _row(12, "review_pass"),
    ) == [11]
    # What a clearing writes, in its order.
    assert _walk(
        judgment,
        _row(11, "unflag"),
        _row(12, "verify", **promotion),
        _row(13, "unflag_cascade", **marked),
        _row(14, "verify", **{**promotion, "target_id": "9", "label": "C"}),
        _row(15, "review_pass"),
        _row(16, "verify", actor="system"),
        _row(17, "verify", **{**promotion, "target_id": "11", "label": "D",
                              "cascade_id": "cascade-2"}),
    ) == [11, 12, 13, 14, 15, 16, 17]


def _last_change_id(service: BackendService) -> int:
    latest = service.store.get_change_log(limit=1)
    return latest[0].change_id if latest else 0


def test_the_walk_takes_exactly_what_each_arm_of_a_judgment_wrote(
    project_root: Path, clock: _Clock
) -> None:
    """Every arm of a node judgment, written through the store in one held
    second: the walk over the whole log takes, for each judgment, exactly the
    ids its call wrote after its own row."""
    service = _service(project_root)
    s = service.store
    _dispatch(service, "sess-r")
    clock.tick()
    calls: list[tuple[str, int, int, list[str]]] = []

    def judge(name: str, label: str, verdict: str, wrote: list[str], **kwargs: Any) -> None:
        before = _last_change_id(service)
        s.judge_node(label=label, verdict=verdict, feedback="f", **kwargs)
        calls.append((name, before, _last_change_id(service), wrote))

    agent = {"session_id": "sess-r"}
    human = {"actor": "human"}
    # A pass that reviews the node and promotes it and two levels of dependents.
    _node(service, "N1")
    _node(service, "N1D", "N1")
    _node(service, "N1DD", "N1D")
    _judge(service, "N1D", actor="human")
    _judge(service, "N1DD", actor="human")
    judge("pass-promotes", "N1", "NOISSUE",
          ["review_pass", "verify", "verify", "verify"], **agent)
    # A pass pending closure.
    _node(service, "U2")
    _node(service, "P2", "U2")
    judge("pass-pending", "P2", "NOISSUE", ["review_pass"], **agent)
    # A blocking verdict whose flag cascades; again, on the node it flagged.
    _node(service, "B3")
    _node(service, "B3D", "B3")
    _node(service, "I9", "B3")  # inherits the flag below
    judge("block-cascades", "B3", "WARNING", ["flag", "flag_cascade"], **agent)
    judge("block-again", "B3", "SERIOUS", ["flag"], **agent)
    # A pass on a node whose flag is inherited.
    judge("pass-inherited-flag", "I9", "NOISSUE", ["review_pass"], **agent)
    # A person's pass that clears a verified node's flag, promoting one
    # descendant the flag held and releasing another.
    _node(service, "V5")
    _node(service, "V5D1", "V5")
    _node(service, "V5D2", "V5")
    _judge(service, "V5", actor="human")
    s.flag_node(label="V5", reason="suspect", actor="human")
    _judge(service, "V5D1", actor="human")  # held by the inherited flag
    judge("clear-verified", "V5", "NOISSUE", ["unflag", "unflag_cascade", "verify"], **human)
    # An agent's pass that clears an unreviewed node's flag, then reviews and
    # verifies it and promotes its dependent.
    s.update_agent_flag_clearing(True)
    _node(service, "F6")
    _node(service, "F6D", "F6")
    _judge(service, "F6D", actor="human")
    s.flag_node(label="F6", reason="suspect", actor="human")
    judge("clear-unreviewed", "F6", "NOISSUE",
          ["unflag", "unflag_cascade", "review_pass", "verify", "verify"], **agent)
    # A pass that clears a reviewed node's flag where its closure now holds.
    _node(service, "H7")
    _node(service, "G7", "H7")
    _node(service, "G7D", "G7")
    _judge(service, "G7", actor="human")
    _judge(service, "G7D", actor="human")
    s.flag_node(label="G7", reason="suspect", actor="human")
    _judge(service, "H7", actor="human")
    judge("clear-pending", "G7", "NOISSUE",
          ["unflag", "unflag_cascade", "verify", "verify"], **agent)
    # An agent's pass on a flag it may not clear.
    s.update_agent_flag_clearing(False)
    _node(service, "S8")
    s.flag_node(label="S8", reason="suspect", actor="human")
    judge("pass-flag-stands", "S8", "NOISSUE", ["review_pass"], **agent)
    # Verdicts that record, and an incidental notice at the threshold.
    judge("pass-verified", "N1", "NOISSUE", [], **agent)
    judge("incidental-below", "U2", "MINOR", [], origin="incidental", **agent)
    judge("incidental-at", "U2", "WARNING", ["flag", "flag_cascade"],
          origin="incidental", **agent)

    raw = _raw(service)
    by_id = {row["change_id"]: row for row in raw}
    assert len({row["created_at"] for row in raw if row["change_id"] > calls[0][1]}) == 1
    expected_read: set[int] = set()
    for name, before, after, wrote in calls:
        judgment = by_id[before + 1]
        assert judgment["operation"] == "judge_node", name
        taken = [row["change_id"] for row in judgment_transaction(judgment, by_id)]
        assert taken == list(range(before + 2, after + 1)), name
        assert [by_id[change_id]["operation"] for change_id in taken] == wrote, name
        if judgment["session_id"] == "sess-r":
            expected_read.update(range(before + 1, after + 1))
    read = s.judgment_transactions_before(
        session_ids=["sess-r"], before_change_id=max(by_id) + 1
    )
    assert {entry.change_id for entry in read} == expected_read


def test_a_persons_own_flag_and_clearing_in_the_second_of_the_persons_judgment_keep_their_entries(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    _node(service, "A")
    _node(service, "AD", "A")
    clock.tick()
    before = _last_change_id(service)
    _judge(service, "A", actor="human")  # reviews and verifies A
    after = _last_change_id(service)
    service.store.flag_node(label="A", reason="suspect", actor="human")
    service.store.flag_node(label="A", flagged=False, actor="human")

    raw = _raw(service)
    by_id = {row["change_id"]: row for row in raw}
    assert len({row["created_at"] for row in raw if row["change_id"] > before}) == 1
    taken = [row["change_id"] for row in judgment_transaction(by_id[before + 1], by_id)]
    assert taken == list(range(before + 2, after + 1))

    entries = _pulse(service)
    assert _lone(entries, "A")["run_items"][0]["effect"] == "verified"
    assert _lone(entries, "A")["run_items"][0]["cleared_flag"] is False
    assert [(entry["operation"], entry.get("cascade_kind")) for entry in entries[:5]] == [
        ("cascade", "unflag"), ("unflag", None), ("cascade", "flag"), ("flag", None),
        ("judgment_run", None),
    ]
    assert all(entry["node_label_snapshot"] == "A" for entry in entries[:5])


def test_an_agents_clearing_in_the_second_of_its_blocking_verdict_keeps_its_entry(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    service.store.update_agent_flag_clearing(True)
    _node(service, "G")
    _node(service, "GD", "G")
    _dispatch(service, "sess-r")
    clock.tick()
    before = _last_change_id(service)
    _judge(service, "G", "SERIOUS", session_id="sess-r")  # flags G, stamps GD
    after = _last_change_id(service)
    service.store.flag_node(label="G", flagged=False)  # what `graph.unflag_node` calls

    raw = _raw(service)
    by_id = {row["change_id"]: row for row in raw}
    assert len({row["created_at"] for row in raw if row["change_id"] > before}) == 1
    taken = [row["change_id"] for row in judgment_transaction(by_id[before + 1], by_id)]
    assert taken == list(range(before + 2, after + 1))

    entries = _pulse(service)
    run = _only_run(entries, "sess-r")
    assert (run["run_items"][0]["effect"], run["run_items"][0]["cleared_flag"]) == (
        "flagged", False,
    )
    assert any(
        entry["operation"] == "unflag" and entry["node_label_snapshot"] == "G"
        and entry["actor"] == "agent"
        for entry in entries
    )
    assert any(
        entry["operation"] == "cascade" and entry["cascade_kind"] == "unflag"
        for entry in entries
    )


def test_the_read_of_older_transactions_answers_the_walk_over_the_log(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    service.store.update_agent_flag_clearing(True)
    _node(service, "A")
    _node(service, "B", "A")
    _node(service, "C", "A")
    clock.tick()
    _judge(service, "C", actor="human")
    _dispatch(service, "sess-r")
    clock.tick()
    _judge(service, "B", session_id="sess-r")
    clock.tick()
    _judge(service, "A", "WARNING", session_id="sess-r")
    clock.tick()
    _judge(service, "A", session_id="sess-r")  # clears, verifies A, promotes B and C
    clock.tick()
    _node(service, "E")

    raw = _raw(service)
    by_id = {row["change_id"]: row for row in raw}
    newest = max(by_id)
    expected: set[int] = set()
    for row in raw:
        if row["operation"] == "judge_node" and row["session_id"] == "sess-r":
            expected.add(row["change_id"])
            expected.update(member["change_id"] for member in judgment_transaction(row, by_id))
    read = service.store.judgment_transactions_before(
        session_ids=["sess-r"], before_change_id=newest
    )
    assert {entry.change_id for entry in read} == expected
    assert [entry.change_id for entry in read] == sorted(expected, reverse=True)
    assert {by_id[change_id]["operation"] for change_id in expected} >= {
        "judge_node", "review_pass", "verify", "flag", "flag_cascade", "unflag", "unflag_cascade",
    }


def test_the_read_of_older_transactions_answers_the_sessions_asked_alone(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    for label in ("A", "B", "C", "D"):
        _node(service, label)
    _dispatch(service, "sess-r")
    _dispatch(service, "sess-s")
    clock.tick()
    _judge(service, "A", session_id="sess-r")
    _judge(service, "B", actor="human")
    _judge(service, "C", session_id="sess-s")
    service.store.flag_node(label="A", reason="suspect", actor="human")
    _node(service, "OWN")  # the dispatch's own row that is no judgment
    own = _last_change_id(service)
    service.store.apply_change_attributions(
        [{"change_id": own, "session_id": "sess-r", "status": "certain"}]
    )
    _judge(service, "D", session_id="sess-r")
    clock.tick()
    _node(service, "E")

    raw = _raw(service)
    by_id = {row["change_id"]: row for row in raw}
    first = min(_judgment_ids(service, "A"))
    assert len({row["created_at"] for row in raw if first <= row["change_id"] < max(by_id)}) == 1
    expected: set[int] = set()
    for label in ("A", "D"):
        (judgment,) = _judgment_ids(service, label)
        expected.add(judgment)
        expected.update(
            member["change_id"] for member in judgment_transaction(by_id[judgment], by_id)
        )
    read = service.store.judgment_transactions_before(
        session_ids=["sess-r"], before_change_id=max(by_id)
    )
    assert {entry.change_id for entry in read} == expected
    assert sorted(
        (entry.operation, entry.node_label_snapshot) for entry in read
    ) == sorted(
        (operation, label)
        for label in ("A", "D")
        for operation in ("judge_node", "review_pass", "verify")
    )


# --- whose run --------------------------------------------------------------------


def test_another_sessions_rows_and_the_dispatchs_own_rows_keep_their_lines(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    for label in ("A", "B", "C", "D"):
        _node(service, label)
    _dispatch(service, "sess-r")
    _dispatch(service, "sess-s")
    clock.tick()
    _judge(service, "A", session_id="sess-r")
    clock.tick()
    _judge(service, "C", session_id="sess-s")
    clock.tick()
    _node(service, "OWN")  # the dispatch's own row that is no judgment
    own = [row for row in _raw(service) if row["node_label_snapshot"] == "OWN"][0]
    service.store.apply_change_attributions(
        [{"change_id": own["change_id"], "session_id": "sess-r", "status": "certain"}]
    )
    clock.tick()
    _judge(service, "B", session_id="sess-r")
    clock.tick()
    _judge(service, "D", session_id="sess-s")

    entries = _pulse(service)
    kinds = [
        (entry["operation"], entry.get("run_session") or entry["node_label_snapshot"])
        for entry in entries[:3]
    ]
    assert kinds == [
        ("judgment_run", "sess-s"),
        ("judgment_run", "sess-r"),
        ("create", "OWN"),
    ]
    assert [item["label"] for item in _only_run(entries, "sess-r")["run_items"]] == ["A", "B"]
    assert [item["label"] for item in _only_run(entries, "sess-s")["run_items"]] == ["C", "D"]


def test_a_dispatch_whose_binding_has_ended_is_still_a_run(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    _node(service, "A")
    _node(service, "B")
    _dispatch(service, "sess-r")
    clock.tick()
    _judge(service, "A", session_id="sess-r")
    clock.tick()
    _judge(service, "B", session_id="sess-r")
    assert service.store.clear_active_brief(session_id="sess-r") is True

    run = _only_run(_pulse(service), "sess-r")
    assert [item["label"] for item in run["run_items"]] == ["A", "B"]


def test_a_critics_run_names_each_product_by_its_kind(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    s = service.store
    _node(service, "N")
    target = _dispatch(service, "sess-c", role_set="calculator-critic")
    handles = [
        s.store_prenode(
            label_stem=stem, description=stem, content=stem, target=target, revision=0,
        ).draft.draft_handle
        for stem in ("first sketch", "second sketch")
    ]
    path = "write-up/section-3.md"
    (project_root / "write-up").mkdir()
    (project_root / path).write_text("section three\n", encoding="utf-8")

    def judge(kind: str, ref: str, verdict: str, live: str | None) -> None:
        clock.tick()
        s.judge_product(
            product_kind=kind, product_ref=ref, hash=live, critic_role_set="calculator-critic",
            verdict=verdict, feedback="f", round=0, target_id=target, revision=0,
            session_id="sess-c",
        )

    judge("prenode", handles[0], "SERIOUS", s.prenode_live_hash(handles[0]))
    judge("prenode", handles[1], "NOISSUE", s.prenode_live_hash(handles[1]))
    judge("file", path, "NOISSUE", s.live_product_hash(Product(kind="file", ref=path)))
    judge("prenode", handles[0], "MINOR", s.prenode_live_hash(handles[0]))
    judge(
        "target_completion", target, "WARNING",
        s.live_product_hash(Product(kind="target_completion", ref=target)),
    )
    clock.tick()
    _judge(service, "N", "MINOR", origin="incidental", session_id="sess-c")

    run = _only_run(_pulse(service), "sess-c")
    label = "Loop sess-c"
    assert run["run_items"] == [
        {"kind": "prenode", "label": handles[0], "ref": handles[0], "verdict": "MINOR",
         "effect": "recorded", "cleared_flag": False},
        {"kind": "prenode", "label": handles[1], "ref": handles[1], "verdict": "NOISSUE",
         "effect": "recorded", "cleared_flag": False},
        {"kind": "file", "label": path, "ref": None, "verdict": "NOISSUE",
         "effect": "recorded", "cleared_flag": False},
        {"kind": "target_completion", "label": label, "ref": target, "verdict": "WARNING",
         "effect": "recorded", "cleared_flag": False},
        {"kind": "node", "label": "N", "ref": "N", "verdict": "MINOR",
         "effect": "recorded", "cleared_flag": False},
    ]


def test_an_item_is_its_node_across_a_rename_and_after_a_delete(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    for label in ("OLD", "GONE_ONE", "GONE_TWO"):
        _node(service, label)
    _dispatch(service, "sess-r")
    clock.tick()
    _judge(service, "OLD", "MINOR", origin="incidental", session_id="sess-r")
    clock.tick()
    service.store.update_labels_locked(False)
    service.store.rename_node(label="OLD", new_label="NEW", actor="human")
    clock.tick()
    _judge(service, "NEW", "NOISSUE", origin="incidental", session_id="sess-r")
    for label in ("GONE_ONE", "GONE_TWO"):
        clock.tick()
        _judge(service, label, "MINOR", origin="incidental", session_id="sess-r")
    clock.tick()
    for label in ("GONE_ONE", "GONE_TWO"):
        service.store.delete_node(label=label, actor="human")

    run = _only_run(_pulse(service), "sess-r")
    assert [(item["label"], item["verdict"]) for item in run["run_items"]] == [
        ("NEW", "NOISSUE"), ("GONE_ONE", "MINOR"), ("GONE_TWO", "MINOR"),
    ]


def test_a_judgment_no_dispatch_wrote_is_an_entry_of_its_own(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    for label in ("A", "B", "C", "D"):
        _node(service, label)
    clock.tick()
    _judge(service, "A")  # no session
    service.store.upsert_session_record(
        {"session_id": "sess-main", "session_kind": "main", "provider": "codex",
         "transcript_path": "/tmp/sess-main.jsonl", "staffing_snapshot": "[]"}
    )
    clock.tick()
    _judge(service, "B")  # a session the attribution wrote later, with no brief
    service.store.apply_change_attributions(
        [{"change_id": _judgment_ids(service, "B")[0], "session_id": "sess-main",
          "status": "certain"}]
    )
    clock.tick()
    _judge(service, "C")
    client = TestClient(create_app(service=service))
    clock.tick()
    response = client.post("/node/D/judge", json={"verdict": "NOISSUE", "feedback": "f"})
    assert response.status_code == 200, response.text

    entries = _pulse(service)
    raw = {row["change_id"]: row for row in _raw(service)}
    for label, actor in (("A", "agent"), ("B", "agent"), ("C", "agent"), ("D", "human")):
        entry = _lone(entries, label)
        row = raw[entry["change_id"]]
        assert row["operation"] == "judge_node" and row["node_label_snapshot"] == label
        assert entry["run_session"] is None
        assert entry["actor"] == actor
        for key in ("target_kind", "target_id", "node_label_snapshot", "target_label_snapshot"):
            assert entry[key] == row[key], key
        assert entry["run_items"] == [
            {"kind": "node", "label": label, "ref": label, "verdict": "NOISSUE",
             "effect": "verified", "cleared_flag": False}
        ]
    assert _lone(entries, "B")["session_id"] == "sess-main"


def test_counts_by_session_count_a_run_once_and_the_raw_read_every_row(
    project_root: Path, clock: _Clock
) -> None:
    service = _service(project_root)
    for label in ("A", "B", "C"):
        _node(service, label)
    _dispatch(service, "sess-r")
    for label in ("A", "B", "C"):
        clock.tick()
        _judge(service, label, session_id="sess-r")

    assert service.get_changes(collapse_cascades=True)["counts_by_session"] == {"sess-r": 1}
    raw = service.get_changes()["changes"]
    assert [row["operation"] for row in raw].count("judge_node") == 3
    assert [row["operation"] for row in raw].count("review_pass") == 3
    assert [row["operation"] for row in raw].count("verify") == 3
    assert not any(row["operation"] == "judgment_run" for row in raw)


def test_record_only_verdict_does_not_absorb_the_next_clear_in_its_second(
    project_root: Path, clock: _Clock,
) -> None:
    service = _service(project_root)
    _node(service, "A")
    _node(service, "B", "A")
    service.store.flag_node(label="A", reason="suspect", actor="human")
    _judge(service, "A", actor="human", origin="incidental")
    service.store.flag_node(label="A", flagged=False, actor="human")

    expanded = _raw(service)
    judgment = next(row for row in expanded if row["operation"] == "judge_node")
    clear = next(row for row in expanded if row["operation"] == "unflag_cascade")
    assert judgment["created_at"] == clear["created_at"]
    assert judgment_transaction(judgment, {row["change_id"]: row for row in expanded}) == []
    filtered = _pulse(service, operations=["judge_node", "unflag", "unflag_cascade"])
    assert _lone(filtered, "A")["run_items"][0]["cleared_flag"] is False
    assert [entry["cascade_kind"] for entry in filtered if entry["operation"] == "cascade"] == ["unflag"]

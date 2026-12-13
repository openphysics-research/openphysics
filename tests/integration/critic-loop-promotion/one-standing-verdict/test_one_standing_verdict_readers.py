"""Every reader of a verdict names a product's one standing verdict.

The loop's Critic takes a second key as the issue made it: the author's staff
member is recomposed between two rounds of one target revision (a Calculator,
then a Calculator and a Coder in one member), and the composer induces a Critic
for each. The product's standing verdict is the newest closed-round row of its
current target revision whichever key cast it, and the curation gate, the
completion gate, the dispatch row's count of unapproved products, the
"Review re-opened" card, ``comm.get_judgments``, the author's file and
completion blocks, ``graph.get_prenode`` and a node's ``critic_verdicts`` all
name that row.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

from openphysics.errors import ValidationError
from openphysics.mcp import comm_tools, graph_tools
from openphysics.service import BackendService
from openphysics.store import ensure_project
from openphysics.store.product_judgments import Product
from openphysics.workflow.transitions import (
    draft_to_ready,
    inflight_to_completed,
    queued_to_inflight,
    ready_to_queued,
)

AUTHOR = "calculator--coder"
CODE = "code/integral.0"
SOURCE = f"{CODE}/integral.py"


def _staff(backend: BackendService, roles: list[str]) -> None:
    backend.update_staff_setting([
        {"uid": "main", "slot": "main", "enabled": True, "roles": ["orchestrator"]},
        {"uid": "author", "slot": "subagent", "enabled": True, "roles": roles},
    ])
    backend.compose_skills()


def _two_keys(project_root: Path) -> tuple[BackendService, str, str]:
    """The backend with the author recomposed, and the two induced keys."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    _staff(backend, ["calculator"])
    first = backend._critic_role_set_for_author("calculator")
    _staff(backend, ["calculator", "coder"])
    second = backend._critic_role_set_for_author(AUTHOR)
    assert (first, second) == ("calculator-critic", "calculator-critic--coder-critic")
    return backend, first, second


class Loop:
    """One target worked by the loop: a prenode, a code directory and the
    target's completion."""

    def __init__(self, project_root: Path) -> None:
        self.root = project_root
        self.backend, self.first, self.second = _two_keys(project_root)
        self.store = self.backend.store
        self.target = self.store.target_create(
            label="Two keys", deliverables=["the integral, computed and coded"]
        )
        self.handle = self.store.store_prenode(
            label_stem="integral", description="the integral",
            content="I(s) at one loop", target=self.target["id"],
            revision=self.target["revision"], role_set="calculator",
        ).draft.draft_handle
        self.write_code("print(1)\n")
        brief = self.store.upsert_communication(
            kind="brief", role_set=AUTHOR, target_id=self.target["id"],
            revision=0, round=0, payload={"objective": "compute and code it"},
        )
        self.store.upsert_communication(
            kind="report", role_set=AUTHOR, target_id=self.target["id"],
            revision=0, round=0, brief_id=brief["id"],
            payload={
                "summary": "done",
                "carries_products": True,
                "artifacts": [{
                    "kind": "file", "ref": SOURCE,
                    "hash": hashlib.sha256(b"print(1)\n").hexdigest(),
                }],
            },
        )

    @property
    def tid(self) -> str:
        return self.target["id"]

    def write_code(self, body: str) -> None:
        path = self.root / SOURCE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")

    def edit(self, content: str, code: str) -> None:
        self.store.store_prenode(
            label_stem="integral", description="the integral", content=content,
            target=self.tid, revision=0, role_set="calculator",
        )
        self.write_code(code)

    def judge_all(self, critic: str, verdict: str, round: int) -> None:
        """A verdict on every product under ``critic``, then the round closed."""
        common = dict(
            critic_role_set=critic, verdict=verdict, round=round,
            target_id=self.tid, revision=0,
        )
        self.store.judge_product(
            product_kind="prenode", product_ref=self.handle,
            hash=self.store.prenode_live_hash(self.handle),
            feedback=f"{critic} on the integral: {verdict}", **common,
        )
        self.store.judge_product(
            product_kind="directory", product_ref=CODE,
            hash=self.store.live_product_hash(Product(kind="directory", ref=CODE)),
            feedback=f"{critic} on the code: {verdict}", **common,
        )
        self.store.judge_product(
            product_kind="target_completion", product_ref=self.tid,
            hash=self.store.live_product_hash(
                Product(kind="target_completion", ref=self.tid)
            ),
            feedback=f"{critic} on the work: {verdict}", **common,
        )
        self.close(critic, round)

    def close(self, critic: str, round: int) -> None:
        report = self.store.upsert_communication(
            kind="report", role_set=critic, target_id=self.tid, revision=0,
            round=round, payload={"summary": "closed"},
        )
        self.store.close_round_judgments(
            critic_role_set=critic, round=round, target_id=self.tid,
            revision=0, report_id=report["id"],
        )

    def complete(self) -> None:
        for step in (
            draft_to_ready, ready_to_queued, queued_to_inflight, inflight_to_completed
        ):
            step.apply(self.store, self.tid, actor="system")

    def author_brief(self) -> dict[str, Any]:
        return self.store.upsert_communication(
            kind="brief", role_set=AUTHOR, target_id=self.tid, revision=0,
            round=2, payload={"objective": "rework"},
        )

    def cards(self) -> list[dict[str, Any]]:
        return [
            item for item in self.backend.get_attention()["items"]
            if item["type"] == "approvals_lapsed"
        ]


def _judgments(
    loop: "Loop", monkeypatch: pytest.MonkeyPatch
) -> tuple[str, list[dict[str, Any]]]:
    """``comm.get_judgments`` as a main reads it: the text, and the rows the
    tool handed its formatter."""
    loop.store.bind_main_session_role(session_id="main", role_set="orchestrator")
    served: list[dict[str, Any]] = []
    formatter = loop.backend.formatting.format_comm_get_judgments

    def capture(result: dict[str, Any]) -> str:
        served.extend(result["rows"])
        return formatter(result)

    monkeypatch.setattr(loop.backend.formatting, "format_comm_get_judgments", capture)
    text = comm_tools.get_judgments(
        loop.backend, target_label=loop.tid, subagent_session_id="main"
    )
    return text, served


def _approval_then_objection(loop: Loop) -> None:
    loop.judge_all(loop.first, "NOISSUE", 0)
    loop.judge_all(loop.second, "SERIOUS", 1)


def _objection_then_approval(loop: Loop) -> None:
    loop.judge_all(loop.first, "SERIOUS", 0)
    loop.judge_all(loop.second, "NOISSUE", 1)


def _lapsed_approval_then_approval(loop: Loop) -> None:
    loop.judge_all(loop.first, "NOISSUE", 0)
    loop.edit("I(s) reworked", "print(2)\n")
    loop.judge_all(loop.second, "NOISSUE", 1)


def _approval_edit_objection_undone(loop: Loop) -> None:
    loop.judge_all(loop.first, "NOISSUE", 0)
    loop.edit("I(s) reworked", "print(2)\n")
    loop.judge_all(loop.second, "SERIOUS", 1)
    loop.edit("I(s) at one loop", "print(1)\n")


#: Each situation, and the standing row it leaves on every product: the second
#: key's verdict of round 1, whether it counts.
SITUATIONS = {
    "approval-then-objection": (_approval_then_objection, "SERIOUS", True),
    "objection-then-approval": (_objection_then_approval, "NOISSUE", True),
    "lapsed-approval-then-approval": (_lapsed_approval_then_approval, "NOISSUE", True),
    "approval-edit-objection-undone": (_approval_edit_objection_undone, "SERIOUS", False),
}


@pytest.mark.parametrize("situation", sorted(SITUATIONS))
def test_every_reader_names_the_same_standing_row(
    project_root: Path, situation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    build, verdict, counts = SITUATIONS[situation]
    loop = Loop(project_root)
    build(loop)
    approved = counts and verdict == "NOISSUE"
    refs = [loop.handle, CODE, "target-completion"]
    want = (loop.second, 1, verdict)

    # The curation gate.
    bases = loop.store.curation_bases(draft_handles=[loop.handle])
    assert bases == ({loop.handle: "approved"} if approved else {})

    # The completion gate and the dispatch row's count, under either key.
    unapproved = [] if approved else refs
    for key in (loop.first, loop.second):
        assert loop.backend.unapproved_products(loop.tid, key) == unapproved
        assert loop.backend._open_unapproved_progress(loop.tid, key)["count"] == len(
            unapproved
        )

    # comm.get_judgments, read by a main: one row per product, under the key
    # that cast it.
    text, served = _judgments(loop, monkeypatch)
    assert sorted(row["ref"] for row in served) == sorted(refs)
    assert {
        (row["critic_role_set"], row["round"], row["verdict"]) for row in served
    } == {want}
    assert all(row["counts"] is counts for row in served)
    for ref in refs:
        lines = [line for line in text.splitlines() if line.startswith(f"  {ref} — ")]
        assert len(lines) == 1
        assert f"{verdict} ({loop.second}, round 1" in lines[0]

    # The author's two blocks.
    brief = loop.author_brief()
    (file_product,) = comm_tools._author_file_products(loop.backend, brief)
    assert file_product["ref"] == CODE
    assert [
        (entry["critic_role_set"], entry["round"], entry["verdict"], entry["counts"])
        for entry in file_product["verdicts"]
    ] == [(*want, counts)]
    (completion,) = comm_tools._author_target_completion(loop.backend, brief)
    assert (
        completion["critic_role_set"], completion["round"], completion["verdict"]
    ) == want

    # graph.get_prenode and the node's detail.
    text = graph_tools.graph_get_prenode(loop.backend, label=loop.handle)
    lines = [line for line in text.splitlines() if line.startswith("Latest critic verdict")]
    assert len(lines) == 1
    assert lines[0].startswith(f"Latest critic verdict ({loop.second}, round 1): {verdict}")
    detail = loop.backend.daemon_call("get_node_full", loop.handle)
    assert [
        (row["critic_role_set"], row["round"], row["verdict"], row["counts"])
        for row in detail["critic_verdicts"]
    ] == [(*want, counts)]

    # The card, once the target is completed: no approval of the first key is
    # read as lapsed past the second key's verdict.
    loop.complete()
    assert loop.cards() == []


def test_the_card_names_the_critics_whose_approval_lapsed(project_root: Path) -> None:
    """A guard: where an approval of each key lapsed, the card names both."""
    loop = Loop(project_root)
    loop.judge_all(loop.first, "NOISSUE", 0)
    # The second key approves the code again at new content; the code then
    # changes once more, so only that approval lapses.
    loop.write_code("print(2)\n")
    loop.store.judge_product(
        product_kind="directory", product_ref=CODE,
        hash=loop.store.live_product_hash(Product(kind="directory", ref=CODE)),
        critic_role_set=loop.second, verdict="NOISSUE", feedback="fine",
        round=1, target_id=loop.tid, revision=0,
    )
    loop.close(loop.second, 1)
    loop.write_code("print(3)\n")
    loop.complete()

    (card,) = loop.cards()
    assert card["meta"]["refs"] == [CODE, "target-completion"]
    assert f"carried approval from {loop.first}, {loop.second}," in card["body"]


def test_the_card_leaves_out_a_critic_whose_approvals_still_count(
    project_root: Path,
) -> None:
    loop = Loop(project_root)
    loop.store.judge_product(
        product_kind="prenode", product_ref=loop.handle,
        hash=loop.store.prenode_live_hash(loop.handle),
        critic_role_set=loop.first, verdict="NOISSUE", feedback="fine",
        round=0, target_id=loop.tid, revision=0,
    )
    loop.close(loop.first, 0)
    loop.store.judge_product(
        product_kind="directory", product_ref=CODE,
        hash=loop.store.live_product_hash(Product(kind="directory", ref=CODE)),
        critic_role_set=loop.second, verdict="NOISSUE", feedback="fine",
        round=1, target_id=loop.tid, revision=0,
    )
    loop.close(loop.second, 1)
    loop.write_code("print(2)\n")
    loop.complete()

    (card,) = loop.cards()
    assert card["meta"]["refs"] == [CODE]
    assert f"carried approval from {loop.second}," in card["body"]
    assert f"{loop.first}," not in card["body"]


def test_a_product_no_critic_judged_is_listed_once_with_no_key(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop = Loop(project_root)
    loop.store.judge_product(
        product_kind="prenode", product_ref=loop.handle,
        hash=loop.store.prenode_live_hash(loop.handle),
        critic_role_set=loop.first, verdict="SERIOUS", feedback="a sign",
        round=0, target_id=loop.tid, revision=0,
    )
    loop.close(loop.first, 0)
    loop.store.judge_product(
        product_kind="prenode", product_ref=loop.handle,
        hash=loop.store.prenode_live_hash(loop.handle),
        critic_role_set=loop.second, verdict="NOISSUE", feedback="fine",
        round=1, target_id=loop.tid, revision=0,
    )
    loop.close(loop.second, 1)
    _text, served = _judgments(loop, monkeypatch)

    by_ref = {row["ref"]: row for row in served}
    assert len(served) == len(by_ref) == 3
    assert by_ref[loop.handle]["critic_role_set"] == loop.second
    for ref in (CODE, "target-completion"):
        assert (by_ref[ref]["critic_role_set"], by_ref[ref]["verdict"]) == (None, None)

    brief = loop.author_brief()
    (file_product,) = comm_tools._author_file_products(loop.backend, brief)
    assert [entry["verdict"] for entry in file_product["verdicts"]] == [None]
    rendered = comm_tools.get_brief(
        loop.backend, brief_id=brief["id"], subagent_session_id="author-2"
    )
    assert f"{CODE}  —  none yet" in rendered


def test_a_round_zero_brief_with_no_critic_named_carries_no_file_block(
    project_root: Path,
) -> None:
    """A guard: before any verdict the ledger names no Critic, and the
    author's blocks are empty."""
    loop = Loop(project_root)
    brief = loop.author_brief()

    assert comm_tools._author_file_products(loop.backend, brief) == []
    assert comm_tools._author_target_completion(loop.backend, brief) == []
    rendered = comm_tools.get_brief(
        loop.backend, brief_id=brief["id"], subagent_session_id="author-0"
    )
    assert "Your files" not in rendered
    assert "Target completion —" not in rendered


@pytest.mark.parametrize("recipient", ["author", "critic"])
@pytest.mark.parametrize("round_", [1, 7])
def test_a_loop_brief_cannot_go_back_past_a_collaborators_report(
    project_root: Path, recipient: str, round_: int,
) -> None:
    loop = Loop(project_root)
    loop.judge_all("collaborator-critic", "NOISSUE", 7)
    role_set = AUTHOR if recipient == "author" else loop.second
    next_brief = dict(
        role_set=role_set, target_label=loop.target["label"],
        payload={"objective": "Continue", "success_criteria": [], "failure_modes": []},
    )

    refused = comm_tools.write_brief(loop.backend, round=round_, **next_brief)

    if recipient == "author":
        assert f"awaits the critic ({loop.second})" in refused
    else:
        assert "at round 8" in refused
    assert all(
        brief["round"] != round_ for brief in loop.backend.current_target_revision_briefs(loop.tid)
    )
    if recipient == "author":
        # The unknown Critic sets the numeric floor. The known paired Critic
        # is still due, so the correct round alone cannot switch the side.
        assert "awaits the critic" in comm_tools.write_brief(loop.backend, round=8, **next_brief)
        assert not loop.store.loop_request_targets()
        next_brief["role_set"] = loop.second
    assert "Brief written:" in comm_tools.write_brief(loop.backend, round=8, **next_brief)


def test_as_of_counts_and_worklist_share_the_standing_verdicts(project_root: Path) -> None:
    loop = Loop(project_root)
    loop.judge_all(loop.first, "NOISSUE", 0)
    worklist = comm_tools._critic_product_worklist(loop.backend, {
        "role_set": loop.second, "target_id": loop.tid, "revision": 0,
    })
    assert worklist is not None
    assert {row["ref"] for row in worklist["standing"]} == {loop.handle, CODE, "target-completion"}
    assert worklist["to_judge"] == []

    loop.judge_all(loop.second, "SERIOUS", 1)
    for critic in (loop.first, loop.second):
        for round_, count in ((0, 0), (1, 3)):
            assert loop.store.count_unapproved_products_as_of_round(
                target_id=loop.tid, critic_role_set=critic, verdict_threshold="WARNING",
                round=round_, revision=0, closed_at="2999-01-01T00:00:00Z",
            ) == count


@pytest.mark.parametrize("verdict, expected_state", [("NOISSUE", "completed"), ("FATAL", "blocked")])
def test_a_replacement_critic_round_settles_after_the_old_report_is_refused(
    project_root: Path, verdict: str, expected_state: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = Loop(project_root)
    draft_to_ready.apply(loop.store, loop.tid, actor="human")
    session = "local-critic"
    dispatch = dict(
        role_set=loop.second, target_label=loop.target["label"],
        payload={"objective": "Evaluate the work", "success_criteria": [], "failure_modes": []},
    )
    assert "Brief written:" in comm_tools.write_brief(loop.backend, round=0, **dispatch)
    brief, = [b for b in loop.backend.current_target_revision_briefs(loop.tid) if b["role_set"] == loop.second]
    loop.backend.set_active_brief(brief, subagent_session_id=session)
    code = brief["payload"]["code_shared_directory"]
    loop.store.judge_product(
        product_kind="directory", product_ref=code,
        hash=loop.store.live_product_hash(Product(kind="directory", ref=code)),
        verdict="NOISSUE", feedback="The directory contents are sound.",
        critic_role_set="collaborator-critic", target_id=loop.tid, revision=0, round=7,
    )
    loop.judge_all("collaborator-critic", "NOISSUE", 7)
    digest = loop.store.live_product_hash(Product(kind="target_completion", ref=loop.tid))
    judgment = dict(
        product_kind="target_completion", product_ref=loop.tid, hash=digest,
        feedback="Review of the result.", critic_role_set=loop.second,
        target_id=loop.tid, revision=0,
    )
    report = {
        "summary": "The result is wrong.",
        "success_criteria": [{"text": "Audit complete", "checked": True}],
        "failure_modes": [{"text": "I DID NOT skip the review", "checked": True}],
    }
    earlier = loop.store.judge_product(round=0, brief_id=brief["id"], verdict="FATAL", **judgment)
    retired_ref = "write-up/retired.md"
    retired_path = project_root / retired_ref
    retired_path.parent.mkdir(exist_ok=True)
    retired_path.write_text("An earlier draft.")
    loop.store.judge_product(
        product_kind="file", product_ref=retired_ref,
        hash=loop.store.live_product_hash(Product(kind="file", ref=retired_ref)),
        round=0, brief_id=brief["id"], verdict="FATAL", feedback="An obsolete draft.",
        critic_role_set=loop.second, target_id=loop.tid, revision=0,
    )
    result = comm_tools.write_report(
        loop.backend, subagent_session_id=session, payload=report,
    )

    assert "The Orchestrator must brief the Critic again for a round above 7." in result
    assert loop.store.report_for_brief(brief["id"]) is None
    assert not loop.backend.on_subagent_stop(brief_id=brief["id"])["transitioned"]
    assert not loop.store.brief_is_abandoned(brief["id"])
    assert "at round 8" in comm_tools.write_brief(
        loop.backend, round=7, **dispatch,
    )
    assert not loop.store.brief_is_abandoned(brief["id"])

    def reject_insert(**kwargs: Any) -> None:
        raise ValidationError("Replacement insert refused.")

    with monkeypatch.context() as failed_write:
        failed_write.setattr(loop.store, "upsert_communication", reject_insert)
        assert "Replacement insert refused." in comm_tools.write_brief(loop.backend, round=8, **dispatch)
    assert not loop.store.brief_is_abandoned(brief["id"])

    assert "Brief written:" in comm_tools.write_brief(loop.backend, round=8, **dispatch)
    fresh, = [b for b in loop.backend.current_target_revision_briefs(loop.tid) if b["round"] == 8]
    loop.backend.set_active_brief(fresh, subagent_session_id="rebriefed-critic")
    loop.store.judge_product(round=8, brief_id=fresh["id"], verdict=verdict, **judgment)
    assert "Report written:" in comm_tools.write_report(
        loop.backend, subagent_session_id="rebriefed-critic", payload=report,
    )
    stop = loop.backend.on_subagent_stop(brief_id=fresh["id"])
    assert stop.get("new_state") == expected_state, stop
    assert loop.store.target_get(loop.tid)["state"] == expected_state
    assert loop.store.brief_is_abandoned(brief["id"])
    assert not loop.store.open_revision_briefs(target_id=loop.tid)
    audit = loop.store.upsert_communication(
        kind="report", target_id=loop.tid, revision=0, round=0,
        role_set=loop.second, brief_id=brief["id"], payload=report,
    )
    assert loop.store.close_round_judgments(
        target_id=loop.tid, revision=0, round=0, critic_role_set=loop.second,
        report_id=audit["id"],
    ) == 0
    assert audit["id"] not in {r["id"] for r in loop.backend.current_target_revision_reports(loop.tid)}
    retained, = [row for row in loop.store.list_product_judgments(critic_role_set=loop.second)
                 if row["judgment_id"] == earlier["judgment_id"]]
    assert retained["brief_id"] == brief["id"]
    assert retained["report_id"] is None
    rows = loop.store.open_product_approval_rows_for_target(
        target_id=loop.tid, critic_role_set=loop.second, verdict_threshold="WARNING", revision=0,
    )
    assert retired_ref not in {row["ref"] for row in rows}
    completion, = [row for row in rows if row["kind"] == "target_completion"]
    assert completion["standing"]["verdict"] == verdict


def test_a_higher_rebrief_keeps_an_open_critic_round_that_can_still_report(project_root: Path) -> None:
    loop = Loop(project_root)
    original = loop.store.upsert_communication(
        kind="brief", role_set=loop.second, target_id=loop.tid, revision=0, round=0,
        payload={"objective": "Evaluate the work"},
    )
    loop.store.upsert_communication(
        kind="report", role_set=AUTHOR, target_id=loop.tid, revision=0, round=0,
        payload={"summary": "The round is ready for its Critic."},
    )

    args = dict(role_set=loop.second, target_label=loop.target["label"],
                payload={"objective": "Continue reviewing", "success_criteria": ["Reviewed"], "failure_modes": ["DO NOT skip checks"]})
    assert original["id"] in comm_tools.write_brief(loop.backend, round=1, **args)
    assert not loop.store.loop_request_targets()
    assert "Brief written:" in comm_tools.write_brief(loop.backend, round=0, **args)
    assert {original["id"]} == {row["id"] for row in loop.store.open_revision_briefs(target_id=loop.tid)}
    comm_tools.get_brief(loop.backend, brief_id=original["id"], subagent_session_id="fresh-critic")
    for row in loop.backend._open_product_approval_rows(loop.tid, loop.second):
        judgment = {"verdict": "FATAL", "feedback": "Needs work", "hash": row["hash"],
                    "subagent_session_id": "fresh-critic"}
        if row["kind"] == "prenode":
            result = comm_tools.judge_prenode(loop.backend, label=row["ref"], **judgment)
        elif row["kind"] == "target_completion":
            result = comm_tools.judge_target_completion(loop.backend, **judgment)
        else:
            result = comm_tools.judge_file(loop.backend, path=row["ref"], **judgment)
        assert "rejected" not in result, result
    pinned = loop.store.get_communication(original["id"])["payload"]
    result = comm_tools.write_report(loop.backend, subagent_session_id="fresh-critic", payload={
        "summary": "Reviewed",
        **{name: [{"text": x, "checked": True} for x in pinned["resolved_" + name]]
           for name in ("success_criteria", "failure_modes")},
    })
    assert "Report written:" in result, result
    assert loop.store.report_for_brief(original["id"]) is not None


@pytest.mark.parametrize("key", ["analyst", "curator", "editor", "analyst--cartographer"])
def test_an_auxiliary_report_from_an_uncomposed_key_sets_no_round_floor(project_root: Path, key: str) -> None:
    loop = Loop(project_root)
    loop.store.upsert_communication(
        kind="report", role_set=key, target_id=loop.tid, revision=0, round=12,
        payload={"summary": "Context for the loop"},
    )

    result = comm_tools.write_brief(
        loop.backend, role_set=loop.second, target_label=loop.target["label"], round=0,
        payload={"objective": "Evaluate the work", "success_criteria": [], "failure_modes": []},
    )

    assert "Brief written:" in result


@pytest.mark.parametrize("interleaving", ["report", "revision"])
def test_a_brief_reserves_the_writer_before_inserting(
    project_root: Path, monkeypatch: pytest.MonkeyPatch, interleaving: str,
) -> None:
    import sqlite3

    loop = Loop(project_root)
    loop.complete()
    peer = BackendService(project_root, process="mcp")
    upsert = loop.store.upsert_communication
    blocked = False

    def insert(**kwargs):
        nonlocal blocked
        with sqlite3.connect(loop.store.paths.db_path, timeout=0) as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                assert exc.sqlite_errorcode == sqlite3.SQLITE_BUSY
                blocked = True
            else:
                connection.rollback()
                if interleaving == "report":
                    peer.store.upsert_communication(
                        kind="report", target_id=loop.tid, role_set="writer-critic",
                        revision=0, round=7, payload={"summary": "Peer finished"},
                    )
                else:
                    peer.target_update(loop.tid, deliverables=["a new revision"])
        return upsert(**kwargs)

    monkeypatch.setattr(loop.store, "upsert_communication", insert)
    result = comm_tools.write_brief(
        loop.backend, role_set=loop.second, target_label=loop.target["label"], round=0,
        payload={"objective": "Evaluate the work", "success_criteria": [], "failure_modes": []},
    )

    assert "Brief written:" in result
    assert blocked
    assert loop.store.target_get(loop.tid)["revision"] == 0

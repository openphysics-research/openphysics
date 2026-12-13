"""One standing verdict per product, whichever Critic's key cast it.

A Critic is induced for each author staff member and keyed by that member's
roles, so an author recomposed between two rounds of one target revision gives
the loop's Critic a second key (`calculator-critic`, then
`calculator-critic--coder-critic`). A product's standing verdict is the newest
row in a closed round of its current target revision, by round, then time, then
insertion, under either key: the curation gate, the completion gate and every
other reader read that one row. A file's or a directory's verdict is read with
its target, so two targets holding one path read their own.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from openphysics.errors import ConflictError
from openphysics.store import ensure_project
from openphysics.store.product_judgments import Product

FIRST = "calculator-critic"
SECOND = "calculator-critic--coder-critic"
THRESHOLD = "WARNING"


def _target(store, label: str = "Two keys") -> dict:
    return store.target_create(label=label)


def _emit(store, target, content: str) -> str:
    return store.store_prenode(
        label_stem="integral", description="the integral", content=content,
        target=target["id"], revision=target["revision"], role_set="calculator",
    ).draft.draft_handle


def _judge(store, target, handle: str, critic: str, verdict: str, round: int) -> None:
    store.judge_product(
        product_kind="prenode", product_ref=handle,
        hash=store.prenode_live_hash(handle), critic_role_set=critic,
        verdict=verdict, feedback=f"{critic}: {verdict}", round=round,
        target_id=target["id"], revision=target["revision"],
    )


def _close(store, target, critic: str, round: int) -> None:
    report = store.upsert_communication(
        kind="report", role_set=critic, target_id=target["id"],
        revision=target["revision"], round=round, payload={"summary": "closed"},
    )
    store.close_round_judgments(
        critic_role_set=critic, round=round, target_id=target["id"],
        revision=target["revision"], report_id=report["id"],
    )


def _unapproved(store, target, critic: str, **kwargs) -> list[str]:
    return store.unapproved_products_for_target(
        target_id=target["id"], critic_role_set=critic,
        verdict_threshold=THRESHOLD, revision=target["revision"], **kwargs,
    )


def _complete(store, target) -> None:
    from openphysics.workflow.transitions import (
        draft_to_ready,
        inflight_to_completed,
        queued_to_inflight,
        ready_to_queued,
    )

    with store._write_transaction() as conn:
        conn.execute(
            "UPDATE targets SET deliverables = ? WHERE id = ?",
            ('["fixture deliverable"]', target["id"]),
        )
    for step in (draft_to_ready, ready_to_queued, queued_to_inflight, inflight_to_completed):
        step.apply(store, target["id"], actor="system")


def _curate(store, handle: str) -> None:
    store.store_node(
        label="CURATED", description="curated", content="I(s) = 1",
        variables_introduced=[], variables_used=[], assumptions=[],
        draft_handle=handle, actor="agent",
    )


# --- a prenode ------------------------------------------------------------------


def test_a_later_objection_under_another_key_stands_over_an_earlier_approval(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    handle = _emit(store, target, "I(s) at one loop")
    _judge(store, target, handle, FIRST, "NOISSUE", 0)
    _close(store, target, FIRST, 0)
    _judge(store, target, handle, SECOND, "SERIOUS", 1)
    _close(store, target, SECOND, 1)

    assert store.curation_bases(draft_handles=[handle]) == {}
    _complete(store, target)
    with pytest.raises(ConflictError, match="is not Critic-APPROVED"):
        _curate(store, handle)


def test_a_later_approval_under_another_key_stands_over_an_earlier_objection(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    handle = _emit(store, target, "I(s) at one loop")
    _judge(store, target, handle, FIRST, "SERIOUS", 0)
    _close(store, target, FIRST, 0)
    _judge(store, target, handle, SECOND, "NOISSUE", 1)
    _close(store, target, SECOND, 1)

    assert store.curation_bases(draft_handles=[handle]) == {handle: "approved"}
    # The completion gate reads the same row under whichever key closes the
    # loop: the key selects no row.
    assert handle not in _unapproved(store, target, FIRST)
    assert handle not in _unapproved(store, target, SECOND)


def test_an_undone_edit_does_not_revive_an_approval_past_another_keys_verdict(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    handle = _emit(store, target, "I(s) at one loop")
    _judge(store, target, handle, FIRST, "NOISSUE", 0)
    _close(store, target, FIRST, 0)
    _emit(store, target, "I(s) reworked")
    _judge(store, target, handle, SECOND, "SERIOUS", 1)
    _close(store, target, SECOND, 1)
    _emit(store, target, "I(s) at one loop")

    assert store.curation_bases(draft_handles=[handle]) == {}
    (row,) = [
        row for row in store.open_prenode_approval_rows_for_target(
            target_id=target["id"], critic_role_set=FIRST,
            verdict_threshold=THRESHOLD, revision=target["revision"],
        )
    ]
    assert (row["judged"], row["approved"]) == (False, False)
    assert row["standing"]["critic_role_set"] == SECOND


def test_the_round_orders_the_keys_before_the_time(project_root: Path) -> None:
    """Across keys, as within one, the higher round stands whatever its time."""
    store = ensure_project(project_root)
    target = _target(store)
    handle = _emit(store, target, "I(s) at one loop")
    _judge(store, target, handle, FIRST, "SERIOUS", 2)
    _judge(store, target, handle, SECOND, "NOISSUE", 1)
    _close(store, target, FIRST, 2)
    _close(store, target, SECOND, 1)
    with store._write_transaction() as conn:
        conn.execute(
            "UPDATE product_judgments SET created_at = CASE critic_role_set "
            "WHEN ? THEN '2026-11-28T14:05:00Z' ELSE '2026-11-28T16:40:00Z' END",
            (FIRST,),
        )

    (standing,) = store.latest_closed_judgments([handle])[handle]
    assert (standing["critic_role_set"], standing["verdict"]) == (FIRST, "SERIOUS")
    assert store.curation_bases(draft_handles=[handle]) == {}


def test_a_closing_critic_weighs_its_own_open_round_and_no_other_keys(
    project_root: Path,
) -> None:
    """A guard: the round a report is closing is that Critic's. Another key's
    row of the same round number, still open, is not read — neither its
    approval nor its objection."""
    store = ensure_project(project_root)
    target = _target(store)
    handle = _emit(store, target, "I(s) at one loop")
    _judge(store, target, handle, FIRST, "NOISSUE", 1)

    # The closing Critic judged nothing: another key's open approval is no
    # verdict it may close on.
    assert handle in _unapproved(store, target, SECOND, pending_round=1)

    _judge(store, target, handle, SECOND, "NOISSUE", 1)
    _judge(store, target, handle, FIRST, "SERIOUS", 1)
    # Its own open approval stands; the other key's later open objection is
    # not read.
    assert handle not in _unapproved(store, target, SECOND, pending_round=1)


# --- a file and a directory -----------------------------------------------------


def _file_target(store, root: Path, label: str, ref: str = "write-up/s.md") -> dict:
    target = _target(store, label)
    brief = store.upsert_communication(
        kind="brief", role_set="writer", target_id=target["id"], revision=0,
        round=0, payload={"objective": "o"},
    )
    path = root / ref
    store.upsert_communication(
        kind="report", role_set="writer", target_id=target["id"], revision=0,
        round=0, brief_id=brief["id"],
        payload={
            "summary": "s",
            "carries_products": True,
            "artifacts": [{
                "kind": "file", "ref": ref,
                "hash": hashlib.sha256(path.read_bytes()).hexdigest(),
            }],
        },
    )
    return target


def _write(root: Path, ref: str, body: str) -> str:
    path = root / ref
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _judge_file(store, target, critic: str, verdict: str, round: int,
                ref: str = "write-up/s.md") -> None:
    store.judge_product(
        product_kind="file", product_ref=ref,
        hash=store.live_product_hash(Product(kind="file", ref=ref)),
        critic_role_set=critic, verdict=verdict, feedback=verdict, round=round,
        target_id=target["id"], revision=0,
    )


def _file_row(store, target, critic: str = FIRST, ref: str = "write-up/s.md") -> dict:
    (row,) = [
        row for row in store.open_file_product_approval_rows_for_target(
            target_id=target["id"], critic_role_set=critic,
            verdict_threshold=THRESHOLD, revision=0,
        )
        if row["ref"] == ref
    ]
    return row


def test_a_files_standing_verdict_is_one_across_keys(project_root: Path) -> None:
    """The gate and the undo over a file: an approval, an edit, another key's
    objection, the edit undone — the file reads unjudged under either key."""
    store = ensure_project(project_root)
    _write(project_root, "write-up/s.md", "first\n")
    target = _file_target(store, project_root, "Section")
    _judge_file(store, target, FIRST, "NOISSUE", 0)
    _close(store, target, FIRST, 0)
    _write(project_root, "write-up/s.md", "second\n")
    _judge_file(store, target, SECOND, "SERIOUS", 1)
    _close(store, target, SECOND, 1)
    _write(project_root, "write-up/s.md", "first\n")

    for critic in (FIRST, SECOND):
        row = _file_row(store, target, critic)
        assert (row["judged"], row["approved"]) == (False, False)
        assert row["standing"]["critic_role_set"] == SECOND
        assert "write-up/s.md" in _unapproved(store, target, critic)
    assert store.is_critic_approved(
        product=Product(kind="file", ref="write-up/s.md"),
        verdict_threshold=THRESHOLD, revision=0, target_id=target["id"],
    ) is False


def test_two_targets_holding_one_path_read_their_own_verdicts(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    _write(project_root, "write-up/s.md", "shared\n")
    first = _file_target(store, project_root, "First")
    second = _file_target(store, project_root, "Second")
    _judge_file(store, first, FIRST, "SERIOUS", 0)
    _close(store, first, FIRST, 0)
    _judge_file(store, second, FIRST, "NOISSUE", 0)
    _close(store, second, FIRST, 0)

    assert _file_row(store, first)["approved"] is False
    assert _file_row(store, first)["standing"]["verdict"] == "SERIOUS"
    assert _file_row(store, second)["approved"] is True
    assert _file_row(store, second)["standing"]["verdict"] == "NOISSUE"


def test_a_deleted_targets_verdicts_are_no_later_targets(project_root: Path) -> None:
    store = ensure_project(project_root)
    _write(project_root, "write-up/s.md", "shared\n")
    earlier = _file_target(store, project_root, "Earlier")
    _judge_file(store, earlier, FIRST, "NOISSUE", 0)
    _close(store, earlier, FIRST, 0)
    store.target_delete(earlier["id"])

    later = _file_target(store, project_root, "Later")
    row = _file_row(store, later)
    assert row["standing"] is None
    assert (row["judged"], row["approved"]) == (False, False)


def test_a_directorys_verdict_is_read_with_its_target(project_root: Path) -> None:
    store = ensure_project(project_root)
    _write(project_root, "code/x.0/a.py", "print(1)\n")
    first = _file_target(store, project_root, "First", ref="code/x.0/a.py")
    second = _file_target(store, project_root, "Second", ref="code/x.0/a.py")
    for target, verdict in ((first, "SERIOUS"), (second, "NOISSUE")):
        store.judge_product(
            product_kind="directory", product_ref="code/x.0",
            hash=store.live_product_hash(Product(kind="directory", ref="code/x.0")),
            critic_role_set="coder-critic", verdict=verdict, feedback=verdict,
            round=0, target_id=target["id"], revision=0,
        )
        _close(store, target, "coder-critic", 0)

    assert _file_row(store, first, ref="code/x.0")["approved"] is False
    assert _file_row(store, second, ref="code/x.0")["approved"] is True


def test_a_pending_round_requires_its_critic_key() -> None:
    from openphysics.store.product_judgments import _closed_round_sql

    with pytest.raises(ValueError, match="Critic role-set key"):
        _closed_round_sql(1, None)


@pytest.mark.parametrize("kind", ["file", "directory"])
def test_approval_requires_the_target_of_a_path(
    project_root: Path, kind: str,
) -> None:
    store = ensure_project(project_root)
    with pytest.raises(ValueError, match="require a target"):
        store.is_critic_approved(
            product=Product(kind=kind, ref="write-up/s.md"),
            verdict_threshold=THRESHOLD, revision=0,
        )


@pytest.mark.parametrize("first,second", [(FIRST, SECOND), (SECOND, FIRST)])
@pytest.mark.parametrize("time_tied", [False, True])
def test_time_orders_a_round_before_insertion_and_insertion_breaks_ties(
    project_root: Path, first: str, second: str, time_tied: bool,
) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    handle = _emit(store, target, "I(s) at one loop")
    _judge(store, target, handle, first, "NOISSUE", 1)
    _judge(store, target, handle, second, "SERIOUS", 1)
    _close(store, target, first, 1)
    _close(store, target, second, 1)
    with store._write_transaction() as conn:
        conn.execute("UPDATE product_judgments SET created_at = '2026-12-05T12:00:00Z'")
        if not time_tied:
            conn.execute(
                "UPDATE product_judgments SET created_at = '2026-12-05T12:01:00Z' WHERE critic_role_set = ?",
                (first,),
            )

    (standing,) = store.latest_closed_judgments([handle])[handle]
    assert standing["critic_role_set"] == (second if time_tied else first)


def test_a_judged_ref_for_the_revision_needs_no_critic_key(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    target = _target(store)
    ref = "write-up/judged.md"
    _write(project_root, ref, "a result")
    _judge_file(store, target, SECOND, "SERIOUS", 0, ref=ref)
    _close(store, target, SECOND, 0)
    row = _file_row(store, target, "", ref)
    assert row["counts"] and row["standing"]["critic_role_set"] == SECOND

    (project_root / ref).unlink()
    row = _file_row(store, target, FIRST, ref)
    assert row["vanished"] and not row["counts"]
    assert row["standing"]["critic_role_set"] == SECOND

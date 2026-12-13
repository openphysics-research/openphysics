"""The Critic verdicts a node's detail carries for an open draft.

``GET /node/{label}`` answers ``critic_verdicts``: for an open draft's own
prenode, at most one verdict, its standing one — the latest in a closed round of
the draft's current target revision by round, then time, then insertion,
whichever Critic's key cast it — whether or not it counts; an empty list on
every other detail. The agent's read names the same one verdict; the raw rows
keep every key's.
"""

from __future__ import annotations

import json
from pathlib import Path

from openphysics.mcp import graph_tools
from openphysics.service import BackendService
from openphysics.store import ensure_project

CRITIC = "calculator-critic"
# A composed Critic's key sorts after the single one, so the keys' order cannot
# stand in for the order by round, then time, then insertion that picks the row.
COMPOSED = "calculator-critic--coder-critic"

SHOWN_KEYS = {
    "critic_role_set",
    "round",
    "verdict",
    "feedback",
    "suggested_diff",
    "created_at",
    "counts",
    "approved",
}

RAW_KEYS = {
    "judgment_id",
    "product_kind",
    "product_ref",
    "node_id",
    "node_label_snapshot",
    "judged_hash",
    "round",
    "target_id",
    "revision",
    "brief_id",
    "report_id",
    "critic_role_set",
    "verdict",
    "suggested_diff",
    "feedback",
    "created_at",
}

NODE_FIELDS = {
    "description": "curated",
    "content": "I(s) = 1",
    "variables_introduced": [],
    "variables_used": [],
    "assumptions": [],
}


def _seed(project_root: Path):
    store = ensure_project(project_root)
    backend = BackendService(project_root, process="daemon")
    target = store.target_create(label="Draft verdict fixture")
    return store, backend, target


def _emit(store, target, stem: str, content: str = "I(s) at one loop", **fields) -> str:
    values = {
        "label_stem": stem,
        "description": f"{stem} description",
        "content": content,
        "target": target["id"],
        "revision": target["revision"],
        "role_set": "calculator",
    }
    values.update(fields)
    return store.store_prenode(**values).draft.draft_handle


def _judge(
    store,
    target,
    handle: str,
    *,
    critic: str = CRITIC,
    verdict: str = "NOISSUE",
    round: int = 1,
    feedback: str = "checked",
    suggested_diff: str | None = None,
) -> dict:
    return store.judge_product(
        product_kind="prenode",
        product_ref=handle,
        hash=store.prenode_live_hash(handle),
        critic_role_set=critic,
        verdict=verdict,
        feedback=feedback,
        suggested_diff=suggested_diff,
        round=round,
        target_id=target["id"],
        revision=target["revision"],
    )


def _close(store, target, *, critic: str = CRITIC, round: int = 1) -> None:
    report = store.upsert_communication(
        kind="report",
        role_set=critic,
        target_id=target["id"],
        revision=target["revision"],
        round=round,
        payload={"summary": f"round {round} closed"},
    )
    store.close_round_judgments(
        critic_role_set=critic,
        round=round,
        target_id=target["id"],
        revision=target["revision"],
        report_id=report["id"],
    )


def _detail(backend, label: str) -> dict:
    return backend.daemon_call("get_node_full", label)


def _verdicts(backend, label: str) -> list[dict]:
    return _detail(backend, label)["critic_verdicts"]


def _shown(verdicts: list[dict]) -> list[tuple]:
    return [(row["critic_role_set"], row["round"], row["counts"]) for row in verdicts]


def test_no_verdict_is_shown_before_its_round_closes(project_root: Path) -> None:
    store, backend, target = _seed(project_root)
    handle = _emit(store, target, "integral")
    _judge(store, target, handle, verdict="SERIOUS")

    assert _verdicts(backend, handle) == []


def test_a_closed_verdict_is_shown_with_exactly_its_keys(project_root: Path) -> None:
    store, backend, target = _seed(project_root)
    handle = _emit(store, target, "integral")
    judgment = _judge(
        store,
        target,
        handle,
        verdict="NOISSUE",
        round=0,
        feedback="The sign is right.",
        suggested_diff="- old\n+ new",
    )
    _close(store, target, round=0)

    (row,) = _verdicts(backend, handle)
    assert set(row) == SHOWN_KEYS
    assert row == {
        "critic_role_set": CRITIC,
        "round": 0,
        "verdict": "NOISSUE",
        "feedback": "The sign is right.",
        "suggested_diff": "- old\n+ new",
        "created_at": judgment["created_at"],
        "counts": True,
        "approved": True,
    }


def test_an_edit_lapses_the_verdict_and_undoing_it_restores_it(project_root: Path) -> None:
    store, backend, target = _seed(project_root)
    handle = _emit(store, target, "integral", "I(s) at one loop")
    _judge(store, target, handle)
    _close(store, target)

    _emit(store, target, "integral", "I(s) corrected at one loop")
    (row,) = _verdicts(backend, handle)
    assert row["counts"] is False
    assert row["approved"] is False
    assert row["changed_since"] == ["content"]

    _emit(store, target, "integral", "I(s) at one loop")
    (row,) = _verdicts(backend, handle)
    assert row["counts"] is True
    assert row["approved"] is True
    assert "changed_since" not in row


def test_a_later_round_is_shown_in_place_of_the_earlier(project_root: Path) -> None:
    store, backend, target = _seed(project_root)
    handle = _emit(store, target, "integral")
    _judge(store, target, handle, verdict="SERIOUS", round=1)
    _close(store, target, round=1)
    _judge(store, target, handle, verdict="NOISSUE", round=2)
    _close(store, target, round=2)

    (row,) = _verdicts(backend, handle)
    assert (row["round"], row["verdict"]) == (2, "NOISSUE")


def test_of_two_counting_keys_the_newer_by_round_is_shown(project_root: Path) -> None:
    """Two drafts, the newer verdict of one by each key, so neither the keys'
    order nor its reverse can stand in for the rounds'."""
    store, backend, target = _seed(project_root)
    first = _emit(store, target, "first")
    second = _emit(store, target, "second")
    _judge(store, target, first, critic=CRITIC, round=1)
    _judge(store, target, second, critic=COMPOSED, round=1)
    _close(store, target, critic=CRITIC, round=1)
    _close(store, target, critic=COMPOSED, round=1)
    _judge(store, target, first, critic=COMPOSED, round=2)
    _judge(store, target, second, critic=CRITIC, round=2)
    _close(store, target, critic=CRITIC, round=2)
    _close(store, target, critic=COMPOSED, round=2)

    assert _shown(_verdicts(backend, first)) == [(COMPOSED, 2, True)]
    assert _shown(_verdicts(backend, second)) == [(CRITIC, 2, True)]


def test_an_older_verdict_that_does_not_count_is_not_shown(project_root: Path) -> None:
    store, backend, target = _seed(project_root)
    handle = _emit(store, target, "integral", "I(s) at one loop")
    _judge(store, target, handle, critic=CRITIC, round=1)
    _close(store, target, critic=CRITIC, round=1)
    _emit(store, target, "integral", "I(s) corrected at one loop")
    _judge(store, target, handle, critic=COMPOSED, round=2)
    _close(store, target, critic=COMPOSED, round=2)

    assert _shown(_verdicts(backend, handle)) == [(COMPOSED, 2, True)]


def test_the_newest_verdict_is_shown_though_it_does_not_count(project_root: Path) -> None:
    store, backend, target = _seed(project_root)
    handle = _emit(store, target, "integral", "I(s) at one loop")
    # The composed Critic's round-2 verdict is cast against the first content;
    # the single Critic's round-1 verdict against the edited one.
    _judge(store, target, handle, critic=COMPOSED, verdict="SERIOUS", round=2)
    _emit(store, target, "integral", "I(s) corrected at one loop")
    _judge(store, target, handle, critic=CRITIC, verdict="NOISSUE", round=1)
    _close(store, target, critic=CRITIC, round=1)
    _close(store, target, critic=COMPOSED, round=2)

    # The older counting verdict of the other key is not shown: it no longer
    # stands.
    verdicts = _verdicts(backend, handle)
    assert _shown(verdicts) == [(COMPOSED, 2, False)]
    assert verdicts[0]["changed_since"] == ["content"]
    assert verdicts[0]["approved"] is False


def test_two_keys_in_one_round_at_one_time_show_the_later_cast(project_root: Path) -> None:
    store, backend, target = _seed(project_root)
    handle = _emit(store, target, "integral")
    early = _judge(store, target, handle, critic=CRITIC, round=1)
    late = _judge(store, target, handle, critic=COMPOSED, round=1)
    _close(store, target, critic=CRITIC, round=1)
    _close(store, target, critic=COMPOSED, round=1)
    with store._connect() as conn:
        conn.execute(
            "UPDATE product_judgments SET created_at = ? WHERE judgment_id IN (?, ?)",
            ("2026-11-28T14:05:00Z", early["judgment_id"], late["judgment_id"]),
        )
        conn.commit()

    assert _shown(_verdicts(backend, handle)) == [(COMPOSED, 1, True)]


def test_a_verdict_of_an_earlier_target_revision_is_not_shown(project_root: Path) -> None:
    store, backend, target = _seed(project_root)
    handle = _emit(store, target, "integral")
    _judge(store, target, handle)
    _close(store, target)
    assert len(_verdicts(backend, handle)) == 1

    store.target_update(target["id"], deliverables=["reworked deliverable"])
    assert _verdicts(backend, handle) == []


def test_approved_is_read_at_the_projects_threshold(project_root: Path) -> None:
    store, backend, target = _seed(project_root)
    store.patch_config("workflow.verdict_threshold", "MINOR")
    handle = _emit(store, target, "integral")
    _judge(store, target, handle, verdict="MINOR")
    _close(store, target)

    (row,) = _verdicts(backend, handle)
    assert row["counts"] is True
    assert row["approved"] is False


def test_a_lapsed_verdict_with_no_judge_row_names_nothing(project_root: Path) -> None:
    store, backend, target = _seed(project_root)
    handle = _emit(store, target, "integral", "I(s) at one loop")
    judgment = _judge(store, target, handle)
    _close(store, target)
    _emit(store, target, "integral", "I(s) corrected at one loop")
    # The judge row is matched on the verdict's own time: a time it does not
    # carry leaves the verdict with no judge row to measure from.
    with store._connect() as conn:
        conn.execute(
            "UPDATE product_judgments SET created_at = ? WHERE judgment_id = ?",
            ("2000-01-01T00:00:00Z", judgment["judgment_id"]),
        )
        conn.commit()

    (row,) = _verdicts(backend, handle)
    assert row["counts"] is False
    assert row["changed_since"] == []


def test_every_other_detail_carries_an_empty_list(project_root: Path) -> None:
    store, backend, target = _seed(project_root)
    store.store_node(label="STABLE", actor="human", **NODE_FIELDS)

    # An open Stage with a stable product, its draft carrying a closed verdict.
    open_handle = _emit(store, target, "open_stage")
    _judge(store, target, open_handle)
    store.store_node(
        label="OPEN_PRODUCT", draft_handle=open_handle, actor="human",
        override_review=True, **NODE_FIELDS,
    )
    # A resolved Stage with one product, and an abandoned draft, each judged.
    resolved_handle = _emit(store, target, "resolved_stage")
    _judge(store, target, resolved_handle)
    abandoned_handle = _emit(store, target, "abandoned_stage")
    _judge(store, target, abandoned_handle)
    # A resolved Stage with two products, read as its bare record.
    bare_handle = _emit(store, target, "bare_stage")
    _judge(store, target, bare_handle)
    _close(store, target)
    store.store_node(
        label="RESOLVED_PRODUCT", draft_handle=resolved_handle, actor="human",
        override_review=True, **NODE_FIELDS,
    )
    store.mark_draft_resolved(
        draft_handle=resolved_handle, resolution_state="resolved", note="curated"
    )
    store.mark_draft_resolved(
        draft_handle=abandoned_handle, resolution_state="abandoned", note="dropped"
    )
    for label in ("BARE_ONE", "BARE_TWO"):
        store.store_node(
            label=label, draft_handle=bare_handle, actor="human",
            override_review=True, **NODE_FIELDS,
        )
    store.mark_draft_resolved(
        draft_handle=bare_handle, resolution_state="resolved", note="curated"
    )

    # Each draft still carries its verdict where the agents read it.
    standing = store.latest_closed_judgments(
        [open_handle, resolved_handle, abandoned_handle, bare_handle]
    )
    assert set(standing) == {open_handle, resolved_handle, abandoned_handle, bare_handle}
    assert len(_verdicts(backend, open_handle)) == 1

    assert _verdicts(backend, "STABLE") == []
    product = _detail(backend, "OPEN_PRODUCT")
    assert product["draft_handle"] == open_handle
    assert product["critic_verdicts"] == []
    resolved = _detail(backend, resolved_handle)
    assert resolved["draft_resolution_state"] == "resolved"
    assert resolved["critic_verdicts"] == []
    abandoned = _detail(backend, abandoned_handle)
    assert abandoned["draft_resolution_state"] == "abandoned"
    assert abandoned["critic_verdicts"] == []
    bare = _detail(backend, bare_handle)
    assert "node" not in bare
    assert "critic_verdicts" not in bare


def test_a_text_edit_answers_with_the_lapse_it_has_just_written(project_root: Path) -> None:
    store, backend, target = _seed(project_root)
    handle = _emit(store, target, "integral", "I(s) at one loop")
    _judge(store, target, handle)
    _close(store, target)

    answer = backend.daemon_call(
        "update_prenode_text",
        draft_handle=handle,
        field="content",
        value="I(s) rewritten by hand",
    )
    (row,) = answer["detail"]["critic_verdicts"]
    assert row["counts"] is False
    assert row["changed_since"] == ["content"]


def test_what_changed_is_named_in_the_stores_order(project_root: Path) -> None:
    store, backend, target = _seed(project_root)
    lemma_a = _emit(store, target, "lemma_a", "A at LO")
    lemma_b = _emit(store, target, "lemma_b", "B at LO")
    handle = _emit(store, target, "integral", "I(s) from A", dependencies=[lemma_a])
    _judge(store, target, handle)
    _close(store, target)

    _emit(
        store,
        target,
        "integral",
        "I(s) from A and B",
        description="rewritten summary",
        dependencies=[lemma_a, lemma_b],
        paper_references=["Wald1984:wald.pdf:446:D.9"],
    )
    _emit(store, target, "lemma_b", "B at NLO")
    _emit(store, target, "lemma_a", "A at NLO")

    (row,) = _verdicts(backend, handle)
    assert row["changed_since"] == [
        "content",
        "dependencies",
        "description",
        "paper_references",
        f"dependency {lemma_a}",
        f"dependency {lemma_b}",
    ]


def test_the_agents_read_names_the_one_verdict_and_the_raw_rows_keep_both(
    project_root: Path,
) -> None:
    store, backend, target = _seed(project_root)
    handle = _emit(store, target, "integral", "I(s) at one loop")
    _judge(store, target, handle, critic=COMPOSED, verdict="SERIOUS", round=2,
           feedback="sign error")
    _emit(store, target, "integral", "I(s) corrected at one loop")
    _judge(store, target, handle, critic=CRITIC, verdict="NOISSUE", round=1,
           feedback="fine")
    _close(store, target, critic=CRITIC, round=1)
    _close(store, target, critic=COMPOSED, round=2)

    # The person is shown the newer, lapsed verdict ...
    assert _shown(_verdicts(backend, handle)) == [(COMPOSED, 2, False)]

    # ... and the agent's read names the same one.
    text = graph_tools.graph_get_prenode(backend, label=handle)
    verdict_lines = [line for line in text.splitlines() if line.startswith("Latest critic verdict")]
    assert verdict_lines == [
        f"Latest critic verdict ({COMPOSED}, round 2): SERIOUS — lapsed: changed since: content",
    ]

    standing = store.latest_closed_judgments([handle])[handle]
    assert [row["critic_role_set"] for row in standing] == [COMPOSED]
    assert set(standing[0]) == RAW_KEYS | {"counts", "passes", "approved"}

    rows = backend.daemon_call("list_product_judgments", product_ref=handle)
    assert len(rows) == 2
    assert all(set(row) == RAW_KEYS for row in rows)


def test_a_newer_approval_is_shown_in_place_of_an_older_counting_objection(
    project_root: Path,
) -> None:
    store, backend, target = _seed(project_root)
    handle = _emit(store, target, "integral")
    _judge(store, target, handle, critic=CRITIC, verdict="SERIOUS", round=1)
    _close(store, target, critic=CRITIC, round=1)
    _judge(store, target, handle, critic=COMPOSED, verdict="NOISSUE", round=2)
    _close(store, target, critic=COMPOSED, round=2)

    verdicts = _verdicts(backend, handle)
    assert _shown(verdicts) == [(COMPOSED, 2, True)]
    assert [(row["verdict"], row["approved"]) for row in verdicts] == [("NOISSUE", True)]


def test_the_round_orders_before_the_time(project_root: Path) -> None:
    store, backend, target = _seed(project_root)
    handle = _emit(store, target, "integral")
    higher = _judge(store, target, handle, critic=CRITIC, round=2)
    lower = _judge(store, target, handle, critic=COMPOSED, round=1)
    _close(store, target, critic=CRITIC, round=2)
    _close(store, target, critic=COMPOSED, round=1)
    with store._connect() as conn:
        for judgment, stamp in ((higher, "2026-11-28T14:05:00Z"), (lower, "2026-11-28T16:40:00Z")):
            conn.execute(
                "UPDATE product_judgments SET created_at = ? WHERE judgment_id = ?",
                (stamp, judgment["judgment_id"]),
            )
        conn.commit()

    assert _shown(_verdicts(backend, handle)) == [(CRITIC, 2, True)]


def test_a_threshold_the_vocabulary_does_not_hold_reads_as_the_default(project_root: Path) -> None:
    store, backend, target = _seed(project_root)
    handle = _emit(store, target, "integral")
    _judge(store, target, handle, verdict="MINOR")
    _close(store, target)
    at_default = _verdicts(backend, handle)
    assert [(row["counts"], row["approved"]) for row in at_default] == [(True, True)]

    # A hand-edited configuration, which no validator of the settings sees.
    config_path = store.paths.config_path
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config.setdefault("workflow", {})["verdict_threshold"] = "bogus"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    assert store.load_config()["workflow"]["verdict_threshold"] == "bogus"

    assert _verdicts(backend, handle) == at_default


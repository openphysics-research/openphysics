"""Communications table tests.

Covers schema shape, the brief pin-gate (targetless append-only; targeted
unpinned overwrite / pinned reject), and the brief/report round-trip via
`upsert_communication` / `get_communication`.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import NotFoundError, ValidationError
from openphysics.store import ensure_project


def test_communications_round_trip(project_root: Path) -> None:
    store = ensure_project(project_root)
    target = store.target_create(label="Toy gauge anomaly")
    brief = store.upsert_communication(
        kind="brief",
        role_set="calculator",
        target_id=target["id"],
        round=0,
        payload={"instruction": "derive A_mu"},
    )
    fetched = store.get_communication(brief["id"])
    assert fetched["kind"] == "brief"
    assert fetched["role_set"] == "calculator"
    assert fetched["payload"] == {"instruction": "derive A_mu"}
    assert fetched["target_id"] == target["id"]

    report = store.upsert_communication(
        kind="report",
        role_set="calculator-critic",
        target_id=target["id"],
        round=0,
        brief_id=brief["id"],
        payload={"verdict": "APPROVED"},
    )
    assert report["id"] != brief["id"]


def test_targetless_briefs_are_distinct_rows(project_root: Path) -> None:
    """Targetless briefs are append-only: two Scout dispatches → two rows, never
    a NULL-tuple collision."""
    store = ensure_project(project_root)
    first = store.upsert_communication(
        kind="brief", role_set="scout", payload={"objective": "survey A"}
    )
    second = store.upsert_communication(
        kind="brief", role_set="scout", payload={"objective": "survey B"}
    )
    assert first["id"] != second["id"]
    assert store.get_communication(first["id"])["payload"] == {"objective": "survey A"}
    assert store.get_communication(second["id"])["payload"] == {"objective": "survey B"}


def test_targeted_unpinned_rebrief_overwrites_in_place(project_root: Path) -> None:
    """A targeted brief nobody has read yet is overwritten in place at its open
    `(target, revision, round, role_set)` slot."""
    store = ensure_project(project_root)
    target = store.target_create(label="Anomaly target")
    first = store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target["id"], round=1,
        payload={"v": 1},
    )
    second = store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target["id"], round=1,
        payload={"v": 2},
    )
    assert first["id"] == second["id"]
    assert second["payload"] == {"v": 2}

    # A report shares the tuple but keys on brief_id — a distinct row.
    other = store.upsert_communication(
        kind="report", role_set="calculator", target_id=target["id"], round=1,
        brief_id=first["id"],
    )
    assert other["id"] != first["id"]


def test_targeted_pinned_rebrief_is_rejected(project_root: Path) -> None:
    """The pin-gate: once a subagent has read a targeted brief (its `resolved_*`
    checklist is pinned), the brief is frozen — a re-write raises."""
    store = ensure_project(project_root)
    target = store.target_create(label="Pinned target")
    brief = store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target["id"], round=1,
        payload={"success_criteria": ["a"], "v": 1},
    )
    # Simulate the first get_brief pinning the merged checklist.
    store.set_brief_resolved_checklists(
        brief["id"],
        success_criteria=["a", "baseline"],
        failure_modes=["I DID NOT cut corners"],
    )
    with pytest.raises(ValidationError, match="frozen"):
        store.upsert_communication(
            kind="brief", role_set="calculator", target_id=target["id"], round=1,
            payload={"success_criteria": ["revised"], "v": 2},
        )


def test_targeted_pinned_rebrief_rejected_for_empty_resolved(project_root: Path) -> None:
    """A brief pinned with an *empty* resolved list is still pinned (the
    truthiness edge): `[] is not None`, so the gate rejects the overwrite."""
    store = ensure_project(project_root)
    target = store.target_create(label="Empty-pin target")
    brief = store.upsert_communication(
        kind="brief", role_set="coder", target_id=target["id"], round=1,
        payload={"v": 1},
    )
    store.set_brief_resolved_checklists(
        brief["id"], success_criteria=[], failure_modes=[]
    )
    with pytest.raises(ValidationError, match="frozen"):
        store.upsert_communication(
            kind="brief", role_set="coder", target_id=target["id"], round=1,
            payload={"v": 2},
        )


def test_targeted_rewrite_of_reported_tuple_rejects(project_root: Path) -> None:
    """A same-tuple write after the brief produced a report is rejected — this loop
    step is done; revise via a new round or a target reopen, not by re-authoring."""
    store = ensure_project(project_root)
    target = store.target_create(label="Reported target")
    brief = store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target["id"], round=1,
        payload={"v": 1},
    )
    store.upsert_communication(
        kind="report", role_set="calculator", target_id=target["id"], round=1,
        brief_id=brief["id"], payload={"summary": "done"},
    )
    with pytest.raises(ValidationError, match="already produced a report"):
        store.upsert_communication(
            kind="brief", role_set="calculator", target_id=target["id"], round=1,
            payload={"v": 2},
        )


def test_unpinned_overwrite_prefers_open_row_over_closed_duplicate(
    project_root: Path,
) -> None:
    """When a closed and an open brief coexist at one tuple (a pre-fix duplicate
    state), an unpinned re-write lands on the OPEN row — the lookup prefers it
    (`ORDER BY reported ASC`) rather than tripping on the closed one."""
    store = ensure_project(project_root)
    target = store.target_create(label="Duplicate target")
    closed = store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target["id"], revision=0,
        round=1, payload={"v": "closed"},
    )
    store.upsert_communication(
        kind="report", role_set="calculator", target_id=target["id"], revision=0,
        round=1, brief_id=closed["id"], payload={"summary": "done"},
    )
    # Manufacture the duplicate open row directly (the fixed store no longer mints
    # a second row, but a pre-fix DB could carry one).
    with store._connect() as conn:  # noqa: SLF001 — deliberate duplicate-state setup
        conn.execute(
            "INSERT INTO communications (id, kind, target_id, revision, round, "
            "role_set, payload_json, provenance_ids_json, created_at) VALUES "
            "('brief-open-dup', 'brief', ?, 0, 1, 'calculator', '{}', '[]', "
            "'2026-01-01T00:00:00Z')",
            (target["id"],),
        )
        conn.commit()
    result = store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target["id"], revision=0,
        round=1, payload={"v": "revised"},
    )
    assert result["id"] == "brief-open-dup"
    assert result["payload"]["v"] == "revised"


def test_communications_validation(project_root: Path) -> None:
    store = ensure_project(project_root)
    with pytest.raises(ValidationError):
        store.upsert_communication(kind="bogus", role_set="calculator")
    with pytest.raises(ValidationError):
        store.upsert_communication(kind="brief", role_set="")


def test_get_communication_missing(project_root: Path) -> None:
    store = ensure_project(project_root)
    with pytest.raises(NotFoundError):
        store.get_communication("does-not-exist")


def test_list_communications_filters(project_root: Path) -> None:
    store = ensure_project(project_root)
    target_a = store.target_create(label="A")
    target_b = store.target_create(label="B")
    store.upsert_communication(kind="brief", role_set="calculator", target_id=target_a["id"])
    store.upsert_communication(kind="report", role_set="calculator-critic", target_id=target_a["id"])
    store.upsert_communication(kind="brief", role_set="digester", target_id=target_b["id"])

    briefs = store.list_communications(kind="brief")
    assert {row["role_set"] for row in briefs} == {"calculator", "digester"}

    for_a = store.list_communications(target_id=target_a["id"])
    assert len(for_a) == 2


# --- Relay handoffs (kind='relay', append-only) --------------------------- #


def _relay_payload(summary: str) -> dict:
    return {
        "summary": summary,
        "next_actions": ["dispatch Critic on T2"],
    }


def test_insert_relay_is_append_only(project_root: Path) -> None:
    store = ensure_project(project_root)
    first = store.insert_relay(role_set="orchestrator", payload=_relay_payload("first"))
    second = store.insert_relay(role_set="orchestrator", payload=_relay_payload("second"))
    # Relays are append-only: each insert_relay mints a fresh row (there is no
    # uniqueness constraint, and the writer never looks up an existing row).
    assert first["id"] != second["id"]
    assert first["kind"] == second["kind"] == "relay"
    assert first["role_set"] == "orchestrator"
    assert first["target_id"] is None and first["round"] is None
    assert len(store.list_communications(kind="relay")) == 2


def test_insert_relay_stores_passed_role_set(project_root: Path) -> None:
    # The store persists the caller's role_set verbatim, not a hardcoded
    # 'orchestrator' — a joint-AO main agent relays under its merged key.
    store = ensure_project(project_root)
    row = store.insert_relay(
        role_set="orchestrator--assistant", payload=_relay_payload("joint")
    )
    assert row["role_set"] == "orchestrator--assistant"
    assert store.get_latest_relay()["role_set"] == "orchestrator--assistant"


def test_insert_relay_rejects_empty_role_set(project_root: Path) -> None:
    # Semantic validation (main-agent key containing orchestrator) is the MCP
    # tool's job; the store keeps only a non-empty guard via _require_text.
    store = ensure_project(project_root)
    with pytest.raises(ValidationError):
        store.insert_relay(role_set="", payload=_relay_payload("x"))
    with pytest.raises(ValidationError):
        store.insert_relay(role_set="   ", payload=_relay_payload("x"))


def test_get_latest_relay_returns_newest_full_payload(project_root: Path) -> None:
    store = ensure_project(project_root)
    assert store.get_latest_relay() is None  # empty store
    store.insert_relay(role_set="orchestrator", payload=_relay_payload("older"))
    newest = store.insert_relay(role_set="orchestrator", payload=_relay_payload("newer"))
    latest = store.get_latest_relay()
    assert latest["id"] == newest["id"]
    # Full structured payload is returned, not just a header.
    assert latest["payload"]["summary"] == "newer"
    assert latest["payload"]["next_actions"] == ["dispatch Critic on T2"]


def test_get_latest_relay_recency_survives_same_second(project_root: Path) -> None:
    store = ensure_project(project_root)
    # Recency must resolve by rowid, not created_at (which is per-second).
    ids = [
        store.insert_relay(role_set="orchestrator", payload=_relay_payload(str(i)))["id"]
        for i in range(3)
    ]
    assert store.get_latest_relay()["id"] == ids[-1]


def test_get_latest_relay_resolves_the_callers_lineage(project_root: Path) -> None:
    # Both mains relay, so the newest relay overall belongs to one lineage only.
    # a -> o -> a: each caller reads its own stream, and a merged key reads the
    # newest of either.
    store = ensure_project(project_root)
    assistant = store.insert_relay(role_set="assistant", payload=_relay_payload("A1"))
    orchestrator = store.insert_relay(
        role_set="orchestrator", payload=_relay_payload("O1")
    )
    assert store.get_latest_relay(role_set="assistant")["id"] == assistant["id"]
    assert store.get_latest_relay(role_set="orchestrator")["id"] == orchestrator["id"]
    assert (
        store.get_latest_relay(role_set="orchestrator--assistant")["id"]
        == orchestrator["id"]
    )
    assert store.get_latest_relay()["id"] == orchestrator["id"]

    newer = store.insert_relay(role_set="assistant", payload=_relay_payload("A2"))
    assert store.get_latest_relay(role_set="assistant")["id"] == newer["id"]
    assert store.get_latest_relay(role_set="orchestrator")["id"] == orchestrator["id"]
    assert (
        store.get_latest_relay(role_set="orchestrator--assistant")["id"] == newer["id"]
    )
    assert store.get_latest_relay()["id"] == newer["id"]


def test_get_latest_relay_matches_whole_role_tokens(project_root: Path) -> None:
    # Tokens are the ``--``-separated segments, matched whole: 'calculator' is
    # not a lineage of 'calculator-critic' just because it is a prefix of it.
    store = ensure_project(project_root)
    store.insert_relay(role_set="calculator-critic", payload=_relay_payload("cc"))
    assert store.get_latest_relay(role_set="calculator") is None
    assert store.get_latest_relay(role_set="calculator-critic") is not None

    store.insert_relay(role_set="scout--curator", payload=_relay_payload("sc"))
    assert store.get_latest_relay(role_set="curator") is not None
    assert store.get_latest_relay(role_set="cur") is None


def test_get_latest_relay_lineage_without_a_match_is_none(project_root: Path) -> None:
    store = ensure_project(project_root)
    assert store.get_latest_relay(role_set="orchestrator") is None  # empty store
    store.insert_relay(role_set="orchestrator", payload=_relay_payload("O"))
    assert store.get_latest_relay(role_set="scout") is None
    assert store.get_latest_relay() is not None


# --- current_revision_communications store choke point ----------------------


def _comm(store, target_id, *, kind, role_set, round, revision):
    return store.upsert_communication(
        kind=kind, role_set=role_set, target_id=target_id, round=round,
        revision=revision, payload={"r": round, "rev": revision},
    )["id"]


def test_current_revision_communications_scopes_to_current_revision(
    project_root: Path,
) -> None:
    """Only the target's current-revision rows are returned; prior-revision rows
    (preserved across a content-edit bump) are excluded. Also guards the NULL-safe
    ``revision IS (subquery)`` against the production ``revision=0`` value."""
    store = ensure_project(project_root)
    target = store.target_create(label="T", state="ready")
    tid = target["id"]
    assert target["revision"] == 0

    # Revision 0 rows (the production default value — must match via NULL-safe IS).
    b0 = _comm(store, tid, kind="brief", role_set="calculator", round=1, revision=0)
    r0 = _comm(store, tid, kind="report", role_set="calculator", round=1, revision=0)

    # A substantive content edit bumps the target to revision 1.
    assert (
        store.target_update(tid, suggested_stages=["s"], actor="human")["revision"]
        == 1
    )
    b1 = _comm(store, tid, kind="brief", role_set="calculator", round=1, revision=1)
    r1 = _comm(store, tid, kind="report", role_set="calculator", round=1, revision=1)

    briefs = store.current_revision_communications(target_id=tid, kind="brief")
    reports = store.current_revision_communications(target_id=tid, kind="report")
    assert [b["id"] for b in briefs] == [b1]
    assert [r["id"] for r in reports] == [r1]
    # The rev-0 rows are still on disk (historical record), just out of scope.
    assert {b0, r0} <= {c["id"] for c in store.list_communications(target_id=tid)}


def test_current_revision_communications_order_desc(project_root: Path) -> None:
    """``order='desc'`` returns the current revision's rows newest-first (rowid),
    the shape ``resolve_author_report_id`` relies on."""
    store = ensure_project(project_root)
    tid = store.target_create(label="T", state="ready")["id"]
    first = _comm(store, tid, kind="report", role_set="calculator", round=1, revision=0)
    second = _comm(store, tid, kind="report", role_set="calculator", round=2, revision=0)
    desc = store.current_revision_communications(
        target_id=tid, kind="report", order="desc"
    )
    assert [r["id"] for r in desc] == [second, first]


def test_current_revision_communications_separates_kind(project_root: Path) -> None:
    store = ensure_project(project_root)
    tid = store.target_create(label="T", state="ready")["id"]
    b = _comm(store, tid, kind="brief", role_set="calculator", round=1, revision=0)
    r = _comm(store, tid, kind="report", role_set="calculator", round=1, revision=0)
    assert [c["id"] for c in store.current_revision_communications(
        target_id=tid, kind="brief")] == [b]
    assert [c["id"] for c in store.current_revision_communications(
        target_id=tid, kind="report")] == [r]


def test_current_revision_communications_deleted_target_is_empty(
    project_root: Path,
) -> None:
    """A deleted target nulls ``communications.target_id`` (ON DELETE SET NULL),
    so the ``WHERE target_id = ?`` clause already excludes every row and the read
    returns ``[]`` (the subquery's deleted-target NULL path never decides). Locks
    that outcome against a future SQL regression."""
    store = ensure_project(project_root)
    tid = store.target_create(label="T", state="ready")["id"]
    _comm(store, tid, kind="brief", role_set="calculator", round=1, revision=0)
    store.target_delete(tid, actor="human")
    assert store.current_revision_communications(target_id=tid, kind="brief") == []
    assert store.current_revision_communications(target_id=tid, kind="report") == []


def test_current_revision_communications_rejects_bad_kind_and_order(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    tid = store.target_create(label="T", state="ready")["id"]
    with pytest.raises(ValidationError):
        store.current_revision_communications(target_id=tid, kind="bogus")
    with pytest.raises(ValidationError):
        store.current_revision_communications(
            target_id=tid, kind="brief", order="sideways"
        )




def test_report_rewrite_carries_forward_the_stamped_git_commit(
    project_root: Path,
) -> None:
    """An idempotent re-report keeps the round's stamped ``git_commit``.

    The SHA is stamped onto the row *after* the report is written
    (``set_report_git_commit``, once the Critic closes the round), so it lives
    only on the stored payload. The report upsert replaces ``payload_json``
    wholesale, so without a carry-forward a re-report erases it and the
    target-completion tagger finds no SHA (`communication-files.md` §Reports).
    """
    store = ensure_project(project_root)
    target = store.target_create(label="Toy gauge anomaly")
    brief = store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target["id"], round=0,
        payload={"instruction": "derive"},
    )
    report = store.upsert_communication(
        kind="report", role_set="calculator", target_id=target["id"], round=0,
        brief_id=brief["id"], payload={"summary": "first pass"},
    )
    store.set_report_git_commit(report["id"], "0123456789abcdef")

    rewritten = store.upsert_communication(
        kind="report", role_set="calculator", target_id=target["id"], round=0,
        brief_id=brief["id"], payload={"summary": "corrected pass"},
    )

    assert rewritten["id"] == report["id"]
    assert rewritten["payload"]["summary"] == "corrected pass"
    assert rewritten["payload"]["git_commit"] == "0123456789abcdef"
    assert store.get_communication(report["id"])["payload"]["git_commit"] == "0123456789abcdef"


def test_report_rewrite_git_commit_carry_forward_yields_to_an_explicit_value(
    project_root: Path,
) -> None:
    """A payload that names its own ``git_commit`` is not overwritten by the
    carry-forward — a later round's stamp must be able to replace an earlier."""
    store = ensure_project(project_root)
    target = store.target_create(label="T")
    brief = store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target["id"], round=0,
        payload={"instruction": "derive"},
    )
    report = store.upsert_communication(
        kind="report", role_set="calculator", target_id=target["id"], round=0,
        brief_id=brief["id"], payload={"summary": "s", "git_commit": "aaaa"},
    )
    rewritten = store.upsert_communication(
        kind="report", role_set="calculator", target_id=target["id"], round=0,
        brief_id=brief["id"], payload={"summary": "s2", "git_commit": "bbbb"},
    )
    assert rewritten["id"] == report["id"]
    assert rewritten["payload"]["git_commit"] == "bbbb"


def test_brief_rewrite_does_not_carry_forward_git_commit(project_root: Path) -> None:
    """The carry-forward is report-only: a brief overwrite still replaces its
    payload wholesale (the pin-gate governs whether it may be rewritten at all)."""
    store = ensure_project(project_root)
    target = store.target_create(label="T")
    brief = store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target["id"], round=0,
        payload={"instruction": "v1", "git_commit": "aaaa"},
    )
    rewritten = store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target["id"], round=0,
        payload={"instruction": "v2"},
    )
    assert rewritten["id"] == brief["id"]
    assert "git_commit" not in rewritten["payload"]


# --- the superseded revision's closing report ----------------------------- #


def _rev_brief(store, target_id, *, revision, round, role_set="calculator"):
    return store.upsert_communication(
        kind="brief", role_set=role_set, target_id=target_id,
        revision=revision, round=round, payload={"objective": "o"},
    )


def _rev_report(store, target_id, *, revision, round, brief_id, role_set="calculator"):
    return store.upsert_communication(
        kind="report", role_set=role_set, target_id=target_id,
        revision=revision, round=round, brief_id=brief_id,
        payload={"summary": "s"},
    )


def test_superseded_report_is_the_prior_revisions_last(project_root: Path) -> None:
    """A reopen supersedes the loop's briefs and judgments; its reports survive
    and carry the findings, so the new revision's first brief has one artifact
    to pick the thread up from."""
    store = ensure_project(project_root)
    target = store.target_create(label="Reopened")
    b0 = _rev_brief(store, target["id"], revision=0, round=1)
    _rev_report(store, target["id"], revision=0, round=1, brief_id=b0["id"])
    b0b = _rev_brief(store, target["id"], revision=0, round=2)
    last = _rev_report(store, target["id"], revision=0, round=2, brief_id=b0b["id"])
    b1 = _rev_brief(store, target["id"], revision=1, round=1)

    assert store.superseded_revision_report_id(
        brief_id=b1["id"], target_id=target["id"], revision=1
    ) == last["id"]


def test_superseded_report_is_served_to_the_first_brief_only(project_root: Path) -> None:
    """A later round has the current revision's own reports to work from."""
    store = ensure_project(project_root)
    target = store.target_create(label="Reopened")
    b0 = _rev_brief(store, target["id"], revision=0, round=1)
    _rev_report(store, target["id"], revision=0, round=1, brief_id=b0["id"])
    _rev_brief(store, target["id"], revision=1, round=1)
    second = _rev_brief(store, target["id"], revision=1, round=2)

    assert store.superseded_revision_report_id(
        brief_id=second["id"], target_id=target["id"], revision=1
    ) is None


def test_no_superseded_report_on_revision_zero_or_a_silent_revision(
    project_root: Path,
) -> None:
    store = ensure_project(project_root)
    target = store.target_create(label="Fresh")
    b0 = _rev_brief(store, target["id"], revision=0, round=1)
    assert store.superseded_revision_report_id(
        brief_id=b0["id"], target_id=target["id"], revision=0
    ) is None

    # Revision 0 was reopened before it reported: nothing to point at.
    b1 = _rev_brief(store, target["id"], revision=1, round=1)
    assert store.superseded_revision_report_id(
        brief_id=b1["id"], target_id=target["id"], revision=1
    ) is None

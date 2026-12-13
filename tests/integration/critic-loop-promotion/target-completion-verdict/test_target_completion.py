"""The target-completion verdict: the Critic's judgment on the whole work.

Every product can pass while the work as a whole does not achieve what the
target commissioned — the results each right and together showing nothing the
target set out to show, or a deliverable simply absent — and a round that
produced no products left the gate nothing to adjudicate at all. One verdict on
the target completion closes both.

Driven through the real MCP surface against a real store, because the claims are
about what the tools do to the record: what the worklist serves, what
``comm.judge_target_completion`` accepts, and what the gate reads back.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.mcp import comm_tools
from openphysics.service import BackendService, _card_ref
from openphysics.store import ensure_project
from openphysics.store.product_judgments import TARGET_COMPLETION_REF

from tests.conftest import compose_staffing


CRITIC = "writer-critic"
AUTHOR = "writer"
DELIVERABLES = ["a section showing the counting argument"]


def _backend(project_root: Path, author: str = AUTHOR) -> BackendService:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, author)
    return backend


def _target(backend: BackendService, label: str = "Counting argument") -> dict:
    return backend.store.target_create(label=label, deliverables=list(DELIVERABLES))


def _inflight(backend: BackendService, target: dict) -> None:
    """Put the target where ``on_subagent_stop`` can act on it.

    ``ready -> queued -> inflight`` is daemon-owned (it is decided on the brief
    write and the subagent stop), so a test that drives the stop directly sets
    the state it is testing the exit from.
    """
    with backend.store._write_transaction() as conn:
        conn.execute(
            "UPDATE targets SET state = 'inflight' WHERE id = ?", (target["id"],)
        )


def _brief(
    backend: BackendService,
    target: dict,
    *,
    role_set: str,
    round_: int,
    **payload_extra,
) -> dict:
    return backend.store.upsert_communication(
        kind="brief",
        role_set=role_set,
        target_id=target["id"],
        revision=target["revision"],
        round=round_,
        payload={
            "success_criteria": ["drafted the section"],
            "failure_modes": ["DO NOT overstate a source"],
            "write_up_directory": "write-up",
            **payload_extra,
        },
    )


def _covering(backend: BackendService, brief_id: str, **extra) -> dict:
    payload = backend.store.get_communication(brief_id)["payload"]
    return {
        "summary": "round done",
        "success_criteria": [
            {"text": text, "checked": True}
            for text in payload.get("resolved_success_criteria")
            or ["drafted the section"]
        ],
        "failure_modes": [
            {"text": text, "checked": True}
            for text in payload.get("resolved_failure_modes")
            or ["I DID NOT overstate a source"]
        ],
        **extra,
    }


def _write(project_root: Path, relative: str, body: str) -> Path:
    path = project_root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def _author_round(
    backend: BackendService,
    project_root: Path,
    target: dict,
    *,
    round_: int,
    sections: dict[str, str],
    session: str = "author",
) -> dict:
    brief = _brief(backend, target, role_set=AUTHOR, round_=round_)
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id=session)
    for relative, body in sections.items():
        _write(project_root, relative, body)
    comm_tools.write_report(
        backend, payload=_covering(backend, brief["id"]), subagent_session_id=session
    )
    return brief


def _critic_brief(
    backend: BackendService,
    target: dict,
    *,
    round_: int,
    session: str = "critic",
    **payload_extra,
) -> dict:
    brief = _brief(
        backend, target, role_set=CRITIC, round_=round_, **payload_extra
    )
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id=session)
    return brief


def _rows(backend: BackendService, target: dict, critic: str = CRITIC) -> dict:
    return {
        row["ref"]: row
        for row in backend._open_product_approval_rows(target["id"], critic)
    }


def _completion_hash(backend: BackendService, target: dict, critic: str = CRITIC) -> str:
    return _rows(backend, target, critic)[TARGET_COMPLETION_REF]["hash"]


def _judge_sections(
    backend: BackendService, target: dict, *, session: str, verdict: str = "NOISSUE"
) -> None:
    for ref, row in _rows(backend, target).items():
        if row["kind"] != "file":
            continue
        comm_tools.judge_file(
            backend,
            path=ref,
            hash=row["hash"],
            verdict=verdict,
            feedback="traces to the verified graph",
            subagent_session_id=session,
        )


# ---- the product itself ---------------------------------------------------


def test_the_target_completion_is_a_product_of_every_revision(
    project_root: Path,
) -> None:
    """Always present, so an empty round has something to adjudicate."""
    backend = _backend(project_root)
    target = _target(backend)

    row = _rows(backend, target)[TARGET_COMPLETION_REF]

    assert row["kind"] == "target_completion"
    assert row["judged"] is False
    assert backend.unapproved_products(target["id"], CRITIC) == [
        TARGET_COMPLETION_REF
    ]


def test_the_verdict_with_the_served_hash_records_a_counting_judgment(
    project_root: Path,
) -> None:
    """The success path: the worklist serves the hash, the Critic passes it back."""
    backend = _backend(project_root)
    target = _target(backend)
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "the counting argument"},
    )
    critic = _critic_brief(backend, target, round_=0)
    _judge_sections(backend, target, session="critic")

    text = comm_tools.judge_target_completion(
        backend,
        hash=_completion_hash(backend, target),
        verdict="NOISSUE",
        feedback="the section shows the counting argument the deliverable asks for",
        subagent_session_id="critic",
    )

    assert "Judged target completion" in text
    assert "Counting argument" in text
    # A verdict counts once its round is closed, like any other.
    comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )
    row = _rows(backend, target)[TARGET_COMPLETION_REF]
    assert (row["counts"], row["approved"]) == (True, True)
    assert backend.unapproved_products(target["id"], CRITIC) == []


@pytest.mark.parametrize("what_moved", ["edited", "added", "deliverables"])
def test_the_verdict_is_refused_once_the_work_has_moved(
    project_root: Path, what_moved: str
) -> None:
    """The hash covers the deliverables and every product's content, so the
    verdict cast against the old work never lands against the new."""
    backend = _backend(project_root)
    target = _target(backend)
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "the counting argument"},
    )
    _critic_brief(backend, target, round_=0)
    stale = _completion_hash(backend, target)

    if what_moved == "edited":
        _write(project_root, "write-up/section-1.md", "a different claim entirely")
    elif what_moved == "added":
        _author_round(
            backend, project_root, target, round_=1,
            sections={"write-up/section-2.md": "a second section"},
            session="author-1",
        )
    else:
        backend.store.target_update(
            target["id"], actor="human",
            deliverables=[*DELIVERABLES, "and a numerical cross-check"],
        )

    text = comm_tools.judge_target_completion(
        backend, hash=stale, verdict="NOISSUE", feedback="ok",
        subagent_session_id="critic",
    )

    assert "changed after you read it" in text
    assert TARGET_COMPLETION_REF in text


def test_the_tool_refuses_a_dispatch_with_no_target(project_root: Path) -> None:
    backend = _backend(project_root)
    brief = backend.store.upsert_communication(
        kind="brief",
        role_set=CRITIC,
        target_id=None,
        revision=None,
        round=None,
        payload={"success_criteria": [], "failure_modes": []},
    )
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="critic")

    assert "needs a target-bound critic brief" in comm_tools.judge_target_completion(
        backend, hash="whatever", verdict="NOISSUE", feedback="ok",
        subagent_session_id="critic",
    )


# ---- the gate -------------------------------------------------------------


def _drive_stop(backend: BackendService, target: dict, brief: dict) -> dict:
    return backend.on_subagent_stop(brief_id=brief["id"])


def test_every_product_passing_with_a_failing_verdict_leaves_the_target_inflight(
    project_root: Path,
) -> None:
    """The case the verdict exists for: each result right, the work as a whole
    not achieving what the target commissioned."""
    backend = _backend(project_root)
    target = _target(backend)
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "the result, stated"},
    )
    critic = _critic_brief(backend, target, round_=0)
    _judge_sections(backend, target, session="critic")
    comm_tools.judge_target_completion(
        backend, hash=_completion_hash(backend, target), verdict="SERIOUS",
        feedback="the section states the result but never shows the counting argument",
        subagent_session_id="critic",
    )
    comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )
    _inflight(backend, target)

    outcome = _drive_stop(backend, target, critic)

    assert outcome["transitioned"] is False
    assert TARGET_COMPLETION_REF in outcome["reason"]
    assert backend.store.target_get(target["id"])["state"] == "inflight"


def test_a_target_with_no_products_and_a_failing_verdict_stays_inflight(
    project_root: Path,
) -> None:
    """Zero products is no longer a residual: the Critic adjudicates the empty
    round, and a Critic seeing nothing produced fails it."""
    backend = _backend(project_root)
    target = _target(backend)
    author = _brief(backend, target, role_set=AUTHOR, round_=0)
    comm_tools.get_brief(backend, brief_id=author["id"], subagent_session_id="author")
    comm_tools.write_report(
        backend, payload=_covering(backend, author["id"]),
        subagent_session_id="author",
    )
    critic = _critic_brief(backend, target, round_=0)
    comm_tools.judge_target_completion(
        backend, hash=_completion_hash(backend, target), verdict="FATAL",
        feedback="the round produced nothing; no deliverable is met",
        subagent_session_id="critic",
    )
    comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )
    _inflight(backend, target)

    outcome = _drive_stop(backend, target, critic)

    assert outcome["transitioned"] is False
    assert backend.store.target_get(target["id"])["state"] == "inflight"


def test_a_target_with_no_products_and_a_passing_verdict_completes(
    project_root: Path,
) -> None:
    """The same empty round, adjudicated the other way: the Critic says the
    deliverables are met and the target completes on that verdict, not on the
    absence of anything to object to."""
    backend = _backend(project_root)
    target = _target(backend)
    author = _brief(backend, target, role_set=AUTHOR, round_=0)
    comm_tools.get_brief(backend, brief_id=author["id"], subagent_session_id="author")
    comm_tools.write_report(
        backend, payload=_covering(backend, author["id"]),
        subagent_session_id="author",
    )
    critic = _critic_brief(backend, target, round_=0)
    comm_tools.judge_target_completion(
        backend, hash=_completion_hash(backend, target), verdict="NOISSUE",
        feedback="the deliverable was already in the graph; nothing was needed",
        subagent_session_id="critic",
    )
    comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )
    _inflight(backend, target)

    outcome = _drive_stop(backend, target, critic)

    assert outcome["transitioned"] is True
    assert backend.store.target_get(target["id"])["state"] == "completed"


# ---- the refusal and exhaustion -------------------------------------------


def test_a_complete_critic_report_is_refused_without_the_verdict(
    project_root: Path,
) -> None:
    backend = _backend(project_root)
    target = _target(backend)
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "the counting argument"},
    )
    critic = _critic_brief(backend, target, round_=0)
    _judge_sections(backend, target, session="critic")

    text = comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )

    assert "does not complete the target" in text
    assert TARGET_COMPLETION_REF in text


def test_the_budgets_last_round_is_exempt_and_exhaustion_names_it(
    project_root: Path,
) -> None:
    """The refusal must not trap the last round: the report lands and the loop
    exhausts, naming the target completion among the stuck set."""
    backend = _backend(project_root)
    target = _target(backend)
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "the counting argument"},
    )
    backend.set_config(values={"workflow.max_rounds": 1}, actor="human")
    critic = _critic_brief(backend, target, round_=0)
    _judge_sections(backend, target, session="critic")

    text = comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )

    assert "Report written" in text
    report = next(
        row["payload"]
        for row in backend.store.list_communications(kind="report")
        if row["role_set"] == CRITIC
    )
    assert report["blocked"] is True
    # The note reaches a human through ``recent_blockers`` and the dashboard, so
    # it names the target completion the way the attention card does.
    assert _card_ref(TARGET_COMPLETION_REF) in report["blocked_on"]


def _critic_report(backend: BackendService) -> dict:
    return next(
        row["payload"]
        for row in backend.store.list_communications(kind="report")
        if row["role_set"] == CRITIC
    )


def test_with_review_off_a_critics_round_is_never_the_budgets_last(
    project_root: Path,
) -> None:
    """At ``workflow.max_rounds`` 0 a Critic can still be briefed: its complete
    report is held to the refusal of unjudged products, and a failing round is
    not marked exhausted."""
    backend = _backend(project_root)
    backend.set_config(values={"workflow.max_rounds": 0}, actor="human")
    target = _target(backend)
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "the counting argument"},
    )
    critic = _critic_brief(backend, target, round_=0)

    refused = comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )
    assert "does not complete the target" in refused

    _judge_sections(backend, target, session="critic", verdict="SERIOUS")
    comm_tools.judge_target_completion(
        backend, hash=_completion_hash(backend, target), verdict="SERIOUS",
        feedback="the argument does not close", subagent_session_id="critic",
    )
    text = comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )

    assert "Report written" in text
    report = _critic_report(backend)
    assert not report.get("blocked")
    assert "Round cap reached" not in str(report.get("blocked_on") or "")


def test_the_project_budget_governs_a_brief_carrying_its_own_max_rounds(
    project_root: Path,
) -> None:
    """The project's budget governs: a brief carrying ``max_rounds: 1`` under
    the setting at 4 is not the budget's last round at round 0."""
    backend = _backend(project_root)
    target = _target(backend)
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "the counting argument"},
    )
    critic = _critic_brief(backend, target, round_=0, max_rounds=1)
    _judge_sections(backend, target, session="critic")

    text = comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )

    assert "does not complete the target" in text
    assert backend.store.get_communication(critic["id"])["payload"]["max_rounds"] == 1


# ---- the worklist and the Author's block ----------------------------------


def test_the_worklist_splits_into_what_to_judge_and_what_stands(
    project_root: Path,
) -> None:
    backend = _backend(project_root)
    target = _target(backend)
    _author_round(
        backend, project_root, target, round_=0,
        sections={
            "write-up/section-1.md": "the counting argument",
            "write-up/section-2.md": "the cross-check",
        },
    )
    critic = _critic_brief(backend, target, round_=0)
    row = _rows(backend, target)["write-up/section-1.md"]
    comm_tools.judge_file(
        backend, path="write-up/section-1.md", hash=row["hash"],
        verdict="NOISSUE", feedback="fine", subagent_session_id="critic",
    )
    comm_tools.write_report(
        backend,
        payload=_covering(
            backend, critic["id"], blocked=True, blocked_on="section 2 unread"
        ),
        subagent_session_id="critic",
    )

    text = comm_tools.get_brief(
        backend,
        brief_id=_critic_brief(
            backend, target, round_=1, session="critic-1"
        )["id"],
        subagent_session_id="critic-1",
    )

    assert "Products to judge this round" in text
    assert "Standing (" in text
    # The judged section carries forward; the unjudged one and the target
    # completion are this round's obligation.
    to_judge, standing = text.split("Standing (")
    assert "write-up/section-2.md" in to_judge
    assert TARGET_COMPLETION_REF in to_judge
    assert "write-up/section-1.md" in standing


def test_a_lapsed_verdict_names_what_moved_in_the_work(project_root: Path) -> None:
    """The Critic re-judging the whole work is told which products moved and
    which refs entered the set, so it looks at what changed rather than
    re-reading everything."""
    backend = _backend(project_root)
    target = _target(backend)
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "the result, stated"},
    )
    critic = _critic_brief(backend, target, round_=0)
    _judge_sections(backend, target, session="critic")
    comm_tools.judge_target_completion(
        backend, hash=_completion_hash(backend, target), verdict="WARNING",
        feedback="the counting argument is not shown",
        subagent_session_id="critic",
    )
    comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )

    _author_round(
        backend, project_root, target, round_=1,
        sections={
            "write-up/section-1.md": "the result, now with the counting argument",
            "write-up/section-2.md": "the cross-check",
        },
        session="author-1",
    )

    text = comm_tools.get_brief(
        backend,
        brief_id=_critic_brief(
            backend, target, round_=1, session="critic-1"
        )["id"],
        subagent_session_id="critic-1",
    )

    line = next(
        row for row in text.splitlines() if row.strip().startswith(TARGET_COMPLETION_REF)
    )
    assert "WARNING (round 0) — changed since:" in line
    assert "write-up/section-1.md" in line
    assert "added write-up/section-2.md" in line


def test_a_ref_that_left_the_set_is_named_once(project_root: Path) -> None:
    """A deleted file moved the work by leaving it, so the detail names it under
    `removed` and not also among the products whose content changed."""
    backend = _backend(project_root)
    target = _target(backend)
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "the result, stated"},
    )
    critic = _critic_brief(backend, target, round_=0)
    _judge_sections(backend, target, session="critic")
    comm_tools.judge_target_completion(
        backend, hash=_completion_hash(backend, target), verdict="WARNING",
        feedback="the counting argument is not shown",
        subagent_session_id="critic",
    )
    comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )

    (project_root / "write-up/section-1.md").unlink()
    _author_round(
        backend, project_root, target, round_=1,
        sections={"write-up/section-2.md": "the cross-check"},
        session="author-1",
    )

    text = comm_tools.get_brief(
        backend,
        brief_id=_critic_brief(
            backend, target, round_=1, session="critic-1"
        )["id"],
        subagent_session_id="critic-1",
    )

    line = next(
        row for row in text.splitlines() if row.strip().startswith(TARGET_COMPLETION_REF)
    )
    assert "removed write-up/section-1.md" in line
    assert line.count("write-up/section-1.md") == 1
    assert "added write-up/section-2.md" in line


def test_the_author_reads_the_standing_target_completion_verdict(
    project_root: Path,
) -> None:
    """A failing whole-work verdict with every product passing is what asks for
    another author round, so the Author is handed it with its brief."""
    backend = _backend(project_root)
    target = _target(backend)
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "the result, stated"},
    )
    critic = _critic_brief(backend, target, round_=0)
    _judge_sections(backend, target, session="critic")
    comm_tools.judge_target_completion(
        backend, hash=_completion_hash(backend, target), verdict="WARNING",
        feedback="the section states the result but never shows the counting argument",
        subagent_session_id="critic",
    )
    comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )

    next_round = _brief(backend, target, role_set=AUTHOR, round_=1)
    text = comm_tools.get_brief(
        backend, brief_id=next_round["id"], subagent_session_id="author-1"
    )

    assert "Target completion — the Critic's verdict on whether the work" in text
    assert f"  WARNING ({CRITIC}, round 0) — " in text
    assert "never shows the counting argument" in text

    _write(project_root, "write-up/section-1.md", "now with the counting argument")
    lapsed = comm_tools.get_brief(
        backend,
        brief_id=_brief(backend, target, role_set=AUTHOR, round_=2)["id"],
        subagent_session_id="author-2",
    )
    assert "lapsed — the work changed since" in lapsed
    # The feedback survives the lapse: a round of work is what lapses the
    # verdict, and that is the round the Author is repairing from.
    assert "never shows the counting argument" in lapsed


# ---- what a critic's own round does not contribute ------------------------


def test_a_critics_hook_recorded_file_is_not_a_product(project_root: Path) -> None:
    """A critic's writes are a mandate violation, recorded as audit and never as
    products: its report is stamped `carries_products: false`."""
    backend = _backend(project_root)
    target = _target(backend)
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "the counting argument"},
    )
    critic = _critic_brief(backend, target, round_=0)
    _write(project_root, "write-up/section-9.md", "the critic wrote this")
    backend.store.record_session_artifact(
        subagent_session_id="critic",
        artifact_kind="file",
        artifact_ref="write-up/section-9.md",
    )
    _judge_sections(backend, target, session="critic")
    comm_tools.judge_target_completion(
        backend, hash=_completion_hash(backend, target), verdict="NOISSUE",
        feedback="the deliverable is met", subagent_session_id="critic",
    )
    comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )

    reports = {
        row["role_set"]: row["payload"]
        for row in backend.store.list_communications(kind="report")
    }
    assert reports[CRITIC]["carries_products"] is False
    # Recorded as audit on the critic's own report...
    assert "write-up/section-9.md" in {
        entry["ref"]
        for entry in reports[CRITIC]["artifacts"]
        if entry["kind"] == "file"
    }
    # ...and not a product.
    assert "write-up/section-9.md" not in _rows(backend, target)


def test_a_critics_report_runs_no_directory_scan(project_root: Path) -> None:
    """A human's file landing under write-up/ during a critic round is a product
    only once an author's round records it."""
    backend = _backend(project_root)
    target = _target(backend)
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "the counting argument"},
    )
    critic = _critic_brief(backend, target, round_=0)
    _write(project_root, "write-up/dropped-in.md", "a human put this here")
    _judge_sections(backend, target, session="critic")
    comm_tools.judge_target_completion(
        backend, hash=_completion_hash(backend, target), verdict="NOISSUE",
        feedback="met", subagent_session_id="critic",
    )
    comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )

    critic_report = next(
        row["payload"]
        for row in backend.store.list_communications(kind="report")
        if row["role_set"] == CRITIC
    )
    assert [
        entry for entry in critic_report["artifacts"] if entry["kind"] == "file"
    ] == []
    assert "write-up/dropped-in.md" not in _rows(backend, target)


# ---- curation, and the lapsed-approval card -------------------------------


CALC_CRITIC = "calculator-critic"
NODE_FIELDS = {
    "description": "the promoted claim",
    "content": "I(s) = ...",
    "dependencies": [],
    "variables_introduced": [],
    "variables_used": [],
    "assumptions": [],
}


def test_curation_on_a_completed_target_lapses_nothing(project_root: Path) -> None:
    """Promotion moves work into the graph without changing it, so neither the
    prenode's approval nor the whole-work verdict lapses, and no card is raised."""
    backend = _backend(project_root, author="calculator")
    target = _target(backend, label="Curated loop")
    brief = _brief(backend, target, role_set="calculator", round_=0)
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="author")
    draft = backend.store.store_prenode(
        label_stem="s_channel",
        description="the s-channel loop integral",
        content="I(s) at one loop",
        target=target["id"],
        revision=target["revision"],
    )
    handle = draft.draft.draft_handle
    comm_tools.write_report(
        backend, payload=_covering(backend, brief["id"]),
        subagent_session_id="author",
    )
    critic = _brief(backend, target, role_set=CALC_CRITIC, round_=0)
    comm_tools.get_brief(backend, brief_id=critic["id"], subagent_session_id="critic")
    comm_tools.judge_prenode(
        backend, label=handle,
        hash=_rows(backend, target, CALC_CRITIC)[handle]["hash"],
        verdict="NOISSUE", feedback="re-derived independently",
        subagent_session_id="critic",
    )
    comm_tools.judge_target_completion(
        backend, hash=_completion_hash(backend, target, CALC_CRITIC),
        verdict="NOISSUE", feedback="the deliverable is met",
        subagent_session_id="critic",
    )
    comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )
    _inflight(backend, target)
    assert backend.on_subagent_stop(brief_id=critic["id"])["transitioned"] is True

    backend.store.store_node(
        label="PROMOTED", draft_handle=handle, actor="human",
        override_review=True, **NODE_FIELDS,
    )
    backend.store.mark_draft_resolved(
        draft_handle=handle, resolution_state="resolved", note="curated"
    )

    rows = _rows(backend, target, CALC_CRITIC)
    assert rows[TARGET_COMPLETION_REF]["counts"] is True
    assert [
        item for item in backend.get_attention()["items"]
        if item["type"] == "approvals_lapsed"
    ] == []


def test_an_edit_on_a_completed_target_raises_one_card_naming_both(
    project_root: Path,
) -> None:
    """The product's own approval lapses and so does the whole work's; the card
    names both, truthfully."""
    backend = _backend(project_root)
    target = _target(backend, label="Edited after completion")
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "the counting argument"},
    )
    critic = _critic_brief(backend, target, round_=0)
    _judge_sections(backend, target, session="critic")
    comm_tools.judge_target_completion(
        backend, hash=_completion_hash(backend, target), verdict="NOISSUE",
        feedback="met", subagent_session_id="critic",
    )
    comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )
    _inflight(backend, target)
    assert backend.on_subagent_stop(brief_id=critic["id"])["transitioned"] is True

    _write(project_root, "write-up/section-1.md", "rewritten after the sign-off")

    (card,) = [
        item for item in backend.get_attention()["items"]
        if item["type"] == "approvals_lapsed"
    ]
    assert set(card["meta"]["refs"]) == {
        "write-up/section-1.md",
        TARGET_COMPLETION_REF,
    }
    assert "the work has changed since" in card["body"]
    # The card names the whole-work product in the reader's own words; the
    # machine ref stays on ``meta.refs``.
    assert _card_ref(TARGET_COMPLETION_REF) in card["body"]
    assert TARGET_COMPLETION_REF not in card["body"]


def test_a_deleted_product_with_a_failing_verdict_raises_no_approval_card(
    project_root: Path,
) -> None:
    """The card says the products were approved; a standing verdict that failed
    was never an approval, so its lapse is not one either."""
    backend = _backend(project_root)
    target = _target(backend, label="Withdrawn after a failure")
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "the counting argument"},
    )
    critic = _critic_brief(backend, target, round_=0)
    _judge_sections(backend, target, session="critic", verdict="SERIOUS")
    comm_tools.judge_target_completion(
        backend, hash=_completion_hash(backend, target), verdict="SERIOUS",
        feedback="the deliverable is not met", subagent_session_id="critic",
    )
    comm_tools.write_report(
        backend,
        payload=_covering(
            backend, critic["id"], blocked=True, blocked_on="the section overstates"
        ),
        subagent_session_id="critic",
    )
    with backend.store._write_transaction() as conn:
        conn.execute(
            "UPDATE targets SET state = 'blocked' WHERE id = ?", (target["id"],)
        )
    (project_root / "write-up" / "section-1.md").unlink()

    assert [
        item for item in backend.get_attention()["items"]
        if item["type"] == "approvals_lapsed"
    ] == []

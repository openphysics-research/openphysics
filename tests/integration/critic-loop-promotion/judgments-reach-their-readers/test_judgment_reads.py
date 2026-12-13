"""The read half: a Critic's verdict reaches the Author it is for.

The batch built the write half of a channel. Critics record verdicts on files,
code directories and the target completion, each with feedback and a suggested
diff — and the Author's brief served prenode verdicts only, the report no
longer carries per-product findings, and no tool read the ledger. A Writer loop
therefore burned rounds to exhaustion without learning what to fix.

Two surfaces close it: the Author's brief gains a file-product block carrying
the feedback and the diff in full, and `comm.get_judgments` serves the standing
rows to an author whose brief was compacted and to a main holding no brief at
all.

Driven through the real MCP surface against a real store, because the claims
are about what the tools serve.
"""

from __future__ import annotations

import itertools
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.mcp import comm_tools
from openphysics.service import BackendService
from openphysics.store import ensure_project, product_hash

from tests.conftest import compose_staffing


WRITER = "writer"
WRITER_CRITIC = "writer-critic"
CALCULATOR = "calculator"
CALCULATOR_CRITIC = "calculator-critic"
FEEDBACK = (
    "The section states the counting result but never shows the argument; "
    "the deliverable asks for the derivation."
)
DIFF = 'after "the boundary modes are counted by", add the derivation from S2.'


def _backend(project_root: Path, *roles: str) -> BackendService:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, *(roles or (WRITER,)))
    return backend


def _brief(backend: BackendService, target: dict, *, role_set: str, round_: int,
           **payload) -> dict:
    return backend.store.upsert_communication(
        kind="brief", role_set=role_set, target_id=target["id"],
        revision=target["revision"], round=round_,
        payload={
            "success_criteria": ["drafted the section"],
            "failure_modes": ["DO NOT overstate a source"],
            "write_up_directory": "write-up",
            **payload,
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


def _author_round(backend, project_root, target, *, round_, sections,
                  role_set=WRITER, session="author") -> dict:
    brief = _brief(backend, target, role_set=role_set, round_=round_)
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id=session)
    for relative, body in sections.items():
        _write(project_root, relative, body)
    comm_tools.write_report(
        backend, payload=_covering(backend, brief["id"]), subagent_session_id=session
    )
    return brief


def _critic_brief(backend, target, *, round_, role_set=WRITER_CRITIC,
                  session="critic") -> dict:
    brief = _brief(backend, target, role_set=role_set, round_=round_)
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id=session)
    return brief


def _store_main(backend: BackendService, session_id: str) -> None:
    """Store ``session_id`` as a main thread, as the identity hook does.

    The unbound branch of the prenode gate reads this and nothing else: an
    unbound caller the store does not hold as a main is a subagent that has not
    called `comm.get_brief` yet.
    """
    backend.store.bind_main_session_role(
        session_id=session_id, role_set="orchestrator"
    )


def _row(backend, target, ref, critic=WRITER_CRITIC) -> dict:
    for row in backend._open_product_approval_rows(target["id"], critic):
        if row["ref"] == ref:
            return row
    raise AssertionError(f"{ref} is not a product of {target['id']}")


def _close_critic_round(backend, brief, *, session="critic") -> None:
    comm_tools.write_report(
        backend,
        payload=_covering(backend, brief["id"], blocked=True,
                          blocked_on="findings stand"),
        subagent_session_id=session,
    )


def _judged_writer_loop(project_root: Path) -> tuple[BackendService, dict]:
    """A Writer round reviewed by its Critic: SERIOUS on the section, a
    failing whole-work verdict, both closed."""
    backend = _backend(project_root, WRITER)
    target = backend.store.target_create(
        label="Boundary mode counting", deliverables=["a section with the derivation"]
    )
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-3.md": "the counting result"},
    )
    critic = _critic_brief(backend, target, round_=0)
    comm_tools.judge_file(
        backend, path="write-up/section-3.md",
        hash=_row(backend, target, "write-up/section-3.md")["hash"],
        verdict="SERIOUS", feedback=FEEDBACK, suggested_diff=DIFF,
        subagent_session_id="critic",
    )
    comm_tools.judge_target_completion(
        backend, hash=_row(backend, target, "target-completion")["hash"],
        verdict="WARNING",
        feedback="The introduction promises a bound the sections do not deliver.",
        suggested_diff="Add a cross-check section under write-up/.",
        subagent_session_id="critic",
    )
    _close_critic_round(backend, critic)
    return backend, target


# ---- the Author's brief ---------------------------------------------------


def test_the_critics_verdict_on_a_section_reaches_the_writers_next_brief(
    project_root: Path,
) -> None:
    backend, target = _judged_writer_loop(project_root)

    brief = _brief(backend, target, role_set=WRITER, round_=1)
    rendered = comm_tools.get_brief(
        backend, brief_id=brief["id"], subagent_session_id="author-2"
    )

    assert "Your files (1)" in rendered
    assert "write-up/section-3.md" in rendered
    assert "SERIOUS (writer-critic, round 0)" in rendered
    assert FEEDBACK in rendered
    assert f"Suggested diff: {DIFF}" in rendered


def test_the_target_completions_diff_renders_in_the_authors_block(
    project_root: Path,
) -> None:
    backend, target = _judged_writer_loop(project_root)

    brief = _brief(backend, target, role_set=WRITER, round_=1)
    rendered = comm_tools.get_brief(
        backend, brief_id=brief["id"], subagent_session_id="author-2"
    )

    assert "Target completion" in rendered
    assert "Suggested diff: Add a cross-check section under write-up/." in rendered


def test_a_restaffed_loop_still_shows_the_verdict(project_root: Path) -> None:
    """The block reads the ledger, not the running staffing.

    `_critic_role_set_for_author` pairs the author's key against the currently
    composed staff and returns None once the loop is recomposed — which is
    exactly when the Author most needs the standing findings.
    """
    backend, target = _judged_writer_loop(project_root)
    compose_staffing(backend, "digester", WRITER)
    assert backend._critic_role_set_for_author(WRITER) is not None

    # Recompose the author into a joint role-set: its key no longer resolves a
    # critic, while the ledger still carries writer-critic's verdicts.
    backend.update_staff_setting([
        {"uid": "test-main", "slot": "main", "enabled": True, "roles": ["orchestrator"]},
        {"uid": "joint", "slot": "subagent", "enabled": True,
         "roles": ["digester", "writer"]},
    ])
    backend.compose_skills()
    assert backend._critic_role_set_for_author(WRITER) is None

    brief = _brief(backend, target, role_set=WRITER, round_=1)
    rendered = comm_tools.get_brief(
        backend, brief_id=brief["id"], subagent_session_id="author-3"
    )
    assert "SERIOUS (writer-critic, round 0)" in rendered
    assert FEEDBACK in rendered


# ---- comm.get_judgments ---------------------------------------------------


def test_comm_get_judgments_serves_the_verdict_in_full_to_its_author(
    project_root: Path,
) -> None:
    backend, target = _judged_writer_loop(project_root)
    brief = _brief(backend, target, role_set=WRITER, round_=1)
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="author-2")

    rendered = comm_tools.get_judgments(backend, subagent_session_id="author-2")

    assert 'Standing verdicts on "Boundary mode counting"' in rendered
    assert FEEDBACK in rendered
    assert DIFF in rendered
    assert "target-completion — WARNING (writer-critic, round 0" in rendered


def test_a_bound_session_cannot_read_another_target(project_root: Path) -> None:
    backend, target = _judged_writer_loop(project_root)
    other = backend.store.target_create(label="Something else")
    brief = _brief(backend, target, role_set=WRITER, round_=1)
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="author-2")

    with pytest.raises(ValidationError) as excinfo:
        comm_tools.get_judgments(
            backend, target_label=other["label"], subagent_session_id="author-2"
        )
    assert "a bound session reads its brief's target" in str(excinfo.value)
    # Naming its own target is fine.
    comm_tools.get_judgments(
        backend, target_label=target["label"], subagent_session_id="author-2"
    )


def test_a_main_reads_the_target_completions_feedback_by_id(
    project_root: Path,
) -> None:
    """The Orchestrator holds no brief; a blocked target's cause is here."""
    backend, target = _judged_writer_loop(project_root)
    _store_main(backend, "orchestrator-main")

    rendered = comm_tools.get_judgments(
        backend, target_label=target["id"], subagent_session_id="orchestrator-main"
    )

    assert "The introduction promises a bound the sections do not deliver." in rendered


def test_a_main_without_a_target_label_is_refused(project_root: Path) -> None:
    backend, _target = _judged_writer_loop(project_root)
    with pytest.raises(ValidationError) as excinfo:
        comm_tools.get_judgments(backend, subagent_session_id="orchestrator-main")
    assert "target_label is required outside a dispatch" in str(excinfo.value)


def test_a_ref_that_is_no_product_of_the_target_is_refused(
    project_root: Path,
) -> None:
    backend, target = _judged_writer_loop(project_root)
    with pytest.raises(ValidationError) as excinfo:
        comm_tools.get_judgments(
            backend, target_label=target["label"], ref="write-up/section-9.md",
            subagent_session_id="orchestrator-main",
        )
    assert "is no product of" in str(excinfo.value)


def test_ref_narrows_to_one_product(project_root: Path) -> None:
    backend, target = _judged_writer_loop(project_root)
    rendered = comm_tools.get_judgments(
        backend, target_label=target["label"], ref="write-up/section-3.md",
        subagent_session_id="orchestrator-main",
    )
    assert "write-up/section-3.md" in rendered
    assert "target-completion" not in rendered


# ---- the prenode scope (principles §3.5) ----------------------------------


def _prenode_and_file_target(project_root: Path) -> tuple[BackendService, dict]:
    """A target carrying both a judged prenode and a judged section.

    Two authors work it, so both a Writer (no prenode tool) and a Calculator
    (which holds one) can read the same ledger.
    """
    backend = _backend(project_root, WRITER, CALCULATOR)
    target = backend.store.target_create(
        label="Both kinds", deliverables=["a section and a result"]
    )
    brief = _brief(backend, target, role_set=CALCULATOR, round_=0)
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="calc")
    backend.store.store_prenode(
        label_stem="BOUNDARY_MODE_COUNT", description="the count",
        content="N = ...", target=target["id"], revision=target["revision"],
        role_set=CALCULATOR,
    )
    _write(project_root, "write-up/section-3.md", "the counting result")
    backend.store.record_session_artifact(
        subagent_session_id="calc", artifact_kind="file",
        artifact_ref="write-up/section-3.md",
    )
    comm_tools.write_report(
        backend, payload=_covering(backend, brief["id"]), subagent_session_id="calc"
    )
    critic = _critic_brief(
        backend, target, round_=0, role_set=CALCULATOR_CRITIC, session="calc-critic"
    )
    comm_tools.judge_prenode(
        backend, label="draft:BOUNDARY_MODE_COUNT",
        hash=_row(backend, target, "draft:BOUNDARY_MODE_COUNT",
                  critic=CALCULATOR_CRITIC)["hash"],
        verdict="SERIOUS", feedback="the count double-counts the zero mode",
        subagent_session_id="calc-critic",
    )
    comm_tools.judge_file(
        backend, path="write-up/section-3.md",
        hash=_row(backend, target, "write-up/section-3.md",
                  critic=CALCULATOR_CRITIC)["hash"],
        verdict="SERIOUS", feedback=FEEDBACK, suggested_diff=DIFF,
        subagent_session_id="calc-critic",
    )
    comm_tools.judge_target_completion(
        backend,
        hash=_row(backend, target, "target-completion",
                  critic=CALCULATOR_CRITIC)["hash"],
        verdict="NOISSUE", feedback="the deliverables are in reach",
        subagent_session_id="calc-critic",
    )
    _close_critic_round(backend, critic, session="calc-critic")
    return backend, target


def test_a_writer_gets_no_prenode_row_and_is_told_so(project_root: Path) -> None:
    backend, target = _prenode_and_file_target(project_root)
    brief = _brief(backend, target, role_set=WRITER, round_=1)
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="writer-1")

    rendered = comm_tools.get_judgments(backend, subagent_session_id="writer-1")

    assert "draft:BOUNDARY_MODE_COUNT" not in rendered
    assert "the count double-counts the zero mode" not in rendered
    assert "Prenode verdicts are not served to this role." in rendered
    assert "write-up/section-3.md" in rendered


def test_an_unbound_subagent_is_not_served_prenode_rows(
    project_root: Path,
) -> None:
    """Boundness is the test, not the shape of the session id.

    A subagent that reaches this tool before its `comm.get_brief` resolves no
    brief, and reading that as main-ness handed a Writer the prenode-quoting
    verdicts §3.5 keeps from it. The store holds no main row for this id, so
    the rows are withheld.
    """
    backend, _target = _prenode_and_file_target(project_root)
    assert backend.resolve_active_brief("writer-unbound") is None

    rendered = comm_tools.get_judgments(
        backend, target_label="Both kinds", subagent_session_id="writer-unbound"
    )

    assert "draft:BOUNDARY_MODE_COUNT" not in rendered
    assert "the count double-counts the zero mode" not in rendered
    assert "Prenode verdicts are not served to this role." in rendered
    assert "write-up/section-3.md" in rendered


def test_a_call_with_no_session_id_is_not_served_prenode_rows(
    project_root: Path,
) -> None:
    """No id, no binding, no main row: the fail-closed answer."""
    backend, _target = _prenode_and_file_target(project_root)

    rendered = comm_tools.get_judgments(backend, target_label="Both kinds")

    assert "draft:BOUNDARY_MODE_COUNT" not in rendered
    assert "Prenode verdicts are not served to this role." in rendered


def test_a_stored_main_reads_every_kind(project_root: Path) -> None:
    """The Orchestrator is a participant, and the store is where that is known."""
    backend, _target = _prenode_and_file_target(project_root)
    _store_main(backend, "main-thread")

    rendered = comm_tools.get_judgments(
        backend, target_label="Both kinds", subagent_session_id="main-thread"
    )

    assert "draft:BOUNDARY_MODE_COUNT" in rendered
    assert "the count double-counts the zero mode" in rendered
    assert "Prenode verdicts are not served to this role." not in rendered


def test_a_withheld_prenode_ref_is_refused_as_no_product(
    project_root: Path,
) -> None:
    """No existence side channel: naming a prenode ref a caller may not read
    reads exactly as naming one that does not exist."""
    backend, target = _prenode_and_file_target(project_root)
    brief = _brief(backend, target, role_set=WRITER, round_=1)
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="writer-1")

    with pytest.raises(ValidationError) as withheld:
        comm_tools.get_judgments(
            backend, ref="draft:BOUNDARY_MODE_COUNT",
            subagent_session_id="writer-1",
        )
    with pytest.raises(ValidationError) as absent:
        comm_tools.get_judgments(
            backend, ref="draft:NO_SUCH_PRENODE", subagent_session_id="writer-1"
        )
    assert "is no product of" in str(withheld.value)
    assert str(withheld.value).replace(
        "draft:BOUNDARY_MODE_COUNT", "draft:NO_SUCH_PRENODE"
    ) == str(absent.value)


def test_a_calculator_gets_the_prenode_rows(project_root: Path) -> None:
    backend, target = _prenode_and_file_target(project_root)
    brief = _brief(backend, target, role_set=CALCULATOR, round_=1)
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="calc-2")

    rendered = comm_tools.get_judgments(backend, subagent_session_id="calc-2")

    assert "draft:BOUNDARY_MODE_COUNT" in rendered
    assert "the count double-counts the zero mode" in rendered
    assert "Prenode verdicts are not served to this role." not in rendered


# ---- the write-time ownership check ---------------------------------------


def test_judge_prenode_refuses_a_handle_of_another_target(
    project_root: Path,
) -> None:
    backend, target = _prenode_and_file_target(project_root)
    other = backend.store.target_create(label="A different commitment")
    foreign = _brief(backend, other, role_set=CALCULATOR_CRITIC, round_=0)
    comm_tools.get_brief(backend, brief_id=foreign["id"], subagent_session_id="foreign")

    text = comm_tools.judge_prenode(
        backend, label="draft:BOUNDARY_MODE_COUNT", hash="whatever",
        verdict="NOISSUE", feedback="from the wrong brief",
        subagent_session_id="foreign",
    )
    assert "belongs to \"Both kinds\", not this brief's target" in text


# ---- the Calculator-Critic judges files -----------------------------------


def _inflight(backend: BackendService, target: dict) -> None:
    """Put the target where ``on_subagent_stop`` can act on it."""
    with backend.store._write_transaction() as conn:
        conn.execute(
            "UPDATE targets SET state = 'inflight' WHERE id = ?", (target["id"],)
        )


def test_a_calculators_stray_write_up_file_is_judged_and_the_loop_completes(
    project_root: Path,
) -> None:
    """The location table decides what is a product, not the role.

    A Calculator that writes under `write-up/` has produced a product, and
    without `tool_group.file_judge` its Critic could not clear it — every
    complete report refused until the budget's last round.
    """
    backend = _backend(project_root, CALCULATOR)
    target = backend.store.target_create(
        label="A stray section", deliverables=["the result"]
    )
    brief = _brief(backend, target, role_set=CALCULATOR, round_=0)
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="calc")
    _write(project_root, "write-up/stray.md", "a note the Calculator left")
    backend.store.record_session_artifact(
        subagent_session_id="calc", artifact_kind="file",
        artifact_ref="write-up/stray.md",
    )
    comm_tools.write_report(
        backend, payload=_covering(backend, brief["id"]), subagent_session_id="calc"
    )

    critic = _critic_brief(
        backend, target, round_=0, role_set=CALCULATOR_CRITIC, session="calc-critic"
    )
    grant = backend.role_set_tool_grant(CALCULATOR_CRITIC)
    assert grant is not None and "comm.judge_file" in grant
    comm_tools.judge_file(
        backend, path="write-up/stray.md",
        hash=_row(backend, target, "write-up/stray.md",
                  critic=CALCULATOR_CRITIC)["hash"],
        verdict="NOISSUE", feedback="no deliverable rests on it; it is a note",
        subagent_session_id="calc-critic",
    )
    comm_tools.judge_target_completion(
        backend,
        hash=_row(backend, target, "target-completion",
                  critic=CALCULATOR_CRITIC)["hash"],
        verdict="NOISSUE", feedback="the deliverable is met",
        subagent_session_id="calc-critic",
    )
    comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="calc-critic",
    )
    _inflight(backend, target)

    outcome = backend.on_subagent_stop(brief_id=critic["id"])

    assert outcome["transitioned"] is True
    assert backend.store.target_get(target["id"])["state"] == "completed"


# ---- the lapsed-approval card sees the filesystem --------------------------


def _completed_writer_target(project_root: Path) -> tuple[BackendService, dict]:
    """A Writer target completed on a passing verdict for its one section."""
    backend = _backend(project_root, WRITER)
    target = backend.store.target_create(
        label="Finished work", deliverables=["a section"]
    )
    _author_round(
        backend, project_root, target, round_=0,
        sections={"write-up/section-1.md": "the argument, in full"},
    )
    critic = _critic_brief(backend, target, round_=0)
    comm_tools.judge_file(
        backend, path="write-up/section-1.md",
        hash=_row(backend, target, "write-up/section-1.md")["hash"],
        verdict="NOISSUE", feedback="the argument holds",
        subagent_session_id="critic",
    )
    comm_tools.judge_target_completion(
        backend, hash=_row(backend, target, "target-completion")["hash"],
        verdict="NOISSUE", feedback="the deliverable is met",
        subagent_session_id="critic",
    )
    comm_tools.write_report(
        backend, payload=_covering(backend, critic["id"]),
        subagent_session_id="critic",
    )
    _inflight(backend, target)
    assert backend.on_subagent_stop(brief_id=critic["id"])["transitioned"] is True
    return backend, target


def test_a_hand_edit_to_a_completed_targets_file_raises_the_card(
    project_root: Path,
) -> None:
    """The card's promise — "the researcher finds out here" — becomes true.

    The attention cache key read store revisions and nothing on disk, so an
    edit a human made to a completed target's judged section raised no card
    until some unrelated channel happened to move.
    """
    backend, _ = _completed_writer_target(project_root)

    def _lapsed_ids() -> set[str]:
        return {
            item["id"]
            for item in backend.get_attention()["items"]
            if item["type"] == "approvals_lapsed"
        }

    assert _lapsed_ids() == set()
    before = backend._attention_cache_key()

    _write(project_root, "write-up/section-1.md", "the argument, rewritten by hand")

    assert backend._attention_cache_key() != before
    raised = _lapsed_ids()
    assert len(raised) == 1
    (item,) = [
        item
        for item in backend.get_attention()["items"]
        if item["type"] == "approvals_lapsed"
    ]
    assert "write-up/section-1.md" in item["body"]


def test_concurrent_attention_derivations_take_the_memo_one_at_a_time(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each open editor window derives attention on its own thread, and the
    per-product memo is read, filled and pruned with no lock of its own: two
    passes over it at once raised `dictionary changed size during iteration`.
    A second derivation waits for the first."""
    backend, _ = _completed_writer_target(project_root)
    _write(project_root, "write-up/section-1.md", "the argument, rewritten by hand")

    real = product_hash.memoized_by_stat
    passes = itertools.count()
    first_inside = threading.Event()
    second_inside = threading.Event()
    guard = threading.Lock()
    inside = 0
    most = 0

    @contextmanager
    def watched(memo):
        nonlocal inside, most
        order = next(passes)
        with real(memo):
            with guard:
                inside += 1
                most = max(most, inside)
            if order == 0:
                first_inside.set()
                # Hold the first pass open while the second tries to start. With
                # the passes serialized the second cannot get in, so this wait
                # runs out its full second on every passing run.
                second_inside.wait(timeout=1.0)
            else:
                second_inside.set()
            try:
                yield
            finally:
                with guard:
                    inside -= 1

    monkeypatch.setattr(product_hash, "memoized_by_stat", watched)
    results: list[list[dict]] = []

    def derive() -> None:
        results.append(backend._lapsed_approval_targets())

    first = threading.Thread(target=derive)
    first.start()
    assert first_inside.wait(timeout=10)
    second = threading.Thread(target=derive)
    second.start()
    first.join(timeout=30)
    second.join(timeout=30)

    assert most == 1
    assert len(results) == 2
    assert [card["item_id"] for card in results[0]] == [
        card["item_id"] for card in results[1]
    ]
    assert len(results[0]) == 1

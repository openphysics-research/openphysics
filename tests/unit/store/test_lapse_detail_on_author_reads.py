"""``latest_closed_judgments(lapse_detail=True)`` names what moved since a
verdict that no longer counts, as the Critic's worklist names it.

The author's reads include the round brief and the standalone prenode tools.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import openphysics.formatting as formatting
from openphysics.mcp import comm_tools
from openphysics.service import BackendService
from openphysics.store import ensure_project

CRITIC = "calculator-critic"


def _emit(store, target, stem: str, content: str, *dependencies: str) -> str:
    result = store.store_prenode(
        label_stem=stem,
        description=f"{stem} description",
        content=content,
        dependencies=list(dependencies),
        target=target["id"],
        revision=target["revision"],
        role_set="calculator",
    )
    return result.draft.draft_handle


def _judge_and_close(store, target, handle: str, *, round: int = 1) -> None:
    store.judge_product(
        product_kind="prenode",
        product_ref=handle,
        hash=store.prenode_live_hash(handle),
        critic_role_set=CRITIC,
        verdict="NOISSUE",
        feedback="checked",
        round=round,
        target_id=target["id"],
        revision=target["revision"],
    )
    report = store.upsert_communication(
        kind="report",
        role_set=CRITIC,
        target_id=target["id"],
        revision=target["revision"],
        round=round,
        payload={"summary": f"round {round} closed"},
    )
    store.close_round_judgments(
        critic_role_set=CRITIC,
        round=round,
        target_id=target["id"],
        revision=target["revision"],
        report_id=report["id"],
    )


def _seed(project_root: Path):
    store = ensure_project(project_root)
    target = store.target_create(label="Lapse detail fixture")
    upstream = _emit(store, target, "upstream", "U at LO")
    handle = _emit(store, target, "dependent", "D from U", upstream)
    _judge_and_close(store, target, handle)
    return store, target, upstream, handle


def _row(store, handle: str, **kwargs) -> dict:
    (row,) = store.latest_closed_judgments([handle], **kwargs)[handle]
    return row


def test_a_moved_dependency_is_named(project_root: Path) -> None:
    store, target, upstream, handle = _seed(project_root)
    _emit(store, target, "upstream", "U at NLO")

    row = _row(store, handle, lapse_detail=True)
    assert row["counts"] is False
    assert row["changed_since"] == [f"dependency {upstream}"]


def test_the_prenodes_own_change_names_the_field(project_root: Path) -> None:
    store, target, upstream, handle = _seed(project_root)
    _emit(store, target, "dependent", "D from U, corrected", upstream)

    assert _row(store, handle, lapse_detail=True)["changed_since"] == ["content"]


def test_a_verdict_that_counts_carries_no_list(project_root: Path) -> None:
    store, _target, _upstream, handle = _seed(project_root)
    row = _row(store, handle, lapse_detail=True)
    assert row["counts"] is True
    assert "changed_since" not in row


def test_without_the_parameter_a_lapsed_row_is_as_it_was(project_root: Path) -> None:
    store, target, _upstream, handle = _seed(project_root)
    _emit(store, target, "upstream", "U at NLO")
    row = _row(store, handle)
    assert row["counts"] is False
    assert "changed_since" not in row


def test_the_list_is_the_one_the_critics_worklist_names(project_root: Path) -> None:
    store, target, upstream, handle = _seed(project_root)
    _emit(store, target, "upstream", "U at NLO")
    _emit(store, target, "dependent", "D from U, corrected", upstream)

    row = _row(store, handle, lapse_detail=True)
    worklist = store.product_lapse_detail(
        target_id=target["id"],
        critic_role_set=CRITIC,
        revision=target["revision"],
        ref=handle,
        kind="prenode",
        node_id=row["node_id"],
        standing=row,
    )
    assert row["changed_since"] == worklist == ["content", f"dependency {upstream}"]


def test_the_brief_marks_a_lapsed_verdict_and_names_the_moved_dependency(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, target, upstream, handle = _seed(project_root)
    _emit(store, target, "upstream", "U at NLO")
    brief = store.upsert_communication(
        kind="brief",
        role_set="calculator",
        target_id=target["id"],
        revision=target["revision"],
        round=2,
        payload={"success_criteria": ["x"], "failure_modes": ["DO NOT y"]},
    )
    served: list[dict] = []
    render = formatting.format_comm_get_brief

    def spy(result, *args, **kwargs):
        served.append(result)
        return render(result, *args, **kwargs)

    monkeypatch.setattr(formatting, "format_comm_get_brief", spy)
    backend = BackendService(project_root, process="mcp")
    text = comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="agent-A")

    (result,) = served
    assert handle in [record.draft_handle for record in result["open_prenodes"]]
    (row,) = result["worklist_judgments"][handle]
    assert row["counts"] is False
    assert f"lapsed (calculator-critic r1): NOISSUE — changed since: dependency {upstream}" in text
    assert row["changed_since"] == [f"dependency {upstream}"]
    assert "feedback: checked" in text


def _record_file(store, project_root, loop, role):
    from openphysics.store import product_hash

    ref = "write-up/result.md"
    file = project_root / ref
    file.parent.mkdir(exist_ok=True)
    file.write_text("first draft", encoding="utf-8")
    digest = product_hash.file_hash(file)
    store.upsert_communication(
        kind="report", role_set=role, round=0, **loop,
        payload={"artifacts": [{"kind": "file", "ref": ref, "hash": digest}]},
    )
    return ref, file, digest


def _close_verdict(store, loop, *, critic, kind, ref, digest, round, verdict):
    store.judge_product(
        product_kind=kind, product_ref=ref, hash=digest, critic_role_set=critic,
        round=round, verdict=verdict, feedback="checked", **loop,
    )
    report = store.upsert_communication(
        kind="report", role_set=critic, round=round, payload={"summary": "closed"}, **loop,
    )
    store.close_round_judgments(
        critic_role_set=critic, round=round, report_id=report["id"], **loop,
    )


def test_a_deletion_verdict_is_distinct_from_a_verdict_before_deletion(project_root: Path) -> None:
    from tests.conftest import compose_staffing
    from openphysics.store import product_hash

    store = ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "coder")
    target = store.target_create(label="Deletion decision")
    loop = {"target_id": target["id"], "revision": target["revision"]}
    ref, file, first_hash = _record_file(store, project_root, loop, "coder")
    store.bind_main_session_role(session_id="main", role_set="orchestrator")
    for round, digest, verdict, marker in [
        (0, first_hash, "SERIOUS", "deleted since"),
        (1, product_hash.DELETED, "NOISSUE", "judged the deletion"),
    ]:
        _close_verdict(store, loop, critic="coder-critic", kind="file", ref=ref,
                       digest=digest, round=round, verdict=verdict)
        if round == 0:
            file.unlink()
        brief = store.upsert_communication(
            kind="brief", role_set="coder", round=round + 1,
            payload={"objective": "Read the verdict."}, **loop,
        )
        author = comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="agent-A")
        main = comm_tools.get_judgments(
            backend, target_label=target["label"], ref=ref, subagent_session_id="main",
        )
        for output in (author, main):
            line = next(line for line in output.splitlines() if ref in line and verdict in line)
            assert marker in line


def test_completion_details_follow_the_readers_prenode_grant(project_root: Path) -> None:
    from tests.conftest import compose_staffing

    store = ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "writer")
    target = store.target_create(label="Completion visibility", deliverables=["Check the work"])
    loop = {"target_id": target["id"], "revision": target["revision"]}
    upstream = _emit(store, target, "WITHHELD_UPSTREAM", "U at LO")
    draft = _emit(store, target, "WITHHELD_PRODUCT", "First draft", upstream)
    ref, file, _ = _record_file(store, project_root, loop, "writer")
    row = next(row for row in backend._open_product_approval_rows(target["id"], "writer-critic")
               if row["kind"] == "target_completion")
    _close_verdict(store, loop, critic="writer-critic", kind="target_completion", ref=target["id"],
                   digest=row["hash"], round=0, verdict="NOISSUE")
    _emit(store, target, "WITHHELD_UPSTREAM", "U at NLO")
    _emit(store, target, "WITHHELD_PRODUCT", "Updated draft.", upstream)
    added = _emit(store, target, "WITHHELD_ADDED", "A new product.")
    file.write_text("second draft", encoding="utf-8")
    brief = store.upsert_communication(
        kind="brief", role_set="writer", round=1,
        payload={"objective": "Check the work."}, **loop,
    )
    author = comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="agent-A")
    judgments = comm_tools.get_judgments(backend, subagent_session_id="agent-A")
    store.bind_main_session_role(session_id="main", role_set="orchestrator")
    main = comm_tools.get_judgments(backend, target_label=target["label"], subagent_session_id="main")

    for output in (author, judgments):
        line = next(line for line in output.splitlines() if "the work changed since" in line)
        assert ref in line
        assert all(handle not in line for handle in (upstream, draft, added))
    assert draft in main and ref in main

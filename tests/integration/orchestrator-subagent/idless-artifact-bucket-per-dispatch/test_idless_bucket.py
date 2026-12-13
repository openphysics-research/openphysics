"""Id-less artifact records are keyed per dispatch, not on a shared bucket.

Every id-less subagent's prenode/judgment artifact records used to land in one
global ``"__legacy__"`` bucket, and ``comm.write_report`` drained the whole
bucket — a crashed subagent's residual records cross-attributed into the next
subagent's report (and, on the same-target variant, stamped the wrong
``report_id`` onto the crashed author's prenode via the provenance back-link).
The bucket is now keyed on the per-dispatch ``seq:<uuid>`` binding id, so a
report can only drain records its own dispatch produced.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from openphysics.mcp import comm_tools, graph_tools
from openphysics.service import BackendService
from openphysics.store import ensure_project

from tests.conftest import compose_staffing


def _set_serial_dispatch(backend: BackendService, value: bool) -> None:
    config = backend.store.load_config()
    config.setdefault("integration", {})["serial_dispatch"] = value
    backend.store.save_config(config)


def _idless_binding_session(backend: BackendService) -> str:
    sessions = [
        b["session_id"] for b in backend.store.list_open_bindings() if b["idless"]
    ]
    (session_id,) = sessions
    return session_id


def _covering_payload(backend: BackendService, brief_id: str, summary: str) -> dict:
    payload = backend.store.get_communication(brief_id)["payload"]
    return {
        "summary": summary,
        "success_criteria": [
            {"text": text, "checked": True}
            for text in payload.get("resolved_success_criteria") or ["did the task"]
        ],
        "failure_modes": [
            {"text": text, "checked": True}
            for text in payload.get("resolved_failure_modes") or ["I DID NOT rush"]
        ],
    }


def _read_provenance(backend: BackendService, label: str) -> str | None:
    with sqlite3.connect(backend.store.paths.db_path) as conn:
        row = conn.execute(
            "SELECT provenance_report_id FROM nodes WHERE label = ?",
            (label,),
        ).fetchone()
    return row[0] if row is not None else None


def _seed_brief(backend: BackendService, *, role_set: str, target_id: str) -> str:
    row = backend.store.upsert_communication(
        kind="brief", role_set=role_set, target_id=target_id,
        # `comm.write_brief` stamps the target's revision on every targeted
        # brief; the judgment rows and the gate's reads are scoped by it.
        revision=backend.store.target_get(target_id)["revision"], round=1,
        payload={
            "success_criteria": ["did the task"],
            "failure_modes": ["DO NOT rush"],
        },
    )
    return row["id"]


def test_crashed_idless_dispatch_records_do_not_leak_into_next_report(
    project_root: Path,
) -> None:
    """Cross-target variant: subagent A (target X) stores a prenode and crashes
    unreported; subagent B (target Y) reports — B's report must not consume A's
    records, and A's records survive for reconciliation."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    _set_serial_dispatch(backend, True)

    tx = backend.store.target_create(label="Target X")
    ty = backend.store.target_create(label="Target Y")
    brief_a = _seed_brief(backend, role_set="calculator", target_id=tx["id"])
    brief_b = _seed_brief(backend, role_set="calculator", target_id=ty["id"])

    # Dispatch A (id-less): binds seq:A, stores a prenode, crashes unreported.
    comm_tools.get_brief(backend, brief_id=brief_a)
    seq_a = _idless_binding_session(backend)
    graph_tools.graph_store_prenode(
        backend, label_stem="x_claim", description="d", content="c"
    )

    # Dispatch B (id-less): supersedes seq:A, binds seq:B, reports cleanly.
    comm_tools.get_brief(backend, brief_id=brief_b)
    seq_b = _idless_binding_session(backend)
    assert seq_b != seq_a
    comm_tools.write_report(
        backend, payload=_covering_payload(backend, brief_b, "B done")
    )

    # B's report carried none of A's residual artifacts ...
    (report,) = backend.store.list_communications(kind="report")
    assert report["brief_id"] == brief_b
    assert report["payload"]["artifacts"] == []
    # ... A's records survive in A's own bucket ...
    assert [
        {"kind": r["kind"], "ref": r["ref"]}
        for r in backend.store.list_session_artifacts(seq_a)
    ] == [{"kind": "prenode", "ref": "draft:X_CLAIM"}]
    # ... and A's prenode was never stamped with B's report id.
    assert _read_provenance(backend, "draft:X_CLAIM") is None


def test_crashed_author_records_do_not_stamp_critic_report_id_same_target(
    project_root: Path,
) -> None:
    """Same-target variant (the confirmed wrong-``report_id`` endpoint): the
    author crashes unreported; the critic dispatched on the same target reports.
    The critic's report must carry only its own judgment artifact, and the
    author's prenode must not be back-linked to the critic's report."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    _set_serial_dispatch(backend, True)

    target = backend.store.target_create(label="Shared target")
    author_brief = _seed_brief(backend, role_set="calculator", target_id=target["id"])
    critic_brief = _seed_brief(
        backend, role_set="calculator-critic", target_id=target["id"]
    )

    # Author (id-less): binds, stores the prenode, crashes unreported.
    comm_tools.get_brief(backend, brief_id=author_brief)
    seq_author = _idless_binding_session(backend)
    graph_tools.graph_store_prenode(
        backend, label_stem="shared_claim", description="d", content="c"
    )

    # Critic (id-less): supersedes, judges, reports.
    comm_tools.get_brief(backend, brief_id=critic_brief)
    comm_tools.judge_prenode(
        backend,
        label="draft:SHARED_CLAIM",
        hash=backend.store.prenode_live_hash("draft:SHARED_CLAIM"),
        verdict="NOISSUE",
        feedback="ok",
    )
    completion = next(
        row
        for row in backend._open_product_approval_rows(
            target["id"], "calculator-critic"
        )
        if row["kind"] == "target_completion"
    )
    comm_tools.judge_target_completion(
        backend, hash=completion["hash"], verdict="NOISSUE",
        feedback="the deliverables are met",
    )
    comm_tools.write_report(
        backend, payload=_covering_payload(backend, critic_brief, "review done")
    )

    critic_report = next(
        row for row in backend.store.list_communications(kind="report")
        if row["role_set"] == "calculator-critic"
    )
    kinds = [entry["kind"] for entry in critic_report["payload"]["artifacts"]]
    # Only the critic's own judgment records — the per-product verdict and the
    # whole-work one — not the crashed author's prenode.
    assert kinds == ["judgment", "judgment"]
    assert _read_provenance(backend, "draft:SHARED_CLAIM") is None
    # The author's residual record survives in its own bucket.
    assert [
        {"kind": r["kind"], "ref": r["ref"]}
        for r in backend.store.list_session_artifacts(seq_author)
    ] == [{"kind": "prenode", "ref": "draft:SHARED_CLAIM"}]

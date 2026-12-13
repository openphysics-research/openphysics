"""Curator-poke threshold knob drives smart-stat ``pokes.curator``.

When the count of APPROVED-pending-curation prenodes exceeds
``curator.poke_when_approved_prenodes_exceeds`` (DEFAULT_CONFIG: 10),
``workflow.get_status`` surfaces a ``pokes.curator`` hint. Below the
threshold the key is omitted, so the orchestrator role-file never sees
a noisy default-zero state.
"""
from __future__ import annotations

import json
from pathlib import Path

from openphysics.service import BackendService
from openphysics.store import ensure_project


def _block(status: dict, subscription_id: str) -> dict:
    """The ``data`` payload of a curated subscription in a get_status result."""
    return status["subscriptions"][subscription_id]["data"]


def _approve_prenode(backend: BackendService, *, target_id: str, stem: str, round_: int) -> None:
    backend.store.store_prenode(
        label_stem=stem,
        description=stem,
        content=stem,
        target=target_id,
        revision=0,
    )
    report = backend.store.upsert_communication(
        kind="report",
        role_set="calculator-critic",
        target_id=target_id,
        revision=0,
        round=round_,
        payload={"summary": f"round {round_}"},
    )
    backend.store.judge_product(
        product_kind="prenode",
        product_ref=f"draft:{stem.upper()}",
        hash=backend.store.prenode_live_hash(f"draft:{stem.upper()}"),
        critic_role_set="calculator-critic",
        verdict="NOISSUE",
        feedback="lgtm",
        target_id=target_id,
        revision=0,
        round=round_,
        report_id=report["id"],
    )


def test_count_under_threshold_omits_poke(project_root: Path) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    target = backend.store.target_create(label="T1", state="completed")
    for i in range(3):
        _approve_prenode(backend, target_id=target["id"], stem=f"p{i}", round_=i)
    status = backend.get_workflow_status()
    # default threshold = 10; 3 < 10 → no poke
    assert "curator" not in _block(status, "pokes")["pokes"]
    assert _block(status, "prenode_state")["approved_pending_curation"] == 3


def test_count_over_threshold_emits_poke(project_root: Path) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    # Set threshold low so the test does not need to seed 11 prenodes.
    config = backend.store.load_config()
    config.setdefault("curator", {})["poke_when_approved_prenodes_exceeds"] = 2
    backend.store.save_config(config)

    target = backend.store.target_create(label="T2", state="completed")
    for i in range(3):
        _approve_prenode(backend, target_id=target["id"], stem=f"q{i}", round_=i)

    status = backend.get_workflow_status()
    pokes = _block(status, "pokes")["pokes"]
    assert pokes["curator"]["suggested"] is True
    assert pokes["curator"]["count"] == 3
    assert pokes["curator"]["threshold"] == 2


def test_unapproved_prenodes_do_not_count(project_root: Path) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    target = backend.store.target_create(label="T3", state="completed")
    # Seed three prenodes, only one APPROVED. The other two have SERIOUS
    # verdicts (below WARNING threshold) so do not count.
    _approve_prenode(backend, target_id=target["id"], stem="ok1", round_=0)
    for i in range(2):
        backend.store.store_prenode(
            label_stem=f"bad{i}",
            description="d",
            content="x",
            target=target["id"],
            revision=0,
        )
        rep = backend.store.upsert_communication(
            kind="report",
            role_set="calculator-critic",
            target_id=target["id"],
            revision=0,
            round=10 + i,
            payload={"summary": "bad"},
        )
        backend.store.judge_product(
            product_kind="prenode",
            product_ref=f"draft:BAD{i}",
            hash=backend.store.prenode_live_hash(f"draft:BAD{i}"),
            critic_role_set="calculator-critic",
            verdict="SERIOUS",
            feedback="needs work",
            target_id=target["id"],
            revision=0,
            round=10 + i,
            report_id=rep["id"],
        )
    status = backend.get_workflow_status()
    prenode_state = _block(status, "prenode_state")
    assert prenode_state["approved_pending_curation"] == 1
    assert prenode_state["unapproved"] == 2
    _ = json.dumps  # silence unused-import warning

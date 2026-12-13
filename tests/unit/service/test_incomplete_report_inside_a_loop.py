"""An incomplete report inside a loop is the next round's to answer.

No serve key stands for it and no instruction is served beside the row that
names its next round; the key that stands for a blocked or incomplete target
counts an incomplete newest report only where the loop has nothing left to
dispatch. The instruction that once told the Orchestrator not to re-dispatch is
retired from every surface. The fixture composes skills so the role-set keys
resolve against the manifest.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openphysics.service import BackendService
from openphysics.skills import load_builtin_source_library
from openphysics.skills.composer.state_namespaces import SERVE_STATE_KEYS
from openphysics.skills.roots import skill_source_root
from openphysics.store.product_judgments import Product
from openphysics.workflow.transitions import (
    draft_to_ready,
    queued_to_inflight,
    ready_to_queued,
)

RETIRED = "status_instruction.incomplete_not_a_redispatch"
MENU = "status_instruction.blocked_or_incomplete_target"
KEY = "state.blocked_or_incomplete_target_active"


def _service(project_root: Path, *, split: bool = False) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    if split:
        service.set_assistant_orchestrator("split")
    service.compose_skills()
    return service


def _target(service: BackendService, *, inflight: bool = True) -> str:
    target_id = service.store.target_create(
        label="Partial loop", deliverables=["the result"], state="draft", actor="human"
    )["id"]
    draft_to_ready.apply(service.store, target_id, actor="human")
    service.store.set_target_active(target_id, active=True)
    if inflight:
        ready_to_queued.apply(service.store, target_id, actor="system")
        queued_to_inflight.apply(service.store, target_id, actor="system")
    return target_id


def _round(
    service: BackendService, target_id: str, role_set: str, round: int = 0, **flags: object
) -> str:
    brief_id = service.store.upsert_communication(
        kind="brief", role_set=role_set, target_id=target_id,
        revision=0, round=round, payload={"objective": role_set},
    )["id"]
    return service.store.upsert_communication(
        kind="report", role_set=role_set, target_id=target_id,
        revision=0, round=round, brief_id=brief_id,
        payload={"summary": f"{role_set} done", **flags},
    )["id"]


def _key(service: BackendService) -> bool:
    state, _ = service._derive_serve_state(
        config=service.store.load_config(), role_set_key="orchestrator", session_id=None
    )
    assert "state.incomplete_target_active" not in state
    return state[KEY]


def _served_instructions(service: BackendService, role_set: str, session: str) -> set[str]:
    served = service.get_workflow_status(role_set=role_set, session_id=session)
    ids = {
        str(item.get("fragment_id"))
        for block in served["subscriptions"].values()
        for item in block.get("instructions") or []
    }
    ids |= {str(entry.get("fragment_id")) for entry in served["serve"].get("standing") or []}
    return ids


@pytest.mark.parametrize(
    ("split", "role_sets"),
    [(True, ("orchestrator", "assistant")), (False, ("orchestrator--assistant",))],
)
def test_an_authors_incomplete_report_with_the_critic_next_serves_neither_instruction(
    project_root: Path, split: bool, role_sets: tuple[str, ...]
) -> None:
    service = _service(project_root, split=split)
    target_id = _target(service)
    _round(service, target_id, "calculator", 0, incomplete=True)

    assert _key(service) is False
    for index, role_set in enumerate(role_sets):
        served = _served_instructions(service, role_set, f"s{index}")
        assert RETIRED not in served
        assert MENU not in served


def test_a_scouts_incomplete_report_sets_no_key(project_root: Path) -> None:
    service = _service(project_root)
    target_id = _target(service)
    _round(service, target_id, "scout", 0, incomplete=True)

    assert _key(service) is False


def test_a_critics_incomplete_report_with_its_author_next_sets_no_key(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _target(service)
    _round(service, target_id, "calculator", 0)
    service.store.judge_product(
        product_kind="target_completion", product_ref=target_id,
        hash=service.store.live_product_hash(
            Product(kind="target_completion", ref=target_id)
        ),
        critic_role_set="calculator-critic", verdict="NOISSUE",
        feedback="the deliverables are met", round=0,
        target_id=target_id, revision=0,
    )
    report_id = _round(service, target_id, "calculator-critic", 0, incomplete=True)
    service.store.close_round_judgments(
        critic_role_set="calculator-critic", round=0,
        target_id=target_id, revision=0, report_id=report_id,
    )

    assert _key(service) is False


def test_an_incomplete_closing_report_outside_the_loops_live_states_sets_the_key(
    project_root: Path,
) -> None:
    service = _service(project_root)
    target_id = _target(service, inflight=False)
    _round(service, target_id, "calculator", 0, incomplete=True)
    assert service.store.target_get(target_id)["state"] == "ready"

    assert _key(service) is True


def test_the_retired_instruction_is_in_no_surface() -> None:
    assert "state.incomplete_target_active" not in SERVE_STATE_KEYS
    root = skill_source_root()
    assert not (
        root / "fragments" / "status_instruction" / "incomplete_not_a_redispatch.md"
    ).exists()
    library = load_builtin_source_library()
    for role in library.list_role_metadata():
        text = (root / "roles" / f"{role.role_id}.md").read_text(encoding="utf-8")
        assert RETIRED not in text, role.role_id
    schema = json.loads(
        (root / "schemas" / "skill-block-role.schema.json").read_text(encoding="utf-8")
    )
    assert RETIRED not in json.dumps(schema)

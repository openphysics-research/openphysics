"""The Curator repair warning of ``comm.write_brief``, against the store's gate.

A Curator's brief that names a flagged verified node warns while neither
``workflow.flag_repair_mode`` nor the effective ``workflow.auto_node_edits`` is
on; the store's edit gate is what refuses an agent's edit of a verified node.
On a real project, over the settings that open a verified node, the warning
names the flagged verified node exactly where the gate refuses an agent's edit
of it. An unflagged verified node is named in none: the warning speaks of the
flagged nodes, though the gate refuses the edit of an unflagged one with both
settings off and with ``flag_repair_mode`` alone.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ConflictError
from openphysics.mcp import comm_tools
from openphysics.service import BackendService
from openphysics.store import ensure_project

from tests.conftest import compose_staffing


def _verified_node(store, label: str) -> None:
    store.store_node(
        label=label,
        description=f"{label} description",
        content=r"\gamma",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        dependencies=[],
    )
    store.judge_node(verdict="NOISSUE", feedback="review pass", label=label)
    assert store.get_node(label).node.status == "verified"


def _agent_edit_is_refused(store, label: str) -> bool:
    try:
        store.store_node(
            label=label, content=r"\gamma_1", actor="agent", may_update=True
        )
    except ConflictError:
        return True
    return False


@pytest.mark.parametrize(
    ("workflow", "refused"),
    (
        pytest.param({}, True, id="both-off"),
        pytest.param({"flag_repair_mode": True}, False, id="flag_repair_mode"),
        pytest.param({"auto_node_edits": True}, False, id="auto_node_edits"),
        pytest.param({"full_auto": True}, False, id="full_auto"),
        pytest.param(
            {"flag_repair_mode": True, "auto_node_edits": True},
            False,
            id="flag_repair_mode-and-auto_node_edits",
        ),
    ),
)
def test_the_warning_names_a_flagged_verified_node_where_the_gate_refuses_its_edit(
    project_root: Path, workflow: dict, refused: bool
) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "curator")
    store = backend.store
    _verified_node(store, "FLAGGED_V")
    _verified_node(store, "PLAIN_V")
    store.flag_node(label="FLAGGED_V", reason="Needs repair")
    config = store.load_config()
    config["workflow"].update(workflow)
    store.save_config(config)

    text = comm_tools.write_brief(
        backend,
        role_set="curator",
        payload={
            "objective": "Repair FLAGGED_V, then re-check PLAIN_V against it.",
            "graph_references": ["FLAGGED_V", "PLAIN_V"],
            "success_criteria": ["FLAGGED_V is repaired"],
            "failure_modes": ["DO NOT edit PLAIN_V"],
        },
    )

    assert "Brief written" in text
    warning = "\n".join(
        line for line in text.splitlines() if line.startswith("WARNING:")
    )
    names_flagged = "flagged verified nodes (FLAGGED_V)" in warning
    assert _agent_edit_is_refused(store, "FLAGGED_V") is refused
    assert names_flagged is refused
    assert "PLAIN_V" not in warning

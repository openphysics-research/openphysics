"""The Digester emission seam carries the canonical paper_references format.

The Digester emits prenodes drawn from paper passages, each carrying one or
more ``paperKEY:fileName:lineNumber:eqLabel`` strings in ``paper_references``.
These tests exercise the *emission* seam rather than the raw storage gate
(which is owned by ``tests/unit/store/test_paper_references.py``):

1. Composing the Digester role with ``state.digester_emit_prenodes=true`` grants
   the prenode-emit tool and pulls in the paper-reference emission discipline,
   and well-formed reference strings round-trip through the granted MCP tool onto the
   persisted prenode.
2. A malformed within-string entry routed through the MCP emission wrapper
   WARNs but does not REJECT.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from openphysics.mcp import graph_tools
from openphysics.service import BackendService
from openphysics.skills import (
    ComposeState,
    compose_instruction_bundles,
    load_builtin_source_library,
)
from openphysics.store import ensure_project

from tests.conftest import bind_brief


_R30_REF_A = "Weinberg:1973:mixing_angle.tex:42:eq:weak-mixing"
_R30_REF_B = "Planck:2018vyg:cosmo.tex:117"  # eqLabel optional
_MALFORMED_REF = "no-colons-at-all-just-a-string"


def _digester_staff() -> list[dict]:
    return [
        {
            "uid": "main",
            "slot": "main",
            "enabled": True,
            "roles": ["orchestrator"],
            "model": None,
            "effort": None,
        },
        {
            "uid": "digester",
            "slot": "subagent",
            "enabled": True,
            "roles": ["digester"],
            "model": None,
            "effort": None,
        },
    ]


def _digester_bundle(*, digester_emit_prenodes: bool):
    library = load_builtin_source_library()
    capabilities = {
        "mathematica": {"enabled": True},
        "latex": {"enabled": True},
        "literature": {"enabled": True},
    }
    result = compose_instruction_bundles(
        library,
        _digester_staff(),
        capabilities,
        compose_state=ComposeState(
            state={"state.digester_emit_prenodes": digester_emit_prenodes},
        ),
    )
    for bundle in result.bundles:
        if bundle.bundle_kind == "staff" and bundle.role_id == "digester":
            return bundle
    raise AssertionError("No staff bundle for the Digester role")


def _persisted_paper_references(backend: BackendService, label: str) -> list[str]:
    with sqlite3.connect(backend.store.paths.db_path) as conn:
        row = conn.execute(
            "SELECT paper_references FROM nodes WHERE label = ?",
            (label,),
        ).fetchone()
    assert row is not None, f"no prenode persisted for {label!r}"
    return json.loads(row[0]) if row[0] else []


def test_well_formed_paper_references_round_trip_through_prenode(
    project_root: Path,
) -> None:
    # Emission seam: with state.digester_emit_prenodes=true the Digester role
    # composes the prenode-emit tool and the paper-reference emission discipline.
    bundle = _digester_bundle(digester_emit_prenodes=True)
    assert "graph.store_prenode" in bundle.composed_tool_ids
    # failure_mode.emit_prenode_without_paper_references — a report-checklist
    # section, so it is captured onto the bundle for the brief's seeded
    # checklist rather than rendered into the bundle body (C76).
    assert any(
        "without its supporting `paper_references`" in item
        for item in bundle.report_checklist["failure_modes"]
    )
    # deliverable_kind.digester_prenodes
    assert "carrying its exact citation" in bundle.body

    # Round-trip: the granted MCP tool persists paper_references onto the prenode.
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    # The Digester emits under a dispatch, which is where the prenode's target
    # comes from: every prenode belongs to the target its brief was sent for.
    target = backend.store.target_create(
        label="Digest the Weinberg derivation", deliverables=["a prenode"]
    )
    bind_brief(
        backend.store,
        session_id="agent-digester",
        target_id=target["id"],
        role_set="digester",
    )
    graph_tools.graph_store_prenode(
        backend,
        label_stem="weinberg_weak_mixing_angle",
        description="Weinberg's weak mixing angle derivation",
        content="The mixing angle satisfies tan(theta) = g'/g.",
        paper_references=[_R30_REF_A, _R30_REF_B],
        subagent_session_id="agent-digester",
    )
    persisted = _persisted_paper_references(
        backend, "draft:WEINBERG_WEAK_MIXING_ANGLE"
    )
    assert _R30_REF_A in persisted
    assert _R30_REF_B in persisted


def test_malformed_within_string_format_warns_not_rejects(project_root: Path) -> None:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    target = backend.store.target_create(
        label="Digest the Planck release", deliverables=["a prenode"]
    )
    bind_brief(
        backend.store,
        session_id="agent-digester",
        target_id=target["id"],
        role_set="digester",
    )
    summary = graph_tools.graph_store_prenode(
        backend,
        label_stem="planck_cmb_summary",
        description="CMB constraints from Planck 2018",
        content="The 2018 release tightens omega_b h^2.",
        paper_references=[_R30_REF_A, _MALFORMED_REF],
        subagent_session_id="agent-digester",
    )
    # Warn-but-keep: the prenode is created and BOTH entries survive into storage.
    persisted = _persisted_paper_references(backend, "draft:PLANCK_CMB_SUMMARY")
    assert _R30_REF_A in persisted
    assert _MALFORMED_REF in persisted
    # The malformed entry surfaces as a warning through the MCP emission path.
    assert "paper_reference" in summary.lower()
    assert _MALFORMED_REF in summary

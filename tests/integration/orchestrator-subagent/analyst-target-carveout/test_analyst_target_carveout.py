"""An Analyst brief may name a target without being dispatched against it.

An Analyst dispatched to *plan* a target names that target on its brief, but it is
asking about the target rather than working its deliverables. Before this carve-out
the shared dispatch machinery treated the two identically, with three consequences
observed in the 2026-07-27 run:

1. the brief drove the target `ready → queued → inflight`, so a target the user had
   not yet approved appeared to be under active work;
2. the Analyst's own brief/report rows counted as "current-revision work", so its
   plan write staged as a `pending_edit` instead of applying — with an unactionable
   message, since the only work in the way was its own paperwork;
3. its open brief occupied the target's one-loop-per-target slot, so a subsequent
   Calculator brief was rejected as "a different adversarial loop".

The carve-out is **Analyst-only**: it is dispatched to answer a question about a
target rather than to produce its deliverables. Every other role — including the
other targetless ones (Scout, Curator, Reviewer, Editor, Cartographer) — keeps the
ordinary dispatch behavior, pinned by the guard tests at the end of this file. A
composed member carrying `analyst` alongside a review-loop author is likewise not
exempt: it does produce deliverables.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ConflictError
from openphysics.mcp import comm_tools
from openphysics.service import BackendService
from openphysics.store import ensure_project

from tests.conftest import compose_staffing


_PAYLOAD = {
    "success_criteria": ["did the work"],
    "failure_modes": ["DO NOT skip a step"],
}


def _backend(project_root: Path) -> BackendService:
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    # A review-loop author (calculator, induces its critic) plus the two
    # non-review-loop roles under test.
    compose_staffing(backend, "calculator", "analyst", "curator")
    return backend


def _ready_target(backend: BackendService, label: str) -> dict:
    # `target_create` is the user-vetted path; it writes `state=draft` unless
    # the caller asks for a dispatchable target, as this fixture does.
    target = backend.store.target_create(
        label=label, deliverables=["a result"], state="ready"
    )
    assert target["state"] == "ready"
    return target


# --- 1. lifecycle is not driven -------------------------------------------


def test_analyst_brief_leaves_a_ready_target_ready(project_root: Path) -> None:
    backend = _backend(project_root)
    target = _ready_target(backend, "Analyst leaves ready alone")

    comm_tools.write_brief(
        backend, role_set="analyst", payload=_PAYLOAD, target_label=target["id"]
    )

    assert backend.store.target_get(target["id"])["state"] == "ready"


def test_analyst_brief_on_a_draft_target_returns_no_warning(project_root: Path) -> None:
    """`draft` is not "non-dispatchable" for a question about the target."""
    backend = _backend(project_root)
    target = backend.store.target_propose(label="Draft target", deliverables=["a result"])
    assert target["state"] == "draft"

    result = comm_tools.write_brief(
        backend, role_set="analyst", payload=_PAYLOAD, target_label=target["id"]
    )

    assert "not" not in result.lower() or "dispatchable" not in result.lower()
    assert backend.store.target_get(target["id"])["state"] == "draft"


def test_calculator_brief_still_advances_the_target(project_root: Path) -> None:
    """Regression: the review-loop path is untouched."""
    backend = _backend(project_root)
    target = _ready_target(backend, "Calculator still dispatches")

    comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_PAYLOAD,
        target_label=target["id"],
        round=0,
    )

    assert backend.store.target_get(target["id"])["state"] == "inflight"


# --- 2. own paperwork is not work-to-supersede ----------------------------


def test_analyst_plan_write_applies_when_only_its_own_rows_exist(
    project_root: Path,
) -> None:
    """The observed bug: the Analyst's own brief made its own edit stage."""
    backend = _backend(project_root)
    target = _ready_target(backend, "Analyst plans this")
    comm_tools.write_brief(
        backend, role_set="analyst", payload=_PAYLOAD, target_label=target["id"]
    )

    result = backend.target_update(
        target["id"], actor="agent", suggested_stages=["- [ ] first", "- [ ] second"]
    )

    assert not result.get("staged_pending_edit")
    assert backend.store.target_get(target["id"])["suggested_stages"] == [
        "- [ ] first",
        "- [ ] second",
    ]


def test_a_calculator_row_still_gates_an_agent_edit(project_root: Path) -> None:
    """Real loop work in the way must still stop the edit.

    The Calculator brief drove the target `inflight`, so the edit is refused
    outright rather than staged: a dispatch is in motion, and a subagent may be
    working the revision. The carve-out's subject is unchanged — a Calculator's
    brief is a loop in flight where the Analyst's own paperwork is not.
    """
    backend = _backend(project_root)
    target = _ready_target(backend, "Calculator working here")
    comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_PAYLOAD,
        target_label=target["id"],
        round=0,
    )
    assert backend.store.target_get(target["id"])["state"] == "inflight"

    with pytest.raises(ConflictError, match="dispatch in motion"):
        backend.target_update(
            target["id"], actor="agent", suggested_stages=["- [ ] rewritten"]
        )

    assert backend.store.target_get(target["id"])["pending_edit"] is None


def test_a_human_edit_is_stopped_by_the_same_running_loop(project_root: Path) -> None:
    """The staging gate is agent-only, but the dispatch-in-motion refusal is
    not: a live subagent is orphaned whoever asked."""
    backend = _backend(project_root)
    target = _ready_target(backend, "Human edits directly")
    comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_PAYLOAD,
        target_label=target["id"],
        round=0,
    )

    with pytest.raises(ConflictError, match="dispatch in motion"):
        backend.target_update(
            target["id"], actor="human", suggested_stages=["- [ ] human step"]
        )

    assert backend.store.target_get(target["id"])["revision"] == 0


# --- 3. the one-loop-per-target slot is not occupied ----------------------


def test_open_analyst_brief_does_not_block_a_calculator_brief(
    project_root: Path,
) -> None:
    """The dispatch-blocking bug: latent before the carve-out, common after it.

    `role_sets_same_loop("analyst", "calculator")` is False, so an unreported
    Analyst brief made `comm.write_brief` reject the Calculator as a second
    adversarial loop on the target.
    """
    backend = _backend(project_root)
    target = _ready_target(backend, "Analyst then Calculator")
    comm_tools.write_brief(
        backend, role_set="analyst", payload=_PAYLOAD, target_label=target["id"]
    )

    comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_PAYLOAD,
        target_label=target["id"],
        round=0,
    )

    briefs = backend.store.list_communications(kind="brief", target_id=target["id"])
    assert {row["role_set"] for row in briefs} == {"analyst", "calculator"}


def test_open_calculator_brief_still_blocks_an_unrelated_author(
    project_root: Path,
) -> None:
    """Guard against an over-broad filter: the one-loop rule must still hold."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator", "writer")
    target = _ready_target(backend, "One loop only")
    comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_PAYLOAD,
        target_label=target["id"],
        round=0,
    )

    refused = comm_tools.write_brief(
        backend,
        role_set="writer",
        payload=_PAYLOAD,
        target_label=target["id"],
        round=0,
    )
    assert "comm.write_brief rejected" in refused, (
        "a second author role-set was accepted on the target"
    )
    assert "loop" in refused.lower()


def test_analyst_brief_does_not_report_mid_dispatch(project_root: Path) -> None:
    """`mid_dispatch` documents "a subagent is in flight" against the loop."""
    backend = _backend(project_root)
    target = _ready_target(backend, "Analyst is not a dispatch")
    backend.store.target_update(target["id"], actor="human", active=True)
    comm_tools.write_brief(
        backend, role_set="analyst", payload=_PAYLOAD, target_label=target["id"]
    )

    assert backend.open_brief_role_sets(target["id"]) == set()


# --- 4. the nodes probe stays unfiltered ----------------------------------


def test_curator_promoted_node_still_counts_as_work(project_root: Path) -> None:
    """Curator is non-review-loop, but a node it promotes IS deliverable work.

    The comms exclusion must not leak into the nodes probe. The target is kept
    on `ready` with no open brief, so nothing but the node can put it in the
    staging bucket — otherwise this passes without exercising the nodes branch.
    """
    backend = _backend(project_root)
    target = _ready_target(backend, "Curator promotes here")
    revision = int(backend.store.target_get(target["id"])["revision"])
    backend.store.store_prenode(
        label_stem="curated",
        description="a claim",
        content="x = 1",
        target=target["id"],
        revision=revision,
    )

    assert backend.store.target_get(target["id"])["state"] == "ready"
    result = backend.target_update(
        target["id"], actor="agent", suggested_stages=["- [ ] edited after promotion"]
    )

    assert result.get("staged_pending_edit") is True


# --- 4b. the dispatch-point guard ----------------------------------------


def test_an_author_brief_on_an_inactive_target_draws_the_guard(
    project_root: Path,
) -> None:
    """DR-9: the guard fires where it matters — the moment a lifecycle-driving
    brief is written for a target outside the user's active set. `active` is
    the user's sanction of what may be worked, so dispatching off it is a
    warning, not a refusal: the brief is durable and the lifecycle advances.
    """
    backend = _backend(project_root)
    target = _ready_target(backend, "Author brief on a deselected target")
    assert backend.store.target_get(target["id"])["active"] is False

    result = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_PAYLOAD,
        target_label=target["id"],
        round=0,
    )

    assert "target is not in the user's active set" in result
    assert "confirm with the user or ask them to activate the target" in result
    assert backend.store.target_get(target["id"])["state"] == "inflight"


def test_an_analyst_brief_on_an_inactive_target_draws_no_guard(
    project_root: Path,
) -> None:
    """The guard is about driving a loop the user has not sanctioned. An
    Analyst brief drives no lifecycle, so there is no dispatch to warn about."""
    backend = _backend(project_root)
    target = _ready_target(backend, "Analyst brief on a deselected target")

    result = comm_tools.write_brief(
        backend, role_set="analyst", payload=_PAYLOAD, target_label=target["id"]
    )

    assert "active set" not in result
    assert "WARNING" not in result


def test_an_author_brief_on_an_active_target_stays_quiet(
    project_root: Path,
) -> None:
    """The sanctioned case carries no advisory: one the caller reads on every
    dispatch is one it learns to ignore."""
    backend = _backend(project_root)
    target = _ready_target(backend, "Author brief on a selected target")
    backend.store.set_target_active(target["id"], active=True, actor="human")

    result = comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_PAYLOAD,
        target_label=target["id"],
        round=0,
    )

    assert "active set" not in result
    assert "WARNING" not in result


# --- 5. the exemption is Analyst-only ------------------------------------


def test_other_targetless_roles_still_drive_the_lifecycle(project_root: Path) -> None:
    """Scout, Curator, Reviewer, and Editor are NOT exempt.

    The carve-out was briefly built on "is this role-set a review loop", which
    swept in every targetless role. The observed defect was Analyst-only and the
    exemption is too — these four keep the ordinary dispatch behavior.
    """
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "analyst", "scout", "curator", "reviewer", "editor")

    for role_set in ("scout", "curator", "reviewer", "editor"):
        target = _ready_target(backend, f"Dispatch {role_set}")
        # Naming a target, each brief carries a round (an Analyst's apart).
        comm_tools.write_brief(
            backend, role_set=role_set, payload=_PAYLOAD, target_label=target["id"],
            round=0,
        )
        assert backend.store.target_get(target["id"])["state"] == "inflight", (
            f"{role_set} must still advance the target"
        )


def test_only_the_analyst_key_is_exempt(project_root: Path) -> None:
    """The exempt set is exactly {analyst} for a single-role staffing."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "analyst", "scout", "curator", "reviewer", "editor", "calculator")

    assert backend._analyst_role_set_keys() == frozenset({"analyst"})


def test_analyst_composed_with_a_review_loop_author_is_not_exempt(
    project_root: Path,
) -> None:
    """`calculator--analyst` produces deliverables, so the exemption must not apply."""
    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    backend.update_staff_setting([
        {"uid": "main", "slot": "main", "enabled": True, "roles": ["orchestrator"]},
        {"uid": "sub", "slot": "subagent", "enabled": True,
         "roles": ["calculator", "analyst"]},
    ])
    backend.compose_skills()

    assert "calculator--analyst" not in backend._analyst_role_set_keys()
    target = _ready_target(backend, "Composed author dispatches")
    comm_tools.write_brief(
        backend,
        role_set="calculator--analyst",
        payload=_PAYLOAD,
        target_label=target["id"],
        round=0,
    )
    assert backend.store.target_get(target["id"])["state"] == "inflight"


def test_an_open_loop_still_rejects_an_analyst_brief(project_root: Path) -> None:
    """The exclusion is one-directional, and that is intended.

    An open Analyst brief does not occupy the one-loop slot (see above), but an
    Analyst brief is still rejected *by* an open loop: a target whose loop is
    running is not open to a mid-flight re-plan. Substantially changing it means
    a bumping target edit, which supersedes the loop on a fresh revision.
    """
    backend = _backend(project_root)
    target = _ready_target(backend, "Loop already running")
    comm_tools.write_brief(
        backend,
        role_set="calculator",
        payload=_PAYLOAD,
        target_label=target["id"],
        round=0,
    )

    refused = comm_tools.write_brief(
        backend, role_set="analyst", payload=_PAYLOAD, target_label=target["id"]
    )
    assert "comm.write_brief rejected" in refused, (
        "an Analyst brief was accepted onto a running loop"
    )
    assert "loop" in refused.lower()

"""Which leaf opens a verified node, and the one message that refuses.

Two routes, and they are not the same permission. `auto_node_edits` is the
autonomy delegation: agents may write nodes directly, flagged or not, and it
reads through the `workflow.full_auto` umbrella like every other autonomy leaf.
`flag_repair_mode` is a scope: it opens a **flagged** verified node to the agent
repairing it, and the umbrella does not cover it.

The umbrella's *exclusion* of `flag_repair_mode` cannot be pinned from out here.
With `full_auto` on the first disjunct is already true, so an unflagged node
opens whether or not the second one leaked — the outcome is identical on correct
and regressed code. `tests/contract/autonomy-gates-read-effective/` owns that
property, tree-wide, by asserting no call anywhere hands the leaf to
`effective_workflow_flag`.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.errors import ConflictError
from openphysics.store import ensure_project


CLOSED = (
    "Node SUSPECT is verified and closed to agent edits: "
    "workflow.auto_node_edits is off (workflow.full_auto also turns it on), "
    "and workflow.flag_repair_mode opens a flagged node only. Until the user "
    "enables one, put the edit to them with graph.propose_node_edit: their "
    "accept applies it."
)


def _verified_node(store, label: str = "SUSPECT", dependencies: list[str] | None = None):
    store.store_node(
        label=label,
        description=f"{label} description",
        content=r"\gamma",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        dependencies=dependencies or [],
    )
    store.judge_node(verdict="NOISSUE", feedback="review pass", label=label)
    assert store.get_node(label).node.status == "verified"


def _agent_edit(store, label: str = "SUSPECT"):
    return store.store_node(
        label=label, content=r"\gamma_1", actor="agent", may_update=True
    )


def _enable(project_paths, leaf: str) -> None:
    config = project_paths.load_config()
    config["workflow"][leaf] = True
    project_paths.save_config(config)


def test_an_unflagged_node_with_both_leaves_off_hears_the_one_refusal(
    project_paths,
) -> None:
    store = ensure_project(project_paths)
    _verified_node(store)

    with pytest.raises(ConflictError) as excinfo:
        _agent_edit(store)

    assert str(excinfo.value) == CLOSED


def test_a_flagged_node_with_both_leaves_off_hears_the_same_refusal(
    project_paths,
) -> None:
    """One message covers both closed cases; it names what each leaf would open
    rather than reporting which conjunct failed."""
    store = ensure_project(project_paths)
    _verified_node(store)
    store.flag_node(label="SUSPECT", reason="Needs repair")

    with pytest.raises(ConflictError) as excinfo:
        _agent_edit(store)

    assert str(excinfo.value) == CLOSED


def test_flag_repair_mode_opens_a_flagged_node(project_paths) -> None:
    """The surgical case: a briefed Curator correcting the flagged region."""
    store = ensure_project(project_paths)
    _verified_node(store)
    store.flag_node(label="SUSPECT", reason="Needs repair")
    _enable(project_paths, "flag_repair_mode")

    repaired = _agent_edit(store)

    assert repaired.node.status == "provisional"
    # The human's standing note survives the edit; it is the sign-off checkpoint.
    assert repaired.node.flag_reason == "Needs repair"


def test_flag_repair_mode_does_not_open_an_unflagged_node(project_paths) -> None:
    """The scope is the flag. A defect below `workflow.review_threshold` never
    flags a node, so this is the case `auto_node_edits` exists for."""
    store = ensure_project(project_paths)
    _verified_node(store)
    _enable(project_paths, "flag_repair_mode")

    with pytest.raises(ConflictError) as excinfo:
        _agent_edit(store)

    assert str(excinfo.value) == CLOSED


def test_full_auto_does_not_open_an_unflagged_node_through_flag_repair_mode(
    project_paths,
) -> None:
    """`flag_repair_mode` is outside the umbrella, so raising `full_auto` while
    the leaf is off has to leave the flagged-only scope exactly as it was.

    This is an outcome test and it can only pin the half that is observable: it
    is `auto_node_edits`, raised by the same umbrella, that opens the node here.
    Delete the second disjunct's umbrella exclusion and this test still passes —
    which is why the tree-wide AST rule in
    `tests/contract/autonomy-gates-read-effective/` is the guard that matters.
    """
    store = ensure_project(project_paths)
    _verified_node(store)
    _enable(project_paths, "full_auto")

    repaired = _agent_edit(store)

    assert repaired.node.status == "provisional"
    config = project_paths.load_config()
    assert config["workflow"]["flag_repair_mode"] is False
    assert config["workflow"]["auto_node_edits"] is False


def test_auto_node_edits_opens_an_unflagged_node(project_paths) -> None:
    """The papercut's own case: the four nodes were unflagged because the
    Reviewer's findings sat below the threshold, and the run had autonomy on.

    The edit leaves the node unflagged. What the flag used to carry — the fields
    that changed — is on the demotion's `change_log` row instead;
    `test_edit_cascade_scope.py` owns that and the frontier membership it buys.
    """
    store = ensure_project(project_paths)
    _verified_node(store)
    _enable(project_paths, "auto_node_edits")

    repaired = _agent_edit(store)

    assert repaired.node.status == "provisional"
    assert repaired.node.flagged is False


def test_auto_node_edits_opens_a_flagged_node_too(project_paths) -> None:
    store = ensure_project(project_paths)
    _verified_node(store)
    store.flag_node(label="SUSPECT", reason="Needs repair")
    _enable(project_paths, "auto_node_edits")

    repaired = _agent_edit(store)

    assert repaired.node.status == "provisional"
    assert repaired.node.flag_reason == "Needs repair"


def test_full_auto_alone_opens_an_unflagged_node(project_paths) -> None:
    """`auto_node_edits` reads through the umbrella, so `full_auto` is enough."""
    store = ensure_project(project_paths)
    _verified_node(store)
    _enable(project_paths, "full_auto")

    repaired = _agent_edit(store)

    assert repaired.node.status == "provisional"
    assert repaired.node.flagged is False


def test_full_auto_alone_opens_a_flagged_node(project_paths) -> None:
    store = ensure_project(project_paths)
    _verified_node(store)
    store.flag_node(label="SUSPECT", reason="Needs repair")
    _enable(project_paths, "full_auto")

    repaired = _agent_edit(store)

    assert repaired.node.status == "provisional"
    assert repaired.node.flag_reason == "Needs repair"


def test_the_edit_cascade_fires_from_an_unflagged_subject(project_paths) -> None:
    """The cascade is what protects the cone, so it has to run for the edit the
    flag no longer authorizes — and it is all that runs: an unflagged subject is
    no tip, so nothing downstream of it is stamped."""
    store = ensure_project(project_paths)
    _verified_node(store)
    _verified_node(store, label="DOWNSTREAM", dependencies=["SUSPECT"])
    _enable(project_paths, "auto_node_edits")

    _agent_edit(store)

    downstream = store.get_node("DOWNSTREAM").node
    assert downstream.status == "provisional"
    assert downstream.review_state == "unreviewed"
    assert downstream.flagged is False


@pytest.mark.parametrize(
    "leaves",
    [(), ("flag_repair_mode",), ("auto_node_edits",), ("full_auto",)],
)
def test_the_locked_refusal_is_unchanged(project_paths, leaves) -> None:
    """Locked is settled before the verified gate and answers for itself, on
    every setting of every leaf that opens a verified node."""
    store = ensure_project(project_paths)
    _verified_node(store)
    store.flag_node(label="SUSPECT", reason="Needs repair")
    store.lock_node(label="SUSPECT")
    for leaf in leaves:
        _enable(project_paths, leaf)

    with pytest.raises(ConflictError) as excinfo:
        _agent_edit(store)

    assert str(excinfo.value) == "Locked nodes are immutable."

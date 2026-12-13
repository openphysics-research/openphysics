"""The autonomy family: four delegable ``workflow.*`` leaves plus the
``workflow.full_auto`` umbrella over them.

The umbrella is a derived overlay — every gate reads ``leaf OR full_auto``,
nothing rewrites a leaf, and switching the umbrella off restores the regime
the leaves carry. These cover the gates that are not the target-promotion one
(``test_target_promotion_gate.py``), the flag-clearing sweep on an effective
rise, and the lesson-approval path.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.common import effective_workflow_flag
from openphysics.errors import ConflictError
from openphysics.service import BackendService


AUTONOMY_LEAVES = (
    "auto_target", "auto_guidance", "auto_node_edits", "auto_flag_clearing"
)

#: Not an autonomy leaf, and not under the umbrella: a scope on one flagged
#: node rather than a decision handed over. It is absent from the tuple above
#: deliberately — parametrizing it there would assert the very umbrella
#: membership stage 9a removed.
UNGATED_BY_THE_UMBRELLA = "flag_repair_mode"


@pytest.mark.parametrize("leaf", AUTONOMY_LEAVES)
def test_effective_flag_reads_leaf_or_umbrella(leaf: str) -> None:
    assert effective_workflow_flag({"workflow": {}}, leaf) is False
    assert effective_workflow_flag({"workflow": {leaf: True}}, leaf) is True
    assert effective_workflow_flag({"workflow": {"full_auto": True}}, leaf) is True
    assert effective_workflow_flag({}, leaf) is False


def test_the_umbrella_does_not_cover_flag_repair_mode() -> None:
    """Asserted where its gate reads the leaf, not through the helper: the
    helper ORs the umbrella into whatever leaf it is handed, so there is no
    value of `effective_workflow_flag` that could express this. The property
    lives in the gate, and `tests/contract/autonomy-gates-read-effective/`
    holds the whole tree to it."""
    assert UNGATED_BY_THE_UMBRELLA not in AUTONOMY_LEAVES


def _service(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def _verified_flagged_node(service: BackendService, label: str) -> None:
    """A verified node carrying a flag — the flag-repair gate's subject."""
    service.store.store_node(
        label=label, description="d", content="c",
        variables_introduced=[], variables_used=[], assumptions=[], actor="human",
    )
    with service.store._write_transaction() as conn:
        conn.execute("UPDATE nodes SET status = 'verified' WHERE label = ?", (label,))
    service.store.flag_node(label=label, reason="needs repair", actor="human")


def test_node_edit_gate_opens_on_the_leaf_and_on_the_umbrella(
    project_root: Path,
) -> None:
    service = _service(project_root)
    _verified_flagged_node(service, "REPAIRABLE")

    def _agent_edit(content: str) -> None:
        service.store.store_node(
            label="REPAIRABLE", content=content, actor="agent", may_update=True
        )

    with pytest.raises(ConflictError, match="workflow.auto_node_edits is off"):
        _agent_edit("revised")

    service.store.patch_config("workflow.full_auto", True)
    _agent_edit("revised under the umbrella")
    assert service.get_settings()["workflow"]["auto_node_edits"] is False


def test_node_edit_gate_closes_again_when_the_umbrella_goes_off(
    project_root: Path,
) -> None:
    service = _service(project_root)
    _verified_flagged_node(service, "REPAIRABLE")
    service.store.patch_config("workflow.full_auto", True)
    service.store.store_node(
        label="REPAIRABLE", content="revised", actor="agent", may_update=True
    )

    _verified_flagged_node(service, "SECOND")
    service.store.patch_config("workflow.full_auto", False)
    with pytest.raises(ConflictError, match="workflow.auto_node_edits is off"):
        service.store.store_node(
            label="SECOND", content="revised", actor="agent", may_update=True
        )


def test_the_flag_repair_leaf_is_unmoved_by_the_umbrella(project_root: Path) -> None:
    """The regression a rename sweep reintroduces, from the side the gate can
    show: with `flag_repair_mode` stored off and `full_auto` on, the node opens
    — but through `auto_node_edits`, and dropping the umbrella closes it again
    while the flag-repair leaf never moved."""
    service = _service(project_root)
    _verified_flagged_node(service, "REPAIRABLE")
    service.store.patch_config("workflow.full_auto", True)
    service.store.store_node(
        label="REPAIRABLE", content="revised", actor="agent", may_update=True
    )
    assert service.get_settings()["workflow"]["flag_repair_mode"] is False

    _verified_flagged_node(service, "SECOND")
    service.store.patch_config("workflow.full_auto", False)
    with pytest.raises(ConflictError, match="workflow.auto_node_edits is off"):
        service.store.store_node(
            label="SECOND", content="revised", actor="agent", may_update=True
        )

    # …and the leaf on its own, without the umbrella, is what opens it.
    service.store.patch_config("workflow.flag_repair_mode", True)
    service.store.store_node(
        label="SECOND", content="revised", actor="agent", may_update=True
    )
    assert service.get_settings()["workflow"]["full_auto"] is False


def test_repair_delete_gate_opens_on_the_leaf_and_on_the_umbrella(
    project_root: Path,
) -> None:
    """What `repair=true` delegates is the destructive rewrite of a node's live
    dependents: the gate is `auto_node_edits`, which is under the umbrella."""
    service = _service(project_root)

    def _seed(upstream: str, downstream: str) -> None:
        for label in (upstream, downstream):
            service.store.store_node(
                label=label, description="d", content="c",
                variables_introduced=[], variables_used=[], assumptions=[],
                actor="human",
            )
        service.store.store_node(
            label=downstream, dependencies=[upstream], actor="human", may_update=True
        )

    _seed("UP_ONE", "DOWN_ONE")
    with pytest.raises(ConflictError, match="workflow.auto_node_edits is off"):
        service.store.delete_node(label="UP_ONE", repair=True, actor="agent")

    service.store.patch_config("workflow.full_auto", True)
    result = service.store.delete_node(label="UP_ONE", repair=True, actor="agent")
    assert result.affected_dependents == ["DOWN_ONE"]
    assert service.get_settings()["workflow"]["auto_node_edits"] is False

    # …and closes again when the umbrella drops, the leaf never having moved.
    _seed("UP_TWO", "DOWN_TWO")
    service.store.patch_config("workflow.full_auto", False)
    with pytest.raises(ConflictError, match="workflow.auto_node_edits is off"):
        service.store.delete_node(label="UP_TWO", repair=True, actor="agent")


def test_flag_repair_mode_does_not_open_the_repair_delete(project_root: Path) -> None:
    """The two gates stopped being the same gate in two modules. Flag repair
    mode opens a flagged verified node for correction; it deliberately does not
    grant the destructive delete, which stays the user's while they still hold
    the flag-clearing power."""
    service = _service(project_root)
    for label in ("UP_THREE", "DOWN_THREE"):
        service.store.store_node(
            label=label, description="d", content="c",
            variables_introduced=[], variables_used=[], assumptions=[],
            actor="human",
        )
    service.store.store_node(
        label="DOWN_THREE", dependencies=["UP_THREE"], actor="human", may_update=True
    )
    service.store.patch_config("workflow.flag_repair_mode", True)

    with pytest.raises(ConflictError, match="workflow.auto_node_edits is off"):
        service.store.delete_node(label="UP_THREE", repair=True, actor="agent")


def test_flag_clearing_gate_opens_on_the_umbrella(project_root: Path) -> None:
    service = _service(project_root)
    service.store.store_node(
        label="FLAGGED", description="d", content="c",
        variables_introduced=[], variables_used=[], assumptions=[], actor="human",
    )
    service.store.flag_node(label="FLAGGED", reason="suspect", actor="human")

    with pytest.raises(ConflictError, match="flag clearing"):
        service.store.flag_node(label="FLAGGED", flagged=False, actor="agent")

    service.store.patch_config("workflow.full_auto", True)
    service.store.flag_node(label="FLAGGED", flagged=False, actor="agent")
    assert service.store.get_node("FLAGGED").node.flagged is False
    assert service.get_settings()["workflow"]["auto_flag_clearing"] is False


def _standing_clearable_flag(service: BackendService, label: str) -> None:
    """A direct flag with a newer below-threshold judgment standing against it
    — what the sweep is defined to clear."""
    service.store.judge_node(verdict="WARNING", feedback="broken", label=label)
    service.store.judge_node(verdict="NOISSUE", feedback="fixed", label=label)
    with service.store._write_transaction() as conn:
        conn.execute(
            "UPDATE node_review_judgments SET created_at = "
            "strftime('%Y-%m-%dT%H:%M:%SZ', created_at, '+5 seconds')"
        )
    assert service.store.get_node(label).node.flagged


def test_full_auto_via_patch_fires_the_sweep(project_root: Path) -> None:
    """``full_auto`` has no dedicated setter, so the scoped patch is its only
    write path — and it raises the effective clearing value, so it must sweep
    exactly as the leaf's own setter does."""
    service = _service(project_root)
    service.store.store_node(
        label="SWEPT", description="d", content="c",
        variables_introduced=[], variables_used=[], assumptions=[], actor="human",
    )
    _standing_clearable_flag(service, "SWEPT")

    result = service.patch_config_setting(path="workflow.full_auto", value=True)
    assert result["agent_flag_clearing_sweep"] == {"cleared": ["SWEPT"]}
    assert service.store.get_node("SWEPT").node.flagged is False


def test_no_sweep_when_the_effective_value_does_not_rise(project_root: Path) -> None:
    """With the leaf already on, neither raising the umbrella nor re-writing
    the leaf changes what agents may do, so neither sweeps. (Nothing is left
    to sweep either: with clearing on, a below-threshold judgment clears its
    flag as it lands — the sweep exists for the flip, not for steady state.)"""
    service = _service(project_root)
    service.store.store_node(
        label="STANDING", description="d", content="c",
        variables_introduced=[], variables_used=[], assumptions=[], actor="human",
    )
    service.store.patch_config("workflow.auto_flag_clearing", True)

    assert "agent_flag_clearing_sweep" not in service.patch_config_setting(
        path="workflow.full_auto", value=True
    )
    assert "agent_flag_clearing_sweep" not in service.update_agent_flag_clearing(True)


def test_no_sweep_when_a_write_lowers_the_effective_value(project_root: Path) -> None:
    service = _service(project_root)
    service.store.patch_config("workflow.full_auto", True)
    assert "agent_flag_clearing_sweep" not in service.patch_config_setting(
        path="workflow.full_auto", value=False
    )
    assert "agent_flag_clearing_sweep" not in service.update_agent_flag_clearing(False)


def _propose(service: BackendService, content: str) -> dict:
    service.store.propose_guidance_entries([{"content": content}], actor="agent")
    entries = service.store.get_project_guidance()["entries"]
    return entries[-1]


def test_lesson_lands_pending_by_default(project_root: Path) -> None:
    service = _service(project_root)
    assert _propose(service, "prefer natural units")["enabled"] is False


@pytest.mark.parametrize("path", ["workflow.auto_guidance", "workflow.full_auto"])
def test_lesson_lands_enabled_under_leaf_or_umbrella(
    project_root: Path, path: str
) -> None:
    service = _service(project_root)
    service.store.patch_config(path, True)
    assert _propose(service, "prefer natural units")["enabled"] is True


def _lesson_item_ids(service: BackendService, entry_id: str) -> set[str]:
    """Every attention id naming this lesson, whatever the kind."""
    return {
        item["id"]
        for item in service.get_attention()["items"]
        if item["id"].endswith(f":{entry_id}")
    }


def test_auto_enabled_lesson_raises_nothing(project_root: Path) -> None:
    """The delegated approval step is silent, matching ``auto_target``'s
    delegated promotion: the guidance panel stays the review surface."""
    service = _service(project_root)
    service.store.patch_config("workflow.auto_guidance", True)
    entry = _propose(service, "prefer natural units")
    assert entry["enabled"] is True

    assert _lesson_item_ids(service, entry["id"]) == set()


def test_pending_lesson_keeps_its_own_item(project_root: Path) -> None:
    service = _service(project_root)
    entry = _propose(service, "prefer natural units")
    assert _lesson_item_ids(service, entry["id"]) == {f"lesson:{entry['id']}"}


def _approve(service: BackendService, entry: dict) -> dict:
    """The user's save of the lesson flipped on — the human
    approval path (`update_project_guidance`, actor='human')."""
    service.store.update_project_guidance(
        [{**entry, "enabled": True}], actor="human"
    )
    return service.store.get_project_guidance()["entries"][0]


def test_human_approval_retires_the_pending_card(project_root: Path) -> None:
    service = _service(project_root)
    entry = _propose(service, "prefer natural units")
    assert entry["enabled"] is False

    approved = _approve(service, entry)
    assert approved["enabled"] is True
    assert approved["author_kind"] == "agent"

    assert _lesson_item_ids(service, entry["id"]) == set()


def test_disabling_an_auto_enabled_lesson_returns_it_to_pending(
    project_root: Path,
) -> None:
    service = _service(project_root)
    service.store.patch_config("workflow.auto_guidance", True)
    entry = _propose(service, "prefer natural units")

    service.store.update_project_guidance(
        [{**entry, "enabled": False}], actor="human"
    )
    disabled = service.store.get_project_guidance()["entries"][0]
    assert disabled["enabled"] is False
    assert _lesson_item_ids(service, entry["id"]) == {f"lesson:{entry['id']}"}

    _approve(service, disabled)
    assert _lesson_item_ids(service, entry["id"]) == set()


def test_auto_enable_never_activates_a_pending_lesson(project_root: Path) -> None:
    """The knob is read once, at propose time: flipping it on leaves lessons
    already pending exactly where they are."""
    service = _service(project_root)
    entry = _propose(service, "prefer natural units")
    service.store.patch_config("workflow.auto_guidance", True)

    assert service.store.get_project_guidance()["entries"][0]["enabled"] is False
    assert _lesson_item_ids(service, entry["id"]) == {f"lesson:{entry['id']}"}


def test_workflow_knob_subscription_lists_the_autonomy_leaves(
    project_root: Path,
) -> None:
    service = _service(project_root)
    knobs = service._subscription_workflow_knobs()["data"]["knobs"]
    for leaf in AUTONOMY_LEAVES:
        assert leaf in knobs
    assert "full_auto" in knobs

"""Reconciliation planning (sharing.md § Reconciliation, § Library API `reconcile.py`).

Every scenario is built from real projects: a workspace, a collaborator copied
from one of its checkpoints and diverging from it, and the checkpoints both
publish, materialized for comparison. The comparison state is the checkpoint the
two started from, as `history.py` would name it.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from openphysics.errors import ValidationError
from openphysics.sharing.canonical import file_unit_id, parse_file_unit_id
from openphysics.sharing.closure import contribution_closure, move_base_seed
from openphysics.sharing.diff import state_payloads
from openphysics.sharing.materialize import materialize
from openphysics.sharing.reconcile import (
    _expand_side,
    _plan,
    _rebind,
    apply_choices,
    dispositions_for,
    expand_answers,
    plan_move_base,
    plan_pull,
)
from openphysics.store.changelog import flag_cascade_json, flag_cascade_payload
from openphysics.sharing.types import (
    FileAnchor,
    IdentityEvent,
    UnitDisposition,
    UnitRef,
)

from sharing_lab import (
    Lab,
    file_import,
    goal,
    imported,
    node,
    paper,
    record_directory,
    uid,
    write,
)

pytestmark = pytest.mark.explicit_node_target


from openphysics.sharing.types import ComparisonStates, Holding, RecordedDisposition


def _against(lab: Lab, mine, incoming: str, *compared: str, **parts) -> dict:
    """The comparison input for ``incoming``: its research state against ``compared``."""
    answer = ComparisonStates(incoming=incoming, research=tuple(compared), **parts)
    named = set(compared) | {i for ids in parts.get("scopes", {}).values() for i in ids} | {
        i for ids in parts.get("units", {}).values() for i in ids
    }
    return {
        "comparison": [answer],
        "states": {checkpoint: lab.checkpoint(mine, checkpoint) for checkpoint in named},
    }


class _Held:
    """A `held_identities` answer: the members `named` holds, and any other
    member as `holdings` gives it."""

    def __init__(
        self,
        holdings: dict[tuple[str, str, str], Holding] | None = None,
        named: dict[tuple[str, str, str], Holding] | None = None,
    ) -> None:
        self.holdings = holdings or {}
        self.named = named or {}

    def held(self, source: str, family: str, member: str, unit: UnitRef) -> Holding | None:
        key = (source, family, member)
        return self.named.get(key) or self.holdings.get(key)

    def before_consideration(self, source: str) -> _Held:
        return _Held(
            holdings={key: holding for key, holding in self.holdings.items() if key[0] != source},
            named={key: holding for key, holding in self.named.items() if key[0] != source},
        )


def _held(
    recorded: dict[str, tuple[RecordedDisposition, ...]] | None = None,
    lineage: dict[str, dict[str, tuple[IdentityEvent, ...]]] | None = None,
) -> dict[str, _Held]:
    """`held` for the checkpoints a test gives records and lineage
    substitutions for: each member a substitution names, the side holding it as
    the lineage's substitutions say and the workspace as the records' say, each
    as itself where they do not."""
    recorded, lineage = recorded or {}, lineage or {}
    answer: dict[str, _Held] = {}
    for checkpoint in set(recorded) | set(lineage):
        side: dict[tuple[str, str, str], set[str]] = {}
        workspace: dict[tuple[str, str, str], set[str]] = {}
        for record in recorded.get(checkpoint, ()):
            for event in record.disposition.events:
                if event.kind == "substitution" and event.local_ref:
                    key = (record.source, event.member_family, event.source_ref)
                    workspace.setdefault(key, set()).add(event.local_ref)
        for source, events in lineage.get(checkpoint, {}).items():
            for event in events:
                if event.kind == "substitution" and event.local_ref:
                    key = (source, event.member_family, event.source_ref)
                    side.setdefault(key, set()).add(event.local_ref)
        answer[checkpoint] = _Held(named={
            key: Holding(
                side=frozenset(side.get(key, {key[2]})),
                workspace=frozenset(workspace.get(key, {key[2]})),
            )
            for key in side.keys() | workspace.keys()
        })
    return answer


# --- the design's A₁/A₂/B example, keep-both and labels ---------------------


def _divergent_definition(tmp_path: Path):
    """A supported by nothing, B depending on A; both sides edit A differently."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    horizon = goal(mine, "Horizon")
    a = node(mine, "A", "A0", horizon)
    b = node(mine, "B", "B0", horizon, dependencies=["A"])
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    node(mine, "A", "A1", horizon, update=True)
    node(theirs, "A", "A2", horizon, update=True)
    incoming = lab.publish(theirs)
    return lab, mine, horizon, a, b, common, incoming


def test_both_sides_editing_a_node_offers_the_alternatives(tmp_path: Path) -> None:
    lab, mine, _, a, b, common, incoming = _divergent_definition(tmp_path)
    source = lab.checkpoint(mine, incoming)
    plan = plan_pull(
        lab.workspace(mine), [source], **_against(lab, mine, incoming, common)
    )
    choice = plan.choices[f"unit:node:{a}"]
    assert choice.kind == "alternatives"
    assert choice.options == ("workspace", source.label, "keep_both")
    assert choice.selected is None
    assert plan.unresolved == (f"unit:node:{a}",)
    assert f"unit:node:{b}" not in plan.choices
    with pytest.raises(ValidationError):
        dispositions_for(plan, source)


def test_a_side_is_answered_by_its_label_or_the_first_12_characters_of_its_checkpoint(
    tmp_path: Path,
) -> None:
    """`sharing.md` §Choices: the prefix stands for the label, which the plan records."""
    lab, mine, _, a, _b, common, incoming = _divergent_definition(tmp_path)
    source = lab.checkpoint(mine, incoming)
    plan = plan_pull(lab.workspace(mine), [source], **_against(lab, mine, incoming, common))
    choice = f"unit:node:{a}"
    assert source.label.endswith(f":{incoming}")

    assert expand_answers(plan, {choice: incoming[:12]}) == {choice: source.label}
    by_prefix = apply_choices(plan, {choice: incoming[:12]})
    assert by_prefix.choices[choice].selected == source.label
    assert by_prefix.selections == apply_choices(plan, {choice: source.label}).selections
    with pytest.raises(ValidationError, match="offers"):
        apply_choices(plan, {choice: incoming[:11]})


def test_a_prefix_that_begins_two_sides_is_refused_and_another_text_passes_through() -> None:
    shared, other = "origin-aa:" + "0" * 64, "origin-bb:" + "0" * 63 + "1"
    options = ("workspace", shared, other, "keep_both")
    assert _expand_side("c", "0" * 63 + "1", options) == other
    assert _expand_side("c", "f" * 12, options) == "f" * 12
    assert _expand_side("c", "workspace", options) == "workspace"
    with pytest.raises(ValidationError, match="2 sides"):
        _expand_side("c", "0" * 12, options)


def test_keeping_both_alternatives_leaves_one_b_with_the_combined_dependencies(tmp_path: Path) -> None:
    """The design's section 5: B stays one node depending on A₁ and A₂."""
    lab, mine, horizon, a, b, common, incoming = _divergent_definition(tmp_path)
    source = lab.checkpoint(mine, incoming)
    plan = apply_choices(
        plan_pull(lab.workspace(mine), [source], **_against(lab, mine, incoming, common)),
        {f"unit:node:{a}": "keep_both"},
    )
    assert plan.unresolved == ()
    assert plan.selections[f"node:{a}"] == "keep_both"
    (substitution,) = plan.substitutions
    fresh = substitution.local_ref
    assert substitution == IdentityEvent(
        kind="substitution", member_family="node", source_ref=a, local_ref=fresh
    )
    assert fresh.startswith("node-") and fresh != a

    # The incoming copy lives under the fresh uid; the local copy keeps its own.
    assert plan.writes[f"node:{fresh}"]["content"] == "A2"
    assert f"node:{a}" not in plan.writes
    # One B, depending on both alternatives.
    assert sorted(plan.writes[f"node:{b}"]["dependencies"]) == sorted([a, fresh])
    assert [key for key in plan.writes if key.startswith("node:") and "B" == plan.writes[key]["label"]] == [f"node:{b}"]
    # Both alternatives carry a direct concern for repair.
    assert plan.writes[f"node_assessment:{a}"]["concern"]
    assert plan.writes[f"node_assessment:{fresh}"]["concern"]
    assert {c["cause"] for c in plan.assessments[a]["concerns"]} == {"alternative"}

    # The fresh copy's label collided with A's and takes the bulk suffix. Its
    # choice names it by the source identity and side, never the fresh uid.
    assert plan.label_renames == {f"node:{fresh}": f"A_{fresh.split('-')[1][:6].upper()}"}
    assert plan.choices[f"label:node:{a}@{source.label}"].selected == "suffix"

    # The Goal is retained, recording the substitution so the collaborator sees
    # their earlier work under the fresh uid.
    assert dispositions_for(plan, source) == (
        UnitDisposition(unit=UnitRef("goal", horizon), disposition="retained", events=(substitution,)),
    )


def test_a_label_collision_between_distinct_nodes_suffixes_the_incoming_one(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    horizon = goal(mine, "Horizon")
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    local = node(mine, "ENTROPY", "S = A/4", horizon)
    other = node(theirs, "ENTROPY", "S = A/4 + c", horizon)
    incoming = lab.publish(theirs)
    source = lab.checkpoint(mine, incoming)

    plan = plan_pull(lab.workspace(mine), [source], **_against(lab, mine, incoming, common))
    renamed = f"ENTROPY_{other.split('-')[1][:6].upper()}"
    assert plan.choices[f"unit:node:{other}"].selected == source.label
    assert plan.label_renames == {f"node:{other}": renamed}
    assert plan.writes[f"node:{other}"]["label"] == renamed
    assert f"node:{local}" not in plan.writes
    assert plan.unresolved == ()
    # A label rename rebinds nothing, so it is no identity event.
    assert dispositions_for(plan, source) == (
        UnitDisposition(unit=UnitRef("goal", horizon), disposition="retained"),
    )

    chosen = apply_choices(plan, {f"label:node:{other}": "ENTROPY_CORRECTED"})
    assert chosen.writes[f"node:{other}"]["label"] == "ENTROPY_CORRECTED"
    assert chosen.label_renames == {f"node:{other}": "ENTROPY_CORRECTED"}
    with pytest.raises(ValidationError):
        apply_choices(plan, {f"label:node:{other}": "ENTROPY"})


# --- files ------------------------------------------------------------------


def test_a_file_conflict_keeps_both_under_the_deterministic_rename(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    write(mine, "write-up/intro.tex", "draft")
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    write(mine, "write-up/intro.tex", "my intro")
    write(theirs, "write-up/intro.tex", "their intro")
    incoming = lab.publish(theirs)
    source = lab.checkpoint(mine, incoming)
    unit = file_unit_id(FileAnchor(kind="project"), "write-up/intro.tex")

    plan = plan_pull(lab.workspace(mine), [source], **_against(lab, mine, incoming, common))
    assert plan.choices[f"unit:research_file:{unit}"].options == ("workspace", source.label, "keep_both")
    assert plan.unresolved == (f"unit:research_file:{unit}",)

    kept = apply_choices(plan, {f"unit:research_file:{unit}": "keep_both"})
    renamed = file_unit_id(FileAnchor(kind="project"), f"write-up/intro_{incoming[:8]}.tex")
    assert kept.writes[f"research_file:{renamed}"]["path"] == f"write-up/intro_{incoming[:8]}.tex"
    assert f"research_file:{unit}" not in kept.writes
    event = IdentityEvent(kind="substitution", member_family="research_file", source_ref=unit, local_ref=renamed)
    assert kept.substitutions == (event,)
    assert dispositions_for(kept, source) == (
        UnitDisposition(unit=UnitRef("research_file", unit), disposition="retained", events=(event,)),
    )

    taken = apply_choices(plan, {f"unit:research_file:{unit}": source.label})
    assert taken.writes[f"research_file:{unit}"]["object"] == kept.writes[f"research_file:{renamed}"]["object"]
    assert taken.writes[f"research_file:{unit}"]["path"] == "write-up/intro.tex"
    assert dispositions_for(taken, source)[0].disposition == "retained"
    declined = apply_choices(plan, {f"unit:research_file:{unit}": "workspace"})
    assert declined.writes == {}
    assert dispositions_for(declined, source) == (
        UnitDisposition(unit=UnitRef("research_file", unit), disposition="rejected"),
    )


def test_a_renamed_path_holding_other_bytes_takes_the_counter(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    write(mine, "write-up/intro.tex", "draft")
    theirs = lab.clone(mine, "theirs")
    write(theirs, "write-up/intro.tex", "their intro")
    incoming = lab.publish(theirs)
    source = lab.checkpoint(mine, incoming)
    unit = file_unit_id(FileAnchor(kind="project"), "write-up/intro.tex")
    derived = f"write-up/intro_{incoming[:8]}.tex"

    write(mine, derived, "something else")
    plan = apply_choices(plan_pull(lab.workspace(mine), [source]), {f"unit:research_file:{unit}": "keep_both"})
    assert [event.local_ref for event in plan.substitutions] == [
        file_unit_id(FileAnchor(kind="project"), f"write-up/intro_{incoming[:8]}_2.tex")
    ]

    write(mine, derived, "their intro")
    same = apply_choices(plan_pull(lab.workspace(mine), [source]), {f"unit:research_file:{unit}": "keep_both"})
    assert [event.local_ref for event in same.substitutions] == [
        file_unit_id(FileAnchor(kind="project"), derived)
    ]
    assert same.writes.get(f"research_file:{file_unit_id(FileAnchor(kind='project'), derived)}") is not None


def test_a_record_directory_conflict_is_renamed_as_a_whole(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    theirs = lab.clone(mine, "theirs")
    reference = record_directory(mine, "calc.1_R1", {"run.py": "print(1)"})
    record_directory(theirs, "calc.1_R1", {"run.py": "print(2)", "out.txt": "2"})
    incoming = lab.publish(theirs)
    source = lab.checkpoint(mine, incoming)

    plan = apply_choices(
        plan_pull(lab.workspace(mine), [source]), {f"unit:record_directory:{reference}": "keep_both"}
    )
    renamed = f"{reference}_{incoming[:8]}"
    assert plan.writes[f"record_directory:{renamed}"]["path"] == renamed
    assert plan.substitutions == (
        IdentityEvent(kind="substitution", member_family="record_directory", source_ref=reference, local_ref=renamed),
    )


# --- default treatment ------------------------------------------------------


def _pair(tmp_path: Path):
    """A workspace and a collaborator copied from its published checkpoint."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    horizon = goal(mine, "Horizon")
    node(mine, "A", "A0", horizon)
    node(mine, "B", "B0", horizon, dependencies=["A"])
    common = lab.publish(mine)
    return lab, mine, lab.clone(mine, "theirs"), horizon, common


def _pull(lab: Lab, mine, incoming: str, common: str | None, **kwargs):
    source = lab.checkpoint(mine, incoming)
    comparison = {} if common is None else _against(lab, mine, incoming, common)
    return source, plan_pull(lab.workspace(mine), [source], **comparison, **kwargs)


def test_only_the_incoming_side_changing_offers_the_update(tmp_path: Path) -> None:
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    a = node(theirs, "A", "A1", horizon, update=True)
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    choice = plan.choices[f"unit:node:{a}"]
    assert (choice.kind, choice.selected) == ("update", source.label)
    assert plan.unresolved == ()
    assert plan.writes[f"node:{a}"]["content"] == "A1"
    declined = apply_choices(plan, {f"unit:node:{a}": "workspace"})
    assert f"node:{a}" not in declined.writes
    assert dispositions_for(declined, source) == (
        UnitDisposition(unit=UnitRef("goal", horizon), disposition="rejected"),
    )


def test_an_incoming_copy_left_as_the_comparison_had_it_keeps_the_workspace(tmp_path: Path) -> None:
    """The design's item 3: an authored unit unchanged on the incoming side."""
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    a = node(mine, "A", "A local", horizon, update=True)
    node(theirs, "C", "C0", horizon)
    _, plan = _pull(lab, mine, lab.publish(theirs), common)
    assert f"unit:node:{a}" not in plan.choices
    assert f"node:{a}" not in plan.writes
    assert plan.unresolved == ()


def test_without_a_comparison_state_differing_copies_are_alternatives(tmp_path: Path) -> None:
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    a = node(theirs, "A", "A1", horizon, update=True)
    gone = uid(theirs, "B")
    theirs.delete_node(label="B", actor="human")
    _, plan = _pull(lab, mine, lab.publish(theirs), None)
    assert plan.choices[f"unit:node:{a}"].kind == "alternatives"
    assert plan.choices[f"unit:node:{a}"].selected is None
    # Absence alone does not establish deletion.
    assert f"removal:node:{gone}" not in plan.choices
    assert UnitRef("node", gone) not in plan.deletions


def test_an_addition_defaults_to_the_incoming_side_and_can_be_rejected(tmp_path: Path) -> None:
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    fresh = node(theirs, "C", "C0", horizon, dependencies=["A"])
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    assert plan.choices[f"unit:node:{fresh}"].kind == "addition"
    assert plan.writes[f"node:{fresh}"]["content"] == "C0"
    assert f"node_assessment:{fresh}" in plan.writes
    # The node's assessment follows it rather than taking a choice of its own.
    assert not any(key.startswith("unit:node_assessment") for key in plan.choices)
    rejected = apply_choices(plan, {f"unit:node:{fresh}": "workspace"})
    assert f"node:{fresh}" not in rejected.writes
    assert f"node_assessment:{fresh}" not in rejected.writes


def test_a_recognized_removal_takes_the_keep_or_delete_decision(tmp_path: Path) -> None:
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    b = uid(theirs, "B")
    theirs.delete_node(label="B", actor="human")
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    choice = plan.choices[f"removal:node:{b}"]
    assert (choice.kind, choice.options, choice.selected) == ("removal", ("kept_flagged", "deleted"), None)
    assert f"removal:node:{b}" in plan.unresolved

    deleted = apply_choices(plan, {f"removal:node:{b}": "deleted"})
    assert UnitRef("node", b) in deleted.deletions
    removal = IdentityEvent(kind="removal", member_family="node", source_ref=b, decision="deleted")
    assert deleted.removals == (removal,)
    (disposition,) = [d for d in dispositions_for(deleted, source) if d.unit == UnitRef("goal", horizon)]
    assert disposition.disposition == "retained"
    assert removal in disposition.events

    kept = apply_choices(plan, {f"removal:node:{b}": "kept_flagged"})
    assert UnitRef("node", b) not in kept.deletions
    assert kept.writes[f"node_assessment:{b}"]["concern"]
    assert kept.removals == (
        IdentityEvent(kind="removal", member_family="node", source_ref=b, decision="kept_flagged"),
    )


def test_a_removed_goal_carries_its_nodes_with_one_decision(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    horizon = goal(mine, "Horizon")
    side = goal(mine, "Side")
    node(mine, "A", "A0", horizon)
    s1 = node(mine, "S1", "s", side)
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    theirs.delete_node(label="S1", actor="human")
    theirs.target_delete(side, actor="human")
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    assert f"removal:goal:{side}" in plan.unresolved
    assert f"removal:node:{s1}" not in plan.choices
    deleted = apply_choices(plan, {f"removal:goal:{side}": "deleted"})
    assert {UnitRef("goal", side), UnitRef("node", s1)} <= set(deleted.deletions)
    (disposition,) = [d for d in dispositions_for(deleted, source) if d.unit == UnitRef("goal", side)]
    assert {(e.member_family, e.source_ref, e.decision) for e in disposition.events} == {
        ("goal", side, "deleted"),
        ("node", s1, "deleted"),
    }


def test_several_incoming_sides_proposing_different_results_are_alternatives(tmp_path: Path) -> None:
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    third = lab.clone(theirs, "third")
    a = node(theirs, "A", "A theirs", horizon, update=True)
    node(third, "A", "A third", horizon, update=True)
    first_id, second_id = lab.publish(theirs), lab.publish(third)
    first, second = lab.checkpoint(mine, first_id), lab.checkpoint(mine, second_id)
    base = lab.checkpoint(mine, common)
    plan = plan_pull(
        lab.workspace(mine), [first, second],
        comparison=[ComparisonStates(first_id, (common,)), ComparisonStates(second_id, (common,))],
        states={common: base},
    )
    choice = plan.choices[f"unit:node:{a}"]
    assert choice.kind == "alternatives" and choice.selected is None
    assert choice.options == ("workspace", first.label, second.label, "keep_both")
    both = apply_choices(plan, {f"unit:node:{a}": "keep_both"})
    assert len(both.substitutions) == 2
    assert {both.writes[f"node:{event.local_ref}"]["content"] for event in both.substitutions} == {
        "A theirs", "A third",
    }


def test_the_same_change_from_two_sides_is_one_proposal(tmp_path: Path) -> None:
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    third = lab.clone(theirs, "third")
    a = node(theirs, "A", "A1", horizon, update=True)
    node(third, "A", "A1", horizon, update=True)
    first_id, second_id = lab.publish(theirs), lab.publish(third)
    base = lab.checkpoint(mine, common)
    first = lab.checkpoint(mine, first_id)
    plan = plan_pull(
        lab.workspace(mine), [first, lab.checkpoint(mine, second_id)],
        comparison=[ComparisonStates(first_id, (common,)), ComparisonStates(second_id, (common,))],
        states={common: base},
    )
    assert plan.choices[f"unit:node:{a}"].kind == "update"
    assert plan.choices[f"unit:node:{a}"].selected == first.label


# --- relationships ----------------------------------------------------------


def test_dependency_changes_merge_element_by_element(tmp_path: Path) -> None:
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    node(mine, "D", "D0", horizon)
    node(mine, "B", "B0", horizon, dependencies=["A", "D"], update=True)
    node(theirs, "E", "E0", horizon)
    b = node(theirs, "B", "B0", horizon, dependencies=["E"], update=True)
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    choice = plan.choices[f"relationship:node:{b}:dependencies"]
    assert choice.selected == source.label
    # Their removal of A and addition of E apply; my addition of D stays.
    assert sorted(plan.writes[f"node:{b}"]["dependencies"]) == sorted([uid(mine, "D"), uid(theirs, "E")])
    kept = apply_choices(plan, {f"relationship:node:{b}:dependencies": "workspace"})
    assert f"node:{b}" not in kept.writes


# --- revisiting and recorded substitutions ---------------------------------


def _kept_both_and_installed(tmp_path: Path):
    """Pull a divergent A, keep both, install, and record the consideration."""
    lab, mine, horizon, a, _, common, incoming = _divergent_definition(tmp_path)
    source = lab.checkpoint(mine, incoming)
    plan = apply_choices(
        plan_pull(lab.workspace(mine), [source], **_against(lab, mine, incoming, common)),
        {f"unit:node:{a}": "keep_both"},
    )
    from sharing_lab import install

    install(mine, plan)
    # What `history.py` then answers about the source: the pending row's
    # dispositions, for a Pull of the source or of anything in whose lineage it is.
    records = tuple(
        RecordedDisposition(incoming, None, unit) for unit in dispositions_for(plan, source)
    )
    fresh = plan.substitutions[0].local_ref
    return lab, mine, horizon, a, fresh, incoming, records


def test_a_later_change_to_a_kept_both_copy_reaches_its_alternative(tmp_path: Path) -> None:
    """The recorded substitution says which local node continues the incoming lineage."""
    lab, mine, horizon, a, fresh, incoming, records = _kept_both_and_installed(tmp_path)
    from openphysics.store import OpenPhysicsStore

    # The collaborator publishes a child of their checkpoint with A edited again.
    theirs = OpenPhysicsStore(lab.root / "theirs")
    node(theirs, "A", "A3", horizon, update=True)
    child = lab.publish(theirs)
    source = lab.checkpoint(mine, child)
    # Each side is aligned through its own records: the comparison state's
    # are the pending row's too, since the row names it.
    recorded = {child: records, incoming: records}
    plan = plan_pull(
        lab.workspace(mine), [source], held=_held(recorded=recorded), **_against(lab, mine, child, incoming)
    )
    assert plan.choices[f"unit:node:{fresh}"].kind == "update"
    assert plan.writes[f"node:{fresh}"]["content"] == "A3"
    assert f"unit:node:{a}" not in plan.choices
    assert f"node:{a}" not in plan.writes

    # Without the recorded substitution the change lands on the local copy's uid.
    unaligned = plan_pull(lab.workspace(mine), [source], **_against(lab, mine, child, incoming))
    assert unaligned.choices[f"unit:node:{a}"].kind == "alternatives"


def test_an_ordinary_repeat_is_a_no_op_and_revisit_offers_the_material_again(tmp_path: Path) -> None:
    lab, mine, _, a, fresh, incoming, records = _kept_both_and_installed(tmp_path)
    recorded = {incoming: records}
    source = lab.checkpoint(mine, incoming)
    repeat = plan_pull(
        lab.workspace(mine), [source], held=_held(recorded=recorded), **_against(lab, mine, incoming, incoming)
    )
    assert repeat.choices == {} and repeat.writes == {} and repeat.deletions == ()

    # A Revisit sets the recorded dispositions aside, and history answers with
    # the rest of what the draft covers (ruling R14): here, nothing.
    revisit = plan_pull(lab.workspace(mine), [source], held=_held(recorded=recorded), revisit=[incoming])
    assert revisit.choices[f"unit:node:{a}"].kind == "alternatives"
    assert f"removal:node:{fresh}" not in revisit.choices


def test_every_dependent_of_a_kept_both_node_gains_the_fresh_uid(tmp_path: Path) -> None:
    """Whatever order the uids sort in, the substitution is known before any write."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    horizon = goal(mine, "Horizon")
    a = node(mine, "A", "A0", horizon)
    dependents = [node(mine, f"D{index}", f"d{index}", horizon, dependencies=["A"]) for index in range(8)]
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    node(mine, "A", "A1", horizon, update=True)
    node(theirs, "A", "A2", horizon, update=True)
    incoming = lab.publish(theirs)
    source, plan = _pull(lab, mine, incoming, common)
    plan = apply_choices(plan, {f"unit:node:{a}": "keep_both"})
    fresh = plan.substitutions[0].local_ref
    for dependent in dependents:
        assert sorted(plan.writes[f"node:{dependent}"]["dependencies"]) == sorted([a, fresh])


def test_evidence_about_a_declined_statement_stays_behind(tmp_path: Path) -> None:
    """A judgment of the incoming copy follows the decision on that copy."""
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    a = node(mine, "A", "A mine", horizon, update=True)
    node(theirs, "A", "A theirs", horizon, update=True)
    theirs.judge_node(label="A", verdict="NOISSUE", feedback="stands", role_set="reviewer", actor="agent")
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    judgments = [key for key in plan.writes if key.startswith("node_review_judgment:")]
    assert judgments == []
    assert not any(key.startswith("unit:node_review_judgment") for key in plan.choices)

    taken = apply_choices(plan, {f"unit:node:{a}": source.label})
    (judgment,) = [key for key in taken.writes if key.startswith("node_review_judgment:")]
    assert taken.writes[judgment]["node"] == a

    both = apply_choices(plan, {f"unit:node:{a}": "keep_both"})
    fresh = both.substitutions[0].local_ref
    (judgment,) = [key for key in both.writes if key.startswith("node_review_judgment:")]
    assert both.writes[judgment]["node"] == fresh


# --- trust selection --------------------------------------------------------


def _reviewed_elsewhere(tmp_path: Path):
    """The collaborator verified A; the workspace's copy is the same statement."""
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    theirs.judge_node(label="A", verdict="NOISSUE", feedback="stands", role_set="reviewer", actor="agent")
    return lab, mine, theirs, horizon, common, uid(mine, "A")


def test_the_higher_review_state_is_selected_by_default(tmp_path: Path) -> None:
    lab, mine, theirs, _, common, a = _reviewed_elsewhere(tmp_path)
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    assert plan.trust_policy == "higher"
    assert plan.writes[f"node_assessment:{a}"]["review_state"] == "local_verified"
    assert plan.assessments[a]["selected"] == source.label
    assert plan.assessments[a]["candidates"]["workspace"]["review_state"] == "unreviewed"


def test_the_lower_policy_and_a_preferred_source_select_otherwise(tmp_path: Path) -> None:
    lab, mine, theirs, _, common, a = _reviewed_elsewhere(tmp_path)
    incoming = lab.publish(theirs)
    _, lower = _pull(lab, mine, incoming, common, policy="lower")
    assert f"node_assessment:{a}" not in lower.writes
    source, preferred = _pull(lab, mine, incoming, common, policy="prefer_source", prefer_source=incoming)
    assert preferred.prefer_source == source.label
    assert preferred.writes[f"node_assessment:{a}"]["review_state"] == "local_verified"
    with pytest.raises(ValidationError):
        _pull(lab, mine, incoming, common, policy="prefer_source", prefer_source="elsewhere")
    with pytest.raises(ValidationError):
        _pull(lab, mine, incoming, common, prefer_source=incoming)


def test_reviewing_individually_makes_each_disagreement_a_choice(tmp_path: Path) -> None:
    lab, mine, theirs, _, common, a = _reviewed_elsewhere(tmp_path)
    source, plan = _pull(lab, mine, lab.publish(theirs), common, policy="individual")
    assert plan.choices[f"review:{a}"].options == ("workspace", source.label)
    assert f"review:{a}" in plan.unresolved
    answered = apply_choices(plan, {f"review:{a}": "workspace"})
    assert f"node_assessment:{a}" not in answered.writes


def test_incoming_locks_are_offered_and_the_workspace_lock_is_kept(tmp_path: Path) -> None:
    lab, mine, theirs, _, common, a = _reviewed_elsewhere(tmp_path)
    theirs.lock_node(label="A", actor="human")
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    lock = plan.choices[f"lock:{a}"]
    assert (lock.options, lock.selected) == (("workspace", source.label), "workspace")
    assert plan.writes[f"node_assessment:{a}"]["locked"] is False
    locked = apply_choices(plan, {f"lock:{a}": source.label})
    assert locked.writes[f"node_assessment:{a}"]["locked"] is True


def test_a_concern_on_any_participating_copy_stays_active(tmp_path: Path) -> None:
    lab, mine, theirs, _, common = _pair(tmp_path)
    b = uid(mine, "B")
    theirs.flag_node(label="B", reason="the bound is off", actor="human")
    _, plan = _pull(lab, mine, lab.publish(theirs), common)
    assert plan.writes[f"node_assessment:{b}"]["concern"] == {"reason": "the bound is off"}
    assert plan.assessments[b]["concerns"] == ({"side": plan.sources[0], "reason": "the bound is off"},)


def test_a_non_ordered_assessment_keeps_the_workspace_value_and_offers_the_other(tmp_path: Path) -> None:
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    # The workflow transition that moves a Goal's state, stood in for directly.
    with theirs._write_transaction() as connection:
        connection.execute("UPDATE targets SET state = 'ready' WHERE id = ?", (horizon,))
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    choice = plan.choices[f"non_ordered:goal:{horizon}"]
    assert (choice.options, choice.selected) == (("workspace", source.label), "workspace")
    assert f"goal:{horizon}" not in plan.writes
    assert plan.non_ordered[f"goal:{horizon}"]["candidates"][source.label] == {"state": "ready"}
    taken = apply_choices(plan, {f"non_ordered:goal:{horizon}": source.label})
    assert taken.writes[f"goal:{horizon}"]["state"] == "ready"


# --- change records follow the decision on the field they record ------------


def _records(plan, *operations: str) -> list[tuple[str, str | None]]:
    """The change records the plan writes of ``operations``: each one's
    operation and the node it names."""
    return sorted(
        (payload["operation"], payload.get("node"))
        for key, payload in plan.writes.items()
        if key.startswith("change_event:") and payload["operation"] in operations
    )


def test_a_lock_record_follows_the_lock_decision(tmp_path: Path) -> None:
    """The lock's record follows `lock:`: declined by default, so not written
    and the side's Goal is rejected; taken, it is written with the lock."""
    lab, mine, theirs, _, common, a = _reviewed_elsewhere(tmp_path)
    mine.judge_node(label="A", verdict="NOISSUE", feedback="stands", role_set="reviewer", actor="agent")
    common = lab.publish(mine)
    theirs = lab.clone(mine, "locker")
    theirs.lock_node(label="A", actor="human")
    source, plan = _pull(lab, mine, lab.publish(theirs), common)

    assert plan.choices[f"lock:{a}"].selected == "workspace"
    assert _records(plan, "lock") == []
    assert not any(key.startswith("unit:change_event:") for key in plan.choices)
    assert [unit.disposition for unit in dispositions_for(plan, source)] == ["rejected"]
    locked = apply_choices(plan, {f"lock:{a}": source.label})
    assert locked.writes[f"node_assessment:{a}"]["locked"] is True
    assert _records(locked, "lock") == [("lock", a)]


def _locked_and_verified(store) -> None:
    store.judge_node(label="A", verdict="NOISSUE", feedback="stands", role_set="reviewer", actor="agent")
    store.lock_node(label="A", actor="human")


def test_an_unlock_and_its_reverification_follow_the_lock_decision(tmp_path: Path) -> None:
    """A status record follows the trust selection as a whole: the collaborator's
    unlock re-verifies A at once, and both records follow `lock:`, left behind
    while the workspace keeps A locked and written once the unlock is taken."""
    lab, mine, _, _, _ = _pair(tmp_path)
    _locked_and_verified(mine)
    common = lab.publish(mine)
    theirs = lab.clone(mine, "unlocker")
    theirs.unlock_node(label="A", actor="human")
    a = uid(mine, "A")
    source, plan = _pull(lab, mine, lab.publish(theirs), common)

    assert plan.choices[f"lock:{a}"].selected == "workspace"
    assert not any(key.startswith("unit:change_event:") for key in plan.choices)
    assert _records(plan, "unlock", "verify") == []
    taken = apply_choices(plan, {f"lock:{a}": source.label})
    assert _records(taken, "unlock", "verify") == [("unlock", a), ("verify", a)]


def test_an_unlock_cascade_follows_the_unlocked_nodes_lock_decision(tmp_path: Path) -> None:
    """A stays provisional on its unlock, Z having lost its verification while A
    was locked, so B, resting on A, is demoted in A's cascade. B's own trust did
    not change: its `unverify` follows A's lock decision with A's own record."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    horizon = goal(mine, "Horizon")
    node(mine, "Z", "z0", horizon)
    node(mine, "A", "a0", horizon, dependencies=["Z"])
    b = node(mine, "B", "b0", horizon, dependencies=["A"])
    for label in ("Z", "A"):
        mine.judge_node(label=label, verdict="NOISSUE", feedback="stands", role_set="reviewer", actor="agent")
    mine.lock_node(label="A", actor="human")
    node(mine, "Z", "z1", horizon, update=True)
    mine.judge_node(label="B", verdict="NOISSUE", feedback="stands", role_set="reviewer", actor="agent")
    common = lab.publish(mine)
    theirs = lab.clone(mine, "unlocker")
    theirs.unlock_node(label="A", actor="human")
    a = uid(mine, "A")
    source, plan = _pull(lab, mine, lab.publish(theirs), common)

    assert plan.choices[f"lock:{a}"].selected == "workspace"
    assert not any(key.startswith("unit:change_event:") for key in plan.choices)
    assert _records(plan, "unlock", "unverify") == []
    taken = apply_choices(plan, {f"lock:{a}": source.label})
    assert _records(taken, "unlock", "unverify") == [("unlock", a), ("unverify", b)]


def _offered_records(plan) -> list[str]:
    """The operations of the change records a plan offers on their own."""
    (source,) = plan.basis.sources
    return sorted(
        source.side.get("change_event", key.split(":", 2)[2])["operation"]
        for key in plan.choices
        if key.startswith("unit:change_event:")
    )


@pytest.mark.parametrize("declined_edit", [False, True], ids=["unchanged", "declined-edit"])
def test_a_flag_record_goes_with_its_flag_event(tmp_path: Path, declined_edit: bool) -> None:
    """The collaborator's flag keeps its concern active on the result (ruling
    R5), and its `flag` and `flag_cascade` records go with the flag event:
    written wherever the result holds A, whatever its statement's decision,
    and never offered on their own."""
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    if declined_edit:
        node(theirs, "A", "A1", horizon, update=True)
    theirs.flag_node(label="A", reason="sign wrong", actor="human")
    a = uid(mine, "A")
    _, plan = _pull(lab, mine, lab.publish(theirs), common)
    if declined_edit:
        plan = apply_choices(plan, {f"unit:node:{a}": "workspace"})

    assert _offered_records(plan) == []
    assert _records(plan, "flag", "flag_cascade") == [("flag", a), ("flag_cascade", a)]
    assert plan.writes[f"node_assessment:{a}"]["concern"] == {"reason": "sign wrong"}


@pytest.mark.parametrize("workspace_keeps", [True, False], ids=["concern-kept", "concern-cleared"])
def test_an_unflag_record_follows_the_results_concern(
    tmp_path: Path, workspace_keeps: bool
) -> None:
    """A was flagged when the collaborator copied it, and they cleared the flag.
    Where the workspace still holds the concern, the result keeps it active
    (ruling R5) and the `unflag` record is left behind; where the workspace
    cleared it too, the result's concern is cleared and the record written.
    Neither is offered on its own."""
    lab, mine, _, horizon, _ = _pair(tmp_path)
    mine.flag_node(label="A", reason="sign wrong", actor="human")
    common = lab.publish(mine)
    theirs = lab.clone(mine, "clearer")
    theirs.flag_node(label="A", flagged=False, actor="human")
    if not workspace_keeps:
        mine.flag_node(label="A", flagged=False, actor="human")
    a = uid(mine, "A")
    _, plan = _pull(lab, mine, lab.publish(theirs), common)

    assert _offered_records(plan) == []
    result = (
        plan.writes.get(f"node_assessment:{a}")
        or state_payloads(lab.workspace(mine))["node_assessment"][a]
    )
    unflags = _records(plan, "unflag", "unflag_cascade")
    if workspace_keeps:
        assert result["concern"] == {"reason": "sign wrong"}
        assert unflags == []
    else:
        assert result.get("concern") is None
        assert unflags == [("unflag", a), ("unflag_cascade", a)]


def test_a_review_record_follows_the_review_selection(tmp_path: Path) -> None:
    """The collaborator's review pass is written where the result takes their
    review, and left behind where it keeps the workspace's."""
    lab, mine, theirs, _, common, a = _reviewed_elsewhere(tmp_path)
    incoming = lab.publish(theirs)

    _, higher = _pull(lab, mine, incoming, common)
    assert _records(higher, "review_pass", "verify") == [("review_pass", a), ("verify", a)]
    _, lower = _pull(lab, mine, incoming, common, policy="lower")
    assert _records(lower, "review_pass", "verify") == []
    assert not {"review_pass", "verify"} & set(_offered_records(lower))


def _resolved_stage(tmp_path: Path, *, mine_resolves: bool):
    """A prenode's Stage the collaborator abandoned, and the workspace too
    where ``mine_resolves``, by another hand."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    horizon = goal(mine, "Horizon")
    handle = mine.store_prenode(
        label_stem="bound", description="b", content="S", target=horizon,
        role_set="calculator", actor="agent",
    ).draft.draft_handle
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    theirs.mark_draft_resolved(draft_handle=handle, resolution_state="abandoned", note="dead end", actor="human")
    if mine_resolves:
        mine.mark_draft_resolved(draft_handle=handle, resolution_state="abandoned", note="mine", actor="agent")
    with mine.read_transaction() as connection:
        stage = str(connection.execute("SELECT uid FROM draft_handles").fetchone()["uid"])
    return lab, mine, horizon, stage, common, lab.publish(theirs)


def test_a_stage_resolution_is_a_non_ordered_choice_its_record_follows(tmp_path: Path) -> None:
    """A Pull keeps the workspace's open Stage and offers the abandonment; the
    abandonment's record follows that answer."""
    lab, mine, _, stage, common, incoming = _resolved_stage(tmp_path, mine_resolves=False)
    source, plan = _pull(lab, mine, incoming, common)

    key = f"non_ordered:stage:{stage}"
    choice = plan.choices[key]
    assert (choice.kind, choice.options, choice.selected) == (
        "non_ordered", ("workspace", source.label), "workspace"
    )
    assert choice.fields == ("resolution_state", "resolved_by")
    assert plan.unresolved == () and f"stage:{stage}" not in plan.writes
    assert _records(plan, "resolve_draft") == []
    taken = apply_choices(plan, {key: source.label})
    assert taken.writes[f"stage:{stage}"]["resolution_state"] == "abandoned"
    assert [operation for operation, _ in _records(taken, "resolve_draft")] == ["resolve_draft"]


def test_a_move_base_offers_a_stage_resolution_both_sides_changed(tmp_path: Path) -> None:
    """The Stage's Goal is carried local work, and both the workspace and the
    target abandoned it, by different hands: the target's resolution is offered
    with the workspace's selected, and its record follows the answer."""
    lab, mine, horizon, stage, common, target = _resolved_stage(tmp_path, mine_resolves=True)
    target_state, _, plan = _move_base(lab, mine, target, common)

    key = f"non_ordered:stage:{stage}"
    assert UnitRef("goal", horizon) in _carried(lab, mine, common)
    assert plan.choices[key].selected == "workspace" and plan.unresolved == ()
    assert len(_records(plan, "resolve_draft")) == 0
    taken = apply_choices(plan, {key: target_state.label})
    assert taken.writes[f"stage:{stage}"]["resolved_by"] == "human"
    assert len(_records(taken, "resolve_draft")) == 1


def _renamed(tmp_path: Path):
    """The collaborator renamed A and B; the workspace renamed B too."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    mine.update_labels_locked(False)
    horizon = goal(mine, "Horizon")
    a = node(mine, "A", "A0", horizon)
    b = node(mine, "B", "B0", horizon)
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    theirs.update_labels_locked(False)
    theirs.rename_node(label="A", new_label="ALPHA", actor="human")
    theirs.rename_node(label="B", new_label="BETA", actor="human")
    mine.rename_node(label="B", new_label="BEE", actor="human")
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    return source, plan, a, b


def test_a_label_is_a_field_choice_its_rename_record_follows(tmp_path: Path) -> None:
    """A rename only the collaborator made is an update defaulting to them; one
    both sides made is unresolved. Each rename's record follows its answer."""
    source, plan, a, b = _renamed(tmp_path)

    alpha, beta = f"field:node:{a}:label", f"field:node:{b}:label"
    assert (plan.choices[alpha].kind, plan.choices[alpha].selected) == ("field", source.label)
    assert plan.choices[alpha].options == ("workspace", source.label)
    assert plan.choices[beta].selected is None and plan.unresolved == (beta,)
    assert plan.writes[f"node:{a}"]["label"] == "ALPHA"
    assert _records(plan, "rename") == [("rename", a)]

    taken = apply_choices(plan, {beta: source.label})
    assert taken.writes[f"node:{b}"]["label"] == "BETA"
    assert _records(taken, "rename") == sorted([("rename", a), ("rename", b)])
    declined = apply_choices(plan, {alpha: "workspace", beta: "workspace"})
    assert f"node:{a}" not in declined.writes and f"node:{b}" not in declined.writes
    assert _records(declined, "rename") == []
    assert [unit.disposition for unit in dispositions_for(declined, source)] == ["rejected"]


def test_a_node_note_is_a_field_choice_its_update_record_follows(tmp_path: Path) -> None:
    """A node's notes are a field of their own: the collaborator's edit defaults
    to them, one both sides made is unresolved, and the edit's record follows
    the answer."""
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    a = node(theirs, "A", "A0", horizon, update=True, notes="theirs")
    b = node(theirs, "B", "B0", horizon, dependencies=["A"], update=True, notes="theirs")
    node(mine, "B", "B0", horizon, dependencies=["A"], update=True, notes="mine")
    source, plan = _pull(lab, mine, lab.publish(theirs), common)

    one, both = f"field:node:{a}:notes", f"field:node:{b}:notes"
    assert (plan.choices[one].kind, plan.choices[one].selected) == ("field", source.label)
    assert plan.choices[both].selected is None and plan.unresolved == (both,)
    assert plan.writes[f"node:{a}"]["notes"] == "theirs"
    assert _records(plan, "update") == [("update", a)]
    declined = apply_choices(plan, {one: "workspace", both: "workspace"})
    assert f"node:{a}" not in declined.writes and _records(declined, "update") == []
    taken = apply_choices(plan, {both: source.label})
    assert taken.writes[f"node:{b}"]["notes"] == "theirs"
    assert _records(taken, "update") == sorted([("update", a), ("update", b)])


# --- required support -------------------------------------------------------


def test_new_work_needing_discarded_support_is_exposed(tmp_path: Path) -> None:
    """The design's item 3: C needs an A the workspace discarded."""
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    node(mine, "B", "B0", horizon, dependencies=[], update=True)
    a = uid(mine, "A")
    mine.delete_node(label="A", actor="human")
    c = node(theirs, "C", "C0", horizon, dependencies=["A"])
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    support = f"support:node:{c}:node:{a}"
    assert plan.choices[support].options == ("include", "exclude")
    assert plan.choices[support].related == UnitRef("node", a)
    assert support in plan.unresolved

    included = apply_choices(plan, {support: "include"})
    assert included.writes[f"node:{a}"]["content"] == "A0"
    assert included.choices[support].selected == "include"
    assert support not in included.unresolved
    excluded = apply_choices(plan, {support: "exclude"})
    assert f"node:{c}" not in excluded.writes
    assert excluded.unresolved == ()


def test_an_unknown_choice_or_option_is_refused(tmp_path: Path) -> None:
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    a = node(theirs, "A", "A1", horizon, update=True)
    _, plan = _pull(lab, mine, lab.publish(theirs), common)
    with pytest.raises(ValidationError):
        apply_choices(plan, {"unit:node:nowhere": "workspace"})
    with pytest.raises(ValidationError):
        apply_choices(plan, {f"unit:node:{a}": "somewhere"})


# --- Move Base --------------------------------------------------------------


def _carried(lab: Lab, store, base: str | None):
    """The Move Base contribution: the closure of the seed against ``base``."""
    from openphysics.sharing.types import CaptureContext, OriginDraft

    context = CaptureContext(store=store, paths=store.paths, scope=())
    draft = OriginDraft(origin_id=lab.origin.identity().origin_id, base_checkpoint=base)
    materialized = None if base is None else materialize(lab.origin, base, store.paths)
    return contribution_closure(context, move_base_seed(context, draft, materialized))


def _move_base(lab: Lab, mine, target: str, base: str | None, **kwargs):
    target_state = lab.checkpoint(mine, target)
    base_state = None if base is None else lab.checkpoint(mine, base)
    plan = plan_move_base(
        lab.workspace(mine), target_state, base_state, _carried(lab, mine, base), **kwargs
    )
    return target_state, base_state, plan


def test_a_clean_move_base_adopts_the_target(tmp_path: Path) -> None:
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    a = node(theirs, "A", "A1", horizon, update=True)
    b = uid(theirs, "B")
    node(theirs, "B", "B0", horizon, dependencies=[], update=True)
    theirs.delete_node(label="B", actor="human")
    fresh = node(theirs, "C", "C0", horizon)
    theirs.judge_node(label="A", verdict="NOISSUE", feedback="stands", role_set="reviewer", actor="agent")
    theirs.lock_node(label="A", actor="human")
    # The workflow transition that moves a Goal's state, stood in for directly.
    with theirs._write_transaction() as connection:
        connection.execute("UPDATE targets SET state = 'ready' WHERE id = ?", (horizon,))
    target = lab.publish(theirs)

    assert _carried(lab, mine, common) == ()
    target_state, _, plan = _move_base(lab, mine, target, common)
    assert plan.operation == "move_base"
    assert plan.sources == (target_state.label,)
    assert plan.choices == {} and plan.unresolved == ()
    assert plan.writes[f"node:{a}"]["content"] == "A1"
    assert plan.writes[f"node:{fresh}"]["content"] == "C0"
    assert UnitRef("node", b) in plan.deletions
    assert plan.writes[f"node_assessment:{a}"]["locked"] is True
    assert plan.writes[f"node_assessment:{a}"]["review_state"] == "local_verified"
    assert plan.writes[f"goal:{horizon}"]["state"] == "ready"

    from sharing_lab import install

    install(mine, plan)
    for family in ("node", "goal"):
        remaining = {
            key for key in apply_choices(
                plan_move_base(lab.workspace(mine), target_state, lab.checkpoint(mine, common), ()), {}
            ).writes
            if key.startswith(f"{family}:")
        }
        assert remaining == set()


def test_a_local_deletion_is_carried_as_a_removal_decision(tmp_path: Path) -> None:
    """The U7 hand-off: n1 deleted locally, its Goal untouched, the target still holding n1."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    g = goal(mine, "G")
    n1 = node(mine, "N1", "n1", g)
    n2 = node(mine, "N2", "n2", g)
    base = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    mine.delete_node(label="N1", actor="human")
    node(theirs, "N2", "n2 revised", g, update=True)
    target = lab.publish(theirs)

    # G's own object is unchanged, so the seed does not carry it.
    assert UnitRef("goal", g) not in _carried(lab, mine, base)
    target_state, base_state, plan = _move_base(lab, mine, target, base)
    removal = plan.choices[f"removal:node:{n1}"]
    assert (removal.selected, removal.sources) == ("deleted", (base_state.label,))
    assert plan.unresolved == ()
    # n1 does not come back; the rest of G adopts the target.
    assert f"node:{n1}" not in plan.writes
    assert plan.writes[f"node:{n2}"]["content"] == "n2 revised"
    event = IdentityEvent(kind="removal", member_family="node", source_ref=n1, decision="deleted")
    assert plan.removals == (event,)
    assert dispositions_for(plan, base_state) == (
        UnitDisposition(unit=UnitRef("goal", g), disposition="retained", events=(event,)),
    )
    assert UnitDisposition(unit=UnitRef("goal", g), disposition="retained", events=(event,)) in (
        dispositions_for(plan, lab.workspace(mine))
    )

    kept = apply_choices(plan, {f"removal:node:{n1}": "kept_flagged"})
    assert kept.writes[f"node:{n1}"]["content"] == "n1"
    assert kept.writes[f"node_assessment:{n1}"]["concern"]


def test_a_local_deletion_the_target_changed_is_an_open_decision(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    g = goal(mine, "G")
    n1 = node(mine, "N1", "n1", g)
    base = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    mine.delete_node(label="N1", actor="human")
    node(theirs, "N1", "n1 revised", g, update=True)
    _, _, plan = _move_base(lab, mine, lab.publish(theirs), base)
    assert plan.choices[f"removal:node:{n1}"].selected is None
    assert f"removal:node:{n1}" in plan.unresolved


def test_carried_work_is_combined_with_the_target(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    g = goal(mine, "G")
    n1 = node(mine, "N1", "n1", g)
    n2 = node(mine, "N2", "n2", g)
    base = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    node(mine, "N2", "n2 mine", g, update=True)
    local = node(mine, "N3", "n3 mine", g, dependencies=["N1"])
    node(theirs, "N1", "n1 theirs", g, update=True)
    target_state, _, plan = _move_base(lab, mine, lab.publish(theirs), base)
    assert UnitRef("goal", g) in _carried(lab, mine, base)
    # Only the target changed n1: taken without an offer.
    assert f"unit:node:{n1}" not in plan.choices
    assert plan.writes[f"node:{n1}"]["content"] == "n1 theirs"
    # Only the workspace changed n2, and n3 is local: both carried as they are.
    assert f"node:{n2}" not in plan.writes and f"node:{local}" not in plan.writes
    assert UnitRef("node", local) not in plan.deletions
    assert plan.unresolved == ()

    node(theirs, "N2", "n2 theirs", g, update=True)
    _, _, conflicted = _move_base(lab, mine, lab.publish(theirs), base)
    choice = conflicted.choices[f"unit:node:{n2}"]
    assert choice.kind == "alternatives" and choice.selected is None
    kept = apply_choices(conflicted, {f"unit:node:{n2}": "keep_both"})
    (substitution,) = kept.substitutions
    assert kept.writes[f"node:{substitution.local_ref}"]["content"] == "n2 theirs"
    (target_disposition,) = [
        d for d in dispositions_for(kept, lab.checkpoint(mine, conflicted.sources[0].split(":")[1]))
        if d.unit == UnitRef("goal", g)
    ]
    assert substitution in target_disposition.events


def test_a_move_base_with_no_base_carries_everything_and_removes_nothing(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    g = goal(mine, "G")
    n1 = node(mine, "N1", "n1", g)
    theirs = lab.clone(mine, "theirs")
    local = node(mine, "LOCAL", "only here", g)
    node(theirs, "N1", "n1 theirs", g, update=True)
    elsewhere = node(theirs, "ELSEWHERE", "only there", g)
    target_state, _, plan = _move_base(lab, mine, lab.publish(theirs), None)
    assert plan.choices[f"unit:node:{n1}"].kind == "alternatives"
    assert plan.writes[f"node:{elsewhere}"]["content"] == "only there"
    assert UnitRef("node", local) not in plan.deletions
    assert not any(key.startswith("removal:") for key in plan.choices)


def test_a_locally_removed_node_carries_its_dependents_with_one_decision(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    g = goal(mine, "G")
    n1 = node(mine, "N1", "n1", g)
    mine.annotate_node(label="N1", content="a note", actor="human")
    base = lab.publish(mine)
    mine.delete_node(label="N1", actor="human")
    # A Move Base onto the base itself: the target holds n1 as the base did.
    _, base_state, plan = _move_base(lab, mine, base, base)
    assert [key for key in plan.choices if key.startswith("removal:")] == [f"removal:node:{n1}"]
    assert not any(key.startswith("node_annotation:") for key in plan.writes)
    kept = apply_choices(plan, {f"removal:node:{n1}": "kept_flagged"})
    assert any(key.startswith("node_annotation:") for key in kept.writes)
    assert kept.writes[f"node:{n1}"]["label"] == "N1"


def test_a_move_base_takes_checkpoints(tmp_path: Path) -> None:
    lab, mine, _, _, common = _pair(tmp_path)
    with pytest.raises(ValidationError):
        plan_move_base(lab.workspace(mine), lab.workspace(mine), None, ())
    with pytest.raises(ValidationError):
        plan_pull(lab.workspace(mine), [lab.workspace(mine)])


def test_each_part_is_decided_against_its_own_comparison_answer(tmp_path: Path) -> None:
    """A Goal whose answer differs from the research state's is compared apart."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    g, h = goal(mine, "G"), goal(mine, "H")
    g1 = node(mine, "G1", "g1", g)
    h1 = node(mine, "H1", "h1", h)
    older = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    node(theirs, "G1", "g1 theirs", g, update=True)
    node(theirs, "H1", "h1 theirs", h, update=True)
    incoming = lab.publish(theirs)
    source = lab.checkpoint(mine, incoming)

    # The research state as a whole was last considered at the incoming
    # checkpoint itself; Goal G only ever at the older one.
    whole = plan_pull(lab.workspace(mine), [source], **_against(lab, mine, incoming, incoming))
    assert whole.choices == {}
    parted = plan_pull(
        lab.workspace(mine), [source],
        **_against(lab, mine, incoming, incoming, units={UnitRef("goal", g): (older,)}),
    )
    assert parted.choices[f"unit:node:{g1}"].kind == "update"
    assert f"unit:node:{h1}" not in parted.choices


def test_an_optional_scope_without_an_answer_has_no_covered_history(tmp_path: Path) -> None:
    """The research state's answer does not answer for an optional scope key."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    write(mine, "user-notes/idea.md", "an idea")
    older = lab.publish(mine, scope=("user_notes",))
    theirs = lab.clone(mine, "theirs")
    write(theirs, "user-notes/idea.md", "their idea")
    incoming = lab.publish(theirs, scope=("user_notes",))
    source = lab.checkpoint(mine, incoming)
    unit = f"unit:user_note_file:{file_unit_id(FileAnchor(kind='project'), 'user-notes/idea.md')}"
    workspace = lab.workspace(mine, ("user_notes",))

    unanswered = plan_pull(workspace, [source], **_against(lab, mine, incoming, older))
    assert unanswered.choices[unit].kind == "alternatives"
    answered = plan_pull(
        workspace, [source], **_against(lab, mine, incoming, older, scopes={"user_notes": (older,)})
    )
    assert answered.choices[unit].kind == "update"


def test_a_comparison_for_a_checkpoint_not_pulled_or_without_its_state_is_refused(tmp_path: Path) -> None:
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    incoming = lab.publish(theirs)
    source = lab.checkpoint(mine, incoming)
    with pytest.raises(ValidationError):
        plan_pull(lab.workspace(mine), [source], comparison=[ComparisonStates(common, (common,))])
    with pytest.raises(ValidationError):
        plan_pull(lab.workspace(mine), [source], comparison=[ComparisonStates(incoming, (common,))])


# --- imported material ------------------------------------------------------


def test_an_imported_material_kept_both_takes_a_fresh_identity_and_root(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    theirs = lab.clone(mine, "theirs")
    imported(mine, "imp-1111111111111111", "openphysics-imports/notes", {"a.md": "mine"})
    imported(theirs, "imp-1111111111111111", "openphysics-imports/notes", {"a.md": "theirs"})
    incoming = lab.publish(theirs)
    source = lab.checkpoint(mine, incoming)
    plan = apply_choices(
        plan_pull(lab.workspace(mine), [source]),
        {"unit:imported_material:imp-1111111111111111": "keep_both"},
    )
    renamed = f"openphysics-imports/notes_{incoming[:8]}"
    (identity,) = [e for e in plan.substitutions if e.source_ref == "imp-1111111111111111"]
    assert identity.member_family == "imported_material" and identity.local_ref.startswith("imp-")
    written = plan.writes[f"imported_material:{identity.local_ref}"]
    assert written["import_id"] == identity.local_ref
    assert written["root"] == renamed
    # The root rename is recorded too, so a later Pull can apply it.
    assert IdentityEvent(
        kind="substitution", member_family="imported_material",
        source_ref="openphysics-imports/notes", local_ref=renamed,
    ) in plan.substitutions


def test_an_incoming_import_at_a_root_another_import_holds_is_renamed(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    theirs = lab.clone(mine, "theirs")
    imported(mine, "imp-1111111111111111", "openphysics-imports/notes", {"a.md": "mine"})
    imported(theirs, "imp-2222222222222222", "openphysics-imports/notes", {"a.md": "theirs"})
    incoming = lab.publish(theirs)
    source = lab.checkpoint(mine, incoming)
    plan = plan_pull(lab.workspace(mine), [source])
    renamed = f"openphysics-imports/notes_{incoming[:8]}"
    assert plan.writes["imported_material:imp-2222222222222222"]["root"] == renamed
    assert plan.substitutions == (
        IdentityEvent(
            kind="substitution", member_family="imported_material",
            source_ref="openphysics-imports/notes", local_ref=renamed,
        ),
    )


def test_a_prenode_and_its_stage_take_one_suffix(tmp_path: Path) -> None:
    """`store_prenode` mints the node with `label = draft_handle`; the pair stays bound."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    horizon = goal(mine, "Horizon")
    theirs = lab.clone(mine, "theirs")
    emit = dict(description="the bound", content="S <= A/4", target=horizon, role_set="calculator", actor="agent")
    mine.store_prenode(label_stem="entropy bound", **emit)
    draft = theirs.store_prenode(label_stem="entropy bound", **emit)
    handle = draft.draft.draft_handle
    prenode = uid(theirs, handle)
    incoming = lab.publish(theirs)
    plan = plan_pull(lab.workspace(mine), [lab.checkpoint(mine, incoming)])
    renamed = f"{handle}_{prenode.split('-')[1][:6].upper()}"
    (stage,) = [key for key in plan.writes if key.startswith("stage:")]
    assert plan.writes[f"node:{prenode}"]["label"] == renamed
    assert plan.writes[stage]["handle"] == renamed
    assert plan.label_renames == {f"node:{prenode}": renamed, stage: renamed}


def test_goal_labels_collide_under_their_normalized_key(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    theirs = lab.clone(mine, "theirs")
    goal(mine, "Horizon  entropy")
    other = goal(theirs, "horizon entropy")
    incoming = lab.publish(theirs)
    plan = plan_pull(lab.workspace(mine), [lab.checkpoint(mine, incoming)])
    assert plan.label_renames == {f"goal:{other}": f"horizon entropy_{other.split('-')[1][:6]}"}


# --- round one: coverage by category, papers, evidence, prenodes, ids -------


def test_a_change_event_whose_category_the_incoming_scope_omits_is_no_removal(tmp_path: Path) -> None:
    """B1: a preference row the collaborator's narrowed Push omits is omitted material."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    mine.patch_config("workflow.auto_guidance", True)
    common = lab.publish(mine, scope=("preferences",))
    theirs = lab.clone(mine, "theirs")
    narrowed = lab.publish(theirs)
    source = lab.checkpoint(mine, narrowed)
    plan = plan_pull(lab.workspace(mine, ("preferences",)), [source], **_against(lab, mine, narrowed, common))
    assert plan.choices == {} and plan.deletions == ()


def _reclassified(tmp_path: Path, scope: tuple[str, ...]):
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    paper(mine, {"arxiv_id": "2501.00001"}, relevance="central", note="a first read")
    common = lab.publish(mine, scope=scope)
    theirs = lab.clone(mine, "theirs")
    theirs.update_paper({"arxiv_id": "2501.00001"}, set_build_policy="do_not_build", actor="human")
    return lab, mine, theirs, common


def test_a_build_policy_difference_is_one_paper_with_a_non_ordered_policy(tmp_path: Path) -> None:
    """R19: Pull keeps the workspace's policy and offers the incoming one."""
    scope = ("restricted_literature",)
    lab, mine, theirs, common = _reclassified(tmp_path, scope)
    incoming = lab.publish(theirs, scope=scope)
    source = lab.checkpoint(mine, incoming)
    plan = plan_pull(lab.workspace(mine, scope), [source], **_against(lab, mine, incoming, common))
    key = "non_ordered:literature_entry:arxiv:2501.00001"
    assert plan.choices[key].selected == "workspace"
    assert not any(choice.startswith(("removal:", "unit:restricted")) for choice in plan.choices)
    assert "restricted_literature_entry:arxiv:2501.00001" not in plan.writes
    assert plan.unresolved == ()
    taken = apply_choices(plan, {key: source.label})
    assert taken.writes["restricted_literature_entry:arxiv:2501.00001"]["build_policy"] == "do_not_build"
    assert dispositions_for(taken, source) == (
        UnitDisposition(unit=UnitRef("restricted_literature_entry", "arxiv:2501.00001"), disposition="retained"),
    )

    # A clean Move Base adopts the target's policy.
    moved = plan_move_base(
        lab.workspace(mine, scope), source, lab.checkpoint(mine, common), _carried(lab, mine, common)
    )
    assert moved.choices == {}
    assert moved.writes["restricted_literature_entry:arxiv:2501.00001"]["build_policy"] == "do_not_build"


def test_a_paper_the_workspace_holds_outside_its_scope_takes_no_claim(tmp_path: Path) -> None:
    """R19: a restricted local paper and an incoming buildable copy, restricted out of scope."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    paper(mine, {"arxiv_id": "2501.00001"}, build_policy="do_not_build")
    theirs = lab.clone(mine, "theirs")
    theirs.update_paper({"arxiv_id": "2501.00001"}, set_build_policy="buildable", actor="human")
    incoming = lab.publish(theirs)
    plan = plan_pull(lab.workspace(mine), [lab.checkpoint(mine, incoming)])
    assert plan.choices == {} and plan.writes == {}


def test_a_reclassified_paper_a_narrowed_push_omits_is_one_removal_decision(tmp_path: Path) -> None:
    """R19 as ruled: the checkpoint's literature carries no such paper, so its
    absence is a recognized removal, decided once with the paper's change events."""
    lab, mine, theirs, common = _reclassified(tmp_path, ())
    incoming = lab.publish(theirs)
    source = lab.checkpoint(mine, incoming)
    plan = plan_pull(lab.workspace(mine), [source], **_against(lab, mine, incoming, common))
    # One decision: the paper's change events and its note file follow it.
    assert plan.unresolved == ("removal:literature_entry:arxiv:2501.00001",)
    assert [choice for choice in plan.choices if choice.startswith("removal:")] == list(plan.unresolved)
    note = [ref for ref in apply_choices(
        plan, {"removal:literature_entry:arxiv:2501.00001": "deleted"}
    ).deletions if ref.family == "research_file"]
    assert [parse_file_unit_id(ref.unit_id)[1] for ref in note] == ["read.md"]
    kept = apply_choices(plan, {"removal:literature_entry:arxiv:2501.00001": "kept_flagged"})
    assert kept.deletions == ()
    (disposition,) = dispositions_for(kept, source)
    assert disposition.unit == UnitRef("literature_entry", "arxiv:2501.00001")
    assert [(e.member_family, e.decision) for e in disposition.events] == [("literature_entry", "kept_flagged")]


def test_the_evidence_of_a_concern_the_result_keeps_is_retained(tmp_path: Path) -> None:
    """B3: keeping the workspace's statement keeps the incoming concern and its flag event."""
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    a = node(mine, "A", "A mine", horizon, update=True)
    node(theirs, "A", "A theirs", horizon, update=True)
    theirs.flag_node(label="A", reason="their concern about A", actor="human")
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    # The flag event is no offer the user could decline: it follows its node.
    assert not any(choice.startswith("unit:flag_event:") for choice in plan.choices)
    kept = apply_choices(plan, {f"unit:node:{a}": "workspace"})
    assert kept.writes[f"node_assessment:{a}"]["concern"] == {"reason": "their concern about A"}
    flags = [payload for key, payload in kept.writes.items() if key.startswith("flag_event:")]
    assert [flag["node"] for flag in flags] == [a]
    both = apply_choices(plan, {f"unit:node:{a}": "keep_both"})
    fresh = both.substitutions[0].local_ref
    assert [p["node"] for k, p in both.writes.items() if k.startswith("flag_event:")] == [fresh]


def test_keeping_both_of_a_prenode_keeps_its_stage_under_a_fresh_identity(tmp_path: Path) -> None:
    """B4: the fresh prenode's label and its Stage's handle stay bound."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    horizon = goal(mine, "Horizon")
    emit = dict(description="the bound", target=horizon, role_set="calculator", actor="agent")
    handle = mine.store_prenode(label_stem="bound", content="S0", **emit).draft.draft_handle
    prenode = uid(mine, handle)
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    mine.store_prenode(label_stem="bound", content="S mine", **emit)
    theirs.store_prenode(label_stem="bound", content="S theirs", **emit)
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    plan = apply_choices(plan, {f"unit:node:{prenode}": "keep_both"})
    fresh = next(e.local_ref for e in plan.substitutions if e.member_family == "node")
    (stage_event,) = [e for e in plan.substitutions if e.member_family == "stage"]
    stage = plan.writes[f"stage:{stage_event.local_ref}"]
    assert stage["prenode"] == fresh
    assert stage["handle"] == plan.writes[f"node:{fresh}"]["label"] != handle
    # The workspace's Stage keeps its own prenode and takes no write.
    assert f"stage:{stage_event.source_ref}" not in plan.writes


def test_two_previews_of_the_same_inputs_offer_the_same_choice_ids(tmp_path: Path) -> None:
    """B5: a kept-both copy's choices are named by source identity, never the fresh uid."""
    lab, mine, horizon, a, _, common, incoming = _divergent_definition(tmp_path)
    source = lab.checkpoint(mine, incoming)
    first = apply_choices(
        plan_pull(lab.workspace(mine), [source], **_against(lab, mine, incoming, common)),
        {f"unit:node:{a}": "keep_both"},
    )
    second = apply_choices(
        plan_pull(lab.workspace(mine), [source], **_against(lab, mine, incoming, common)),
        {f"unit:node:{a}": "keep_both"},
    )
    assert set(first.choices) == set(second.choices)
    assert f"label:node:{a}@{source.label}" in first.choices
    replayed = apply_choices(second, {choice: first.choices[choice].selected for choice in first.choices
                                      if first.choices[choice].selected is not None})
    assert replayed.unresolved == ()


def test_support_brings_the_missing_node_with_its_evidence(tmp_path: Path) -> None:
    """R21: annotations, provenance, flag history and judgments come; dependents do not."""
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    mine.annotate_node(label="A", content="a note on A", actor="human")
    mine.flag_node(label="A", reason="check the limit", actor="human")
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs2")
    node(mine, "B", "B0", horizon, dependencies=[], update=True)
    a = uid(mine, "A")
    mine.delete_node(label="A", actor="human")
    c = node(theirs, "C", "C0", horizon, dependencies=["A"])
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    included = apply_choices(plan, {f"support:node:{c}:node:{a}": "include"})
    families = {key.split(":", 1)[0] for key in included.writes}
    assert {"node_annotation", "flag_event"} <= families
    assert included.writes[f"node:{a}"]["content"] == "A0"


def test_support_from_several_holders_offers_each_side(tmp_path: Path) -> None:
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    third = lab.clone(theirs, "third")
    node(mine, "B", "B0", horizon, dependencies=[], update=True)
    a = uid(mine, "A")
    mine.delete_node(label="A", actor="human")
    c = node(theirs, "C", "C0", horizon, dependencies=["A"])
    first_id, second_id = lab.publish(theirs), lab.publish(third)
    first, second = lab.checkpoint(mine, first_id), lab.checkpoint(mine, second_id)
    plan = plan_pull(
        lab.workspace(mine), [first, second],
        comparison=[ComparisonStates(first_id, (common,)), ComparisonStates(second_id, (common,))],
        states={common: lab.checkpoint(mine, common)},
    )
    support = f"support:node:{c}:node:{a}"
    assert plan.choices[support].options == (first.label, second.label, "exclude")
    assert plan.choices[support].selected is None
    taken = apply_choices(plan, {support: second.label})
    assert taken.writes[f"node:{a}"]["content"] == "A0"
    with pytest.raises(ValidationError):
        apply_choices(plan, {support: "include"})


def test_a_declined_goal_edit_is_rejected_whatever_the_revision(tmp_path: Path) -> None:
    """S3: adopting the larger revision counter is no offer taken."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    plans = goal(mine, "Plans")
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    theirs.target_update(plans, deliverables=["a revised result"], actor="human")
    # The workflow transition that bumps a Goal's revision, stood in for directly.
    with theirs._write_transaction() as connection:
        connection.execute("UPDATE targets SET revision = revision + 1 WHERE id = ?", (plans,))
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    declined = apply_choices(plan, {f"unit:goal:{plans}": "workspace"})
    assert declined.writes[f"goal:{plans}"]["revision"] == 1
    goals = [d for d in dispositions_for(declined, source) if d.unit == UnitRef("goal", plans)]
    assert [d.disposition for d in goals] == ["rejected"]


def test_a_recorded_import_root_rename_applies_on_a_later_pull(tmp_path: Path) -> None:
    """S4: a routine member edit to a renamed import is an update, not a conflict."""
    from sharing_lab import install

    lab = Lab(tmp_path)
    mine = lab.project("mine")
    theirs = lab.clone(mine, "theirs")
    imported(mine, "imp-1111111111111111", "openphysics-imports/notes", {"a.md": "mine"})
    imported(theirs, "imp-2222222222222222", "openphysics-imports/notes", {"a.md": "theirs"})
    incoming = lab.publish(theirs)
    source = lab.checkpoint(mine, incoming)
    plan = plan_pull(lab.workspace(mine), [source])
    renamed = f"openphysics-imports/notes_{incoming[:8]}"
    install(mine, plan)
    write(mine, f"{renamed}/a.md", "theirs")
    records = tuple(RecordedDisposition(incoming, None, unit) for unit in dispositions_for(plan, source))

    write(theirs, "openphysics-imports/notes/a.md", "theirs, revised")
    child = lab.publish(theirs)
    later = lab.checkpoint(mine, child)
    aligned = plan_pull(
        lab.workspace(mine), [later], held=_held(recorded={child: records, incoming: records}),
        **_against(lab, mine, child, incoming),
    )
    choice = aligned.choices["unit:imported_material:imp-2222222222222222"]
    assert (choice.kind, choice.selected) == ("update", later.label)
    assert aligned.writes["imported_material:imp-2222222222222222"]["root"] == renamed


def test_a_stage_holding_a_kept_both_product_gains_the_fresh_uid(tmp_path: Path) -> None:
    """S6: the ordered product membership rebinds as a relationship does."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    horizon = goal(mine, "Horizon")
    handle = mine.store_prenode(
        label_stem="bound", description="b", content="S", target=horizon, role_set="calculator", actor="agent"
    ).draft.draft_handle
    product = node(mine, "PRODUCT", "P0", horizon, draft_handle=handle, override_review=True)
    mine.mark_draft_resolved(draft_handle=handle, resolution_state="resolved", actor="human")
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    node(mine, "PRODUCT", "P mine", horizon, update=True)
    node(theirs, "PRODUCT", "P theirs", horizon, update=True)
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    plan = apply_choices(plan, {f"unit:node:{product}": "keep_both"})
    fresh = plan.substitutions[0].local_ref
    (stage,) = [p for k, p in plan.writes.items() if k.startswith("stage:")]
    assert [element["node"] for element in stage["products"]] == [product, fresh]
    assert stage["products"][1]["label_snapshot"] == plan.writes[f"node:{fresh}"]["label"]


def test_a_cluster_holding_a_kept_both_member_gains_the_fresh_uid(tmp_path: Path) -> None:
    lab, mine, horizon, a, _, common, incoming = _divergent_definition(tmp_path)
    del common
    lab2 = Lab(tmp_path / "second")
    mine = lab2.project("mine")
    horizon = goal(mine, "Horizon")
    a = node(mine, "A", "A0", horizon)
    mine.store_cluster_node(cluster_id="cluster:core", member_ids=["A"])
    common = lab2.publish(mine)
    theirs = lab2.clone(mine, "theirs")
    node(mine, "A", "A1", horizon, update=True)
    node(theirs, "A", "A2", horizon, update=True)
    source, plan = _pull(lab2, mine, lab2.publish(theirs), common)
    plan = apply_choices(plan, {f"unit:node:{a}": "keep_both"})
    fresh = plan.substitutions[0].local_ref
    (cluster,) = [p for k, p in plan.writes.items() if k.startswith("cluster_node:")]
    assert sorted(cluster["members"]) == sorted([a, fresh])


def test_papers_align_inside_a_plan(tmp_path: Path) -> None:
    """S6: an incoming paper carrying a higher-priority identifier is the local one."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    paper(mine, {"arxiv_id": "2501.00001"})
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    theirs.upsert_paper_metadata(
        {"arxiv_id": "2501.00001", "inspire_texkey": "Ada:2025", "title": "A paper"}, actor="human"
    )
    theirs.update_paper({"arxiv_id": "2501.00001"}, relevance="central", actor="human")
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    assert [c for c in plan.choices if "literature" in c] == ["unit:literature_entry:arxiv:2501.00001"]
    assert plan.choices["unit:literature_entry:arxiv:2501.00001"].kind == "update"


def test_the_old_base_names_only_the_carried_units_it_holds(tmp_path: Path) -> None:
    """S6 and R11: `from_old_base` is the part of `carried` the old base supplied."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    g = goal(mine, "G")
    node(mine, "N1", "n1", g)
    base = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    node(mine, "N1", "n1 mine", g, update=True)
    local = goal(mine, "Local")
    node(mine, "L1", "l1", local)
    _, base_state, plan = _move_base(lab, mine, lab.publish(theirs), base)
    carried = {d.unit for d in dispositions_for(plan, lab.workspace(mine))}
    from_old_base = {d.unit for d in dispositions_for(plan, base_state)}
    assert {UnitRef("goal", g), UnitRef("goal", local)} <= carried
    assert UnitRef("goal", g) in from_old_base
    assert UnitRef("goal", local) not in from_old_base


def test_a_kept_both_prenodes_stage_keeps_its_judgments(tmp_path: Path) -> None:
    """R2-B2: a verdict on the incoming Stage names the fresh Stage, never the workspace's."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    horizon = goal(mine, "Horizon")
    emit = dict(description="the bound", target=horizon, role_set="calculator", actor="agent")
    handle = mine.store_prenode(label_stem="bound", content="S0", **emit).draft.draft_handle
    prenode = uid(mine, handle)
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    mine.store_prenode(label_stem="bound", content="S mine", **emit)
    theirs.store_prenode(label_stem="bound", content="S theirs", **emit)
    mine.judge_product(product_kind="prenode", product_ref=handle, hash=mine.prenode_live_hash(handle), critic_role_set="critic", verdict="SERIOUS", feedback="mine is off")
    theirs.judge_product(product_kind="prenode", product_ref=handle, hash=theirs.prenode_live_hash(handle), critic_role_set="critic", verdict="NOISSUE", feedback="theirs stands")
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    plan = apply_choices(plan, {f"unit:node:{prenode}": "keep_both"})
    fresh = {e.member_family: e.local_ref for e in plan.substitutions}
    workspace_stage = next(e.source_ref for e in plan.substitutions if e.member_family == "stage")
    (verdict,) = [p for k, p in plan.writes.items() if k.startswith("product_judgment:")]
    assert verdict["feedback"] == "theirs stands"
    assert verdict["product_ref"] == fresh["stage"] != workspace_stage
    assert verdict["node"] == fresh["node"]


def test_an_added_node_carries_its_incoming_lock(tmp_path: Path) -> None:
    """R23: with no workspace copy, the incoming copy's assessment is taken whole."""
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    fresh = node(theirs, "C", "C0", horizon)
    theirs.judge_node(label="C", verdict="NOISSUE", feedback="stands", role_set="reviewer", actor="agent")
    theirs.lock_node(label="C", actor="human")
    _, plan = _pull(lab, mine, lab.publish(theirs), common)
    assert plan.writes[f"node_assessment:{fresh}"]["locked"] is True
    assert not any(choice.startswith("lock:") for choice in plan.choices)


def test_a_kept_both_copy_carries_its_incoming_lock(tmp_path: Path) -> None:
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    a = node(mine, "A", "A mine", horizon, update=True)
    node(theirs, "A", "A theirs", horizon, update=True)
    theirs.judge_node(label="A", verdict="NOISSUE", feedback="stands", role_set="reviewer", actor="agent")
    theirs.lock_node(label="A", actor="human")
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    plan = apply_choices(plan, {f"unit:node:{a}": "keep_both"})
    fresh = plan.substitutions[0].local_ref
    assert plan.writes[f"node_assessment:{fresh}"]["locked"] is True
    assert plan.writes[f"node_assessment:{a}"]["locked"] is False
    assert f"lock:{a}@{source.label}" not in plan.choices


# --- an import root that is one file (ruling R22) ------------------------------


def _digest(body: bytes) -> str:
    import hashlib

    return hashlib.sha256(body).hexdigest()


def _kept_both_import(lab: Lab, mine, incoming: str):
    """The plan of a Pull keeping both copies of ``imp-1111…``."""
    source = lab.checkpoint(mine, incoming)
    plan = apply_choices(
        plan_pull(lab.workspace(mine), [source]),
        {"unit:imported_material:imp-1111111111111111": "keep_both"},
    )
    (identity,) = [e for e in plan.substitutions if e.source_ref == "imp-1111111111111111"]
    return plan, plan.writes[f"imported_material:{identity.local_ref}"]


@pytest.mark.parametrize(
    ("file_root", "root", "renamed"),
    [
        (True, "openphysics-imports/handout.pdf", "openphysics-imports/handout_{c8}.pdf"),
        (False, "openphysics-imports/bundle.v2", "openphysics-imports/bundle.v2_{c8}"),
    ],
)
def test_a_kept_both_import_root_renames_in_its_own_shape(
    tmp_path: Path, file_root: bool, root: str, renamed: str
) -> None:
    """A file root renames as a file, `<stem>_<c8><suffix>`, its one entry with it;
    a directory root renames as a whole, `<name>_<c8>`, its members unchanged."""
    from openphysics.sharing.families import family_for

    lab = Lab(tmp_path)
    mine = lab.project("mine")
    theirs = lab.clone(mine, "theirs")
    if file_root:
        file_import(mine, "imp-1111111111111111", root, b"mine")
        file_import(theirs, "imp-1111111111111111", root, b"theirs")
    else:
        imported(mine, "imp-1111111111111111", root, {"a.md": "mine"})
        imported(theirs, "imp-1111111111111111", root, {"a.md": "theirs"})
    incoming = lab.publish(theirs)

    plan, written = _kept_both_import(lab, mine, incoming)

    renamed = renamed.format(c8=incoming[:8])
    assert written["root"] == renamed
    if file_root:
        assert written["root_kind"] == "file"
        assert written["entries"] == [[renamed.rsplit("/", 1)[1], _digest(b"theirs")]]
        assert family_for("imported_material").file_root_object(written) == _digest(b"theirs")
    else:
        assert "root_kind" not in written
        assert written["entries"] == [["a.md", _digest(b"theirs")]]
    assert IdentityEvent(
        kind="substitution", member_family="imported_material", source_ref=root, local_ref=renamed,
    ) in plan.substitutions


def _import_roots(plan, workspace) -> dict[str, str]:
    """Every import's root in the plan's result, by import id."""
    roots = {
        unit_id: str(payload["root"])
        for unit_id, payload in state_payloads(workspace)["imported_material"].items()
    }
    for key, payload in plan.writes.items():
        family, _, unit_id = key.partition(":")
        if family == "imported_material":
            roots[unit_id] = str(payload["root"])
    return roots


@pytest.mark.parametrize("bytes_there", [b"something else", b"theirs"])
def test_a_kept_both_import_copy_never_takes_a_root_another_import_holds(
    tmp_path: Path, bytes_there: bytes
) -> None:
    """Ruling R32: a derived root another import holds is taken whatever its bytes,
    so the copy takes `_2` before the suffix, recorded as one root substitution."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    theirs = lab.clone(mine, "theirs")
    file_import(mine, "imp-1111111111111111", "openphysics-imports/handout.pdf", b"mine")
    file_import(theirs, "imp-1111111111111111", "openphysics-imports/handout.pdf", b"theirs")
    incoming = lab.publish(theirs)
    derived = f"openphysics-imports/handout_{incoming[:8]}.pdf"
    file_import(mine, "imp-3333333333333333", derived, bytes_there)

    plan, written = _kept_both_import(lab, mine, incoming)

    counted = f"openphysics-imports/handout_{incoming[:8]}_2.pdf"
    assert written["root"] == counted
    assert written["entries"] == [[f"handout_{incoming[:8]}_2.pdf", _digest(b"theirs")]]
    assert [
        (event.source_ref, event.local_ref) for event in plan.substitutions
        if event.source_ref.startswith("openphysics-imports/")
    ] == [("openphysics-imports/handout.pdf", counted)]
    roots = list(_import_roots(plan, lab.workspace(mine)).values())
    assert len(roots) == len(set(roots))


@pytest.mark.parametrize("file_root", [True, False])
def test_an_incoming_import_never_moves_onto_a_root_another_import_holds(
    tmp_path: Path, file_root: bool
) -> None:
    """Ruling R32: the rename of an incoming import whose root another import holds
    skips a derived root a third import holds with the same bytes."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    theirs = lab.clone(mine, "theirs")
    root = "openphysics-imports/handout.pdf" if file_root else "openphysics-imports/bundle"

    def place(store, import_id: str, path: str, body: str) -> None:
        if file_root:
            file_import(store, import_id, path, body.encode())
        else:
            imported(store, import_id, path, {"a.md": body})

    place(mine, "imp-1111111111111111", root, "mine")
    place(theirs, "imp-2222222222222222", root, "theirs")
    incoming = lab.publish(theirs)
    stem = "openphysics-imports/handout" if file_root else "openphysics-imports/bundle"
    suffix = ".pdf" if file_root else ""
    place(mine, "imp-0000000000000000", f"{stem}_{incoming[:8]}{suffix}", "theirs")

    plan = plan_pull(lab.workspace(mine), [lab.checkpoint(mine, incoming)])

    counted = f"{stem}_{incoming[:8]}_2{suffix}"
    assert plan.writes["imported_material:imp-2222222222222222"]["root"] == counted
    assert [(event.source_ref, event.local_ref) for event in plan.substitutions] == [(root, counted)]
    roots = list(_import_roots(plan, lab.workspace(mine)).values())
    assert len(roots) == len(set(roots))


def test_an_incoming_file_root_at_a_root_another_import_holds_takes_the_file_rename(
    tmp_path: Path,
) -> None:
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    theirs = lab.clone(mine, "theirs")
    file_import(mine, "imp-1111111111111111", "openphysics-imports/handout.pdf", b"mine")
    file_import(theirs, "imp-2222222222222222", "openphysics-imports/handout.pdf", b"theirs")
    incoming = lab.publish(theirs)
    source = lab.checkpoint(mine, incoming)

    plan = plan_pull(lab.workspace(mine), [source])

    renamed = f"openphysics-imports/handout_{incoming[:8]}.pdf"
    written = plan.writes["imported_material:imp-2222222222222222"]
    assert written["root"] == renamed
    assert written["entries"] == [[f"handout_{incoming[:8]}.pdf", _digest(b"theirs")]]
    assert plan.substitutions == (
        IdentityEvent(
            kind="substitution", member_family="imported_material",
            source_ref="openphysics-imports/handout.pdf", local_ref=renamed,
        ),
    )


def test_a_recorded_file_root_rename_moves_its_entry_on_a_later_pull(tmp_path: Path) -> None:
    """The aligned incoming root lists its one file under the renamed root's name,
    so a routine revision of the file is an update, not a conflict."""
    from sharing_lab import install

    lab = Lab(tmp_path)
    mine = lab.project("mine")
    theirs = lab.clone(mine, "theirs")
    file_import(mine, "imp-1111111111111111", "openphysics-imports/handout.pdf", b"mine")
    file_import(theirs, "imp-2222222222222222", "openphysics-imports/handout.pdf", b"theirs")
    incoming = lab.publish(theirs)
    source = lab.checkpoint(mine, incoming)
    plan = plan_pull(lab.workspace(mine), [source])
    renamed = f"openphysics-imports/handout_{incoming[:8]}.pdf"
    install(mine, plan)
    (mine.paths.root / renamed).write_bytes(b"theirs")
    records = tuple(RecordedDisposition(incoming, None, unit) for unit in dispositions_for(plan, source))

    (theirs.paths.root / "openphysics-imports/handout.pdf").write_bytes(b"theirs, revised")
    child = lab.publish(theirs)
    later = lab.checkpoint(mine, child)
    aligned = plan_pull(
        lab.workspace(mine), [later], held=_held(recorded={child: records, incoming: records}),
        **_against(lab, mine, child, incoming),
    )

    choice = aligned.choices["unit:imported_material:imp-2222222222222222"]
    assert (choice.kind, choice.selected) == ("update", later.label)
    written = aligned.writes["imported_material:imp-2222222222222222"]
    assert written["root"] == renamed
    assert written["entries"] == [[f"handout_{incoming[:8]}.pdf", _digest(b"theirs, revised")]]


# --- a report's record-directory citation is live (ruling R26) -----------------


def _report_citing(store, reference: str) -> str:
    """The id of the one report citing ``reference``."""
    (report,) = [
        row for row in store.list_communications(kind="report")
        if any(artifact.get("ref") == reference for artifact in row["payload"].get("artifacts") or ())
    ]
    return str(report["id"])


def _record_directory_kept_both(tmp_path: Path):
    """Both sides close a round under one record-directory name; the Pull keeps both."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    theirs = lab.clone(mine, "theirs")
    reference = record_directory(mine, "calc.1_R1", {"run.py": "print('mine')"})
    record_directory(theirs, "calc.1_R1", {"run.py": "print('theirs')"})
    ours_report = _report_citing(mine, reference)
    their_report = _report_citing(theirs, reference)
    incoming = lab.publish(theirs)
    source = lab.checkpoint(mine, incoming)
    plan = apply_choices(
        plan_pull(lab.workspace(mine), [source]), {f"unit:record_directory:{reference}": "keep_both"}
    )
    return lab, mine, theirs, reference, ours_report, their_report, incoming, source, plan


def test_a_report_arriving_with_a_kept_both_record_directory_cites_the_rename(
    tmp_path: Path,
) -> None:
    lab, mine, _, reference, ours_report, their_report, incoming, _, plan = (
        _record_directory_kept_both(tmp_path)
    )
    renamed = f"{reference}_{incoming[:8]}"

    arrived = plan.writes[f"communication:{their_report}"]
    assert arrived["payload"]["artifacts"] == [{"kind": "record_dir", "ref": renamed}]
    assert f"communication:{ours_report}" not in plan.writes
    assert plan.writes[f"record_directory:{renamed}"]["path"] == renamed


def test_a_recorded_record_directory_rename_moves_the_incoming_citations(tmp_path: Path) -> None:
    """A later Move Base onto the collaborator's next checkpoint aligns their report
    with the renamed directory, so the decision the Pull recorded is not offered
    again (ruling R28)."""
    from sharing_lab import install

    lab, mine, theirs, reference, _, their_report, incoming, source, plan = (
        _record_directory_kept_both(tmp_path)
    )
    renamed = f"{reference}_{incoming[:8]}"
    install(mine, plan)
    write(mine, f"{renamed}/run.py", "print('theirs')")
    records = tuple(RecordedDisposition(incoming, None, unit) for unit in dispositions_for(plan, source))

    node(theirs, "N", "n", goal(theirs, "Later"))
    child = lab.publish(theirs)
    _, _, moved = _move_base(lab, mine, child, None, held=_held(recorded={child: records}))

    assert f"unit:communication:{their_report}" not in moved.choices
    assert f"communication:{their_report}" not in moved.writes
    assert moved.unresolved == ()


def test_every_source_keeping_one_copy_of_a_record_directory_cites_its_rename(
    tmp_path: Path,
) -> None:
    """Two sources carrying the same differing copy keep it once; the reports of
    both cite the rename (ruling R26), and both record it (ruling R35)."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    first, second = lab.clone(mine, "first"), lab.clone(mine, "second")
    reference = record_directory(mine, "calc.1_R1", {"run.py": "print('mine')"})
    record_directory(first, "calc.1_R1", {"run.py": "print('theirs')"})
    record_directory(second, "calc.1_R1", {"run.py": "print('theirs')"})
    reports = (_report_citing(first, reference), _report_citing(second, reference))
    sides = [lab.checkpoint(mine, lab.publish(first)), lab.checkpoint(mine, lab.publish(second))]

    plan = apply_choices(
        plan_pull(lab.workspace(mine), sides), {f"unit:record_directory:{reference}": "keep_both"}
    )

    (renamed,) = [
        key.partition(":")[2] for key in plan.writes if key.startswith("record_directory:")
    ]
    assert renamed != reference
    for report in reports:
        assert plan.writes[f"communication:{report}"]["payload"]["artifacts"] == [
            {"kind": "record_dir", "ref": renamed}
        ]
    rename = IdentityEvent(
        kind="substitution", member_family="record_directory", source_ref=reference, local_ref=renamed
    )
    for side in sides:
        (unit,) = [
            unit for unit in dispositions_for(plan, side) if unit.unit.family == "record_directory"
        ]
        assert (unit.disposition, unit.events) == ("retained", (rename,))


def _one_copy_from_two_sources(tmp_path: Path):
    """Two sources carrying the same changed node N, each with a dependent of its
    own, started from the workspace's checkpoint; the Pull keeps both of N, and
    one copy stands for both sources."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    horizon = goal(mine, "Horizon")
    n = node(mine, "N", "base", horizon)
    common = lab.publish(mine)
    first, second = lab.clone(mine, "first"), lab.clone(mine, "second")
    node(mine, "N", "mine", horizon, update=True)
    for store, dependent in ((first, "DA"), (second, "DB")):
        node(store, "N", "theirs", horizon, update=True)
        node(store, dependent, dependent.lower(), horizon, dependencies=["N"])
    sides = [lab.checkpoint(mine, lab.publish(first)), lab.checkpoint(mine, lab.publish(second))]
    plan = apply_choices(plan_pull(lab.workspace(mine), sides), {f"unit:node:{n}": "keep_both"})
    return lab, mine, second, horizon, n, common, sides, plan


def test_every_source_a_kept_node_copy_stands_for_records_it_and_rebinds_its_dependents(
    tmp_path: Path,
) -> None:
    """Ruling R35: both sources' dispositions carry the substitution, and a
    dependent from the second source depends on the kept copy."""
    _, _, _, _, n, _, sides, plan = _one_copy_from_two_sources(tmp_path)

    (fresh,) = [event.local_ref for event in plan.substitutions if event.source_ref == n]
    substitution = IdentityEvent(kind="substitution", member_family="node", source_ref=n, local_ref=fresh)
    for side in sides:
        assert any(substitution in unit.events for unit in dispositions_for(plan, side)), side.label
    dependents = {
        payload["label"]: payload["dependencies"]
        for key, payload in plan.writes.items()
        if key.startswith("node:") and payload.get("label") in {"DA", "DB"}
    }
    assert dependents == {"DA": [fresh], "DB": [fresh]}


def test_a_move_base_onto_the_second_sources_next_checkpoint_finds_the_decision_settled(
    tmp_path: Path,
) -> None:
    """Ruling R35: the second source's recorded substitution aligns its descendant,
    so nothing about N, its copy, or the second source's dependent is offered.

    The Pull left both sources pending, so the Goal's material is compared with
    the second source, which the target carries it from, as `preview_move_base`
    compares it; the target and that state are each aligned by the records
    about their own lineage, which name the second source."""
    from sharing_lab import install

    lab, mine, second, horizon, n, common, sides, plan = _one_copy_from_two_sources(tmp_path)
    install(mine, plan)
    (fresh,) = [event.local_ref for event in plan.substitutions if event.source_ref == n]
    second_id = sides[1].checkpoint.checkpoint_id
    records = tuple(
        RecordedDisposition(second_id, None, unit) for unit in dispositions_for(plan, sides[1])
    )
    node(second, "LATER", "later", horizon)
    child = lab.publish(second)

    _, _, moved = _move_base(
        lab, mine, child, common,
        pending=(UnitRef("goal", horizon),),
        comparison=ComparisonStates(child, (second_id,)),
        states={second_id: lab.checkpoint(mine, second_id)},
        held=_held(recorded={child: records, second_id: records}),
    )

    about = {n, fresh, uid(mine, "DB")}
    assert [key for key in moved.choices if any(identity in key for identity in about)] == []
    assert [key for key in moved.writes if key.partition(":")[2] in about] == []
    assert moved.unresolved == ()


def test_every_source_a_kept_prenode_copy_stands_for_records_its_stage_too(
    tmp_path: Path,
) -> None:
    """Ruling R35 for a prenode: one fresh prenode and one fresh Stage stand for
    both sources, both record the two substitutions, and the second source's
    Stage is no proposal for the workspace's."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    horizon = goal(mine, "Horizon")
    emit = dict(description="the bound", target=horizon, role_set="calculator", actor="agent")
    handle = mine.store_prenode(label_stem="bound", content="S0", **emit).draft.draft_handle
    prenode = uid(mine, handle)
    common = lab.publish(mine)
    first, second = lab.clone(mine, "first"), lab.clone(mine, "second")
    mine.store_prenode(label_stem="bound", content="S mine", **emit)
    for store in (first, second):
        store.store_prenode(
            label_stem="bound", content="S theirs", **dict(emit, description="the bound, revised")
        )
    sides = [lab.checkpoint(mine, lab.publish(first)), lab.checkpoint(mine, lab.publish(second))]
    comparison = [ComparisonStates(incoming=side.checkpoint.checkpoint_id, research=(common,)) for side in sides]

    plan = apply_choices(
        plan_pull(
            lab.workspace(mine), sides, comparison=comparison,
            states={common: lab.checkpoint(mine, common)},
        ),
        {f"unit:node:{prenode}": "keep_both"},
    )

    assert plan.unresolved == ()
    fresh = {event.member_family: event for event in plan.substitutions}
    assert set(fresh) == {"node", "stage"} and len(plan.substitutions) == 2
    for side in sides:
        events = {event for unit in dispositions_for(plan, side) for event in unit.events}
        assert set(fresh.values()) <= events, side.label
    assert plan.writes[f"stage:{fresh['stage'].local_ref}"]["prenode"] == fresh["node"].local_ref
    assert f"stage:{fresh['stage'].source_ref}" not in plan.writes
    assert not [key for key in plan.choices if fresh["stage"].source_ref in key]


# --- lineage alignment per side (ruling R36) ---------------------------------


def _kept_both_by_the_collaborator(tmp_path: Path):
    """Design § 11's keep-both trace. From P, the workspace publishes Q with A₁
    and the collaborator R with A₂; the collaborator pulls Q and keeps both,
    their copy of the workspace's A₁ under A′, and publishes S. `continues` is
    what `history.lineage_substitutions` answers for S where the draft covers
    Q: S holds Q's A as A′."""
    from sharing_lab import install

    lab = Lab(tmp_path)
    mine = lab.project("mine")
    horizon = goal(mine, "Horizon")
    a = node(mine, "A", "A0", horizon)
    node(mine, "B", "B0", horizon, dependencies=["A"])
    p = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    node(mine, "A", "A1", horizon, update=True)
    q = lab.publish(mine)
    node(theirs, "A", "A2", horizon, update=True)
    r = lab.publish(theirs)
    kept = apply_choices(
        plan_pull(lab.workspace(theirs), [lab.checkpoint(theirs, q)], **_against(lab, theirs, q, p)),
        {f"unit:node:{a}": "keep_both"},
    )
    install(theirs, kept)
    (copy,) = [event.local_ref for event in kept.substitutions]
    s = lab.publish(theirs)
    held_as = IdentityEvent(kind="substitution", member_family="node", source_ref=a, local_ref=copy)
    return lab, mine, theirs, horizon, a, copy, p, q, r, s, {q: (held_as,)}


def _node_writes(plan) -> dict[str, dict]:
    return {key.partition(":")[2]: payload for key, payload in plan.writes.items() if key.startswith("node:")}


def test_an_incoming_unit_displaced_by_the_alignment_takes_a_fresh_identity(tmp_path: Path) -> None:
    """S's A′ continues the workspace's A, which keeps its content and label; S's
    own A, the collaborator's A₂ the workspace has never seen, takes a fresh uid
    and the label suffix, arrives as an addition beside it, and the substitution
    is recorded in the disposition of S."""
    lab, mine, _, horizon, a, copy, _, q, _, s, continues = _kept_both_by_the_collaborator(tmp_path)
    source = lab.checkpoint(mine, s)
    b = uid(mine, "B")

    plan = plan_pull(lab.workspace(mine), [source], held=_held(lineage={s: continues}), **_against(lab, mine, s, q))

    written = _node_writes(plan)
    assert a not in written and copy not in written
    (fresh,) = [unit_id for unit_id, payload in written.items() if payload["content"] == "A2"]
    assert fresh not in {a, copy}
    assert written[fresh]["label"] == f"A_{fresh.split('-', 1)[1][:6].upper()}"
    assert plan.choices[f"unit:node:{a}@{source.label}"].kind == "addition"
    assert plan.choices[f"label:node:{a}@{source.label}"].selected == "suffix"
    assert sorted(written[b]["dependencies"]) == sorted([a, fresh])
    assert plan.unresolved == ()
    # Both moves are recorded (ruling R37): the copy onto the workspace's A,
    # and the collaborator's own A onto its fresh uid.
    (goal_disposition,) = [unit for unit in dispositions_for(plan, source) if unit.unit == UnitRef("goal", horizon)]
    assert goal_disposition.disposition == "retained"
    assert set(goal_disposition.events) == {
        IdentityEvent(kind="substitution", member_family="node", source_ref=a, local_ref=fresh),
        IdentityEvent(kind="substitution", member_family="node", source_ref=copy, local_ref=a),
    }


def test_each_comparison_state_is_aligned_by_the_records_of_its_own_lineage(tmp_path: Path) -> None:
    """Having pulled R and kept both, the workspace holds R's A as its copy A″.
    S's A continues R's and aligns onto A″; S's A′ continues Q's and aligns
    onto A; Q's A, the workspace's own, is not moved by the record of R. S is
    then the workspace's own state, and nothing is offered."""
    from sharing_lab import install

    lab, mine, _, horizon, a, copy, p, q, r, s, continues = _kept_both_by_the_collaborator(tmp_path)
    against_r = lab.checkpoint(mine, r)
    kept = apply_choices(
        plan_pull(lab.workspace(mine), [against_r], **_against(lab, mine, r, p)),
        {f"unit:node:{a}": "keep_both"},
    )
    install(mine, kept)
    (mine_copy,) = [event.local_ref for event in kept.substitutions]
    records = tuple(RecordedDisposition(r, None, unit) for unit in dispositions_for(kept, against_r))

    plan = plan_pull(
        lab.workspace(mine), [lab.checkpoint(mine, s)],
        held=_held(recorded={s: records, r: records}, lineage={s: continues}),
        **_against(lab, mine, s, q, r),
    )

    assert _node_writes(plan) == {}
    assert [choice for choice in plan.choices if ":node:" in choice] == []
    assert plan.unresolved == ()
    assert {a, mine_copy} <= set(state_payloads(lab.workspace(mine))["node"])


def test_a_substitution_whose_target_the_checkpoint_lacks_removes_that_lineage(tmp_path: Path) -> None:
    """A checkpoint whose lineage says Q's A continues as a copy it does not
    hold — a copy kept both and deleted before the Push — removes A's lineage:
    the workspace's A is a recognized removal, and the checkpoint's own A takes
    a fresh identity rather than standing in for it."""
    lab, mine, _, horizon, a, _, _, q, r, _, _ = _kept_both_by_the_collaborator(tmp_path)
    gone = IdentityEvent(
        kind="substitution", member_family="node", source_ref=a, local_ref="node-00000000000000de"
    )

    plan = plan_pull(
        lab.workspace(mine), [lab.checkpoint(mine, r)], held=_held(lineage={r: {q: (gone,)}}),
        **_against(lab, mine, r, q),
    )

    removal = plan.choices[f"removal:node:{a}"]
    assert removal.kind == "removal" and removal.selected is None
    written = _node_writes(plan)
    (fresh,) = [unit_id for unit_id, payload in written.items() if payload["content"] == "A2"]
    assert a not in written and fresh != a
    # The checkpoint's B rests on its own A, now under the fresh uid.
    assert written[uid(mine, "B")]["dependencies"] == [fresh]


def test_a_unit_whose_lineages_reach_two_local_identities_is_left_as_it_is(tmp_path: Path) -> None:
    """The draft's records name two local identities for Q's A with nothing
    ordering them: S's A′ is left under its own uid, an addition, and nothing
    is displaced by it."""
    lab, mine, _, horizon, a, copy, _, q, _, s, continues = _kept_both_by_the_collaborator(tmp_path)
    records = tuple(
        RecordedDisposition(q, recorder, UnitDisposition(
            unit=UnitRef("goal", horizon), disposition="retained",
            events=(IdentityEvent(kind="substitution", member_family="node", source_ref=a, local_ref=local),),
        ))
        for recorder, local in ((None, "node-00000000000000a1"), ("e" * 64, "node-00000000000000a2"))
    )

    plan = plan_pull(
        lab.workspace(mine), [lab.checkpoint(mine, s)],
        held=_held(recorded={s: records}, lineage={s: continues}), **_against(lab, mine, s, q),
    )

    assert plan.choices[f"unit:node:{copy}"].kind == "addition"
    assert plan.choices[f"unit:node:{a}"].kind == "update"
    assert _node_writes(plan)[a]["content"] == "A2"


def test_several_sources_displacing_one_unit_share_its_fresh_identity(tmp_path: Path) -> None:
    """Ruling R35 with R36: two checkpoints of the collaborator both hold their
    own A beside their copy of the workspace's; one fresh uid stands for it,
    and both sources record the substitution."""
    lab, mine, theirs, horizon, a, _, _, q, _, s, continues = _kept_both_by_the_collaborator(tmp_path)
    node(theirs, "N", "N0", horizon)
    s2 = lab.publish(theirs)
    sides = [lab.checkpoint(mine, s), lab.checkpoint(mine, s2)]

    plan = plan_pull(
        lab.workspace(mine), sides,
        comparison=[ComparisonStates(s, (q,)), ComparisonStates(s2, (q,))],
        states={q: lab.checkpoint(mine, q)},
        held=_held(lineage={s: continues, s2: continues}),
    )

    (fresh,) = [unit_id for unit_id, payload in _node_writes(plan).items() if payload["content"] == "A2"]
    substitution = IdentityEvent(kind="substitution", member_family="node", source_ref=a, local_ref=fresh)
    for side in sides:
        assert any(substitution in unit.events for unit in dispositions_for(plan, side)), side.label


def test_a_side_whose_displaced_copy_the_result_does_not_take_records_no_substitution(
    tmp_path: Path,
) -> None:
    """Ruling R35 with R37: two checkpoints of the collaborator displace their
    own A onto one fresh uid, each with different content. The user takes the
    first's; the second did not supply the copy the result holds, and records
    no substitution to it."""
    lab, mine, theirs, horizon, a, _, _, q, _, s, continues = _kept_both_by_the_collaborator(tmp_path)
    node(theirs, "A", "A3", horizon, update=True)
    s2 = lab.publish(theirs)
    sides = [lab.checkpoint(mine, s), lab.checkpoint(mine, s2)]
    first, second = (side.label for side in sides)

    def planned(answers):
        return apply_choices(
            plan_pull(
                lab.workspace(mine), sides,
                comparison=[ComparisonStates(s, (q,)), ComparisonStates(s2, (q,))],
                states={q: lab.checkpoint(mine, q)},
                held=_held(lineage={s: continues, s2: continues}),
            ),
            answers,
        )

    offered = planned({})
    taken = offered.choices[f"unit:node:{a}@{first}"]
    assert taken.kind == "alternatives" and set(taken.options) >= {first, second}
    answers = {choice_id: first for choice_id in offered.unresolved}
    plan = planned(answers)

    assert plan.unresolved == ()
    (fresh,) = [unit_id for unit_id, payload in _node_writes(plan).items() if payload["content"] == "A2"]
    substitution = IdentityEvent(kind="substitution", member_family="node", source_ref=a, local_ref=fresh)
    recorded = {
        side.label: {event for unit in dispositions_for(plan, side) for event in unit.events}
        for side in sides
    }
    assert substitution in recorded[first]
    assert substitution not in recorded[second]


def test_a_displaced_units_choices_are_named_by_its_source_identity(tmp_path: Path) -> None:
    """A fresh uid is minted anew by every plan; the choice ids are not."""
    lab, mine, _, _, a, _, _, q, _, s, continues = _kept_both_by_the_collaborator(tmp_path)

    def planned():
        return plan_pull(
            lab.workspace(mine), [lab.checkpoint(mine, s)], held=_held(lineage={s: continues}),
            **_against(lab, mine, s, q),
        )

    first, second = planned(), planned()
    assert set(first.choices) == set(second.choices)
    (fresh,) = [unit_id for unit_id, payload in _node_writes(first).items() if payload["content"] == "A2"]
    assert not any(fresh in choice for choice in first.choices)


def test_a_comparison_state_holding_the_displaced_unit_takes_the_same_identity(tmp_path: Path) -> None:
    """The workspace considered S and declined the collaborator's A₂. Their next
    checkpoint T carries it unchanged, and S, its comparison state, displaces
    it the same way: it is not offered again, while T's new N is."""
    lab, mine, theirs, horizon, a, _, _, q, _, s, continues = _kept_both_by_the_collaborator(tmp_path)
    node(theirs, "N", "N0", horizon)
    t = lab.publish(theirs)
    declined = (RecordedDisposition(s, None, UnitDisposition(unit=UnitRef("goal", horizon), disposition="rejected")),)

    plan = plan_pull(
        lab.workspace(mine), [lab.checkpoint(mine, t)],
        held=_held(recorded={t: declined, s: declined}, lineage={t: continues, s: continues}),
        **_against(lab, mine, t, s),
    )

    assert [payload["content"] for payload in _node_writes(plan).values()] == ["N0"]
    assert [choice for choice in plan.choices if choice.startswith("unit:node:") and a in choice] == []


def test_a_displaced_import_takes_a_fresh_identity_at_its_roots_rename(tmp_path: Path) -> None:
    """The collaborator kept both of the workspace's import, their copy under a
    fresh identity at `notes_<Q>`, beside their own at `notes`: the copy aligns
    onto the workspace's import and root, and their own takes a fresh identity
    at `notes_<S>`, both substitutions recorded."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    imported(mine, "imp-1111111111111111", "openphysics-imports/notes", {"a.md": "mine"})
    q = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    write(theirs, "openphysics-imports/notes/a.md", "theirs")
    kept_root = f"openphysics-imports/notes_{q[:8]}"
    imported(theirs, "imp-9999999999999999", kept_root, {"a.md": "mine"})
    s = lab.publish(theirs)
    source = lab.checkpoint(mine, s)
    held_as = (
        IdentityEvent(kind="substitution", member_family="imported_material",
                      source_ref="imp-1111111111111111", local_ref="imp-9999999999999999"),
        IdentityEvent(kind="substitution", member_family="imported_material",
                      source_ref="openphysics-imports/notes", local_ref=kept_root),
    )

    plan = plan_pull(lab.workspace(mine), [source], held=_held(lineage={s: {q: held_as}}), **_against(lab, mine, s, q))

    imports = {key.partition(":")[2]: payload for key, payload in plan.writes.items() if key.startswith("imported_material:")}
    (fresh,) = imports
    assert fresh not in {"imp-1111111111111111", "imp-9999999999999999"}
    assert imports[fresh]["root"] == f"openphysics-imports/notes_{s[:8]}"
    assert plan.choices["unit:imported_material:imp-1111111111111111@" + source.label].kind == "addition"
    (disposition,) = [
        unit for unit in dispositions_for(plan, source)
        if unit.unit == UnitRef("imported_material", "imp-1111111111111111")
    ]
    assert set(disposition.events) == {
        IdentityEvent(kind="substitution", member_family="imported_material",
                      source_ref="imp-1111111111111111", local_ref=fresh),
        IdentityEvent(kind="substitution", member_family="imported_material",
                      source_ref="openphysics-imports/notes", local_ref=f"openphysics-imports/notes_{s[:8]}"),
    }


def test_a_move_base_target_records_every_unit_its_alignment_moved(tmp_path: Path) -> None:
    """The target becomes the base the next Push names: its disposition records
    the collaborator's copy aligned onto the workspace's A and their own A
    displaced beside it, so that base entry says which local unit continues
    each of the target's units."""
    lab, mine, _, horizon, a, copy, _, q, _, s, continues = _kept_both_by_the_collaborator(tmp_path)

    target, _, plan = _move_base(lab, mine, s, q, held=_held(lineage={s: continues}))

    written = _node_writes(plan)
    (fresh,) = [unit_id for unit_id, payload in written.items() if payload["content"] == "A2"]
    assert a not in written and copy not in written
    (goal_disposition,) = [
        unit for unit in dispositions_for(plan, target) if unit.unit == UnitRef("goal", horizon)
    ]
    assert set(goal_disposition.events) == {
        IdentityEvent(kind="substitution", member_family="node", source_ref=copy, local_ref=a),
        IdentityEvent(kind="substitution", member_family="node", source_ref=a, local_ref=fresh),
    }


# --- keeping both of a unit an alignment moved (ruling R71) -------------------


def _label_of(store, node_uid: str) -> str:
    with store.read_transaction() as connection:
        row = connection.execute("SELECT label FROM nodes WHERE uid = ?", (node_uid,)).fetchone()
    return str(row["label"])


def _project_file(path: str) -> str:
    return file_unit_id(FileAnchor(kind="project"), path)


def _substitution(family: str, source_ref: str, local_ref: str) -> IdentityEvent:
    return IdentityEvent(kind="substitution", member_family=family, source_ref=source_ref, local_ref=local_ref)


def test_keeping_both_of_a_node_an_alignment_moved_records_it_once_from_its_own_identity(
    tmp_path: Path,
) -> None:
    """The collaborator revises A′, their copy of the workspace's A, and
    publishes S; the workspace revises A. S's A′ aligns onto A and S's own A is
    displaced. Keeping both of the aligned copy keeps it under a fresh uid,
    recorded from A′: the side's disposition names A′ and A once each, and the
    two fresh copies' label choices are named apart."""
    lab, mine, theirs, horizon, a, copy, _, q, _, _, continues = _kept_both_by_the_collaborator(tmp_path)
    node(theirs, _label_of(theirs, copy), "A1, revised by them", horizon, update=True)
    s = lab.publish(theirs)
    node(mine, "A", "A1, revised here", horizon, update=True)
    source = lab.checkpoint(mine, s)

    offered = plan_pull(lab.workspace(mine), [source], held=_held(lineage={s: continues}), **_against(lab, mine, s, q))
    assert offered.unresolved == (f"unit:node:{a}",)
    plan = apply_choices(offered, {f"unit:node:{a}": "keep_both"})

    assert plan.unresolved == ()
    written = _node_writes(plan)
    (kept,) = [unit_id for unit_id, payload in written.items() if payload["content"] == "A1, revised by them"]
    (displaced,) = [unit_id for unit_id, payload in written.items() if payload["content"] == "A2"]
    assert a not in written and len({a, copy, kept, displaced}) == 4
    (goal_disposition,) = [
        unit for unit in dispositions_for(plan, source) if unit.unit == UnitRef("goal", horizon)
    ]
    assert sorted(goal_disposition.events, key=lambda event: event.source_ref) == sorted(
        [_substitution("node", copy, kept), _substitution("node", a, displaced)],
        key=lambda event: event.source_ref,
    )
    assert {f"label:node:{copy}@{source.label}", f"label:node:{a}@{source.label}"} <= set(plan.choices)
    from openphysics.sharing.reconcile import inspect_choice
    aligned = inspect_choice(plan, f"label:node:{copy}@{source.label}")
    displaced_read = inspect_choice(plan, f"label:node:{a}@{source.label}")
    assert [row["content"]["content"] for row in aligned if row["side"] == source.label] == ["A1, revised by them"]
    assert [row["content"]["content"] for row in displaced_read if row["side"] == source.label] == ["A2"]


def test_sides_sharing_the_kept_copy_of_an_aligned_node_each_record_their_own_identity(
    tmp_path: Path,
) -> None:
    """Ruling R35 with R71: the collaborator's S and S2 both hold their revised
    A′, aligned onto the workspace's A. One kept copy stands for both, and each
    side records its own A′ and its own A once, to the kept copy and to the one
    displaced copy."""
    lab, mine, theirs, horizon, a, copy, _, q, _, _, continues = _kept_both_by_the_collaborator(tmp_path)
    node(theirs, _label_of(theirs, copy), "A1, revised by them", horizon, update=True)
    s = lab.publish(theirs)
    node(theirs, "N", "N0", horizon)
    s2 = lab.publish(theirs)
    node(mine, "A", "A1, revised here", horizon, update=True)
    sides = [lab.checkpoint(mine, s), lab.checkpoint(mine, s2)]

    plan = apply_choices(
        plan_pull(
            lab.workspace(mine), sides,
            comparison=[ComparisonStates(s, (q,)), ComparisonStates(s2, (q,))],
            states={q: lab.checkpoint(mine, q)},
            held=_held(lineage={s: continues, s2: continues}),
        ),
        {f"unit:node:{a}": "keep_both"},
    )

    assert plan.unresolved == ()
    written = _node_writes(plan)
    (kept,) = [unit_id for unit_id, payload in written.items() if payload["content"] == "A1, revised by them"]
    (displaced,) = [unit_id for unit_id, payload in written.items() if payload["content"] == "A2"]
    expected = {_substitution("node", copy, kept), _substitution("node", a, displaced)}
    for side in sides:
        (goal_disposition,) = [
            unit for unit in dispositions_for(plan, side) if unit.unit == UnitRef("goal", horizon)
        ]
        assert sorted(goal_disposition.events, key=lambda event: event.source_ref) == sorted(
            expected, key=lambda event: event.source_ref
        ), side.label


def test_keeping_both_of_a_prenode_an_alignment_moved_records_its_stage_from_its_own_identity(
    tmp_path: Path,
) -> None:
    """The collaborator kept both of the workspace's prenode (`Q.P → P′` with
    its Stage, `Q.St → St′`), revised P′ and published S; the workspace revised
    P. S's P′ and St′ align onto P and St, and S's own P and St are displaced.
    Keeping both keeps P′ with a Stage of its own, recorded from P′ and St′,
    and the side names each of its four members once."""
    from sharing_lab import install

    lab = Lab(tmp_path)
    mine = lab.project("mine")
    horizon = goal(mine, "Horizon")
    emit = dict(description="the bound", target=horizon, role_set="calculator", actor="agent")
    prenode = uid(mine, mine.store_prenode(label_stem="bound", content="S0", **emit).draft.draft_handle)
    p = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    mine.store_prenode(label_stem="bound", content="S1", **emit)
    q = lab.publish(mine)
    theirs.store_prenode(label_stem="bound", content="S2", **emit)
    kept_by_them = apply_choices(
        plan_pull(lab.workspace(theirs), [lab.checkpoint(theirs, q)], **_against(lab, theirs, q, p)),
        {f"unit:node:{prenode}": "keep_both"},
    )
    install(theirs, kept_by_them)
    held_as = {event.member_family: event for event in kept_by_them.substitutions}
    stage, copy, copy_stage = held_as["stage"].source_ref, held_as["node"].local_ref, held_as["stage"].local_ref
    copy_handle = state_payloads(lab.workspace(theirs))["stage"][copy_stage]["handle"]
    theirs.store_prenode(label_stem=copy_handle.partition(":")[2], content="S1, revised by them", **emit)
    s = lab.publish(theirs)
    mine.store_prenode(label_stem="bound", content="S1, revised here", **emit)
    source = lab.checkpoint(mine, s)

    plan = apply_choices(
        plan_pull(
            lab.workspace(mine), [source], held=_held(lineage={s: {q: tuple(held_as.values())}}),
            **_against(lab, mine, s, q),
        ),
        {f"unit:node:{prenode}": "keep_both"},
    )

    assert plan.unresolved == ()
    written = _node_writes(plan)
    (kept,) = [unit_id for unit_id, payload in written.items() if payload["content"] == "S1, revised by them"]
    (displaced,) = [unit_id for unit_id, payload in written.items() if payload["content"] == "S2"]
    stages = {
        payload["prenode"]: key.partition(":")[2]
        for key, payload in plan.writes.items() if key.startswith("stage:")
    }
    (goal_disposition,) = [
        unit for unit in dispositions_for(plan, source) if unit.unit == UnitRef("goal", horizon)
    ]
    assert sorted(goal_disposition.events, key=lambda event: event.source_ref) == sorted(
        [
            _substitution("node", copy, kept),
            _substitution("node", prenode, displaced),
            _substitution("stage", copy_stage, stages[kept]),
            _substitution("stage", stage, stages[displaced]),
        ],
        key=lambda event: event.source_ref,
    )


def test_keeping_both_of_a_file_an_alignment_moved_renames_it_from_its_own_path(
    tmp_path: Path,
) -> None:
    """Dan publishes S with y. A collaborator holding their own y kept both
    (`S.y → y_S8`), revised that copy and published X. Dan revises y and pulls
    X: X's y_S8 aligns onto y and X's own y is displaced to y_X8. Keeping both
    of the aligned copy writes it at y_S8_X8, the rename of the path X published
    it at, beside the displaced file, and the side records each substitution
    once, under its own file."""
    lab = Lab(tmp_path)
    mine, theirs = lab.project("mine"), lab.project("theirs")
    y = "write-up/y.tex"
    write(mine, y, "Dan's y")
    s = lab.publish(mine)
    kept_path = f"write-up/y_{s[:8]}.tex"
    write(theirs, y, "their own y")
    write(theirs, kept_path, "Dan's y, revised by them")
    x = lab.publish(theirs)
    write(mine, y, "Dan's y, second")
    source = lab.checkpoint(mine, x)
    lineage = {x: {s: (_substitution("research_file", _project_file(y), _project_file(kept_path)),)}}

    offered = plan_pull(lab.workspace(mine), [source], held=_held(lineage=lineage), **_against(lab, mine, x, s))
    assert offered.unresolved == (f"unit:research_file:{_project_file(y)}",)
    plan = apply_choices(offered, {f"unit:research_file:{_project_file(y)}": "keep_both"})

    assert plan.unresolved == ()
    objects = {
        unit_id: payload["object"]
        for unit_id, payload in state_payloads(source)["research_file"].items()
    }
    displaced, copied = f"write-up/y_{x[:8]}.tex", f"write-up/y_{s[:8]}_{x[:8]}.tex"
    assert {
        parse_file_unit_id(key.partition(":")[2])[1]: payload["object"]
        for key, payload in plan.writes.items()
        if key.startswith("research_file:")
    } == {displaced: objects[_project_file(y)], copied: objects[_project_file(kept_path)]}
    assert {
        disposition.unit: disposition.events for disposition in dispositions_for(plan, source)
    } == {
        UnitRef("research_file", _project_file(y)): (
            _substitution("research_file", _project_file(y), _project_file(displaced)),
        ),
        UnitRef("research_file", _project_file(kept_path)): (
            _substitution("research_file", _project_file(kept_path), _project_file(copied)),
        ),
    }


def _carried_elsewhere(tmp_path: Path):
    """Dan holds his own y and his copy y_kept of Fay's, and published D with
    both. Wes's Q holds one y, which its lineage says continues D's y_kept."""
    lab = Lab(tmp_path)
    mine, theirs = lab.project("mine"), lab.project("theirs")
    y, kept = "write-up/y.tex", "write-up/y_kept.tex"
    write(mine, y, "Dan's y")
    write(mine, kept, "Fay's y")
    d = lab.publish(mine)
    write(theirs, y, "Wes's y")
    q = lab.publish(theirs)
    lineage = {q: {d: (_substitution("research_file", _project_file(kept), _project_file(y)),)}}
    return lab, mine, d, q, _project_file(y), _project_file(kept), lineage


def test_a_comparison_member_the_side_carries_elsewhere_is_no_removal(tmp_path: Path) -> None:
    """Q's y aligns onto y_kept, so Q holds nothing at y where D holds Dan's y.
    Q holds D's y as itself, and holds y: D's y is no removal. The plan offers
    Wes's y as an update of y_kept and nothing at y."""
    lab, mine, d, q, y, kept, lineage = _carried_elsewhere(tmp_path)
    source = lab.checkpoint(mine, q)

    plan = plan_pull(lab.workspace(mine), [source], held=_held(lineage=lineage), **_against(lab, mine, q, d))

    assert plan.unresolved == ()
    assert set(plan.choices) == {f"unit:research_file:{kept}"}
    update = plan.choices[f"unit:research_file:{kept}"]
    assert update.kind == "update" and update.selected == source.label
    assert set(plan.writes) == {f"research_file:{kept}"}


def test_a_move_base_answers_no_removal_of_a_base_member_the_target_carries_elsewhere(
    tmp_path: Path,
) -> None:
    """The same sides in a Move Base onto Q from D, Dan having revised y since:
    y is local work, and the target holds D's y as itself, so y stays Dan's with
    no removal offered; y_kept, which Dan left as D has it, takes the target's
    copy."""
    lab, mine, d, q, y, kept, lineage = _carried_elsewhere(tmp_path)
    write(mine, "write-up/y.tex", "Dan's y, revised")

    target, _, plan = _move_base(lab, mine, q, d, held=_held(lineage=lineage))

    assert f"removal:research_file:{y}" not in plan.choices
    assert plan.unresolved == ()
    assert set(plan.writes) == {f"research_file:{kept}"}
    assert plan.writes[f"research_file:{kept}"]["object"] == (
        state_payloads(target)["research_file"][y]["object"]
    )
    assert UnitRef("research_file", y) not in plan.deletions


def test_a_comparison_member_the_side_holds_renamed_along_its_lineage_is_no_removal(
    tmp_path: Path,
) -> None:
    """D holds y and y_kept. Q holds w alone, which, as `held` composes Q's
    lineage, continues both of D's files, though no substitution names them: w
    reaches two local identities and stays at its own, so Q holds nothing at y
    or y_kept. Q carries each of D's members as w, so neither is a removal
    (sharing.md § Default treatment: a comparison state's member is held as
    `held` gives it)."""
    lab = Lab(tmp_path)
    mine, theirs = lab.project("mine"), lab.project("theirs")
    y, kept, w = (_project_file(f"write-up/{name}.tex") for name in ("y", "y_kept", "w"))
    write(mine, "write-up/y.tex", "Dan's y")
    write(mine, "write-up/y_kept.tex", "Fay's y")
    d = lab.publish(mine)
    write(theirs, "write-up/w.tex", "Wes's w")
    q = lab.publish(theirs)
    held = {
        q: _Held({
            (d, "research_file", y): Holding(side=frozenset({w}), workspace=frozenset({y})),
            (d, "research_file", kept): Holding(side=frozenset({w}), workspace=frozenset({kept})),
        }),
        d: _Held({}),
    }

    plan = plan_pull(lab.workspace(mine), [lab.checkpoint(mine, q)], held=held, **_against(lab, mine, q, d))

    assert not [choice for choice in plan.choices if choice.startswith("removal:")]
    assert plan.choices[f"unit:research_file:{w}"].kind == "addition"


def test_a_comparison_member_the_side_renamed_and_holds_is_no_removal(tmp_path: Path) -> None:
    """K holds A and Z. The incoming checkpoint I holds A′ alone: its lineage
    says it holds K's A as A′, and holds a checkpoint C's x as A′ too, which the
    workspace holds as Z. A′ reaches two local identities and stays at its own,
    so I holds nothing at A or Z. I carries K's A as A′, so A is no removal; it
    carries K's Z under no identity it holds, so Z is one."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    horizon = goal(mine, "Horizon")
    a = node(mine, "A", "A0", horizon)
    z = node(mine, "Z", "Z0", horizon)
    k = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    a_prime = node(theirs, "AP", "A, theirs", horizon)
    theirs.delete_node(label="A", actor="human")
    theirs.delete_node(label="Z", actor="human")
    i = lab.publish(theirs)
    c, x = "c" * 64, "node-00000000000000c1"
    recorded = {
        i: (
            RecordedDisposition(c, None, UnitDisposition(
                unit=UnitRef("goal", horizon), disposition="retained",
                events=(_substitution("node", x, z),),
            )),
        )
    }
    lineage = {i: {k: (_substitution("node", a, a_prime),), c: (_substitution("node", x, a_prime),)}}

    plan = plan_pull(
        lab.workspace(mine), [lab.checkpoint(mine, i)], held=_held(recorded=recorded, lineage=lineage),
        **_against(lab, mine, i, k),
    )

    assert f"removal:node:{a}" not in plan.choices
    assert plan.choices[f"removal:node:{z}"].kind == "removal"
    assert plan.choices[f"unit:node:{a_prime}"].kind == "addition"


# --- the payload digest (P2) --------------------------------------------------


def test_equal_digests_decide_and_unequal_ones_fall_through_to_the_fields() -> None:
    """A side payload's canonical digest settles equality where it matches; where
    it does not, the set-aware field comparison decides: a reordered
    relationship is equal, `True` and `1` are not, a tuple and a list are."""
    from openphysics.sharing.reconcile import _Digests, _Side

    def side(label: str, payloads: dict) -> _Side:
        return _Side(label=label, checkpoint_id=None, scope=frozenset(), payloads={"node": payloads})

    left = side("left", {
        "reordered": {"dependencies": ["node-a", "node-b"]},
        "flag": {"kind": True},
        "sequence": {"variables_used": [1, 2]},
    })
    right = side("right", {
        "reordered": {"dependencies": ["node-b", "node-a"]},
        "flag": {"kind": 1},
        "sequence": {"variables_used": (1, 2)},
    })
    digests = _Digests([left, right])

    def same(unit_id: str) -> bool:
        return digests.same("node", left.get("node", unit_id), right.get("node", unit_id))

    assert same("reordered")
    assert not same("flag")
    assert same("sequence")
    built = {"dependencies": ["node-b", "node-a"]}
    assert digests.same("node", left.get("node", "reordered"), built)
    assert not digests.same("node", {"kind": True}, {"kind": 1})


# --- the old base's units, and pending material -----------------------------


def test_the_old_base_names_a_carried_paper_under_the_family_it_supplied_it_in(
    tmp_path: Path,
) -> None:
    """R11: `from_old_base` is `carried` intersected with the old base by family
    and identity. A restricted paper the base held is among it; a paper the base
    held buildable, which the workspace has restricted since, is carried as a
    restricted entry the base never supplied."""
    from openphysics.sharing.types import CaptureContext, OriginDraft

    scope = ("restricted_literature",)
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    paper(mine, {"arxiv_id": "2501.00001"}, build_policy="do_not_build", relevance="central")
    paper(mine, {"arxiv_id": "2501.00002"}, relevance="central")
    paper(mine, {"arxiv_id": "2501.00003"}, relevance="central")
    g = goal(mine, "G")
    node(mine, "N", "n0", g)
    base = lab.publish(mine, scope=scope)
    theirs = lab.clone(mine, "theirs")
    for arxiv in ("2501.00001", "2501.00002"):
        mine.update_paper({"arxiv_id": arxiv}, relevance="peripheral", actor="human")
    mine.update_paper({"arxiv_id": "2501.00003"}, set_build_policy="do_not_build", actor="human")
    node(theirs, "N", "n1", g, update=True)
    target = lab.publish(theirs, scope=scope)

    context = CaptureContext(store=mine, paths=mine.paths, scope=scope)
    draft = OriginDraft(origin_id=lab.origin.identity().origin_id, base_checkpoint=base, scope=scope)
    carried = contribution_closure(
        context, move_base_seed(context, draft, materialize(lab.origin, base, mine.paths))
    )
    base_state = lab.checkpoint(mine, base)
    plan = plan_move_base(
        lab.workspace(mine, scope), lab.checkpoint(mine, target), base_state, carried
    )

    restricted = UnitRef("restricted_literature_entry", "arxiv:2501.00001")
    buildable = UnitRef("literature_entry", "arxiv:2501.00002")
    reclassified = UnitRef("restricted_literature_entry", "arxiv:2501.00003")
    assert {restricted, buildable, reclassified} <= set(carried)
    assert {d.unit for d in dispositions_for(plan, base_state)} == {restricted, buildable}


def test_a_move_base_naming_pending_units_without_a_comparison_is_refused(
    tmp_path: Path,
) -> None:
    """Pending material is decided against the target's comparison states."""
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    node(theirs, "A", "A1", horizon, update=True)
    target = lab.publish(theirs)
    with pytest.raises(ValidationError, match="comparison"):
        _move_base(lab, mine, target, common, pending=(UnitRef("goal", horizon),))


# --- labels answered in the store's label form -------------------------------


def _colliding_labels(tmp_path: Path):
    """The incoming side adds ENTROPY; the workspace holds its own ENTROPY and ENTROPY_B."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    horizon = goal(mine, "Horizon")
    theirs = lab.clone(mine, "theirs")
    node(mine, "ENTROPY", "S = A/4", horizon)
    node(mine, "ENTROPY_B", "other", horizon)
    incoming = node(theirs, "ENTROPY", "S = A/4 + c", horizon)
    plan = plan_pull(lab.workspace(mine), [lab.checkpoint(mine, lab.publish(theirs))])
    return plan, incoming


def test_a_label_answer_is_written_in_the_store_label_form(tmp_path: Path) -> None:
    plan, incoming = _colliding_labels(tmp_path)
    choice = f"label:node:{incoming}"
    answered = apply_choices(plan, {choice: "Entropy corrected"})
    assert answered.writes[f"node:{incoming}"]["label"] == "ENTROPY_CORRECTED"
    assert answered.label_renames == {f"node:{incoming}": "ENTROPY_CORRECTED"}


@pytest.mark.parametrize("answer", ["entropy", "entropy_b", "Entropy-B"])
def test_a_label_answer_colliding_under_the_store_lookup_is_refused(
    tmp_path: Path, answer: str
) -> None:
    plan, incoming = _colliding_labels(tmp_path)
    with pytest.raises(ValidationError, match="already taken"):
        apply_choices(plan, {f"label:node:{incoming}": answer})


def test_a_label_answer_leaving_no_name_is_refused(tmp_path: Path) -> None:
    plan, incoming = _colliding_labels(tmp_path)
    with pytest.raises(ValidationError, match="no name"):
        apply_choices(plan, {f"label:node:{incoming}": "--"})


def test_a_prenode_label_answer_takes_the_draft_form_with_its_stage(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    horizon = goal(mine, "Horizon")
    theirs = lab.clone(mine, "theirs")
    emit = dict(description="the bound", content="S <= A/4", target=horizon, role_set="calculator", actor="agent")
    mine.store_prenode(label_stem="entropy bound", **emit)
    draft = theirs.store_prenode(label_stem="entropy bound", **emit)
    prenode = uid(theirs, draft.draft.draft_handle)
    plan = plan_pull(lab.workspace(mine), [lab.checkpoint(mine, lab.publish(theirs))])

    answered = apply_choices(plan, {f"label:node:{prenode}": "my bound"})

    (stage,) = [key for key in answered.writes if key.startswith("stage:")]
    assert answered.writes[f"node:{prenode}"]["label"] == "draft:MY_BOUND"
    assert answered.writes[stage]["handle"] == "draft:MY_BOUND"
    with pytest.raises(ValidationError, match="already taken"):
        apply_choices(plan, {f"label:node:{prenode}": "draft:entropy bound"})


# --- a relationship several comparison states disagree about -----------------


def _two_comparison_states(tmp_path: Path, theirs_deps: list[str], mine_deps: list[str]):
    """R holds A and B; P, from R, makes B depend on A; Q, from R, leaves B's
    dependencies and edits X. The incoming side continues P and takes Q's X;
    each state holds B's dependencies as named."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    g = goal(mine, "G")
    node(mine, "A", "A0", g)
    b = node(mine, "B", "B0", g)
    node(mine, "X", "X0", g)
    common = lab.publish(mine)
    p = lab.clone(mine, "p")
    node(p, "B", "B0", g, dependencies=["A"], update=True)
    first = lab.publish(p)
    q = lab.clone(mine, "q")
    node(q, "X", "X1", g, update=True)
    second = lab.publish(q)
    theirs = lab.clone(p, "theirs")
    node(theirs, "X", "X1", g, update=True)
    node(theirs, "B", "B0", g, dependencies=theirs_deps, update=True)
    incoming = lab.publish(theirs)
    node(mine, "X", "X1", g, update=True)
    node(mine, "B", "B0", g, dependencies=mine_deps, update=True)
    return lab, mine, g, b, common, (first, second), incoming


@pytest.mark.parametrize(
    ("theirs_deps", "mine_deps", "settling"),
    [(["A"], [], 1), ([], ["A"], 0)],
    ids=["added-against-one", "removed-against-one"],
)
def test_a_relationship_the_comparison_states_disagree_about_is_unresolved(
    tmp_path: Path, theirs_deps: list[str], mine_deps: list[str], settling: int
) -> None:
    """The incoming side added B's dependency on A against Q and left it as P
    had it, or removed it against P and left it as Q had it. The states
    disagree, so the choice has no default, and the incoming side's option
    takes its reading of A."""
    lab, mine, g, b, common, compared, incoming = _two_comparison_states(
        tmp_path, theirs_deps, mine_deps
    )
    source = lab.checkpoint(mine, incoming)
    plan = plan_pull(lab.workspace(mine), [source], **_against(lab, mine, incoming, *compared))

    key = f"relationship:node:{b}:dependencies"
    assert plan.choices[key].options == ("workspace", source.label)
    assert plan.choices[key].selected is None and plan.unresolved == (key,)
    assert f"node:{b}" not in plan.writes
    side = apply_choices(plan, {key: source.label})
    assert side.writes[f"node:{b}"]["dependencies"] == [uid(mine, name) for name in theirs_deps]
    workspace = apply_choices(plan, {key: "workspace"})
    assert f"node:{b}" not in workspace.writes
    # The change records of the disputed edit follow the relationship's answer.
    records = _dependency_records(plan, b)
    assert records and side.unresolved == () and workspace.unresolved == ()
    assert {f"change_event:{record}" for record in records} <= set(side.writes)
    assert not any(record in key for record in records for key in workspace.writes)

    # The one comparison state against which the side changed it settles it.
    single = plan_pull(
        lab.workspace(mine), [source], **_against(lab, mine, incoming, compared[settling])
    )
    assert single.choices[key].selected == source.label

    # A Move Base carrying B's Goal as pending material does not adopt the
    # target's reading over the disagreement either.
    moved = plan_move_base(
        lab.workspace(mine), source, lab.checkpoint(mine, common), _carried(lab, mine, common),
        pending=(UnitRef("goal", g),),
        comparison=ComparisonStates(incoming, research=compared),
        states={checkpoint: lab.checkpoint(mine, checkpoint) for checkpoint in compared},
    )
    assert moved.choices[key].selected is None and moved.unresolved == (key,)
    taken = apply_choices(moved, {key: source.label})
    assert taken.unresolved == ()
    assert {f"change_event:{record}" for record in _dependency_records(moved, b)} <= set(taken.writes)
    kept = apply_choices(moved, {key: "workspace"})
    assert kept.unresolved == () and f"node:{b}" not in kept.writes
    assert not any(
        record in written for record in _dependency_records(moved, b) for written in kept.writes
    )


def _dependency_records(plan, node_uid: str) -> set[str]:
    """The incoming side's change records of an edit to a node's dependencies."""
    (source,) = plan.basis.sources
    return {
        unit_id
        for unit_id, payload in (source.side.payloads.get("change_event") or {}).items()
        if payload.get("field") == "dependencies" and payload.get("node") == node_uid
        and plan.basis.workspace.get("change_event", unit_id) is None
    }


def test_an_ordered_relationship_held_as_one_comparison_state_and_not_another_is_unresolved() -> None:
    """The workspace holds a Stage's products as P ordered them, not as Q did:
    against P the incoming order is taken whole, against Q the workspace's order
    stands. The states disagree; the incoming side's option takes its order."""
    from openphysics.sharing.reconcile import _Basis, _plan, _Side, _Source

    def products(*nodes: str) -> list[dict]:
        return [
            {"node": node_uid, "sort_order": order, "label_snapshot": node_uid.upper()}
            for order, node_uid in enumerate(nodes)
        ]

    def side(label: str, *nodes: str) -> _Side:
        stage = {"uid": "stage-1", "handle": "draft:S", "products": products(*nodes)}
        return _Side(
            label=label, checkpoint_id=f"{label}-id", scope=frozenset(),
            payloads={"stage": {"stage-1": stage}},
        )

    first, second = side("P", "a", "b"), side("Q", "b", "a")
    incoming = _Source(side=side("I", "b", "a", "c"), research=(first, second))
    plan = _plan(_Basis(
        operation="pull", workspace=side("workspace", "a", "b"), sources=(incoming,),
        base=None, carried=frozenset(), policy="higher", prefer_source=None,
    ))

    key = "relationship:stage:stage-1:products"
    assert plan.choices[key].selected is None and key in plan.unresolved
    taken = apply_choices(plan, {key: "I"})
    assert [element["node"] for element in taken.writes["stage:stage-1"]["products"]] == ["b", "a", "c"]


# --- a support answer holds while its need does -------------------------------


def _discarded_support(tmp_path: Path, *, edit_a: bool = False):
    """The workspace deleted A; the incoming C depends on A (and, with
    ``edit_a``, the incoming side changed A)."""
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    node(mine, "B", "B0", horizon, dependencies=[], update=True)
    a = uid(mine, "A")
    mine.delete_node(label="A", actor="human")
    if edit_a:
        node(theirs, "A", "A1", horizon, update=True)
    c = node(theirs, "C", "C0", horizon, dependencies=["A"])
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    return source, plan, a, c


def test_an_include_answer_takes_no_effect_once_its_dependent_is_declined(
    tmp_path: Path,
) -> None:
    """Declining C withdraws the need `include` answered: A stays out, as
    declining C alone leaves it, whether the answers come in one call or two;
    taking C again brings the need, and the answer, back."""
    source, plan, a, c = _discarded_support(tmp_path)
    support, unit = f"support:node:{c}:node:{a}", f"unit:node:{c}"
    included = apply_choices(plan, {support: "include"})
    assert f"node:{a}" in included.writes and included.choices[support].selected == "include"

    declined = apply_choices(included, {unit: "workspace"})
    together = apply_choices(plan, {support: "include", unit: "workspace"})
    control = apply_choices(plan, {unit: "workspace"})
    for answered in (declined, together):
        assert answered.writes == control.writes
        assert answered.choices.keys() == control.choices.keys()
        assert dispositions_for(answered, source) == dispositions_for(control, source)
    assert f"node:{a}" not in control.writes and f"node:{c}" not in control.writes

    retaken = apply_choices(declined, {unit: source.label})
    assert f"node:{a}" in retaken.writes and f"node:{c}" in retaken.writes
    assert retaken.choices[support].selected == "include"
    excluded = apply_choices(retaken, {support: "exclude"})
    assert f"node:{a}" not in excluded.writes and f"node:{c}" not in excluded.writes
    assert excluded.choices[support].selected == "exclude" and excluded.unresolved == ()


def test_an_exclude_answer_takes_no_effect_once_the_missing_unit_is_taken(
    tmp_path: Path,
) -> None:
    """Taking the incoming side's A answers the need `exclude` answered, so C,
    whose own choice still takes it, is written, as taking A alone writes it."""
    source, plan, a, c = _discarded_support(tmp_path, edit_a=True)
    support, missing = f"support:node:{c}:node:{a}", f"unit:node:{a}"
    assert plan.choices[missing].selected is None and support in plan.unresolved
    excluded = apply_choices(plan, {support: "exclude", missing: "workspace"})
    assert f"node:{c}" not in excluded.writes and excluded.unresolved == ()

    taken = apply_choices(excluded, {missing: source.label})
    control = apply_choices(plan, {missing: source.label})
    assert f"node:{c}" in taken.writes and f"node:{a}" in taken.writes
    assert taken.writes == control.writes
    assert support not in taken.choices and taken.unresolved == ()


# --- support answers found from none, and conflicting ones --------------------


def _two_dependents(tmp_path: Path, *, dependents: dict[str, list[str]]):
    """The workspace deleted every node the incoming dependents require; the
    incoming side adds each dependent requiring the nodes named."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    horizon = goal(mine, "H")
    missing = sorted({name for required in dependents.values() for name in required})
    ids = {name: node(mine, name, f"{name}0", horizon) for name in missing}
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    for name in missing:
        mine.delete_node(label=name, actor="human")
    for name, required in dependents.items():
        ids[name] = node(theirs, name, f"{name}0", horizon, dependencies=required)
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    return source, plan, ids


def _written(plan, ids: dict[str, str]) -> set[str]:
    return {name for name, unit_id in ids.items() if f"node:{unit_id}" in plan.writes}


def test_an_answer_whose_need_is_gone_acts_on_nothing(tmp_path: Path) -> None:
    """C requires A and B, E requires B. Including B for E answers the need
    excluding C for B answered, so that exclusion acts on nothing: C is written
    and including A for it applies, as the answers without the exclusion give,
    whether the answers come at once, one by one, or again."""
    source, plan, ids = _two_dependents(tmp_path, dependents={"C": ["A", "B"], "E": ["B"]})
    x = f"support:node:{ids['C']}:node:{ids['A']}"
    y = f"support:node:{ids['C']}:node:{ids['B']}"
    z = f"support:node:{ids['E']}:node:{ids['B']}"
    answers = {x: "include", y: "exclude", z: "include"}

    at_once = apply_choices(plan, answers)
    one_by_one = plan
    for choice_id, answer in answers.items():
        one_by_one = apply_choices(one_by_one, {choice_id: answer})
    control = apply_choices(plan, {x: "include", z: "include"})
    for answered in (at_once, one_by_one, apply_choices(at_once, {x: "include"})):
        assert _written(answered, ids) == {"A", "B", "C", "E"}
        assert answered.writes == control.writes
        assert answered.choices.keys() == control.choices.keys() and y not in answered.choices
        assert (answered.choices[x].selected, answered.choices[z].selected) == ("include", "include")
        assert answered.unresolved == () and answered.conflicts == ()

    # E declined, B's inclusion has no need, so excluding C for B holds again.
    declined = apply_choices(at_once, {f"unit:node:{ids['E']}": "workspace"})
    assert _written(declined, ids) == set()
    assert declined.choices[y].selected == "exclude" and x not in declined.choices


def test_an_include_beside_an_exclude_declining_its_unit_conflicts(tmp_path: Path) -> None:
    """Including A for B brings A, which requires Z; excluding A for Z declines
    the unit the inclusion brings. Neither applies, both choices stay offered
    with no selection, and the plan names them together; answering either
    differently settles it."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    horizon = goal(mine, "H")
    z = node(mine, "Z", "Z0", horizon)
    a = node(mine, "A", "A0", horizon, dependencies=["Z"])
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    mine.delete_node(label="A", actor="human")
    mine.delete_node(label="Z", actor="human")
    b = node(theirs, "B", "B0", horizon, dependencies=["A"])
    _, plan = _pull(lab, mine, lab.publish(theirs), common)
    x, y = f"support:node:{b}:node:{a}", f"support:node:{a}:node:{z}"
    included = apply_choices(plan, {x: "include"})
    assert y in included.unresolved

    both = apply_choices(included, {y: "exclude"})

    assert f"node:{a}" not in both.writes
    assert both.choices[x].selected is None and both.choices[y].selected is None
    assert set(both.unresolved) == {x, y} and both.conflicts == (tuple(sorted((x, y))),)
    settled = apply_choices(both, {y: "include"})
    assert settled.conflicts == () and settled.unresolved == ()
    assert {f"node:{a}", f"node:{z}", f"node:{b}"} <= set(settled.writes)


def test_includes_naming_different_sides_for_one_unit_conflict(tmp_path: Path) -> None:
    """Two sides hold A differently; C (from one) and D (from the other) require
    it. Taking A from each side for its own dependent picks no winner: neither
    applies and the plan names both. Naming one side for both applies."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    horizon = goal(mine, "H")
    a = node(mine, "A", "A0", horizon)
    common = lab.publish(mine)
    first, second = lab.clone(mine, "s1"), lab.clone(mine, "s2")
    mine.delete_node(label="A", actor="human")
    node(first, "A", "A from s1", horizon, update=True)
    c = node(first, "C", "C0", horizon, dependencies=["A"])
    node(second, "A", "A from s2", horizon, update=True)
    d = node(second, "D", "D0", horizon, dependencies=["A"])
    ids = lab.publish(first), lab.publish(second)
    sides = [lab.checkpoint(mine, checkpoint) for checkpoint in ids]
    plan = plan_pull(
        lab.workspace(mine), sides,
        comparison=[ComparisonStates(checkpoint, (common,)) for checkpoint in ids],
        states={common: lab.checkpoint(mine, common)},
    )
    x, y = f"support:node:{c}:node:{a}", f"support:node:{d}:node:{a}"
    unit = f"unit:node:{a}"

    for answers in ({x: sides[0].label, y: sides[1].label}, {x: sides[1].label, y: sides[0].label}):
        answered = apply_choices(plan, {**answers, unit: "workspace"})
        assert f"node:{a}" not in answered.writes
        assert answered.choices[x].selected is None and answered.choices[y].selected is None
        assert set(answered.unresolved) == {x, y}
        assert answered.conflicts == (tuple(sorted((x, y))),)

    agreed = apply_choices(plan, {x: sides[1].label, y: sides[1].label, unit: "workspace"})
    assert agreed.writes[f"node:{a}"]["content"] == "A from s2"
    assert agreed.unresolved == () and agreed.conflicts == ()


def test_answers_each_withdrawing_anothers_need_conflict(tmp_path: Path) -> None:
    """D1 and D2 each require Q1 and Q2. Including Q1 and excluding D1 for Q2,
    including Q2 and excluding D2 for Q1: taken together the inclusions leave
    the exclusions no need and the exclusions leave the inclusions none, so the
    answers applied never settle. None applies and the plan names all four."""
    source, plan, ids = _two_dependents(
        tmp_path, dependents={"D1": ["Q1", "Q2"], "D2": ["Q1", "Q2"]}
    )
    def support(dependent: str, required: str) -> str:
        return f"support:node:{ids[dependent]}:node:{ids[required]}"
    answers = {
        support("D1", "Q1"): "include", support("D1", "Q2"): "exclude",
        support("D2", "Q2"): "include", support("D2", "Q1"): "exclude",
    }

    answered = apply_choices(plan, answers)

    assert answered.conflicts == (tuple(sorted(answers)),)
    assert set(answered.unresolved) == set(answers)
    assert _written(answered, ids) == {"D1", "D2"}


def test_a_goal_label_answer_is_written_trimmed(tmp_path: Path) -> None:
    """A Goal's label answer is written as given, trimmed, and collides under
    the store's key whatever its surrounding spaces."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    theirs = lab.clone(mine, "theirs")
    goal(mine, "Horizon entropy")
    other = goal(theirs, "horizon entropy")
    plan = plan_pull(lab.workspace(mine), [lab.checkpoint(mine, lab.publish(theirs))])
    choice = f"label:goal:{other}"
    assert apply_choices(plan, {choice: "  Horizon bound  "}).writes[f"goal:{other}"]["label"] == (
        "Horizon bound"
    )
    with pytest.raises(ValidationError, match="already taken"):
        apply_choices(plan, {choice: " horizon  entropy "})


# --- a step-independent rule for support answers ------------------------------


def _chained(tmp_path: Path, *, deep: bool):
    """M1 requires M0 (and, deep, M2 requires M0); the workspace deleted them.
    The incoming D0 requires M1, and E requires M0 or, deep, M2."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    h = goal(mine, "H")
    ids = {"M0": node(mine, "M0", "M00", h)}
    ids["M1"] = node(mine, "M1", "M10", h, dependencies=["M0"])
    if deep:
        ids["M2"] = node(mine, "M2", "M20", h, dependencies=["M0"])
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    for label in (["M2"] if deep else []) + ["M1", "M0"]:
        mine.delete_node(label=label, actor="human")
    ids["D0"] = node(theirs, "D0", "D00", h, dependencies=["M1"])
    ids["E"] = node(theirs, "E", "E0", h, dependencies=["M2"] if deep else ["M0"])
    _, plan = _pull(lab, mine, lab.publish(theirs), common)
    return plan, ids


def _support_id(ids: dict[str, str], dependent: str, required: str) -> str:
    return f"support:node:{ids[dependent]}:node:{ids[required]}"


def _answered_as_raised(plan, answers: dict[str, str]):
    """The answers given as the plan raises their choices, one apply per plan."""
    for _ in range(len(answers) + 1):
        offered = {choice: answer for choice, answer in answers.items() if choice in plan.choices}
        plan = apply_choices(plan, offered)
    return plan


def test_an_exclude_whose_need_a_deeper_include_answers_does_not_conflict(tmp_path: Path) -> None:
    """Including M1 for D0 beside excluding M1 for M0: once M0 is brought, the
    exclusion has no need, whether M0 is brought for E directly or for M2,
    which is itself brought for E. The one consistent reading applies."""
    results = []
    for deep in (False, True):
        plan, ids = _chained(tmp_path / str(deep), deep=deep)
        s = lambda dependent, required: _support_id(ids, dependent, required)
        answers = {s("D0", "M1"): "include", s("M1", "M0"): "exclude"}
        answers |= (
            {s("E", "M2"): "include", s("M2", "M0"): "include"} if deep
            else {s("E", "M0"): "include"}
        )
        settled = _answered_as_raised(plan, answers)
        assert settled.conflicts == () and settled.unresolved == ()
        assert s("M1", "M0") not in settled.choices
        written = {
            name for name, uid_ in ids.items() if f"node:{uid_}" in settled.writes
        }
        results.append(written - {"M2"})
    assert results[0] == results[1] == {"D0", "E", "M0", "M1"}


def _two_sides_for_m0(tmp_path: Path, *, staggered: bool):
    """Two sides hold M0, one edits it; the workspace deleted it. Staggered, M1
    requires M0 and D0 requires both; otherwise D0 and D1 each require M0."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    h = goal(mine, "H")
    ids = {"M0": node(mine, "M0", "M00", h)}
    if staggered:
        ids["M1"] = node(mine, "M1", "M10", h, dependencies=["M0"])
    common = lab.publish(mine)
    first, second = lab.clone(mine, "s0"), lab.clone(mine, "s1")
    for label in (["M1"] if staggered else []) + ["M0"]:
        mine.delete_node(label=label, actor="human")
    node(second, "M0", "M0 from s1", h, update=True)
    if staggered:
        ids["D0"] = node(second, "D0", "D00", h, dependencies=["M0", "M1"])
    else:
        ids["D0"] = node(first, "D0", "D00", h, dependencies=["M0"])
        ids["D1"] = node(second, "D1", "D10", h, dependencies=["M0"])
    checkpoints = lab.publish(first), lab.publish(second)
    sides = [lab.checkpoint(mine, checkpoint) for checkpoint in checkpoints]
    plan = plan_pull(
        lab.workspace(mine), sides,
        comparison=[ComparisonStates(checkpoint, (common,)) for checkpoint in checkpoints],
        states={common: lab.checkpoint(mine, common)},
    )
    return plan, ids, [side.label for side in sides]


@pytest.mark.parametrize("swapped", [False, True])
def test_includes_taking_one_unit_from_different_sides_conflict_at_any_depth(
    tmp_path: Path, swapped: bool
) -> None:
    """M0 taken from one side for D0 and from the other for M1, whose own choice
    only the inclusion of M1 raises: the answers conflict as they do when both
    choices are raised together, and M1's inclusion, uncontested, applies."""
    plan, ids, labels = _two_sides_for_m0(tmp_path, staggered=True)
    s = lambda dependent, required: _support_id(ids, dependent, required)
    first = apply_choices(plan, {s("D0", "M1"): labels[0]})
    assert s("M1", "M0") in first.choices and s("D0", "M0") in first.choices
    for_d0, for_m1 = (labels[1], labels[0]) if swapped else (labels[0], labels[1])

    answered = apply_choices(first, {
        s("D0", "M0"): for_d0, s("M1", "M0"): for_m1, f"unit:node:{ids['M0']}": "workspace",
    })

    assert answered.conflicts == (tuple(sorted((s("D0", "M0"), s("M1", "M0")))),)
    assert set(answered.unresolved) == {s("D0", "M0"), s("M1", "M0")}
    assert f"node:{ids['M0']}" not in answered.writes
    assert answered.choices[s("D0", "M1")].selected == labels[0]
    assert f"node:{ids['M1']}" in answered.writes


def test_includes_naming_different_sides_conflict_when_raised_together(tmp_path: Path) -> None:
    plan, ids, labels = _two_sides_for_m0(tmp_path, staggered=False)
    s = lambda dependent, required: _support_id(ids, dependent, required)
    answered = apply_choices(plan, {
        s("D0", "M0"): labels[0], s("D1", "M0"): labels[1], f"unit:node:{ids['M0']}": "workspace",
    })
    assert answered.conflicts == (tuple(sorted((s("D0", "M0"), s("D1", "M0")))),)
    assert f"node:{ids['M0']}" not in answered.writes


def test_unrelated_conflicts_are_named_apart(tmp_path: Path) -> None:
    """Two copies of the four-answer case, with no unit in common, are two groups."""
    source, plan, ids = _two_dependents(
        tmp_path, dependents={
            "D1": ["Q1", "Q2"], "D2": ["Q1", "Q2"], "D3": ["Q3", "Q4"], "D4": ["Q3", "Q4"],
        },
    )
    def support(dependent: str, required: str) -> str:
        return _support_id(ids, dependent, required)
    cycles = []
    for d1, d2, q1, q2 in (("D1", "D2", "Q1", "Q2"), ("D3", "D4", "Q3", "Q4")):
        cycles.append({
            support(d1, q1): "include", support(d1, q2): "exclude",
            support(d2, q2): "include", support(d2, q1): "exclude",
        })
    answered = apply_choices(plan, {**cycles[0], **cycles[1]})
    assert set(answered.conflicts) == {tuple(sorted(cycle)) for cycle in cycles}


def test_answers_bringing_units_only_for_one_another_apply_nowhere(tmp_path: Path) -> None:
    """A and B require each other and D requires A; with D declined, the
    inclusions of A for B and of B for A answer no grounded need: nothing is
    brought, nothing conflicts, and their choices leave the plan."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    h = goal(mine, "H")
    a = node(mine, "A", "A0", h)
    b = node(mine, "B", "B0", h, dependencies=["A"])
    node(mine, "A", "A0", h, dependencies=["B"], update=True)
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    mine.delete_node(label="B", actor="human", repair=True)
    mine.delete_node(label="A", actor="human", repair=True)
    d = node(theirs, "D", "D0", h, dependencies=["A"])
    _, plan = _pull(lab, mine, lab.publish(theirs), common)
    loop = {f"support:node:{d}:node:{a}": "include"}
    brought = _answered_as_raised(plan, {
        **loop, f"support:node:{a}:node:{b}": "include", f"support:node:{b}:node:{a}": "include",
    })
    assert {f"node:{a}", f"node:{b}", f"node:{d}"} <= set(brought.writes)

    declined = apply_choices(brought, {f"unit:node:{d}": "workspace"})

    assert declined.conflicts == () and declined.unresolved == ()
    assert not {f"node:{a}", f"node:{b}", f"node:{d}"} & set(declined.writes)
    assert not [choice for choice in declined.choices if choice.startswith("support:")]


def test_a_support_answer_costs_at_most_two_resolutions_whatever_its_depth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Which answers apply is read from the units' facts, not found pass by
    pass: an apply with answers six units deep resolves the plan at most twice,
    and once where the other answers are unchanged."""
    from openphysics.sharing import reconcile

    lab = Lab(tmp_path)
    mine = lab.project("mine")
    h = goal(mine, "H")
    ids: dict[str, str] = {}
    for depth in range(6):
        label = f"M{depth}"
        ids[label] = node(mine, label, f"{label}0", h, dependencies=[f"M{depth - 1}"] if depth else [])
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    for depth in reversed(range(6)):
        mine.delete_node(label=f"M{depth}", actor="human")
    ids["D"] = node(theirs, "D", "D0", h, dependencies=["M5"])
    _, plan = _pull(lab, mine, lab.publish(theirs), common)
    answers = {_support_id(ids, "D", "M5"): "include"} | {
        _support_id(ids, f"M{depth}", f"M{depth - 1}"): "include" for depth in range(1, 6)
    }
    settled = _answered_as_raised(plan, answers)
    assert settled.unresolved == () and all(f"node:{ids[f'M{d}']}" in settled.writes for d in range(6))

    passes = []
    original = reconcile._Resolution.run
    monkeypatch.setattr(
        reconcile._Resolution, "run", lambda self: (passes.append(1), original(self))[1]
    )
    apply_choices(settled, {})
    assert len(passes) == 1
    passes.clear()
    apply_choices(settled, {f"unit:node:{ids['D']}": settled.sources[0]})
    assert len(passes) <= 2


def test_a_disputed_annotation_is_a_decision_of_its_own(tmp_path: Path) -> None:
    """P annotated B and Q did not; the incoming side continues P. Against P the
    workspace dropped the annotation, against Q it is new: the comparison states
    disagree, and only a change record follows its subject over such a
    disagreement, so the annotation is unresolved, whether or not the side
    also edits B's statement."""
    for edit in (False, True):
        lab = Lab(tmp_path / str(edit))
        mine = lab.project("mine")
        g = goal(mine, "G")
        b = node(mine, "B", "B0", g)
        node(mine, "X", "X0", g)
        common = lab.publish(mine)
        p = lab.clone(mine, "p")
        p.annotate_node(label="B", content="a note from P", actor="human")
        first = lab.publish(p)
        q = lab.clone(mine, "q")
        node(q, "X", "X1", g, update=True)
        second = lab.publish(q)
        theirs = lab.clone(p, "theirs")
        node(theirs, "X", "X1", g, update=True)
        if edit:
            node(theirs, "B", "B1", g, update=True)
        incoming = lab.publish(theirs)
        node(mine, "X", "X1", g, update=True)
        plan = plan_pull(
            lab.workspace(mine), [lab.checkpoint(mine, incoming)],
            **_against(lab, mine, incoming, first, second),
        )
        (annotation,) = [c for c in plan.choices if c.startswith("unit:node_annotation:")]
        assert plan.choices[annotation].kind == "alternatives"
        assert plan.choices[annotation].selected is None and annotation in plan.unresolved
        assert not [key for key in plan.writes if key.startswith("node_annotation:")]
        if edit:
            assert plan.writes[f"node:{b}"]["content"] == "B1"


def test_an_include_for_a_unit_its_reading_brings_and_declines_has_no_need(tmp_path: Path) -> None:
    """D requires M, E requires K and N, M requires K and N; the workspace
    deleted M, K and N. A reading bringing M for D and declining it for K leaves
    M unwritten, so including N for M has no need there: the readings bringing
    K, M and N and declining E and M are both consistent, their results differ,
    and all five answers conflict, in one set."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    h = goal(mine, "H")
    ids = {name: node(mine, name, f"{name}0", h) for name in ("K", "N")}
    ids["M"] = node(mine, "M", "M0", h, dependencies=["K", "N"])
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    for name in ("M", "K", "N"):
        mine.delete_node(label=name, actor="human")
    ids["D"] = node(theirs, "D", "D0", h, dependencies=["M"])
    ids["E"] = node(theirs, "E", "E0", h, dependencies=["K", "N"])
    _, plan = _pull(lab, mine, lab.publish(theirs), common)
    s = lambda dependent, required: _support_id(ids, dependent, required)
    first = apply_choices(plan, {s("D", "M"): "include", s("E", "K"): "include", s("E", "N"): "exclude"})
    assert s("M", "K") in first.choices and s("M", "N") in first.choices

    answered = apply_choices(first, {s("M", "K"): "exclude", s("M", "N"): "include"})

    five = (s("D", "M"), s("E", "K"), s("E", "N"), s("M", "K"), s("M", "N"))
    assert answered.conflicts == (tuple(sorted(five)),)
    assert all(answered.choices[choice].selected is None for choice in five)
    assert _written(answered, ids) == {"D", "E"}


def test_an_exclude_needs_only_the_unit_its_choice_names(tmp_path: Path) -> None:
    """D requires M1 and M2, E requires M1. Once M1 is brought for E, excluding
    M1 for D has no need although D still lacks M2: D is written and its own
    choice for M2 is raised."""
    source, plan, ids = _two_dependents(tmp_path, dependents={"D": ["M1", "M2"], "E": ["M1"]})
    s = lambda dependent, required: _support_id(ids, dependent, required)

    answered = apply_choices(plan, {s("D", "M1"): "exclude", s("E", "M1"): "include"})

    assert answered.conflicts == ()
    assert _written(answered, ids) == {"D", "E", "M1"}
    assert s("D", "M1") not in answered.choices
    assert answered.choices[s("D", "M2")].selected is None and s("D", "M2") in answered.unresolved


def test_answers_conflicting_in_turn_are_named_together_where_they_share_a_unit(
    tmp_path: Path,
) -> None:
    """M1 held by two sides, M2 requiring it; D1 requires M1, D3 requires M1 and
    M2. Taking M1 from different sides for D1 and D3 conflicts; decided again
    without those answers, M2 brought for D3 lacks M1, so excluding M1 for M2
    beside including M2 conflicts in turn. D3 names both rounds' answers, so
    all four are one set."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    h = goal(mine, "H")
    ids = {"M1": node(mine, "M1", "M10", h)}
    ids["M2"] = node(mine, "M2", "M20", h, dependencies=["M1"])
    common = lab.publish(mine)
    first, second = lab.clone(mine, "s0"), lab.clone(mine, "s1")
    for label in ("M2", "M1"):
        mine.delete_node(label=label, actor="human")
    ids["D1"] = node(first, "D1", "D10", h, dependencies=["M1"])
    ids["D3"] = node(second, "D3", "D30", h, dependencies=["M1", "M2"])
    checkpoints = lab.publish(first), lab.publish(second)
    sides = [lab.checkpoint(mine, checkpoint) for checkpoint in checkpoints]
    plan = plan_pull(
        lab.workspace(mine), sides,
        comparison=[ComparisonStates(checkpoint, (common,)) for checkpoint in checkpoints],
        states={common: lab.checkpoint(mine, common)},
    )
    labels = [side.label for side in sides]
    s = lambda dependent, required: _support_id(ids, dependent, required)
    taken = apply_choices(plan, {
        s("D1", "M1"): labels[0], s("D3", "M1"): labels[1], s("D3", "M2"): labels[1],
    })
    assert taken.conflicts == (tuple(sorted((s("D1", "M1"), s("D3", "M1")))),)
    assert taken.choices[s("D3", "M2")].selected == labels[1]

    answered = apply_choices(taken, {s("M2", "M1"): "exclude"})

    four = (s("D1", "M1"), s("D3", "M1"), s("D3", "M2"), s("M2", "M1"))
    assert answered.conflicts == (tuple(sorted(four)),)
    assert _written(answered, ids) == {"D1", "D3"}


def _removed_beside_an_addition(tmp_path: Path, *, beside: bool = False):
    """One side removes R; the other adds E requiring R and X, which the
    workspace deleted, and, ``beside``, the remover adds F requiring X. The
    removal is decided `deleted`."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    h = goal(mine, "H")
    ids = {"R": node(mine, "R", "R0", h), "X": node(mine, "X", "X0", h)}
    common = lab.publish(mine)
    remover, adder = lab.clone(mine, "s0"), lab.clone(mine, "s1")
    mine.delete_node(label="X", actor="human")
    remover.delete_node(label="R", actor="human")
    ids["E"] = node(adder, "E", "E0", h, dependencies=["R", "X"])
    if beside:
        ids["F"] = node(remover, "F", "F0", h, dependencies=["X"])
    checkpoints = lab.publish(remover), lab.publish(adder)
    sides = [lab.checkpoint(mine, checkpoint) for checkpoint in checkpoints]
    plan = plan_pull(
        lab.workspace(mine), sides,
        comparison=[ComparisonStates(checkpoint, (common,)) for checkpoint in checkpoints],
        states={common: lab.checkpoint(mine, common)},
    )
    decided = apply_choices(plan, {f"removal:node:{ids['R']}": "deleted"})
    return decided, ids, [side.label for side in sides]


def test_an_include_of_a_removed_unit_conflicts_only_where_the_rule_applies_it(
    tmp_path: Path,
) -> None:
    plan, ids, _ = _removed_beside_an_addition(tmp_path)
    s = lambda dependent, required: _support_id(ids, dependent, required)
    assert s("E", "R") in plan.choices

    refused = apply_choices(plan, {s("E", "R"): "include"})
    assert refused.conflicts == ((s("E", "R"),),)
    assert refused.choices[s("E", "R")].selected is None

    declined = apply_choices(plan, {s("E", "R"): "include", s("E", "X"): "exclude"})
    assert declined.conflicts == () and declined.unresolved == ()
    assert s("E", "R") not in declined.choices
    assert _written(declined, ids) == set()


def test_an_include_that_cannot_be_carried_out_is_named_alone(tmp_path: Path) -> None:
    """Including R for E cannot be carried out; X taken from different sides for
    E and F conflicts in the decision. The two name E in common, and the
    `include` of R is still named on its own."""
    plan, ids, labels = _removed_beside_an_addition(tmp_path, beside=True)
    s = lambda dependent, required: _support_id(ids, dependent, required)

    answered = apply_choices(plan, {
        s("E", "R"): "include", s("E", "X"): labels[0], s("F", "X"): labels[1],
    })

    assert answered.conflicts == tuple(sorted([(s("E", "R"),), tuple(sorted((s("E", "X"), s("F", "X"))))]))
    assert _written(answered, ids) == {"E", "F"}


def _cycles_through_z(tmp_path: Path, count: int):
    """``count`` pairs Dk and Ek, each requiring Z, Qk and Rk, and F requiring
    Z; the workspace deleted Z and every Qk and Rk. Each pair's answers include
    Qk for Dk and Rk for Ek and exclude the other for each, an even loop whose
    two readings write both or neither; every dependent includes Z."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    h = goal(mine, "H")
    ids = {"Z": node(mine, "Z", "Z0", h)}
    for k in range(count):
        for name in (f"Q{k}", f"R{k}"):
            ids[name] = node(mine, name, f"{name} body", h)
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    for name in list(ids):
        mine.delete_node(label=name, actor="human")
    for k in range(count):
        for name in (f"D{k}", f"E{k}"):
            ids[name] = node(theirs, name, f"{name} body", h, dependencies=["Z", f"Q{k}", f"R{k}"])
    ids["F"] = node(theirs, "F", "F body", h, dependencies=["Z"])
    _, plan = _pull(lab, mine, lab.publish(theirs), common)
    s = lambda dependent, required: _support_id(ids, dependent, required)
    loops = {}
    for k in range(count):
        loops |= {
            s(f"D{k}", f"Q{k}"): "include", s(f"D{k}", f"R{k}"): "exclude",
            s(f"E{k}", f"R{k}"): "include", s(f"E{k}", f"Q{k}"): "exclude",
            s(f"D{k}", "Z"): "include", s(f"E{k}", "Z"): "include",
        }
    return plan, ids, loops, s("F", "Z")


@pytest.mark.parametrize("count", [2, 4])
def test_open_answers_past_twelve_conflict_as_the_readings_would_name_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    """Two loops leave twelve answers open and every reading is tried; four
    leave twenty-four, past the limit, and they conflict untried. Either way the
    loops' answers are those the readings differ on, and including Z for F,
    which every reading applies, applies."""
    from openphysics.sharing import reconcile

    plan, ids, loops, for_f = _cycles_through_z(tmp_path, count)
    capped = []
    original = reconcile._Grounded.readings
    monkeypatch.setattr(
        reconcile._Grounded, "readings",
        lambda self: (lambda found: (capped.append(isinstance(found, set)), found)[1])(original(self)),
    )

    answered = apply_choices(plan, {**loops, for_f: "include"})

    assert capped[0] is (count == 4)
    assert answered.conflicts == (tuple(sorted(loops)),)
    assert answered.choices[for_f].selected is not None
    assert all(answered.choices[choice].selected is None for choice in loops)
    written = _written(answered, ids)
    assert "Z" in written and not {f"Q{k}" for k in range(count)} & written


def test_an_answer_no_consistent_reading_applies_is_left_out_beside_open_answers(
    tmp_path: Path,
) -> None:
    """A ring of seven dependents, Dk requiring Mk and the next M, each including
    its own M and excluding the next: two readings, all included or all
    excluded. M0 and M1 also require P; including P for M1 and excluding it
    for M0 are held beside the ring. Every reading bringing M0 brings M1 and P
    with it, so excluding P for M0 applies in none: it is left out and not
    named, while including P for M1 conflicts with the ring's answers."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    h = goal(mine, "H")
    ids = {"P": node(mine, "P", "P0", h)}
    for k in range(7):
        ids[f"M{k}"] = node(mine, f"M{k}", f"M{k}0", h, dependencies=["P"] if k < 2 else [])
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    for k in range(7):
        mine.delete_node(label=f"M{k}", actor="human")
    mine.delete_node(label="P", actor="human")
    for k in range(7):
        ids[f"D{k}"] = node(theirs, f"D{k}", f"D{k}0", h, dependencies=[f"M{k}", f"M{(k + 1) % 7}"])
    _, plan = _pull(lab, mine, lab.publish(theirs), common)
    s = lambda dependent, required: _support_id(ids, dependent, required)
    given = {s("M1", "P"): "include", s("M0", "P"): "exclude"}
    for k in range(7):
        given |= {s(f"D{k}", f"M{k}"): "include", s(f"D{k}", f"M{(k + 1) % 7}"): "exclude"}
    support = {
        choice: (answer, UnitRef("node", choice.split(":")[2]), UnitRef("node", choice.split(":")[4]))
        for choice, answer in given.items()
    }
    basis = plan.basis
    answered = _plan(replace(basis, answers={**basis.answers, **given}, support=support))

    assert answered.conflicts == (tuple(sorted(set(given) - {s("M0", "P")})),)
    assert s("M0", "P") not in answered.choices
    assert _written(answered, ids) == {f"D{k}" for k in range(7)}


def test_replacing_answers_handles_support_hiding_an_earlier_choice(tmp_path: Path) -> None:
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    node(mine, "B", "B0", horizon, dependencies=[], update=True)
    a = uid(mine, "A")
    mine.delete_node(label="A", actor="human")
    c = node(theirs, "C", "C0", horizon, dependencies=["A"])
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    unit = f"unit:node:{c}"
    support = f"support:node:{c}:node:{a}"
    answers = {unit: source.label, support: "exclude"}
    excluded = apply_choices(plan, answers, replace_answers=True)
    repeated = apply_choices(excluded, answers, replace_answers=True)
    assert repeated.writes == excluded.writes
    assert f"node:{c}" not in repeated.writes
    withdrawn = apply_choices(repeated, {unit: source.label}, replace_answers=True)
    assert support in withdrawn.unresolved
    assert f"node:{c}" in withdrawn.writes


def test_inspecting_kept_copy_choices_follows_the_original_content(tmp_path: Path) -> None:
    from openphysics.sharing.reconcile import inspect_choice
    lab, mine, theirs, horizon, common = _pair(tmp_path)
    a = node(theirs, "A", "incoming scientific content", horizon, update=True)
    node(mine, "A", "workspace scientific content", horizon, update=True)
    source, plan = _pull(lab, mine, lab.publish(theirs), common)
    kept = apply_choices(plan, {f"unit:node:{a}": "keep_both"})
    for choice_id, choice in kept.choices.items():
        if choice.unit.family == "node":
            reads = inspect_choice(kept, choice_id)
            assert any(row["content"] is not None for row in reads), choice_id
    assert {row["content"]["content"] for row in inspect_choice(kept, f"unit:node:{a}") if row["content"] is not None} == {"incoming scientific content", "workspace scientific content"}


def test_cascade_subject_and_sources_round_trip_through_lineage_alignment():
    payload = {
        "cause": "dependency",
        "anchor_uid": "node-a",
        "cleared": [],
        "repointed": [{
            "uid": "node-x", "label": "X", "source_uid": "node-b",
            "source_label": "B", "old_source_uid": "node-a", "old_source_label": "A",
        }],
    }
    event = {"operation": "unflag_cascade", "new_value": flag_cascade_json(payload)}
    aliases = {"node-a": "node-a-copy", "node-b": "node-b-copy", "node-x": "node-x-copy"}
    rebound = _rebind("change_event", event, aliases)
    body = flag_cascade_payload(rebound["new_value"])
    (member,) = body["repointed"]
    assert body["anchor_uid"] == "node-a-copy"
    assert (member["uid"], member["source_uid"], member["old_source_uid"]) == (
        "node-x-copy", "node-b-copy", "node-a-copy",
    )
    assert (member["label"], member["source_label"], member["old_source_label"]) == ("X", "B", "A")
    assert _rebind("change_event", rebound, {new: old for old, new in aliases.items()}) == event

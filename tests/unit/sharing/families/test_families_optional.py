"""The two project-singleton optional families.

Per `data-model.md` §"Optional families" (`operational_preferences`,
`presentation_state`). Both are selections over workspace state under one unit id
— the literal `project` — rather than authored objects, so neither is a
contribution unit; what each test checks is the field list, the identity, and that
the apply path puts the values back exactly as published.

`operational_preferences` applies through the ordinary settings write path rather
than through SQL, because `config.json` is not part of the install's write
transaction (`sharing.md` §"Installing Pull and Move Base").
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from openphysics.errors import NotFoundError, ValidationError
from openphysics.sharing.families import (
    CONTRIBUTION_UNIT_FAMILIES,
    operational_preferences,
    presentation_state,
)
from openphysics.store.project_state import GRAPH_FOLD_STATE_KEY


def test_both_are_project_singletons(fixture_project) -> None:
    for family in (operational_preferences.FAMILY, presentation_state.FAMILY):
        assert family.unit_ids(fixture_project.context) == ("project",)
        assert family.category == "optional"


@pytest.mark.parametrize(
    "module", [operational_preferences, presentation_state]
)
def test_a_singleton_refuses_any_other_unit_id(fixture_project, module) -> None:
    """One unit per project under the literal `project`: any other id is not its
    unit and must not be answered with the local project's."""
    with pytest.raises(NotFoundError):
        module.FAMILY.serialize(fixture_project.context, "node-0123456789abcdef")


def test_neither_is_a_contribution_unit() -> None:
    """A selection over workspace state travels under the effective scope without
    an entry of its own (`sharing.md` §"Contribution units")."""
    assert "operational_preferences" not in CONTRIBUTION_UNIT_FAMILIES
    assert "presentation_state" not in CONTRIBUTION_UNIT_FAMILIES


def test_operational_preferences_is_the_named_settings_roots(fixture_project) -> None:
    payload = operational_preferences.FAMILY.serialize(
        fixture_project.context, "project"
    )
    assert set(payload) == {
        "staff",
        "staff_seeded_preset",
        "workflow",
        "digester",
        "curator",
        "summaries",
        "search_weights",
    }
    assert payload["workflow"]["max_rounds"] == 7
    assert payload["summaries"]["flagged_display_cap"] == 3
    assert payload["staff_seeded_preset"] == "theory-first"
    assert payload["staff"][0]["model"] == "a-chosen-model"


def test_operational_preferences_carries_no_local_settings(fixture_project) -> None:
    """`provider`, `capabilities`, `integration`, `logging`, `staff_memory`,
    `capability_host_screened` and
    `wizard_active` are `local` coverage rows, and the two project-content leaves
    belong to `research_context`."""
    fixture_project.store.update_config(lambda config: {**config, "capability_host_screened": True})
    payload = operational_preferences.FAMILY.serialize(
        fixture_project.context, "project"
    )
    for absent in (
        "provider",
        "capabilities",
        "integration",
        "logging",
        "staff_memory",
        "capability_host_screened",
        "wizard_active",
        "research_question",
        "conventions",
    ):
        assert absent not in payload


def test_operational_preferences_round_trips_through_the_settings_path(
    fixture_project, empty_project, canonical_bytes, install_roster_setter
) -> None:
    family = operational_preferences.FAMILY
    published = family.serialize(fixture_project.context, "project")

    # A fresh project holds the install defaults, so the unit is a real change.
    assert canonical_bytes(family.serialize(empty_project, "project")) != (
        canonical_bytes(published)
    )

    row = family.deserialize(published)
    operational_preferences.apply_settings(
        empty_project.store,
        operational_preferences.settings_leaves(row),
        set_roster=install_roster_setter(empty_project.paths.root),
    )

    assert canonical_bytes(family.serialize(empty_project, "project")) == (
        canonical_bytes(published)
    )


def test_an_unrunnable_roster_is_refused_by_the_install(
    empty_project, install_roster_setter
) -> None:
    """`staff` goes through the service's setter, whose validator decides against
    the *receiving* workspace: a roster with no Orchestrator on a main is refused
    and nothing is persisted."""
    before = empty_project.paths.load_config()["staff"]
    leaves = {
        "staff": [{"slot": "main", "roles": ["assistant"], "enabled": True}],
        "workflow": {"max_rounds": 9},
    }

    with pytest.raises(ValidationError, match="Orchestrator"):
        operational_preferences.apply_settings(
            empty_project.store,
            leaves,
            set_roster=install_roster_setter(empty_project.paths.root),
        )

    assert empty_project.paths.load_config()["staff"] == before


def test_the_settings_apply_path_demands_the_roster_setter(empty_project) -> None:
    """The roster's write path is a required argument, so no caller reaches the
    store's unvalidated roster write by omitting it."""
    with pytest.raises(TypeError):
        operational_preferences.apply_settings(  # type: ignore[call-arg]
            empty_project.store, {"staff": []}
        )


def test_presentation_state_is_the_three_parts(fixture_project) -> None:
    payload = presentation_state.FAMILY.serialize(fixture_project.context, "project")
    assert set(payload) == {"layout", "graph_fold_state", "dismissed_attention"}
    assert payload["layout"] == [
        {
            "node": fixture_project.node_uid,
            "x": 12.5,
            "y": -3.0,
            "updated_at": payload["layout"][0]["updated_at"],
        }
    ]
    assert payload["graph_fold_state"] == {"lanes": ["a", "b"], "leans": {}}
    assert payload["dismissed_attention"] == ["lesson:pending", "prenode_queue:deep"]


def test_presentation_state_names_its_nodes_by_identity(fixture_project) -> None:
    """The layout's node is a live reference, so it travels as a uid rather than
    the label the extension saved it under."""
    payload = presentation_state.FAMILY.serialize(fixture_project.context, "project")
    assert payload["layout"][0]["node"].startswith("node-")
    assert fixture_project.node_label not in str(payload["layout"])


@pytest.mark.parametrize("bad", [None, float("nan"), float("inf"), "left", True])
def test_a_layout_coordinate_that_is_not_finite_is_refused(bad) -> None:
    """A coordinate is a finite number, as the interactive writer requires, so one
    bad value is refused at `deserialize` rather than inside the install's write."""
    with pytest.raises(ValidationError, match=r"'layout\[0\]\.x' is not a finite number"):
        presentation_state.FAMILY.deserialize(
            {
                "layout": [
                    {
                        "node": "node-0123456789abcdef",
                        "x": bad,
                        "y": 0.0,
                        "updated_at": "2026-09-27T10:11:12Z",
                    }
                ],
                "graph_fold_state": None,
                "dismissed_attention": [],
            }
        )


def test_presentation_state_round_trips_to_identical_canonical_bytes(
    fixture_project,
    empty_project,
    canonical_bytes,
    seed_published_target,
    seed_published_node,
) -> None:
    family = presentation_state.FAMILY
    seed_published_target(
        empty_project.store, fixture_project.target_id, "Horizon thermodynamics"
    )
    seed_published_node(
        empty_project.store,
        uid=fixture_project.node_uid,
        label=fixture_project.node_label,
        target_id=fixture_project.target_id,
    )

    published = family.serialize(fixture_project.context, "project")
    row = family.deserialize(published)
    getattr(empty_project.store, presentation_state.APPLY)([row])

    assert canonical_bytes(family.serialize(empty_project, "project")) == (
        canonical_bytes(published)
    )


def test_a_layout_entry_for_an_absent_node_places_nothing(
    fixture_project, empty_project
) -> None:
    """A position for a node the operation did not carry has nothing to place."""
    family = presentation_state.FAMILY
    published = family.serialize(fixture_project.context, "project")
    getattr(empty_project.store, presentation_state.APPLY)(
        [family.deserialize(published)]
    )

    installed = family.serialize(empty_project, "project")
    assert installed["layout"] == []
    # The other two parts, which reference nothing, land regardless.
    assert installed["graph_fold_state"] == published["graph_fold_state"]
    assert installed["dismissed_attention"] == published["dismissed_attention"]
    assert (
        empty_project.store.get_state_value(GRAPH_FOLD_STATE_KEY)
        == published["graph_fold_state"]
    )


def test_presentation_state_is_read_on_the_captures_snapshot(fixture_project) -> None:
    """A dismissal, a fold change and a moved node landing after the capture's
    snapshot are not in the unit it serializes on it."""
    store = fixture_project.store
    family = presentation_state.FAMILY
    before = family.serialize(fixture_project.context, "project")
    with store.read_transaction() as conn:
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        store.ack_attention_item("lesson:later")
        store.set_state_value(
            GRAPH_FOLD_STATE_KEY, {"lanes": ["c"], "leans": {}}, source="extension"
        )
        store.save_node_layouts(
            [{"label": fixture_project.node_label, "x": 99.0, "y": 1.0}]
        )
        pinned = replace(fixture_project.context, connection=conn)

        assert family.serialize(pinned, "project") == before

    assert family.serialize(fixture_project.context, "project") != before

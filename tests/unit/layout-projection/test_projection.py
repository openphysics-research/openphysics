from __future__ import annotations

from copy import deepcopy
import hashlib
from types import SimpleNamespace

import pytest

from openphysics.layout.projection import project_snapshot
from openphysics.layout.transport import default_options


def _snapshot() -> dict:
    return {
        "nodes": [
            SimpleNamespace(
                label="Alpha",
                status="accepted",
                target_id="goal-b",
                dependencies=["Beta"],
            ),
            SimpleNamespace(
                label="Beta",
                status="accepted",
                target_id="goal-a",
                dependencies=[],
            ),
        ],
        "targets": [
            {
                "id": "goal-b",
                "label": "Second Goal",
                "state": "ready",
                "active": True,
                "dependencies": [],
                "created_at": "2026-01-02",
                "last_modified_at": "2026-02-02",
            },
            {
                "id": "goal-a",
                "label": "First Goal",
                "state": "completed",
                "active": False,
                "dependencies": [],
                "created_at": "2026-01-01",
                "last_modified_at": "2026-02-01",
            },
        ],
        "hierarchy": {
            "stages": [
                {
                    "draft_handle": "stage-alpha",
                    "uid": "stage-2",
                    "target_id": "goal-b",
                    "description": "Alpha stage",
                    "resolution_state": "resolved",
                    "created_at": "2026-01-04",
                    "updated_at": "2026-01-05",
                    "resolved_at": "2026-01-06",
                    "origin_provenance_report_id": "report-alpha",
                },
                {
                    "draft_handle": "stage-beta",
                    "uid": "stage-1",
                    "target_id": "goal-a",
                    "description": "Beta stage",
                    "resolution_state": "resolved",
                    "created_at": "2026-01-01",
                    "updated_at": "2026-01-02",
                    "resolved_at": "2026-01-03",
                    "origin_provenance_report_id": "report-beta",
                },
            ],
            "products": [
                {
                    "draft_handle": "stage-alpha",
                    "resolved_node_id": 10,
                    "resolved_node_uid": "node-z",
                },
                {
                    "draft_handle": "stage-beta",
                    "resolved_node_id": 20,
                    "resolved_node_uid": "node-a",
                },
            ],
            "nodes": [
                {
                    "node_id": 10,
                    "uid": "node-z",
                    "label": "Alpha",
                    "target_id": "goal-b",
                    "created_at": "2026-01-04",
                    "origin_report_id": "report-alpha",
                },
                {
                    "node_id": 20,
                    "uid": "node-a",
                    "label": "Beta",
                    "target_id": "goal-a",
                    "created_at": "2026-01-01",
                    "origin_report_id": "report-beta",
                },
            ],
        },
        "revisions": {"nodes": 1},
    }


def _project(snapshot: dict | None = None, options: dict | None = None):
    return project_snapshot(snapshot or _snapshot(), options or default_options())


def test_projection_sorts_stable_ids_and_keeps_dependency_orientation() -> None:
    projected = _project()

    assert [row["id"] for row in projected.request["nodes"]] == ["node-a", "node-z"]
    assert [row["id"] for row in projected.request["stages"]] == ["aS:stage-1", "aS:stage-2"]
    assert [row["id"] for row in projected.request["goals"]] == ["aG:goal-a", "aG:goal-b"]
    # Beta is Alpha's dependency, so it is the edge's bottom endpoint.
    assert projected.request["edges"] == [{"bottom": 0, "top": 1}]
    assert projected.request["generation"] == 1
    assert projected.request["nodes"] == [
        {"id": "node-a", "parentStage": 0},
        {"id": "node-z", "parentStage": 1},
    ]
    assert projected.request["stages"] == [
        {"id": "aS:stage-1", "parentGoal": 0},
        {"id": "aS:stage-2", "parentGoal": 1},
    ]


def test_projection_is_order_independent_and_origin_stage_owns_layout_goal() -> None:
    snapshot = _snapshot()
    # The node's independent target metadata says goal-b, but its exact origin
    # report points to stage-beta, which belongs to goal-a.
    snapshot["hierarchy"]["nodes"][0]["origin_report_id"] = "report-beta"
    snapshot["hierarchy"]["products"][0]["draft_handle"] = "stage-beta"
    snapshot["hierarchy"]["products"][0]["resolved_node_id"] = 10
    snapshot["hierarchy"]["products"][0]["resolved_node_uid"] = "node-z"
    snapshot["hierarchy"]["products"][1]["draft_handle"] = "stage-alpha"
    snapshot["hierarchy"]["products"][1]["resolved_node_id"] = 20
    snapshot["hierarchy"]["products"][1]["resolved_node_uid"] = "node-a"

    first = _project(snapshot)
    reordered = deepcopy(snapshot)
    reordered["nodes"].reverse()
    reordered["targets"].reverse()
    reordered["hierarchy"]["nodes"].reverse()
    reordered["hierarchy"]["stages"].reverse()
    reordered["hierarchy"]["products"].reverse()
    second = _project(reordered)

    assert first.request == second.request
    assert first.fingerprint == second.fingerprint
    node_z = next(node for node in first.scene["nodes"] if node["id"] == "node-z")
    assert node_z["target_id"] == "goal-b"
    assert node_z["goal_id"] == "aG:goal-a"
    assert node_z["stage_id"] == "aS:stage-1"
    assert next(goal for goal in first.scene["goals"] if goal["id"] == "aG:goal-a")["target_id"] == "goal-a"
    assert next(stage for stage in first.scene["stages"] if stage["id"] == "aS:stage-1")["uid"] == "stage-1"


def test_unlisted_goal_and_stages_are_stable_and_have_single_parents() -> None:
    snapshot = _snapshot()
    snapshot["nodes"] = [
        SimpleNamespace(label="Known", status="accepted", target_id="goal-a", dependencies=[]),
        SimpleNamespace(label="Unknown", status="accepted", target_id=None, dependencies=[]),
    ]
    snapshot["hierarchy"]["stages"] = [
        {
            "draft_handle": "stage-no-goal",
            "uid": "stage-authored",
            "target_id": None,
            "description": "No Goal",
            "resolution_state": "open",
            "created_at": "2026-03-01",
            "updated_at": None,
            "resolved_at": None,
            "origin_provenance_report_id": None,
        }
    ]
    snapshot["hierarchy"]["products"] = []
    snapshot["hierarchy"]["nodes"] = [
        {
            "node_id": 30,
            "uid": "node-known",
            "label": "Known",
            "target_id": "goal-a",
            "created_at": "2026-03-02",
            "origin_report_id": None,
        },
        {
            "node_id": 40,
            "uid": "node-unknown",
            "label": "Unknown",
            "target_id": None,
            "created_at": "2026-03-02",
            "origin_report_id": None,
        },
    ]

    first = _project(snapshot)
    second = _project(deepcopy(snapshot))
    assert first.request == second.request
    assert first.fingerprint == second.fingerprint

    unlisted_goals = [goal for goal in first.scene["goals"] if goal["unlisted"]]
    unlisted_stages = [stage for stage in first.scene["stages"] if stage["unlisted"]]
    assert len(unlisted_goals) == 1
    assert len(unlisted_stages) == 2
    assert {stage["goal_id"] for stage in unlisted_stages} == {
        "aG:goal-a",
        unlisted_goals[0]["id"],
    }
    assert len({node["stage_id"] for node in first.scene["nodes"]}) == 2
    assert first.request["stages"]
    assert all(
        0 <= node["parentStage"] < len(first.request["stages"])
        for node in first.request["nodes"]
    )
    assert all(
        0 <= stage["parentGoal"] < len(first.request["goals"])
        for stage in first.request["stages"]
    )


def test_synthetic_ids_do_not_change_when_authored_ids_claim_old_bases() -> None:
    snapshot = _snapshot()
    snapshot["nodes"] = [
        SimpleNamespace(label="Solo", status="accepted", target_id=None, dependencies=[])
    ]
    snapshot["targets"] = []
    snapshot["hierarchy"]["stages"] = []
    snapshot["hierarchy"]["products"] = []
    snapshot["hierarchy"]["nodes"] = [
        {
            "node_id": 1,
            "uid": "node-solo",
            "label": "Solo",
            "target_id": None,
            "created_at": "2026-01-01",
            "origin_report_id": None,
        }
    ]

    baseline = _project(snapshot)
    synthetic_goal_id = "uG:unlisted"
    synthetic_stage_id = "uS:" + hashlib.sha256(synthetic_goal_id.encode()).hexdigest()
    assert [goal["id"] for goal in baseline.scene["goals"]] == [synthetic_goal_id]
    assert [stage["id"] for stage in baseline.scene["stages"]] == [synthetic_stage_id]

    with_authored_collisions = deepcopy(snapshot)
    with_authored_collisions["targets"] = [
        {
            "id": synthetic_goal_id,
            "label": "Authored Goal",
            "state": "ready",
            "active": True,
            "dependencies": [],
        }
    ]
    with_authored_collisions["hierarchy"]["stages"] = [
        {
            "draft_handle": "stage-collision",
            "uid": synthetic_stage_id,
            "target_id": None,
            "description": "Authored Stage",
            "resolution_state": "open",
            "created_at": "2026-01-01",
            "updated_at": None,
            "resolved_at": None,
            "origin_provenance_report_id": None,
        }
    ]
    collided = _project(with_authored_collisions)
    assert synthetic_goal_id in {goal["id"] for goal in collided.scene["goals"]}
    assert synthetic_stage_id in {stage["id"] for stage in collided.scene["stages"]}
    assert "aG:" + synthetic_goal_id in {goal["id"] for goal in collided.scene["goals"]}
    assert "aS:" + synthetic_stage_id in {stage["id"] for stage in collided.scene["stages"]}

    removed_again = _project(snapshot)
    assert [goal["id"] for goal in removed_again.scene["goals"]] == [synthetic_goal_id]
    assert [stage["id"] for stage in removed_again.scene["stages"]] == [synthetic_stage_id]


def test_presentation_metadata_changes_scene_but_not_layout_fingerprint() -> None:
    original = _snapshot()
    changed = deepcopy(original)
    changed["revisions"] = {"nodes": 999, "targets": 50}
    changed["targets"][0]["label"] = "Renamed Goal"
    changed["targets"][0]["active"] = False
    changed["hierarchy"]["stages"][0]["description"] = "Edited description"
    changed["hierarchy"]["stages"][0]["resolution_state"] = "blocked"
    changed["hierarchy"]["nodes"][0]["label"] = "Renamed Alpha"
    changed["hierarchy"]["nodes"][0]["created_at"] = "2026-07-01"
    changed["nodes"][0].label = "Renamed Alpha"
    changed["nodes"][0].status = "rejected"
    changed["nodes"][0].description = "Updated node description"
    changed["nodes"][0].review_state = "needs_review"
    changed["nodes"][0].flagged = True
    changed["nodes"][0].flag_reason = "Needs evidence"
    changed["nodes"][0].flag_source = "direct"
    changed["nodes"][0].flag_inherited_from = "Beta"
    changed["nodes"][0].tags = ["review"]
    changed["nodes"][0].content = "word " * 200
    changed["pending_proposals"] = {"Renamed Alpha": [42]}

    first = _project(original)
    second = _project(changed)
    assert first.fingerprint == second.fingerprint
    assert first.scene != second.scene
    assert second.scene["goals"][1]["label"] == "Renamed Goal"
    assert second.scene["nodes"][1]["label"] == "Renamed Alpha"
    assert second.scene["nodes"][1]["description"] == "Updated node description"
    assert second.scene["nodes"][1]["review_state"] == "needs_review"
    assert second.scene["nodes"][1]["flagged"] is True
    assert second.scene["nodes"][1]["flag_inherited_from"] == "Beta"
    assert second.scene["nodes"][1]["tags"] == ["review"]
    assert second.scene["nodes"][1]["pending_proposals"] == [42]
    assert len(second.scene["nodes"][1]["content_preview"]) <= 462
    assert "content" not in second.scene["nodes"][1]


def test_layout_input_changes_update_fingerprint() -> None:
    original = _snapshot()
    baseline = _project(original)

    changed_edge = deepcopy(original)
    changed_edge["nodes"][0].dependencies = []
    assert _project(changed_edge).fingerprint != baseline.fingerprint

    changed_options = default_options()
    changed_options["metric"]["wire_gap"] += 1
    assert _project(original, changed_options).fingerprint != baseline.fingerprint


def test_projection_rejects_dangling_edges_and_product_identity_corruption() -> None:
    bad_edge = _snapshot()
    bad_edge["nodes"][0].dependencies = ["missing"]
    with pytest.raises(ValueError, match="outside the stable graph"):
        _project(bad_edge)

    bad_product = _snapshot()
    bad_product["hierarchy"]["products"][0]["resolved_node_uid"] = "wrong-uid"
    with pytest.raises(ValueError, match="ID and UID disagree"):
        _project(bad_product)

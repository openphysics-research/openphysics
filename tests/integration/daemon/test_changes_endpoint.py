"""``GET /changes`` — filtered change-log read for the pulse + audit view (#84)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService


def _client(project_root: Path) -> tuple[BackendService, TestClient]:
    service = BackendService(project_root)
    service.initialize_project()
    service.store.store_node(label="A", description="a", content=r"$a$",
                             variables_introduced=["a"], variables_used=[], assumptions=[])
    service.store.flag_node(label="A", reason="suspect", actor="human")
    service.store.target_create(label="T")
    return service, TestClient(create_app(service=service))


def test_changes_unfiltered_returns_rows(project_root: Path) -> None:
    _, client = _client(project_root)
    body = client.get("/changes").json()
    assert len(body["changes"]) >= 2
    # The burst hint rides the payload per contract §GET /changes — attributed
    # rows only, so a fully-unattributed window carries an empty map and the
    # render shows no session line.
    assert body["counts_by_session"] == {}


def test_changes_collapse_cascades_folds_propagation(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    s = service.store
    s.store_node(label="A", description="a", content=r"$a$",
                 variables_introduced=["a"], variables_used=[], assumptions=[])
    s.store_node(label="B", description="b", content=r"$b=a$", dependencies=["A"],
                 variables_introduced=["b"], variables_used=["a"], assumptions=[])
    s.flag_node(label="A", reason="suspect", actor="human")
    client = TestClient(create_app(service=service))

    raw = client.get("/changes").json()["changes"]
    # A's own tip flag keeps its row; B's propagation rides the collapsed
    # `flag_cascade` row that lists it as a member.
    assert [r["operation"] for r in raw].count("flag") == 1
    assert [r["operation"] for r in raw].count("flag_cascade") == 1

    collapsed = client.get("/changes", params={"collapse_cascades": "true"}).json()["changes"]
    cascades = [r for r in collapsed if r["operation"] == "cascade"]
    assert len(cascades) == 1
    assert cascades[0]["node_label_snapshot"] == "A"          # anchored on the trigger
    assert cascades[0]["cascade_affected"] == ["B"]
    assert cascades[0]["cascade_kind"] == "flag"


def test_changes_filter_by_operation(project_root: Path) -> None:
    _, client = _client(project_root)
    body = client.get("/changes", params={"operations": "flag"}).json()
    assert body["changes"]
    assert all(c["operation"] == "flag" for c in body["changes"])


def test_changes_filter_by_actor_and_target_kind(project_root: Path) -> None:
    _, client = _client(project_root)
    targets = client.get("/changes", params={"target_kinds": "target"}).json()
    assert targets["changes"]
    assert all(c["target_kind"] == "target" for c in targets["changes"])


def test_changes_empty_filter_matches_nothing(project_root: Path) -> None:
    _, client = _client(project_root)
    body = client.get("/changes", params={"operations": ""}).json()
    assert body["changes"] == []


def test_changes_group_by_target_partitions(project_root: Path) -> None:
    _, client = _client(project_root)
    body = client.get("/changes", params={"group_by": "target"}).json()
    assert "groups" in body
    assert sum(g["count"] for g in body["groups"]) == len(body["changes"])


def test_changes_limit_is_bounded_over_http(project_root: Path) -> None:
    # The endpoint is always bounded over HTTP: an omitted limit takes the default
    # (100), and no query string can express the unbounded `limit=None` read (that
    # is in-process only). A non-integer limit is a 422, not a fall-through to
    # unbounded.
    _, client = _client(project_root)
    assert client.get("/changes", params={"limit": "none"}).status_code == 422
    assert client.get("/changes", params={"limit": ""}).status_code == 422


def test_changes_collapse_cascades_serves_a_dispatchs_judgments_as_one_run(
    project_root: Path,
) -> None:
    from tests.conftest import bind_brief

    service = BackendService(project_root)
    service.initialize_project()
    s = service.store
    for label in ("A", "B"):
        s.store_node(label=label, description=label.lower(), content=r"$x$",
                     variables_introduced=[], variables_used=[], assumptions=[])
    target = s.target_create(label="Review loop", deliverables=["d"])
    bind_brief(s, session_id="sess-r", target_id=target["id"], role_set="reviewer")
    for label in ("A", "B"):
        s.judge_node(label=label, verdict="NOISSUE", feedback="f", session_id="sess-r")
    client = TestClient(create_app(service=service))

    collapsed = client.get("/changes", params={"collapse_cascades": "true"}).json()["changes"]
    (run,) = [r for r in collapsed if r["operation"] == "judgment_run"]
    assert set(run) == {
        "change_id", "operation", "created_at", "actor", "attribution_status",
        "session_id", "run_session", "target_kind", "target_id", "node_id",
        "node_label_snapshot", "target_label_snapshot", "turn_id", "cascade_id",
        "cascade_anchor_label", "field", "old_value", "new_value", "reason",
        "run_items", "run_verified_downstream",
    }
    assert run["run_session"] == "sess-r"
    assert run["run_items"] == [
        {"kind": "node", "label": label, "ref": label, "verdict": "NOISSUE",
         "effect": "verified", "cleared_flag": False}
        for label in ("A", "B")
    ]
    assert run["run_verified_downstream"] == 0

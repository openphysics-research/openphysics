"""A value a caller supplies is refused where it nests deeper than the bound
(`data-model.md` § Published Unit Families; `sharing.md` § Reading a
checkpoint): a settings leaf at its validation, a roster at the staffing
route, a communication's payload, the fold state, a node's `libraries` and a
cluster's `quality_warnings` at the store's writer of each.

The refusal is the bound's own sentence with the field's name. A value at the
bound is written. The bound is measured without recursion, so a caller far
down its own stack is answered in the same words.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.errors import ValidationError
from openphysics.service import BackendService
from openphysics.sharing.families.operational_preferences import apply_settings

_CALCULATOR = "00000000-0000-4000-8000-000000000005"


def _nested(levels: int) -> Any:
    """A list nesting ``levels`` levels of lists."""
    value: Any = "leaf"
    for _level in range(levels):
        value = [value]
    return value


def _object(levels: int) -> dict[str, Any]:
    """An object nesting ``levels`` levels: itself and a list inside it."""
    return {"deep": _nested(levels - 1)}


def _refusal(field: str) -> str:
    return f"{field!r} nests deeper than 100 levels"


def _from_deeper(frames: int, call: Callable[[], Any]) -> Any:
    """``call`` made ``frames`` frames further down the stack."""
    if frames:
        return _from_deeper(frames - 1, call)
    return call()


@pytest.fixture()
def backend(project_root: Path) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


@pytest.fixture()
def http(backend: BackendService) -> TestClient:
    return TestClient(create_app(service=backend))


# --- the settings leaves ------------------------------------------------------


def test_search_weights_at_the_bound_is_written_and_one_deeper_refused(
    backend: BackendService, http: TestClient
) -> None:
    response = http.post("/settings/patch", json={"path": "search_weights", "value": _object(100), "scope": "project"})
    assert response.status_code == 200, response.text
    assert backend.store.load_config()["search_weights"] == _object(100)
    before = backend.paths.config_path.read_bytes()

    response = http.post("/settings/patch", json={"path": "search_weights", "value": _object(101), "scope": "project"})
    assert (response.status_code, response.json()["detail"]) == (400, _refusal("search_weights"))
    for frames in (0, 300):
        with pytest.raises(ValidationError) as refused:
            _from_deeper(frames, lambda: backend.patch_config_setting(path="search_weights", value=_object(101)))
        assert str(refused.value) == _refusal("search_weights")
    assert backend.paths.config_path.read_bytes() == before


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_leaf_of_a_fixed_type_answers_the_bounds_words(
    backend: BackendService, scope: str
) -> None:
    with pytest.raises(ValidationError) as refused:
        backend.patch_config_setting(path="workflow.max_rounds", value=_nested(101), scope=scope)
    assert str(refused.value) == _refusal("workflow.max_rounds")


def test_an_agents_staging_past_the_bound_is_refused_and_nothing_is_staged(
    backend: BackendService,
) -> None:
    # A human decision on the path, so an agent's write stages.
    backend.patch_config_setting(path="search_weights", value={"title": 2.0})

    outcome = backend.set_config(values={"search_weights": _object(101)}, actor="agent")

    assert outcome["outcomes"] == [
        {"path": "search_weights", "status": "rejected", "message": _refusal("search_weights")}
    ]
    assert backend.get_pending_config_edit() is None


def test_an_accept_of_a_staged_leaf_past_the_bound_is_refused(backend: BackendService) -> None:
    """The accept's dry run asks the same validator."""
    backend.store.stage_config_edit({"search_weights": _object(101)})

    answer = backend.resolve_pending_config_edit(accept=True)

    assert answer == {"ok": False, "errors": [_refusal("search_weights")]}


def test_a_leaf_already_past_the_bound_in_the_file_lets_other_writes_through(
    backend: BackendService,
) -> None:
    """A guard: no check stands at the configuration file's write, so an
    unrelated settings write and an install's finishing step go through."""
    path = backend.paths.config_path
    stated = json.loads(path.read_text(encoding="utf-8"))
    stated["search_weights"] = _object(150)
    path.write_text(json.dumps(stated), encoding="utf-8")

    backend.patch_config_setting(path="workflow.max_rounds", value=5)
    apply_settings(backend.store, {"curator": {"poke_when_approved_prenodes_exceeds": 3}}, set_roster=lambda _r: None)

    config = backend.store.load_config()
    assert config["workflow"]["max_rounds"] == 5
    assert config["curator"]["poke_when_approved_prenodes_exceeds"] == 3
    assert config["search_weights"] == _object(150)


# --- the roster ---------------------------------------------------------------


def test_a_staffing_body_at_the_bound_is_written_and_one_deeper_refused(
    backend: BackendService, http: TestClient
) -> None:
    def body(levels: int) -> dict[str, Any]:
        # The member nests two below the list; its note fills the rest.
        member = {"uid": _CALCULATOR, "note": _nested(levels - 2)}
        return {"staff": [member]}

    response = http.post("/settings/staff", json=body(100))
    assert response.status_code == 200, response.text
    before = backend.paths.config_path.read_bytes()

    response = http.post("/settings/staff", json=body(101))
    assert (response.status_code, response.json()["detail"]) == (400, _refusal("staff"))
    for frames in (0, 300):
        with pytest.raises(ValidationError) as refused:
            _from_deeper(frames, lambda: backend.save_staff_members(staff=body(101)["staff"]))
        assert str(refused.value) == _refusal("staff")
    assert backend.paths.config_path.read_bytes() == before


def test_a_member_patch_over_a_roster_already_past_the_bound_goes_through(
    backend: BackendService, http: TestClient
) -> None:
    """A guard: the bound reads what a caller hands in, not the roster."""
    roster = list(backend.store.load_config()["staff"])
    deep = {"uid": "deep", "slot": "subagent", "enabled": True, "roles": ["coder", "writer"],
            "note": _nested(150)}
    backend.store.update_staff_roster(lambda _roster: [*roster, deep])

    response = http.post("/settings/patch", json={"path": "staff", "value": {"calculator": {"model": "opus"}}, "scope": "project"})

    assert response.status_code == 200, response.text
    staff = backend.store.load_config()["staff"]
    assert next(m for m in staff if m.get("uid") == _CALCULATOR)["model"] == "opus"


# --- the fold state -------------------------------------------------------------


def test_the_fold_state_at_the_bound_is_written_and_one_deeper_refused(
    backend: BackendService, http: TestClient
) -> None:
    response = http.post("/layout/fold-state", json={"fold_state": _object(100)})
    assert response.status_code == 200, response.text
    assert http.get("/layout/fold-state").json()["fold_state"] == _object(100)

    response = http.post("/layout/fold-state", json={"fold_state": _object(101)})
    assert (response.status_code, response.json()["detail"]) == (400, _refusal("graph_fold_state"))
    for frames in (0, 300):
        with pytest.raises(ValidationError) as refused:
            _from_deeper(frames, lambda: backend.save_graph_fold_state(_object(101)))
        assert str(refused.value) == _refusal("graph_fold_state")
    assert http.get("/layout/fold-state").json()["fold_state"] == _object(100)


# --- the store's writers of the other fields --------------------------------------


def _node(backend: BackendService) -> str:
    backend.store.store_node(
        label="NODE_P",
        description="A node",
        content=r"x^2 - 1",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="agent",
    )
    return "NODE_P"


# Each writer: the field it refuses by, the write at a nesting, and a read of
# what it stored.
_WRITERS: dict[str, tuple[str, Callable[[BackendService, int], Any], Callable[[BackendService], Any]]] = {
    "a brief's payload": (
        "payload",
        lambda b, levels: b.store.upsert_communication(
            kind="brief", role_set="calculator", payload=_object(levels)
        ),
        lambda b: len(b.store.list_communications()),
    ),
    "a relay's payload": (
        "payload",
        lambda b, levels: b.store.insert_relay(role_set="orchestrator", payload=_object(levels)),
        lambda b: len(b.store.list_communications()),
    ),
    "a node's libraries": (
        "libraries",
        lambda b, levels: b.store.record_provenance(
            label="NODE_P", backend="mathematica", input_text="1", output_text="1",
            libraries=_nested(levels),
        ),
        lambda b: b.store.get_provenance_count("NODE_P"),
    ),
    "a cluster's quality_warnings": (
        "quality_warnings",
        lambda b, levels: b.store.store_cluster_node(
            cluster_id="cluster:deep", quality_warnings=[_object(levels - 1)]
        ),
        lambda b: b.store.get_cluster_node("cluster:deep")["quality_warnings"],
    ),
}


@pytest.mark.parametrize("name", list(_WRITERS))
def test_a_store_writer_takes_a_value_at_the_bound_and_refuses_one_deeper(
    backend: BackendService, name: str
) -> None:
    field, write, read = _WRITERS[name]
    _node(backend)
    write(backend, 100)
    written = read(backend)

    for frames in (0, 300):
        with pytest.raises(ValidationError) as refused:
            _from_deeper(frames, lambda: write(backend, 101))
        assert str(refused.value) == _refusal(field)
    assert read(backend) == written

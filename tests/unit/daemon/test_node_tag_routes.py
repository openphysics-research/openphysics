"""`POST /node/{label}/tags` as the Node Inspector and the command line call it.

The route takes `{add?, remove?}`, two lists of tags, and answers the store's
`{node, operation}`; a refusal is an HTTP 400 carrying its sentence. It is the
user's edit: no agent surface reaches the store method behind it
(`daemon-api-contract.md` § Graph Writes).
"""

from __future__ import annotations

import inspect
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService

NODE_FIELDS = {"variables_introduced": [], "variables_used": [], "assumptions": []}


@pytest.fixture()
def initialized(project_root: Path) -> tuple[BackendService, TestClient]:
    backend = BackendService(project_root)
    backend.initialize_project()
    backend.store.store_node(
        label="A", description="a", content="$a$", tags=["kept"], actor="human", **NODE_FIELDS,
    )
    backend.store.store_prenode(label_stem="OPEN", description="d", content="c")
    return backend, TestClient(create_app(service=backend))


def _tags(backend: BackendService, label: str = "A") -> list[str]:
    with sqlite3.connect(backend.store.paths.db_path) as conn:
        return [
            row[0]
            for row in conn.execute(
                "SELECT tag FROM tags JOIN nodes USING (node_id) WHERE label = ? ORDER BY tag",
                (label,),
            )
        ]


def _rows(backend: BackendService) -> int:
    with sqlite3.connect(backend.store.paths.db_path) as conn:
        return conn.execute("SELECT COUNT(*) FROM change_log").fetchone()[0]


def test_an_edit_answers_the_node_and_the_operation(initialized) -> None:
    backend, client = initialized

    response = client.post("/node/A/tags", json={"add": ["new"], "remove": ["kept"]})

    assert response.status_code == 200, response.text
    body = response.json()
    assert sorted(body) == ["node", "operation"]
    assert body["operation"] == "update"
    assert body["node"]["label"] == "A"
    assert body["node"]["tags"] == ["new"]
    assert _tags(backend) == ["new"]


def test_a_body_with_neither_list_is_a_noop(initialized) -> None:
    backend, client = initialized
    rows = _rows(backend)

    response = client.post("/node/A/tags", json={})

    assert response.status_code == 200, response.text
    assert sorted(response.json()) == ["node", "operation"]
    assert response.json()["operation"] == "noop"
    assert _rows(backend) == rows


@pytest.mark.parametrize(
    ("path", "body", "sentence"),
    [
        ("/node/draft:OPEN/tags", {"add": ["x"]}, "Stable node not found: draft:OPEN"),
        ("/node/NOPE/tags", {"add": ["x"]}, "Node not found: NOPE"),
        ("/node/A/tags", {"add": [1, 2]}, "add must be a list of strings."),
        ("/node/A/tags", {"add": "x"}, "add must be a list of strings."),
        ("/node/A/tags", {"remove": [1]}, "remove must be a list of strings."),
        ("/node/A/tags", {"remove": "kept"}, "remove must be a list of strings."),
        (
            "/node/A/tags",
            {"add": ["x"], "tags": ["x"]},
            "Unknown key(s) for this endpoint: 'tags'. Accepted: add, remove.",
        ),
    ],
    ids=["a-draft", "an-unknown-label", "add-numbers", "add-a-string",
         "remove-numbers", "remove-a-string", "an-undeclared-key"],
)
def test_each_refusal_is_a_400_in_its_sentence_and_writes_nothing(
    initialized, path: str, body: dict, sentence: str
) -> None:
    backend, client = initialized
    rows = _rows(backend)

    response = client.post(path, json=body)

    assert response.status_code == 400, response.text
    assert response.json() == {"detail": sentence}
    assert _tags(backend) == ["kept"]
    assert _rows(backend) == rows


def test_a_request_with_no_body_is_refused_by_the_framework(initialized) -> None:
    backend, client = initialized
    rows = _rows(backend)

    response = client.post("/node/A/tags")

    assert response.status_code == 422
    assert _rows(backend) == rows


def test_no_agent_surface_reaches_the_tags_edit() -> None:
    """The store method is named by its own module and the daemon's route alone,
    so a wrapper anywhere in the package, and a tool calling that, have to name
    it; and no tool of the registry is written for it: an agent's tags go
    through the node write."""
    import openphysics
    from openphysics.mcp.server import build_registry

    package = Path(openphysics.__file__).parent
    naming = sorted(
        module.relative_to(package).as_posix()
        for module in package.rglob("*.py")
        if "edit_node_tags" in module.read_text(encoding="utf-8")
    )
    assert naming == ["daemon.py", "store/node_writes.py"]
    for tool_id, (_metadata, handler) in build_registry().items():
        source = inspect.getsource(inspect.unwrap(handler))
        assert "edit_node_tags" not in source, tool_id
        assert "/tags" not in source, tool_id


@pytest.mark.parametrize(("path", "body"), [
    ("/node/A/tags", {"add": ["\ud800"]}),
    ("/node", {"label": "B", "description": "b", "content": "c", "tags": ["\ud800"], **NODE_FIELDS}),
    ("/node/A/annotate", {"content": "\udc00"}),
    ("/project-guidance", {"entries": [{"enabled": True, "content": "\ud800"}]}),
    ("/node/A/tags", {"\ud800": "x"}),
])
def test_json_writes_refuse_a_lone_surrogate_before_dispatch(initialized, path, body) -> None:
    import json

    backend, _ = initialized
    rows = _rows(backend)
    client = TestClient(create_app(service=backend), raise_server_exceptions=False)

    response = client.post(path, content=json.dumps(body), headers={"Content-Type": "application/json"})

    assert response.status_code == 400, response.text
    assert response.json() == {"detail": "Text must be valid Unicode."}
    assert _rows(backend) == rows


def test_a_json_surrogate_pair_decodes_to_a_valid_character(initialized) -> None:
    backend, client = initialized

    response = client.post(
        "/node/A/annotate", content=r'{"content":"A \ud83d\ude00"}',
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 200, response.text
    assert "😀" in response.text


@pytest.mark.parametrize("invalid", ["%ED%A0%80", "%FF", "%ZZ"])
def test_a_malformed_url_is_refused_before_lookup(initialized, invalid) -> None:
    backend, client = initialized
    rows = _rows(backend)

    write = client.post(f"/node/A{invalid}/tags", json={"add": ["wrong node"]})
    read = client.get(f"/search?q=A{invalid}")

    for response in (write, read):
        assert response.status_code == 400
        assert response.json() == {"detail": "The request URL must use valid UTF-8 percent encoding."}
    assert _tags(backend) == ["kept"]
    assert _rows(backend) == rows


@pytest.mark.parametrize(("body", "status"), [
    (br'{"unused":"\ud800"}', 400),
    (b'{"unused":', 422),
])
def test_an_annotation_delete_validates_supplied_json(initialized, body, status) -> None:
    backend, client = initialized
    created = client.post("/node/A/annotate", json={"content": "Keep this annotation"})
    annotation = created.json()["annotation_id"]
    rows = _rows(backend)

    response = client.post(
        f"/node/A/annotation/{annotation}/delete", content=body,
        headers={"content-type": "application/json"},
    )

    assert response.status_code == status
    with sqlite3.connect(backend.paths.db_path) as conn:
        assert conn.execute(
            "SELECT content FROM node_annotations WHERE annotation_id = ?", (annotation,)
        ).fetchone() == ("Keep this annotation",)
    assert _rows(backend) == rows

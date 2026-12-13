"""``openphysics guidance replace --file``: the save it posts.

The command reads the list, gives each entry of the file that has no id one,
gives an entry the list lacks an ``enabled`` where it has none, and posts the
file's entries, the ids of the list the file leaves out as ``delete`` and the
file's ids as ``order``. Its request goes to a double that serves the daemon's
routes from a real project's store.
"""

from __future__ import annotations

import argparse
import contextlib
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openphysics import cli_guidance
from openphysics.cli_client import DaemonHTTPError
from openphysics.daemon import create_app
from openphysics.service import BackendService


class _Daemon:
    """The daemon's guidance routes over a real store, recording each call."""

    def __init__(self, project_root: Path, *, named_saves: bool = True) -> None:
        self.backend = BackendService(project_root)
        self.backend.initialize_project()
        self.http = TestClient(create_app(service=self.backend))
        self.named_saves = named_saves
        self.calls: list[tuple[str, str, Any]] = []

    def request(self, _endpoint: Any, method: str, path: str, *, body: Any = None, **_: Any) -> Any:
        self.calls.append((method, path, body))
        response = self.http.request(method, path, json=body)
        if response.status_code != 200:
            raise DaemonHTTPError(response.status_code, response.json().get("detail"))
        answer = response.json()
        if not self.named_saves:
            answer.pop("named_saves", None)
        return answer

    def ids(self) -> list[str]:
        return [entry["id"] for entry in self.backend.store.get_project_guidance()["entries"]]


@pytest.fixture()
def daemon(project_root: Path, monkeypatch: pytest.MonkeyPatch) -> _Daemon:
    double = _Daemon(project_root)
    monkeypatch.setattr(cli_guidance, "request", double.request)
    monkeypatch.setattr(
        cli_guidance, "daemon_endpoint", lambda _root: contextlib.nullcontext(object())
    )
    double.backend.store.update_project_guidance(
        [
            {"id": "a", "enabled": True, "content": "First."},
            {"id": "b", "enabled": False, "content": "Second."},
            {"id": "c", "enabled": True, "content": "Third.", "tags": ["label"]},
        ],
        actor="human",
    )
    return double


def _replace(project_root: Path, tmp_path: Path, entries: Any) -> int:
    path = tmp_path / "entries.json"
    path.write_text(json.dumps(entries), encoding="utf-8")
    return cli_guidance.run(
        argparse.Namespace(
            guidance_command="replace",
            file=str(path),
            json_output=True,
            guidance_project_root=str(project_root),
        )
    )


def _posts(daemon: _Daemon) -> list[Any]:
    return [body for method, _path, body in daemon.calls if method == "POST"]


def test_it_posts_the_delete_and_the_order_of_the_file(
    daemon: _Daemon, project_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _replace(project_root, tmp_path, [{"id": "c", "content": "Third, edited."}, {"id": "a"}])

    assert code == 0, capsys.readouterr().err
    (body,) = _posts(daemon)
    assert body == {
        "entries": [{"id": "c", "content": "Third, edited."}, {"id": "a"}],
        "delete": ["b"],
        "order": ["c", "a"],
    }
    assert daemon.ids() == ["c", "a"]
    entries = {entry["id"]: entry for entry in daemon.backend.store.get_project_guidance()["entries"]}
    assert entries["c"]["tags"] == ["label"]
    assert entries["a"]["content"] == "First."


def test_the_files_order_holds_with_an_entry_without_an_id_first(
    daemon: _Daemon, project_root: Path, tmp_path: Path
) -> None:
    code = _replace(
        project_root, tmp_path, [{"content": "New first."}, {"id": "a"}, {"id": "b"}, {"id": "c"}]
    )

    assert code == 0
    entries = daemon.backend.store.get_project_guidance()["entries"]
    assert [entry["content"] for entry in entries] == ["New first.", "First.", "Second.", "Third."]
    assert entries[0]["enabled"] is True


def test_a_disabled_entry_the_file_lists_without_enabled_stays_disabled(
    daemon: _Daemon, project_root: Path, tmp_path: Path
) -> None:
    code = _replace(
        project_root, tmp_path, [{"id": "a"}, {"id": "b", "content": "Second, edited."}, {"id": "c"}]
    )

    assert code == 0
    entries = {entry["id"]: entry for entry in daemon.backend.store.get_project_guidance()["entries"]}
    assert (entries["b"]["content"], entries["b"]["enabled"]) == ("Second, edited.", False)


def test_an_entry_of_the_file_that_carries_audience_keeps_its_labels(
    daemon: _Daemon, project_root: Path, tmp_path: Path
) -> None:
    code = _replace(
        project_root,
        tmp_path,
        [{"id": "a"}, {"id": "b"}, {"id": "c", "audience": ["main"]}, {"content": "New.", "audience": ["writer"]}],
    )

    assert code == 0
    entries = daemon.backend.store.get_project_guidance()["entries"]
    assert [entry["tags"] for entry in entries] == [[], [], ["label", "only-main"], ["only-writer"]]


def test_a_file_that_names_one_id_twice_is_refused(
    daemon: _Daemon, project_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _replace(project_root, tmp_path, [{"id": "a"}, {"id": " a ", "content": "Again."}])

    assert code == 1
    assert capsys.readouterr().err.strip() == "Entry a appears twice in the file."
    assert daemon.calls == []
    assert daemon.ids() == ["a", "b", "c"]


def test_against_a_list_without_the_marker_it_posts_nothing(
    daemon: _Daemon, project_root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    daemon.named_saves = False

    code = _replace(project_root, tmp_path, [{"id": "a"}])

    assert code == 1
    assert capsys.readouterr().err.strip() == (
        "This engine is older than the command and cannot take this save. "
        "Restart the engine, then try again."
    )
    assert [method for method, _path, _body in daemon.calls] == ["GET"]
    assert daemon.ids() == ["a", "b", "c"]

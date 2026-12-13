"""Unit tests for the ``openphysics share`` Layer-2 group.

The routing (``_route``) of every command, the opaque choice ids passing through
whole, the preview and apply commands' need for a running daemon, and each built
request answered by the real daemon routes through a test client.
"""

from __future__ import annotations

import argparse
import http.client
import io
import json
import sys
import threading
import time
import urllib.error
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openphysics import cli_share, formatting
from openphysics.cli_share import _route, add_parser
from openphysics.daemon import create_app
from openphysics.service import BackendService
from openphysics.store import ensure_project

ORIGIN = "origin-3f9c1a7b04e2d856"
CHECKPOINT = "a" * 64


def _parse(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    add_parser(parser.add_subparsers(dest="command", required=True))
    return parser.parse_args(["share", *argv])


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (("origins",), ("GET", "/sharing/origins", None, None, "format_share_list_origins")),
        (
            ("checkpoints", ORIGIN),
            ("GET", f"/sharing/origins/{ORIGIN}/checkpoints", None, None,
             "format_share_list_checkpoints"),
        ),
        (
            ("checkpoint", ORIGIN, CHECKPOINT),
            ("GET", f"/sharing/origins/{ORIGIN}/checkpoints/{CHECKPOINT}", None, None,
             "format_share_get_checkpoint"),
        ),
        (
            ("unit", ORIGIN, CHECKPOINT, "--family", "node", "--id", "node-1"),
            ("GET", f"/sharing/origins/{ORIGIN}/checkpoints/{CHECKPOINT}/unit", None,
             {"family": "node", "id": "node-1"}, "format_share_inspect"),
        ),
        (
            ("draft", ORIGIN),
            ("GET", f"/sharing/origins/{ORIGIN}/draft", None, None, "format_share_draft"),
        ),
        (
            ("diff", "workspace", f"{ORIGIN}:{CHECKPOINT}"),
            ("GET", "/sharing/diff", None,
             {"left": "workspace", "right": f"{ORIGIN}:{CHECKPOINT}"}, "format_share_diff"),
        ),
        (
            ("detach", ORIGIN),
            ("POST", f"/sharing/origins/{ORIGIN}/detach", None, None, "format_share_detach"),
        ),
        (
            ("scope", ORIGIN, "user_notes", "presentation"),
            ("POST", f"/sharing/origins/{ORIGIN}/scope",
             {"scope": ["user_notes", "presentation"]}, None, "format_share_scope"),
        ),
        (
            ("scope", ORIGIN),
            ("POST", f"/sharing/origins/{ORIGIN}/scope", {"scope": []}, None,
             "format_share_scope"),
        ),
        (
            ("pull-preview", ORIGIN, CHECKPOINT, "--revisit"),
            ("POST", f"/sharing/origins/{ORIGIN}/pull/preview",
             {"checkpoint": CHECKPOINT, "revisit": True}, None, "format_share_preview"),
        ),
        (
            ("pull-preview", ORIGIN, CHECKPOINT, "--policy", "prefer_source",
             "--prefer-source", CHECKPOINT),
            ("POST", f"/sharing/origins/{ORIGIN}/pull/preview",
             {"checkpoint": CHECKPOINT, "revisit": False, "policy": "prefer_source",
              "prefer_source": CHECKPOINT}, None, "format_share_preview"),
        ),
        (
            ("move-base-preview", ORIGIN, CHECKPOINT),
            ("POST", f"/sharing/origins/{ORIGIN}/move-base/preview",
             {"checkpoint": CHECKPOINT}, None, "format_share_preview"),
        ),
        (
            ("move-base-preview", ORIGIN, CHECKPOINT, "--policy", "lower"),
            ("POST", f"/sharing/origins/{ORIGIN}/move-base/preview",
             {"checkpoint": CHECKPOINT, "policy": "lower"}, None, "format_share_preview"),
        ),
        (
            ("pull", ORIGIN, "prev-0000000000000001"),
            ("POST", f"/sharing/origins/{ORIGIN}/pull",
             {"preview_id": "prev-0000000000000001", "choices": {}}, None,
             "format_share_apply"),
        ),
        (
            ("move-base", ORIGIN, "prev-0000000000000001"),
            ("POST", f"/sharing/origins/{ORIGIN}/move-base",
             {"preview_id": "prev-0000000000000001", "choices": {}}, None,
             "format_share_apply"),
        ),
        (
            ("push-preview", ORIGIN, "--collaborator-name", "Ada"),
            ("POST", f"/sharing/origins/{ORIGIN}/push/preview",
             {"collaborator_name": "Ada"}, None, "format_share_push_preview"),
        ),
        (
            ("push-preview", ORIGIN, "--collaborator-name", "Ada", "--scope"),
            ("POST", f"/sharing/origins/{ORIGIN}/push/preview",
             {"collaborator_name": "Ada", "scope": []}, None, "format_share_push_preview"),
        ),
        (
            ("push-preview", ORIGIN, "--collaborator-name", "Ada", "--label", "Two-loop",
             "--message", "Agrees."),
            ("POST", f"/sharing/origins/{ORIGIN}/push/preview",
             {"collaborator_name": "Ada", "label": "Two-loop", "message": "Agrees."}, None,
             "format_share_push_preview"),
        ),
        (
            ("push", ORIGIN, "push-0000000000000001"),
            ("POST", f"/sharing/origins/{ORIGIN}/push",
             {"attempt_id": "push-0000000000000001"}, None, "format_share_push"),
        ),
        (
            ("pull", ORIGIN, "prev-0000000000000001", "--load-modified"),
            ("POST", f"/sharing/origins/{ORIGIN}/pull",
             {"preview_id": "prev-0000000000000001", "choices": {}, "load_modified": True},
             None, "format_share_apply"),
        ),
        (
            ("move-base", ORIGIN, "prev-0000000000000001", "--load-modified"),
            ("POST", f"/sharing/origins/{ORIGIN}/move-base",
             {"preview_id": "prev-0000000000000001", "choices": {}, "load_modified": True},
             None, "format_share_apply"),
        ),
    ],
)
def test_each_command_routes_to_its_endpoint(argv: tuple[str, ...], expected: tuple) -> None:
    method, path, body, query, formatter = _route(_parse(*argv))
    assert (method, path, body, query) == expected[:4]
    if argv[0] == "move-base":
        assert formatter.func is formatting.format_share_apply
        assert formatter.keywords == {"move_base": True}
    else:
        assert formatter is getattr(formatting, expected[4])


@pytest.mark.parametrize("command", ["pull", "move-base"])
def test_apply_receipt_reports_whether_the_operation_moves_base(command: str) -> None:
    _, _, _, _, formatter = _route(_parse(command, ORIGIN, "prev-0000000000000001"))
    receipt = formatter({"ok": True, "applied": True, "checkpoint_id": CHECKPOINT, "origin_id": ORIGIN})
    if command == "pull":
        assert receipt == f"Pulled checkpoint {CHECKPOINT[:12]} from origin {ORIGIN}."
    else:
        assert receipt == f"Installed checkpoint {CHECKPOINT[:12]}; it is now the base of origin {ORIGIN}."


def test_folders_are_sent_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = "group"
    monkeypatch.chdir(tmp_path)
    _, path, body, _, formatter = _route(
        _parse("create", "--folder", folder, "--label", "G", "--audience", "personal")
    )
    assert path == "/sharing/origins/create"
    assert body == {
        "folder": str(tmp_path / folder),
        "label": "G",
        "audience": "personal",
    }
    assert formatter is formatting.format_share_origin
    _, path, body, _, _ = _route(_parse("attach", "--folder", folder))
    assert (path, body) == ("/sharing/origins/attach", {"folder": str(tmp_path / folder)})
    _, path, body, _, formatter = _route(
        _parse("restore", "--folder", folder, "--checkpoint", CHECKPOINT)
    )
    assert path == "/sharing/restore-workspace"
    assert body == {"folder": str(tmp_path / folder), "checkpoint": CHECKPOINT}
    assert formatter is formatting.format_share_restore


def test_choice_ids_pass_through_whole(tmp_path: Path) -> None:
    """A choice id is opaque: it carries `:` in its side labels and JSON in a
    file's unit id, and the command sends it unparsed."""
    file_choice = 'unit:research_file:[{"kind":"project"},"write-up/a=b.tex"]'
    side = f"{ORIGIN}:{CHECKPOINT}"
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps({"unit:node:node-1": "workspace", file_choice: "workspace"}))

    _, _, body, _, _ = _route(
        _parse(
            "pull", ORIGIN, "prev-0000000000000001",
            "--choices-file", str(answers),
            "--choice", file_choice, side,
            "--choice", "label:node:node-2", "B_1f2e",
        )
    )

    assert body["choices"] == {
        "unit:node:node-1": "workspace",
        file_choice: side,
        "label:node:node-2": "B_1f2e",
    }


def _refusal(argv: tuple[str, ...], monkeypatch: pytest.MonkeyPatch, capsys: Any) -> str:
    """The one stderr line a command refuses with before any request is sent."""
    monkeypatch.setattr(cli_share, "daemon_endpoint", lambda *_a, **_k: pytest.fail("sent"))
    assert cli_share.run(_parse(*argv)) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    (line,) = captured.err.strip().splitlines()
    return line


@pytest.mark.parametrize("command", ["create", "attach", "restore"])
@pytest.mark.parametrize(
    "folder", ["loop/inside", "~nosuchuserxyz/f"], ids=["symlink-loop", "unknown-user"],
)
def test_a_folder_that_cannot_be_resolved_is_a_one_line_refusal(
    command: str, folder: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "loop").symlink_to(tmp_path / "loop")
    extra = {
        "create": ("--label", "G", "--audience", "personal"),
        "attach": (),
        "restore": ("--checkpoint", CHECKPOINT),
    }[command]

    line = _refusal((command, "--folder", folder, *extra), monkeypatch, capsys)

    assert folder in line and "choices" not in line


@pytest.mark.parametrize(
    "answers",
    [{"a": None}, {"a": True}, {"a": ["workspace"]}, ["workspace"]],
    ids=["null", "boolean", "list", "not-an-object"],
)
def test_a_choices_file_that_does_not_map_ids_to_answers_is_refused(
    answers: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """An answer is a string; the command refuses the file rather than send
    another value's text as an answer."""
    path = tmp_path / "answers.json"
    path.write_text(json.dumps(answers))

    line = _refusal(
        ("pull", ORIGIN, "prev-0000000000000001", "--choices-file", str(path)),
        monkeypatch,
        capsys,
    )

    assert "choices" in line


def test_the_apply_and_revisit_help_name_the_operations() -> None:
    parser = argparse.ArgumentParser()
    add_parser(parser.add_subparsers(dest="command", required=True))
    share = parser._subparsers._group_actions[0].choices["share"]  # type: ignore[union-attr]
    commands = share._subparsers._group_actions[0]  # type: ignore[union-attr]
    helps = {action.dest: action.help for action in commands._choices_actions}
    assert helps["pull"] == "Apply a Pull preview."
    assert helps["move-base"] == "Apply a Move Base preview."
    revisit = next(
        action
        for action in commands.choices["pull-preview"]._actions
        if action.dest == "revisit"
    )
    assert revisit.help


@pytest.mark.parametrize(
    ("argv", "spawns"),
    [
        (("origins",), True),
        (("diff", "workspace", "workspace"), True),
        (("detach", ORIGIN), True),
        (("note", ORIGIN, CHECKPOINT, "--collaborator-name", "Ada", "--label", "x"), True),
        (("pull-preview", ORIGIN, CHECKPOINT), False),
        (("pull", ORIGIN, "prev-0000000000000001"), False),
        (("move-base-preview", ORIGIN, CHECKPOINT), False),
        (("move-base", ORIGIN, "prev-0000000000000001"), False),
        (("push-preview", ORIGIN, "--collaborator-name", "Ada"), False),
        (("push", ORIGIN, "push-0000000000000001"), False),
        (("progress", ORIGIN), False),
    ],
)
def test_the_preview_apply_and_progress_commands_need_a_running_daemon(
    argv: tuple[str, ...], spawns: bool, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """A preview lives in the daemon that prepared it, and a daemon's start
    abandons every previewed Push, so a transient daemon would forget it; the
    progress snapshot is the running daemon's own, which a transient one would
    answer `{"active": false}` for."""
    seen: dict[str, Any] = {}

    class _Endpoint:
        def __enter__(self) -> str:
            return "endpoint"

        def __exit__(self, *_exc: Any) -> None:
            return None

    def endpoint(root: Any, *, allow_spawn: bool = True) -> _Endpoint:
        seen["allow_spawn"] = allow_spawn
        return _Endpoint()

    monkeypatch.setattr(cli_share, "daemon_endpoint", endpoint)
    monkeypatch.setattr(cli_share, "request", lambda *_a, **_k: {"ok": False, "errors": []})

    assert cli_share.run(_parse(*argv)) == 1
    assert seen["allow_spawn"] is spawns
    assert capsys.readouterr().out


@pytest.mark.parametrize(
    "dropped",
    [
        http.client.RemoteDisconnected("Remote end closed connection without response"),
        urllib.error.URLError(ConnectionRefusedError(111, "Connection refused")),
        http.client.IncompleteRead(b"x", 991),
    ],
    ids=["disconnected", "refused", "body-cut-short"],
)
def test_a_daemon_gone_mid_command_is_a_one_line_refusal(
    dropped: Exception, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """A daemon that stops answering during the request, as one dying in an
    install's finishing phase does, leaves the command a refusal, not a traceback."""

    class _Endpoint:
        def __enter__(self) -> str:
            return "endpoint"

        def __exit__(self, *_exc: Any) -> None:
            return None

    def request(*_args: Any, **_kwargs: Any) -> Any:
        raise dropped

    monkeypatch.setattr(cli_share, "daemon_endpoint", lambda root, *, allow_spawn=True: _Endpoint())
    monkeypatch.setattr(cli_share, "request", request)

    assert cli_share.run(_parse("pull", ORIGIN, "prev-0000000000000001")) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert len(captured.err.strip().splitlines()) == 1


def test_every_built_request_is_one_the_daemon_routes_accept(tmp_path: Path) -> None:
    """The bodies the commands build pass the routes' own checks: each answers
    200, a refusal inside the `{ok}` family where the arguments name nothing."""
    root = tmp_path / "project"
    root.mkdir()
    ensure_project(root)
    client = TestClient(create_app(service=BackendService(root, process="daemon")))
    folder = tmp_path / "group"
    created = _route(
        _parse("create", "--folder", str(folder), "--label", "G", "--audience", "personal")
    )
    origin_id = client.post(created[1], json=created[2]).json()["origin"]["origin_id"]
    previewed = _route(_parse("push-preview", origin_id, "--collaborator-name", "Ada"))
    attempt_id = client.post(previewed[1], json=previewed[2]).json()["attempt_id"]
    pushed = _route(_parse("push", origin_id, attempt_id))
    checkpoint = client.post(pushed[1], json=pushed[2]).json()["checkpoint_id"]
    commands = [
        ("origins",),
        ("checkpoints", origin_id),
        ("checkpoint", origin_id, checkpoint),
        ("unit", origin_id, checkpoint, "--family", "research_context", "--id", "project"),
        ("draft", origin_id),
        ("diff", "workspace", f"{origin_id}:{checkpoint}"),
        ("scope", origin_id, "user_notes"),
        ("note", origin_id, checkpoint, "--collaborator-name", "Ada", "--label", "L"),
        ("note", origin_id, CHECKPOINT, "--collaborator-name", "Ada", "--message", ""),
        ("push-preview", origin_id, "--collaborator-name", "Ada", "--scope"),
        ("push-preview", origin_id, "--collaborator-name", "Ada", "--label", "L",
         "--message", "M"),
        ("pull-preview", origin_id, CHECKPOINT),
        ("pull-preview", origin_id, CHECKPOINT, "--policy", "lower"),
        ("move-base-preview", origin_id, CHECKPOINT),
        ("move-base-preview", origin_id, CHECKPOINT, "--policy", "individual"),
        ("pull", origin_id, "prev-0000000000000001", "--choice", "unit:node:n", "workspace"),
        ("pull", origin_id, "prev-0000000000000001", "--load-modified"),
        ("move-base", origin_id, "prev-0000000000000001"),
        ("move-base", origin_id, "prev-0000000000000001", "--load-modified"),
        ("push", origin_id, "push-0000000000000001"),
        ("restore", "--folder", str(folder), "--checkpoint", CHECKPOINT),
        ("restore", "--folder", str(folder), "--checkpoint", CHECKPOINT, "--load-modified"),
        ("attach", "--folder", str(folder)),
        ("detach", origin_id),
    ]
    for argv in commands:
        method, path, body, query, _formatter = _route(_parse(*argv))
        response = client.request(method, path, json=body, params=query)
        assert response.status_code == 200, (argv, response.text)


@pytest.mark.parametrize(
    ("flags", "fields"),
    [
        (("--label", "Two-loop"), {"label": "Two-loop"}),
        (("--message", "Agrees."), {"message": "Agrees."}),
        (("--label", "", "--message", "M"), {"label": "", "message": "M"}),
        ((), {}),
    ],
    ids=["label", "message", "empty-clears", "neither"],
)
def test_the_note_command_sends_the_fields_given_and_renders_the_note(
    flags: tuple[str, ...], fields: dict[str, str]
) -> None:
    """A flag given, empty among them, is a field the edit sets; a flag not
    given is a field it leaves. The edited note renders through the note
    formatter."""
    method, path, body, query, formatter = _route(
        _parse("note", ORIGIN, CHECKPOINT, "--collaborator-name", "Ada", *flags)
    )
    assert (method, path, query, formatter) == (
        "POST",
        f"/sharing/origins/{ORIGIN}/checkpoints/{CHECKPOINT}/note",
        None,
        formatting.format_share_note,
    )
    assert body == {"collaborator_name": "Ada", **fields}


def test_the_note_command_needs_a_collaborator_name(capsys: Any) -> None:
    with pytest.raises(SystemExit):
        _parse("note", ORIGIN, CHECKPOINT, "--label", "x")
    capsys.readouterr()


def test_the_note_command_edits_through_the_route(tmp_path: Path) -> None:
    """`share note`, the route and the history read agree: the fields given
    land with the editor's name, an empty flag clears, and the listing shows
    the note the command answered."""
    root = tmp_path / "project"
    root.mkdir()
    ensure_project(root)
    client = TestClient(create_app(service=BackendService(root, process="daemon")))

    def send(*argv: str) -> Any:
        method, path, body, query, _ = _route(_parse(*argv))
        response = client.request(method, path, json=body, params=query)
        assert response.status_code == 200, (argv, response.text)
        return response.json()

    origin_id = send(
        "create", "--folder", str(tmp_path / "group"), "--label", "G", "--audience", "personal"
    )["origin"]["origin_id"]
    attempt_id = send(
        "push-preview", origin_id, "--collaborator-name", "Ada", "--label", "First"
    )["attempt_id"]
    checkpoint = send("push", origin_id, attempt_id)["checkpoint_id"]

    edited = send(
        "note", origin_id, checkpoint, "--collaborator-name", "Grace", "--message", "Hers"
    )
    cleared = send("note", origin_id, checkpoint, "--collaborator-name", "Bob", "--label", "")

    assert edited["ok"] is True
    assert (edited["note"]["label"], edited["note"]["label_changed_by"]) == ("First", "Ada")
    assert (edited["note"]["message"], edited["note"]["message_changed_by"]) == ("Hers", "Grace")
    assert (cleared["note"]["label"], cleared["note"]["label_changed_by"]) == ("", "Bob")
    (row,) = send("checkpoints", origin_id)["checkpoints"]
    assert row["note"] == cleared["note"]


# --- progress ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("running", "named"),
    [
        ({"goals": [], "main_sessions": []}, []),
        (
            {"goals": [{"id": "target-9a9dfcd5dc084d03", "label": "Horizon"}],
             "main_sessions": ["session-1"]},
            ["Horizon", "target-9a9dfcd5dc084d03", "session-1"],
        ),
    ],
)
@pytest.mark.parametrize("command", ["pull-preview", "move-base-preview"])
def test_a_preview_prints_the_running_agents_warning(
    command: str, running: dict, named: list[str], monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """Every Pull and Move Base preview tells the user to make sure no agents run
    while the operation is performed, naming them where the preview found any."""
    answer = {"ok": True, "preview_id": "prev-5e1f0c9a2b7d4e36", "running_agents": running}
    monkeypatch.setattr(cli_share, "daemon_endpoint", lambda root, *, allow_spawn=True: _Endpoint())
    monkeypatch.setattr(cli_share, "request", lambda *_args, **_kwargs: answer)

    assert cli_share.run(_parse(command, ORIGIN, CHECKPOINT)) == 0

    warning = capsys.readouterr().out.rstrip("\n").rsplit("\n\n", 1)[1]
    assert "no agents are running" in warning
    assert all(name in warning for name in named)


def test_the_restore_help_carries_the_running_agents_instruction(capsys: Any) -> None:
    """A restore runs with no preview, so its help says it."""
    with pytest.raises(SystemExit):
        _parse("restore", "--help")
    assert "no agents are running" in " ".join(capsys.readouterr().out.split())


_ASKING = {
    "ok": False,
    "errors": [{"message": "The database of checkpoint aaaaaaaaaaaa was changed."}],
    "database_modified": True,
}


class _Keyboard(io.StringIO):
    """A stdin that says it is a terminal, holding the user's answer."""

    def isatty(self) -> bool:
        return True


def _answering(
    monkeypatch: pytest.MonkeyPatch, answers: list[Any]
) -> list[dict[str, Any] | None]:
    """Serve each operation request the next of ``answers``; the bodies sent."""
    sent: list[dict[str, Any] | None] = []

    def request(endpoint: Any, method: str, path: str, **kwargs: Any) -> Any:
        assert not path.endswith("/progress")
        sent.append(kwargs.get("body"))
        return answers.pop(0)

    monkeypatch.setattr(cli_share, "daemon_endpoint", lambda root, *, allow_spawn=True: _Endpoint())
    monkeypatch.setattr(cli_share, "request", request)
    return sent


def _loading_command(command: str, tmp_path: Path) -> tuple[str, ...]:
    if command == "restore":
        return ("restore", "--folder", str(tmp_path), "--checkpoint", CHECKPOINT)
    return (command, ORIGIN, "prev-0000000000000001")


@pytest.mark.parametrize("command", ["pull", "move-base", "restore"])
def test_a_refusal_to_load_a_modified_database_is_asked_and_sent_again_with_the_answer(
    command: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """The warning and the question go to the terminal; a yes sends the same
    request again with the answer, as its own request, and prints what it
    answers."""
    applied = {
        "ok": True, "applied": True, "origin_id": ORIGIN, "checkpoint_id": CHECKPOINT,
        "origin": {"origin_id": ORIGIN, "label": "G"}, "draft": {}, "warnings": [],
    }
    sent = _answering(monkeypatch, [dict(_ASKING), applied])
    monkeypatch.setattr(sys, "stdin", _Keyboard("y\n"))

    assert cli_share.run(_parse(*_loading_command(command, tmp_path))) == 0

    first, again = sent
    assert first is not None and again is not None
    assert "load_modified" not in first and again["load_modified"] is True
    assert again["client_request_id"] != first["client_request_id"]
    assert {key: value for key, value in again.items() if key not in {
        "load_modified", "client_request_id"
    }} == {key: value for key, value in first.items() if key != "client_request_id"}
    captured = capsys.readouterr()
    assert _ASKING["errors"][0]["message"] in captured.err
    assert cli_share._LOAD_MODIFIED_QUESTION.strip() in captured.err
    assert captured.out.startswith({
        "pull": "Pulled checkpoint",
        "move-base": "Installed checkpoint",
        "restore": "Restored the workspace",
    }[command])


@pytest.mark.parametrize("answer", ["n\n", "\n", ""])
def test_an_unanswered_question_sends_nothing_more_and_prints_the_refusal(
    answer: str, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    sent = _answering(monkeypatch, [dict(_ASKING)])
    monkeypatch.setattr(sys, "stdin", _Keyboard(answer))

    assert cli_share.run(_parse("pull", ORIGIN, "prev-0000000000000001")) == 1

    assert len(sent) == 1
    assert capsys.readouterr().out.strip() == f"Not applied:\n  - {_ASKING['errors'][0]['message']}"


def test_off_a_terminal_the_refusal_says_how_to_answer_in_advance(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    sent = _answering(monkeypatch, [dict(_ASKING)])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    assert cli_share.run(_parse("pull", ORIGIN, "prev-0000000000000001")) == 1

    assert len(sent) == 1
    captured = capsys.readouterr()
    assert cli_share._LOAD_MODIFIED_HINT in captured.err
    assert captured.out.strip() == f"Not applied:\n  - {_ASKING['errors'][0]['message']}"


@pytest.mark.parametrize(
    "refusal",
    [
        {"ok": False, "errors": [{"message": "Unknown preview id."}]},
        {**_ASKING, "database_modified": False},
    ],
    ids=["another-refusal", "not-marked"],
)
def test_json_or_another_refusal_puts_no_question(
    refusal: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    for argv, answer in (
        (("pull", ORIGIN, "prev-0000000000000001", "--json"), dict(_ASKING)),
        (("pull", ORIGIN, "prev-0000000000000001"), refusal),
    ):
        sent = _answering(monkeypatch, [answer])
        monkeypatch.setattr(sys, "stdin", _Keyboard("y\n"))
        assert cli_share.run(_parse(*argv)) == 1
        assert len(sent) == 1
        assert cli_share._LOAD_MODIFIED_QUESTION.strip() not in capsys.readouterr().err


def test_the_building_stage_has_its_line() -> None:
    assert cli_share._stage_line({"stage": "building", "done": 4, "total": 31}) == (
        f"{cli_share._STAGE_TEXT['building']} (4/31)"
    )


def test_every_stage_the_contract_names_has_its_line() -> None:
    from typing import get_args

    from openphysics.sharing.types import ProgressStage

    assert set(cli_share._STAGE_TEXT) == set(get_args(ProgressStage))


def test_the_progress_command_renders_the_snapshot() -> None:
    method, path, body, query, formatter = _route(_parse("progress", ORIGIN))
    assert (method, path, body, query, formatter) == (
        "GET",
        f"/sharing/origins/{ORIGIN}/progress",
        None,
        None,
        formatting.format_share_progress,
    )


class _Endpoint:
    def __enter__(self) -> str:
        return "endpoint"

    def __exit__(self, *_exc: Any) -> None:
        return None


class _Terminal(io.StringIO):
    """A stderr that says it is a terminal."""

    def isatty(self) -> bool:
        return True


def _requests(monkeypatch: pytest.MonkeyPatch, answer: Any, snapshots: list[Any]) -> list[tuple]:
    """Serve the operation's request once the poller has read every snapshot."""
    calls: list[tuple] = []
    read_all = threading.Event()
    queue = list(snapshots)

    def request(endpoint: Any, method: str, path: str, **kwargs: Any) -> Any:
        calls.append((method, path, kwargs.get("body"), kwargs.get("query")))
        if path.endswith("/progress"):
            if not queue:
                read_all.set()
                return {"active": False}
            snapshot = queue.pop(0)
            return snapshot(calls) if callable(snapshot) else snapshot
        assert read_all.wait(10), "the poller did not read every snapshot"
        return answer

    monkeypatch.setattr(cli_share, "daemon_endpoint", lambda root, *, allow_spawn=True: _Endpoint())
    monkeypatch.setattr(cli_share, "request", request)
    monkeypatch.setattr(cli_share, "_POLL_SECONDS", 0.01)
    return calls


def _own(stage: str, **fields: Any) -> Callable[[list[tuple]], dict[str, Any]]:
    """A snapshot of the command's own operation, carrying the id it sent."""

    def snapshot(calls: list[tuple]) -> dict[str, Any]:
        (sent,) = [body or query for _, path, body, query in calls if not path.endswith("/progress")]
        return {
            "active": True,
            "operation": "push",
            "stage": stage,
            "client_request_id": sent["client_request_id"],
            **fields,
        }

    return snapshot


def test_an_operation_prints_each_stage_it_enters_to_a_terminal(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    calls = _requests(
        monkeypatch,
        {"ok": True, "state": "recorded"},
        [
            _own("confirming", done=0, total=40),
            _own("confirming", done=40, total=40),
            {"active": True, "operation": "pull", "stage": "staging", "client_request_id": "other"},
            _own("writing_objects", done=0, total=40),
            _own("verifying", done=40, total=40),
            _own("writing_checkpoint"),
            _own("recording"),
        ],
    )
    terminal = _Terminal()
    monkeypatch.setattr(sys, "stderr", terminal)

    assert cli_share.run(_parse("push", ORIGIN, "push-0000000000000001")) == 0

    (sent,) = [body for _, path, body, _ in calls if not path.endswith("/progress")]
    assert sent == {"attempt_id": "push-0000000000000001", "client_request_id": sent["client_request_id"]}
    assert all(
        path == f"/sharing/origins/{ORIGIN}/progress"
        for _, path, _, _ in calls
        if path.endswith("/progress")
    )
    lines = terminal.getvalue().splitlines()
    assert len(lines) == 5  # one per stage entered; another client's stage is not ours
    assert lines[0] == f"{cli_share._STAGE_TEXT['confirming']} (0/40)"
    assert [line.split(" (")[0] for line in lines] == [
        cli_share._STAGE_TEXT[stage]
        for stage in ("confirming", "writing_objects", "verifying", "writing_checkpoint", "recording")
    ]
    assert capsys.readouterr().out


OTHER = "origin-0000000000000002"


@pytest.mark.parametrize(
    ("left", "right", "polled"),
    [
        ("workspace", f"{OTHER}:{CHECKPOINT}", OTHER),
        (f"{ORIGIN}:{CHECKPOINT}", f"{OTHER}:{CHECKPOINT}", ORIGIN),
        ("workspace", "workspace", None),
    ],
    ids=["checkpoint-right", "two-origins", "no-checkpoint"],
)
def test_a_diff_polls_its_first_checkpoint_sides_origin_naming_the_checkpoint(
    left: str, right: str, polled: str | None, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    answer = {"left": left, "right": right, "families": {}}
    if polled is None:
        calls: list[tuple] = []

        def request(endpoint: Any, method: str, path: str, **kwargs: Any) -> Any:
            calls.append((method, path, kwargs.get("body"), kwargs.get("query")))
            time.sleep(0.2)  # open long enough for several polls, were any running
            return answer

        monkeypatch.setattr(
            cli_share, "daemon_endpoint", lambda root, *, allow_spawn=True: _Endpoint()
        )
        monkeypatch.setattr(cli_share, "request", request)
        monkeypatch.setattr(cli_share, "_POLL_SECONDS", 0.01)
    else:
        calls = _requests(
            monkeypatch,
            answer,
            [_own("materializing", done=0, total=2, detail=CHECKPOINT), _own("comparing")],
        )
    terminal = _Terminal()
    monkeypatch.setattr(sys, "stderr", terminal)

    assert cli_share.run(_parse("diff", left, right)) == 0

    assert {path for _, path, _, _ in calls if path.endswith("/progress")} == (
        set() if polled is None else {f"/sharing/origins/{polled}/progress"}
    )
    assert terminal.getvalue().splitlines() == ([] if polled is None else [
        f"{cli_share._STAGE_TEXT['materializing']} {CHECKPOINT[:12]} (0/2)",
        cli_share._STAGE_TEXT["comparing"],
    ])
    capsys.readouterr()


def test_a_restore_polls_the_origin_its_folder_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    from openphysics.sharing.origin import OriginStore

    folder = tmp_path / "personal"
    origin_id = OriginStore.create(folder, label="Mine", audience="personal").identity().origin_id
    calls = _requests(
        monkeypatch,
        {"ok": True, "warnings": []},
        [_own("staging", done=64, total=175), _own("committing")],
    )
    terminal = _Terminal()
    monkeypatch.setattr(sys, "stderr", terminal)

    assert cli_share.run(_parse("restore", "--folder", str(folder), "--checkpoint", CHECKPOINT)) == 0

    assert {path for _, path, _, _ in calls if path.endswith("/progress")} == {
        f"/sharing/origins/{origin_id}/progress"
    }
    assert terminal.getvalue().splitlines() == [
        f"{cli_share._STAGE_TEXT['staging']} (64/175)",
        cli_share._STAGE_TEXT["committing"],
    ]
    capsys.readouterr()


@pytest.mark.parametrize("terminal", [True, False])
def test_an_operation_under_json_or_off_a_terminal_polls_nothing_and_prints_nothing(
    terminal: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple] = []

    def request(endpoint: Any, method: str, path: str, **kwargs: Any) -> Any:
        calls.append((method, path, kwargs.get("body"), kwargs.get("query")))
        if not path.endswith("/progress"):
            # Open long enough for several polls, were any running.
            time.sleep(0.2)
        return {"ok": True, "state": "recorded"}

    monkeypatch.setattr(cli_share, "daemon_endpoint", lambda root, *, allow_spawn=True: _Endpoint())
    monkeypatch.setattr(cli_share, "request", request)
    monkeypatch.setattr(cli_share, "_POLL_SECONDS", 0.01)
    stderr = _Terminal() if terminal else io.StringIO()
    monkeypatch.setattr(sys, "stderr", stderr)
    argv = ("push", ORIGIN, "push-0000000000000001", *(("--json",) if terminal else ()))

    assert cli_share.run(_parse(*argv)) == 0

    assert [path for _, path, _, _ in calls] == [f"/sharing/origins/{ORIGIN}/push"]
    assert "client_request_id" in calls[0][2]
    assert stderr.getvalue() == ""


@pytest.mark.parametrize(
    ("argv", "sends"),
    [
        (("pull-preview", ORIGIN, CHECKPOINT), "body"),
        (("pull", ORIGIN, "prev-0000000000000001"), "body"),
        (("move-base-preview", ORIGIN, CHECKPOINT), "body"),
        (("move-base", ORIGIN, "prev-0000000000000001"), "body"),
        (("push-preview", ORIGIN, "--collaborator-name", "Ada"), "body"),
        (("push", ORIGIN, "push-0000000000000001"), "body"),
        (("restore", "--folder", "group", "--checkpoint", CHECKPOINT), "body"),
        (("diff", "workspace", f"{ORIGIN}:{CHECKPOINT}"), "query"),
        (("origins",), None),
        (("draft", ORIGIN), None),
        (("scope", ORIGIN, "user_notes"), None),
        (("detach", ORIGIN), None),
        (("note", ORIGIN, CHECKPOINT, "--collaborator-name", "Ada", "--label", "x"), None),
        (("progress", ORIGIN), None),
    ],
)
def test_every_operation_command_sends_a_request_id_and_no_other_does(
    argv: tuple[str, ...], sends: str | None, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    calls: list[tuple] = []

    def request(endpoint: Any, method: str, path: str, **kwargs: Any) -> Any:
        calls.append((kwargs.get("body"), kwargs.get("query")))
        return {"ok": True}

    monkeypatch.setattr(cli_share, "daemon_endpoint", lambda root, *, allow_spawn=True: _Endpoint())
    monkeypatch.setattr(cli_share, "request", request)

    cli_share.run(_parse(*argv))

    ((body, query),) = calls
    carried = {
        "body": "client_request_id" in (body or {}),
        "query": "client_request_id" in (query or {}),
    }
    assert carried == {"body": sends == "body", "query": sends == "query"}
    capsys.readouterr()


def test_a_request_id_the_command_sends_is_one_the_routes_accept(tmp_path: Path) -> None:
    """The bodies with the id added still pass the routes' own checks."""
    root = tmp_path / "project"
    root.mkdir()
    ensure_project(root)
    client = TestClient(create_app(service=BackendService(root, process="daemon")))
    created = _route(
        _parse("create", "--folder", str(tmp_path / "group"), "--label", "G", "--audience", "personal")
    )
    origin_id = client.post(created[1], json=created[2]).json()["origin"]["origin_id"]
    for argv in (
        ("push-preview", origin_id, "--collaborator-name", "Ada"),
        ("pull-preview", origin_id, CHECKPOINT),
        ("move-base-preview", origin_id, CHECKPOINT),
        ("pull", origin_id, "prev-0000000000000001"),
        ("move-base", origin_id, "prev-0000000000000001"),
        ("push", origin_id, "push-0000000000000001"),
        ("restore", "--folder", str(tmp_path / "group"), "--checkpoint", CHECKPOINT),
        ("diff", "workspace", "workspace"),
        ("progress", origin_id),
    ):
        method, path, body, query, _ = _route(_parse(*argv))
        if method == "GET":
            query = {**(query or {}), "client_request_id": "r1"}
        else:
            body = {**(body or {}), "client_request_id": "r1"}
        response = client.request(method, path, json=body, params=query)
        assert response.status_code == 200, (argv, response.text)

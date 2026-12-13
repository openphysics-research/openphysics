"""Layer-2 ``openphysics share`` command group.

Commands over the daemon's ``/sharing/*`` routes provide history reads, the
structured Diff, origin bookkeeping, checkpoint notes and operations. A Pull
or Move Base preview lives in the
running daemon's memory under its ``preview_id``, and a daemon's start abandons
every previewed Push, so the preview and apply commands talk to a running
daemon (``openphysics daemon``) rather than a transient one that would forget
the preview between two commands.
Choice ids are opaque and pass through whole; human rendering goes through the
``formatting/share.py`` renderers and ``--json`` prints the raw answer.

Each operation command sends a ``client_request_id`` and, while its request is
open, polls the progress snapshot of the origin it runs under, printing each
change of its own stage to stderr where
stderr is a terminal and ``--json`` is not given.

A Pull, Move Base or restore of a checkpoint whose database was changed outside
OpenPhysics is refused until the user answers that it may be loaded:
``--load-modified`` answers in advance, and
otherwise, where stdin is a terminal and ``--json`` is not given, the command
puts the question and sends the request again with the answer. Nothing
remembers the answer.
"""

from __future__ import annotations

import argparse
import http.client
import json
import sys
import threading
import urllib.error
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Any
from uuid import uuid4

from . import formatting
from .formatting.share import STAGE_TEXT, stage_line
from .oscompat import expand_user
from .cli_client import (
    DaemonEndpoint,
    DaemonHTTPError,
    DaemonUnavailableError,
    daemon_endpoint,
    render_result,
    request,
    resolve_project_root,
)

#: The commands whose answer only a running daemon can carry into the next one,
#: and `progress`, whose snapshot is the running daemon's own.
_NEEDS_RUNNING_DAEMON = frozenset(
    {
        "pull-preview",
        "pull",
        "move-base-preview",
        "move-base",
        "push-preview",
        "push",
        "progress",
    }
)

#: The operation commands: each sends a `client_request_id`, which the progress
#: snapshot of its origin echoes while the operation runs.
_OPERATIONS = frozenset(
    {
        "pull-preview",
        "pull",
        "move-base-preview",
        "move-base",
        "push-preview",
        "push",
        "restore",
        "diff",
    }
)

#: How often an operation command reads its origin's progress snapshot, and how
#: long one read may take before it is skipped.
_POLL_SECONDS = 1.0
_POLL_TIMEOUT_SECONDS = 5.0

#: The line an operation command prints to stderr as its operation enters each
#: stage: the same text ``share progress`` renders, kept in one place.
_STAGE_TEXT: Mapping[str, str] = STAGE_TEXT
_stage_line = stage_line

#: A checkpoint is materialized, and an install staged and committed, within one
#: request, so a sharing call is given longer than the transport's default.
_TIMEOUT_SECONDS = 600.0

#: A restore runs with no preview, so its help carries the instruction each Pull
#: and Move Base preview shows.
_RESTORE_DESCRIPTION = (
    "Restore a fresh workspace (no research state, no other origin attached) from "
    "a checkpoint in a personal origin's folder. Make sure no agents are running while the "
    "restore is applied."
)

#: The commands that ask before they load a checkpoint whose database was
#: changed outside OpenPhysics.
_LOADING = frozenset({"pull", "move-base", "restore"})

#: The help of ``--load-modified``, the question a loading command puts to the
#: terminal under the warning the daemon answers, and the line an unanswered
#: refusal adds where no question can be put.
_LOAD_MODIFIED_HELP = (
    "Load the checkpoint even if its database appears changed outside OpenPhysics; "
    "otherwise the command asks at a terminal and refuses elsewhere."
)
_LOAD_MODIFIED_QUESTION = "Load it anyway? [y/N] "
_LOAD_MODIFIED_HINT = "Re-run with --load-modified to load it anyway."


def add_parser(subparsers: Any) -> None:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--project-root", dest="share_project_root", default=None, help="Workspace root."
    )
    common.add_argument("--json", action="store_true", dest="json_output")

    parser = subparsers.add_parser(
        "share", help="Inspect checkpoint history and run Push, Pull, Move Base and Diff."
    )
    sub = parser.add_subparsers(dest="share_command", required=True)

    sub.add_parser("origins", parents=[common], help="List the attached origins.")
    p = sub.add_parser("checkpoints", parents=[common], help="List an origin's checkpoints.")
    p.add_argument("origin", help="Origin id.")
    p = sub.add_parser("checkpoint", parents=[common], help="Show one checkpoint.")
    p.add_argument("origin", help="Origin id.")
    p.add_argument("checkpoint", help="Checkpoint id.")
    p = sub.add_parser("unit", parents=[common], help="Show one unit of a checkpoint.")
    p.add_argument("origin", help="Origin id.")
    p.add_argument("checkpoint", help="Checkpoint id.")
    p.add_argument("--family", required=True)
    p.add_argument("--id", required=True, dest="unit_id")
    p = sub.add_parser("draft", parents=[common], help="Show an origin's draft.")
    p.add_argument("origin", help="Origin id.")
    p = sub.add_parser(
        "progress", parents=[common], help="Show the operation an origin is running."
    )
    p.add_argument("origin", help="Origin id.")
    p = sub.add_parser("diff", parents=[common], help="Compare two snapshots.")
    p.add_argument("left", help="'workspace' or <origin_id>:<checkpoint_id>.")
    p.add_argument("right", help="'workspace' or <origin_id>:<checkpoint_id>.")

    p = sub.add_parser("create", parents=[common], help="Create an origin in a folder.")
    p.add_argument("--folder", required=True)
    p.add_argument("--label", required=True)
    p.add_argument("--audience", required=True, choices=("personal", "collaborators"))
    p = sub.add_parser("attach", parents=[common], help="Attach the origin a folder holds.")
    p.add_argument("--folder", required=True)
    p = sub.add_parser("detach", parents=[common], help="Detach an origin.")
    p.add_argument("origin", help="Origin id.")
    p = sub.add_parser("scope", parents=[common], help="Select the next Push's scope.")
    p.add_argument("origin", help="Origin id.")
    p.add_argument("keys", nargs="*", help="Scope keys; none selects the empty scope.")
    p = sub.add_parser(
        "note", parents=[common], help="Set or edit a checkpoint's label and message."
    )
    p.add_argument("origin", help="Origin id.")
    p.add_argument("checkpoint", help="Checkpoint id.")
    p.add_argument("--collaborator-name", required=True, dest="collaborator_name")
    _add_note_arguments(p, empty="clears it")

    p = sub.add_parser("pull-preview", parents=[common], help="Prepare a Pull.")
    p.add_argument("origin", help="Origin id.")
    p.add_argument("checkpoint", help="Checkpoint id.")
    p.add_argument(
        "--revisit",
        action="store_true",
        help="Offer the checkpoint's material again, setting aside the decisions "
        "recorded for it.",
    )
    _add_trust_arguments(p)
    p = sub.add_parser("move-base-preview", parents=[common], help="Prepare a Move Base.")
    p.add_argument("origin", help="Origin id.")
    p.add_argument("checkpoint", help="Checkpoint id.")
    _add_trust_arguments(p)
    for verb, operation in (("pull", "Pull"), ("move-base", "Move Base")):
        p = sub.add_parser(verb, parents=[common], help=f"Apply a {operation} preview.")
        p.add_argument("origin", help="Origin id.")
        p.add_argument("preview_id", help="The preview's id.")
        p.add_argument(
            "--choice",
            nargs=2,
            action="append",
            default=[],
            metavar=("CHOICE_ID", "ANSWER"),
            dest="choices",
            help=(
                "Answer one choice by its id. Name a side by the first 12 characters of its "
                "checkpoint id, as the preview shows them."
            ),
        )
        p.add_argument(
            "--choices-file", dest="choices_file", help="A JSON object of choice ids to answers."
        )
        _add_load_modified(p)
    p = sub.add_parser("push-preview", parents=[common], help="Prepare a Push.")
    p.add_argument("origin", help="Origin id.")
    p.add_argument("--collaborator-name", required=True, dest="collaborator_name")
    p.add_argument(
        "--scope",
        nargs="*",
        default=None,
        help="Select these scope keys first; given with none, the empty scope.",
    )
    _add_note_arguments(p, empty="leaves it unset")
    p = sub.add_parser("push", parents=[common], help="Confirm a previewed Push.")
    p.add_argument("origin", help="Origin id.")
    p.add_argument("attempt_id", help="The previewed attempt's id.")
    p = sub.add_parser(
        "restore",
        parents=[common],
        help="Restore a fresh workspace from a personal origin's checkpoint.",
        description=_RESTORE_DESCRIPTION,
    )
    p.add_argument("--folder", required=True)
    p.add_argument("--checkpoint", required=True)
    _add_load_modified(p)


def _add_load_modified(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--load-modified", action="store_true", dest="load_modified", help=_LOAD_MODIFIED_HELP
    )


def _add_trust_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--policy",
        choices=("higher", "lower", "prefer_source", "individual"),
        help="Trust policy for review disagreements (default: higher).",
    )
    parser.add_argument(
        "--prefer-source",
        dest="prefer_source",
        help="The preferred incoming side, by label or checkpoint id (--policy prefer_source).",
    )


def _add_note_arguments(parser: argparse.ArgumentParser, *, empty: str) -> None:
    parser.add_argument("--label", help=f"The checkpoint's label; given empty, {empty}.")
    parser.add_argument(
        "--message", help=f"The checkpoint's message; given empty, {empty}."
    )


def _note(args: argparse.Namespace) -> dict[str, str]:
    """The note fields a command was given, an empty one among them, and no
    others."""
    return {
        key: value
        for key, value in (("label", args.label), ("message", args.message))
        if value is not None
    }


def _load(args: argparse.Namespace) -> dict[str, bool]:
    """``load_modified`` where the command answered the question in advance,
    and nothing otherwise."""
    return {"load_modified": True} if args.load_modified else {}


def _trust(args: argparse.Namespace) -> dict[str, str]:
    """The trust keys a preview command was given, and no others."""
    trust: dict[str, str] = {}
    if args.policy is not None:
        trust["policy"] = args.policy
    if args.prefer_source is not None:
        trust["prefer_source"] = args.prefer_source
    return trust


class _Refusal(Exception):
    """A command refused before its request is sent; its message is one line."""


def run(args: argparse.Namespace) -> int:
    try:
        method, path, body, query, formatter = _route(args)
    except _Refusal as refusal:
        print(str(refusal), file=sys.stderr)
        return 1
    request_id: str | None = None
    if args.share_command in _OPERATIONS:
        request_id = uuid4().hex
        if method == "GET":
            query = {**(query or {}), "client_request_id": request_id}
        else:
            body = {**(body or {}), "client_request_id": request_id}
    watched = (
        _progress_origin(args)
        if request_id is not None and not args.json_output and sys.stderr.isatty()
        else None
    )
    root = resolve_project_root(args, "share_project_root")
    try:
        with daemon_endpoint(
            root, allow_spawn=args.share_command not in _NEEDS_RUNNING_DAEMON
        ) as endpoint:
            with _printing_stages(endpoint, watched, request_id):
                result = request(
                    endpoint, method, path, body=body, query=query, timeout=_TIMEOUT_SECONDS
                )
            if (
                _asks_to_load(args, result)
                and not args.json_output
                and _answered_to_load(result)
            ):
                # The same request again with the user's answer, which answers
                # this request alone.
                request_id = uuid4().hex
                body = {**(body or {}), "load_modified": True, "client_request_id": request_id}
                with _printing_stages(endpoint, watched, request_id):
                    result = request(
                        endpoint, method, path, body=body, query=query, timeout=_TIMEOUT_SECONDS
                    )
    except DaemonUnavailableError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except DaemonHTTPError as exc:
        print(f"HTTP {exc.status}: {exc.detail}", file=sys.stderr)
        return 1
    except (
        ConnectionError,
        TimeoutError,
        urllib.error.URLError,
        http.client.HTTPException,
    ) as exc:
        # The daemon went away during the request (`RemoteDisconnected` is a
        # `ConnectionResetError`; a refused connection arrives as a `URLError`;
        # a read that outlives the timeout as a `TimeoutError`; a body cut short
        # after its headers as an `IncompleteRead`, an `HTTPException`).
        # An install it had committed finishes when the daemon starts again.
        print(
            f"The engine stopped answering before this command finished ({exc}). "
            "An install it had committed finishes when the engine next starts.",
            file=sys.stderr,
        )
        return 1
    return render_result(result, formatter=formatter, as_json=args.json_output)


def _asks_to_load(args: argparse.Namespace, result: Any) -> bool:
    """Whether ``result`` refuses to load a checkpoint whose database was
    changed outside OpenPhysics until the user answers."""
    return (
        args.share_command in _LOADING
        and isinstance(result, dict)
        and result.get("ok") is False
        and result.get("database_modified") is True
    )


def _answered_to_load(result: Mapping[str, Any]) -> bool:
    """Put the question under the warning the refusal carries, where stdin is a
    terminal, and answer whether the user said to load it; say how to answer in
    advance where no question can be put."""
    errors = result.get("errors") or []
    for error in errors:
        if isinstance(error, Mapping) and isinstance(error.get("message"), str):
            print(error["message"], file=sys.stderr)
    if not sys.stdin.isatty():
        print(_LOAD_MODIFIED_HINT, file=sys.stderr)
        return False
    print(_LOAD_MODIFIED_QUESTION, end="", file=sys.stderr, flush=True)
    answer = sys.stdin.readline()
    return answer.strip().lower() in {"y", "yes"}


def _progress_origin(args: argparse.Namespace) -> str | None:
    """The origin whose progress snapshot an operation command reports under.

    A Diff's is its first checkpoint side's, and a restore's the origin its
    folder holds; None where there is none to read.
    """
    cmd = args.share_command
    if cmd == "diff":
        for selection in (args.left, args.right):
            origin_id, separator, _ = str(selection).partition(":")
            if separator:
                return origin_id
        return None
    if cmd == "restore":
        from .errors import OpenPhysicsError
        from .sharing.origin import OriginStore

        try:
            return OriginStore(Path(_folder(args))).identity().origin_id
        except (_Refusal, OSError, OpenPhysicsError):
            return None
    return getattr(args, "origin", None)


@contextmanager
def _printing_stages(
    endpoint: DaemonEndpoint, origin_id: str | None, request_id: str | None
) -> Iterator[None]:
    """While the block runs, print each stage this request's operation enters.

    A thread polls the origin's progress snapshot every `_POLL_SECONDS` and
    prints a line to stderr when the stage, or what it names, changes; a
    snapshot of another client's operation is not this request's. A poll that
    fails or times out is skipped. Nothing runs without an origin to poll.
    """
    if origin_id is None or request_id is None:
        yield
        return
    stop = threading.Event()

    def poll() -> None:
        shown: tuple[Any, Any] | None = None
        while not stop.wait(_POLL_SECONDS):
            try:
                snapshot = request(
                    endpoint,
                    "GET",
                    f"/sharing/origins/{origin_id}/progress",
                    timeout=_POLL_TIMEOUT_SECONDS,
                )
            except (
                DaemonHTTPError,
                DaemonUnavailableError,
                OSError,
                ValueError,
                http.client.HTTPException,
            ):
                continue
            if (
                not isinstance(snapshot, dict)
                or not snapshot.get("active")
                or snapshot.get("client_request_id") != request_id
            ):
                continue
            key = (snapshot.get("stage"), snapshot.get("detail"))
            if key != shown and not stop.is_set():
                shown = key
                print(_stage_line(snapshot), file=sys.stderr, flush=True)

    poller = threading.Thread(target=poll, name="share-progress", daemon=True)
    poller.start()
    try:
        yield
    finally:
        stop.set()
        poller.join(timeout=_POLL_TIMEOUT_SECONDS + 1.0)


def _choices(args: argparse.Namespace) -> dict[str, str]:
    """The answers given on the command line, over those in a choices file.

    A choices file is one JSON object mapping choice ids to answers, each a
    string; any other file is refused rather than sent.
    """
    answers: dict[str, str] = {}
    if args.choices_file:
        try:
            loaded = json.loads(Path(args.choices_file).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise _Refusal(f"Could not read the choices file {args.choices_file}: {exc}") from exc
        if not isinstance(loaded, dict) or not all(
            isinstance(answer, str) for answer in loaded.values()
        ):
            raise _Refusal(
                f"The choices file {args.choices_file} must hold one JSON object of "
                "choice ids to answers, each a string."
            )
        answers.update(loaded)
    answers.update({choice_id: answer for choice_id, answer in args.choices})
    return answers


def _folder(args: argparse.Namespace) -> str:
    """The absolute path ``--folder`` names, as the daemon takes it."""
    folder = expand_user(args.folder)
    if str(folder).startswith("~"):
        raise _Refusal(f"Could not resolve the folder {args.folder!r}: Could not determine home directory.")
    try:
        return str(folder.resolve())
    except (OSError, RuntimeError) as exc:
        raise _Refusal(f"Could not resolve the folder {args.folder!r}: {exc}") from exc


def _route(args: argparse.Namespace):
    cmd = args.share_command
    origin = getattr(args, "origin", None)
    if cmd == "origins":
        return "GET", "/sharing/origins", None, None, formatting.format_share_list_origins
    if cmd == "checkpoints":
        return (
            "GET",
            f"/sharing/origins/{origin}/checkpoints",
            None,
            None,
            formatting.format_share_list_checkpoints,
        )
    if cmd == "checkpoint":
        return (
            "GET",
            f"/sharing/origins/{origin}/checkpoints/{args.checkpoint}",
            None,
            None,
            formatting.format_share_get_checkpoint,
        )
    if cmd == "unit":
        return (
            "GET",
            f"/sharing/origins/{origin}/checkpoints/{args.checkpoint}/unit",
            None,
            {"family": args.family, "id": args.unit_id},
            formatting.format_share_inspect,
        )
    if cmd == "draft":
        return "GET", f"/sharing/origins/{origin}/draft", None, None, formatting.format_share_draft
    if cmd == "progress":
        return (
            "GET",
            f"/sharing/origins/{origin}/progress",
            None,
            None,
            formatting.format_share_progress,
        )
    if cmd == "diff":
        return (
            "GET",
            "/sharing/diff",
            None,
            {"left": args.left, "right": args.right},
            formatting.format_share_diff,
        )
    if cmd == "create":
        body = {
            "folder": _folder(args),
            "label": args.label,
            "audience": args.audience,
        }
        return "POST", "/sharing/origins/create", body, None, formatting.format_share_origin
    if cmd == "attach":
        body = {"folder": _folder(args)}
        return "POST", "/sharing/origins/attach", body, None, formatting.format_share_origin
    if cmd == "detach":
        return (
            "POST",
            f"/sharing/origins/{origin}/detach",
            None,
            None,
            formatting.format_share_detach,
        )
    if cmd == "scope":
        return (
            "POST",
            f"/sharing/origins/{origin}/scope",
            {"scope": list(args.keys)},
            None,
            formatting.format_share_scope,
        )
    if cmd == "note":
        return (
            "POST",
            f"/sharing/origins/{origin}/checkpoints/{args.checkpoint}/note",
            {"collaborator_name": args.collaborator_name, **_note(args)},
            None,
            formatting.format_share_note,
        )
    if cmd == "pull-preview":
        body = {"checkpoint": args.checkpoint, "revisit": args.revisit, **_trust(args)}
        return (
            "POST",
            f"/sharing/origins/{origin}/pull/preview",
            body,
            None,
            formatting.format_share_preview,
        )
    if cmd == "move-base-preview":
        return (
            "POST",
            f"/sharing/origins/{origin}/move-base/preview",
            {"checkpoint": args.checkpoint, **_trust(args)},
            None,
            formatting.format_share_preview,
        )
    if cmd == "pull":
        body = {"preview_id": args.preview_id, "choices": _choices(args), **_load(args)}
        return "POST", f"/sharing/origins/{origin}/pull", body, None, formatting.format_share_apply
    if cmd == "move-base":
        body = {"preview_id": args.preview_id, "choices": _choices(args), **_load(args)}
        return (
            "POST",
            f"/sharing/origins/{origin}/move-base",
            body,
            None,
            partial(formatting.format_share_apply, move_base=True),
        )
    if cmd == "push-preview":
        body: dict[str, Any] = {"collaborator_name": args.collaborator_name, **_note(args)}
        if args.scope is not None:
            body["scope"] = list(args.scope)
        return (
            "POST",
            f"/sharing/origins/{origin}/push/preview",
            body,
            None,
            formatting.format_share_push_preview,
        )
    if cmd == "push":
        return (
            "POST",
            f"/sharing/origins/{origin}/push",
            {"attempt_id": args.attempt_id},
            None,
            formatting.format_share_push,
        )
    if cmd == "restore":
        body = {"folder": _folder(args), "checkpoint": args.checkpoint, **_load(args)}
        return (
            "POST",
            "/sharing/restore-workspace",
            body,
            None,
            formatting.format_share_restore,
        )
    raise AssertionError(f"unhandled share command: {cmd}")

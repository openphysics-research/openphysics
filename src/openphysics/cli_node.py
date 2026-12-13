"""Layer-2 ``openphysics node`` group — human graph writes.

The inspector's human action buttons as CLI verbs: flag/unflag, lock/unlock,
rename, judge, delete, annotate. Structured content writes (create/update a
node, batch, prenode, draft resolution) take a JSON ``--body`` — node content is
verbose enough that a JSON body beats a wall of flags, while staying a scoped,
rendered command rather than raw ``call``.
"""

from __future__ import annotations

import argparse
import functools
import json
import sys
from typing import Any, Callable

from . import formatting
from .cli_client import (
    DaemonHTTPError,
    DaemonUnavailableError,
    daemon_endpoint,
    render_result,
    request,
    resolve_project_root,
)


def add_parser(subparsers: Any) -> None:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--project-root", dest="node_project_root", default=None, help="Workspace root."
    )
    common.add_argument("--json", action="store_true", dest="json_output")

    parser = subparsers.add_parser("node", help="Human graph writes (flag, lock, rename, ...).")
    sub = parser.add_subparsers(dest="node_command", required=True)

    p_flag = sub.add_parser("flag", parents=[common], help="Flag a node.")
    p_flag.add_argument("label")
    p_flag.add_argument("--reason", required=True)

    p_unflag = sub.add_parser("unflag", parents=[common], help="Clear a node's own flag.")
    p_unflag.add_argument("label")
    p_unflag.add_argument("--flag-token", help="Clear only the concern named by this token.")

    for verb, helptext in (
        ("lock", "Lock a node."),
        ("unlock", "Unlock a node."),
    ):
        p = sub.add_parser(verb, parents=[common], help=helptext)
        p.add_argument("label")

    # The delete command's help.
    p_delete = sub.add_parser("delete", parents=[common], help="Delete a node; --repair where other nodes depend on it.")
    p_delete.add_argument("label")
    p_delete.add_argument(
        "--repair",
        action="store_true",
        # The --repair option's help.
        help="Remove the node from each dependent; a graph node among them loses its review pass and is flagged.",
    )

    p_judge = sub.add_parser(
        "judge",
        parents=[common],
        help="Record a review verdict; the system derives pass/flag from the review threshold.",
    )
    p_judge.add_argument("label")
    p_judge.add_argument(
        "--verdict",
        required=True,
        choices=["FATAL", "SERIOUS", "WARNING", "MINOR", "NOISSUE"],
    )
    p_judge.add_argument("--feedback", required=True)

    p_rename = sub.add_parser("rename", parents=[common], help="Rename a node.")
    p_rename.add_argument("label")
    p_rename.add_argument("new_label")

    p_annotate = sub.add_parser("annotate", parents=[common], help="Add an annotation.")
    p_annotate.add_argument("label")
    p_annotate.add_argument("content")

    p_create = sub.add_parser("create", parents=[common], help="Create/update a stable node from JSON.")
    p_create.add_argument("--body", required=True, help="JSON node spec.")

    p_prenode = sub.add_parser("prenode", parents=[common], help="Create/update a prenode from JSON.")
    p_prenode.add_argument("--body", required=True, help="JSON prenode spec.")

    p_resolve = sub.add_parser("resolve", parents=[common], help="Finalize a draft resolution.")
    p_resolve.add_argument("draft_handle")
    p_resolve.add_argument("--body", default="{}", help="JSON resolution payload.")


def run(args: argparse.Namespace) -> int:
    try:
        method, path, body, formatter = _route(args)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    try:
        with daemon_endpoint(resolve_project_root(args, "node_project_root")) as endpoint:
            result = request(endpoint, method, path, body=body)
    except DaemonUnavailableError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except DaemonHTTPError as exc:
        print(f"HTTP {exc.status}: {exc.detail}", file=sys.stderr)
        return 1
    return render_result(result, formatter=formatter, as_json=args.json_output)


def _json_body(raw: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"--body is not valid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError("--body must be a JSON object.")
    return value


def _write(verb: str) -> Callable:
    # The daemon node-write endpoints return the serialized NodeWriteResult dict;
    # the human formatter takes a verb. (The agent format_* writers take the
    # NodeWriteResult dataclass — not usable on the daemon's JSON.)
    return functools.partial(formatting.format_node_write_human, verb=verb)


def _route(args: argparse.Namespace) -> tuple[str, str, Any, Callable | None]:
    cmd = args.node_command
    if cmd == "flag":
        return "POST", f"/node/{args.label}/flag", {"reason": args.reason}, _write("Flagged")
    if cmd == "unflag":
        body = {"flag_token": args.flag_token} if args.flag_token is not None else {}
        return "POST", f"/node/{args.label}/unflag", body, _write("Unflagged")
    if cmd == "lock":
        return "POST", f"/node/{args.label}/lock", None, _write("Locked")
    if cmd == "unlock":
        return "POST", f"/node/{args.label}/unlock", None, _write("Unlocked")
    if cmd == "judge":
        return (
            "POST",
            f"/node/{args.label}/judge",
            {"verdict": args.verdict, "feedback": args.feedback},
            _write("Judged"),
        )
    if cmd == "delete":
        body = {"repair": True} if args.repair else {}
        return "POST", f"/node/{args.label}/delete", body, formatting.format_delete_node_human
    if cmd == "rename":
        return "POST", f"/node/{args.label}/rename", {"new_label": args.new_label}, _write("Renamed to")
    if cmd == "annotate":
        return "POST", f"/node/{args.label}/annotate", {"content": args.content}, formatting.format_annotation_write_human
    if cmd == "create":
        return "POST", "/node", _json_body(args.body), _write("Wrote")
    if cmd == "prenode":
        return "POST", "/prenode-node", _json_body(args.body), _write("Wrote prenode")
    if cmd == "resolve":
        return "POST", f"/draft/{args.draft_handle}/resolution", _json_body(args.body), _write("Resolved draft")
    raise AssertionError(f"unhandled node command: {cmd}")

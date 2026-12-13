"""Layer-2 ``openphysics target`` command group.

Ergonomic sugar over the daemon ``/target*`` routes: human-readable rendering via
the dual-use ``formatting`` corpus, ``--json`` for raw output. ``create`` is the
human-only vetted path (agents ``propose`` through the draft gate); the daemon
``POST /target/create`` endpoint backs it. It lands the target ``draft`` like the
dashboard's **+ Add target**; ``--ready`` asks for a dispatchable one, which the
endpoint refuses without a deliverable.
"""

from __future__ import annotations

import argparse
import re
import sys
from typing import Any

from . import formatting
from .cli_client import (
    DaemonHTTPError,
    DaemonUnavailableError,
    daemon_endpoint,
    render_result,
    request,
    resolve_project_root,
)

# Internal target id shape; anything else in an id-or-label positional is a label.
_TARGET_ID_RE = re.compile(r"target-[0-9a-f]{16}")


def _label_key(value: str) -> str:
    """Match store/targets._target_label_key: trim, collapse WS, case-fold."""
    return re.sub(r"\s+", " ", value.strip()).casefold()


def add_parser(subparsers: Any) -> None:
    # Common options live on a parent parser so they are accepted *after* the
    # leaf subcommand (``openphysics target list --project-root X``).
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--project-root", dest="target_project_root", default=None, help="Workspace root."
    )
    common.add_argument("--json", action="store_true", dest="json_output")

    parser = subparsers.add_parser("target", help="Inspect and steer workflow targets.")
    sub = parser.add_subparsers(dest="target_command", required=True)

    p_list = sub.add_parser("list", parents=[common], help="List targets.")
    p_list.add_argument("--state")
    p_list.add_argument("--active", action="store_true", default=None)

    p_get = sub.add_parser("get", parents=[common], help="Show one target.")
    p_get.add_argument("id", metavar="TARGET", help="Target id or label.")

    for verb in ("create", "propose"):
        p = sub.add_parser(verb, parents=[common], help=f"{verb.capitalize()} a target.")
        p.add_argument("--label", required=True)
        p.add_argument("--type", default="essential", choices=("essential", "stretch"))
        p.add_argument("--deliverable", action="append", default=[], dest="deliverables")
        p.add_argument(
            "--stage", action="append", default=[], dest="suggested_stages"
        )
        p.add_argument("--dependency", action="append", default=[], dest="dependencies")
        p.add_argument(
            "--one-off", action="append", default=[], dest="one_off_instructions"
        )
        if verb == "create":
            p.add_argument(
                "--ready",
                action="store_true",
                dest="ready",
                help="Create the target ready for dispatch; requires a deliverable.",
            )

    p_update = sub.add_parser("update", parents=[common], help="Patch a target's content fields.")
    p_update.add_argument("id", metavar="TARGET", help="Target id or label.")
    p_update.add_argument("--label")
    p_update.add_argument("--type", choices=("essential", "stretch"))
    p_update.add_argument("--deliverable", action="append", default=None, dest="deliverables")
    p_update.add_argument(
        "--stage", action="append", default=None, dest="suggested_stages"
    )
    p_update.add_argument("--dependency", action="append", default=None, dest="dependencies")
    p_update.add_argument(
        "--one-off", action="append", default=None, dest="one_off_instructions"
    )

    p_trans = sub.add_parser("transition", parents=[common], help="Request a lifecycle transition.")
    p_trans.add_argument("id", metavar="TARGET", help="Target id or label.")
    p_trans.add_argument("to_state", metavar="to_status")
    p_trans.add_argument("--reason")

    p_pending = sub.add_parser(
        "pending-edit",
        parents=[common],
        help="Accept or reject a staged agent edit (accepting restarts the review loop).",
    )
    p_pending.add_argument("id", metavar="TARGET", help="Target id or label.")
    p_pending.add_argument("decision", choices=("accept", "reject"))

    p_active = sub.add_parser("active", parents=[common], help="Set the dashboard active flag.")
    p_active.add_argument("id", metavar="TARGET", help="Target id or label.")
    p_active.add_argument("value", choices=("true", "false"))

    p_delete = sub.add_parser("delete", parents=[common], help="Delete a target.")
    p_delete.add_argument("id", metavar="TARGET", help="Target id or label.")

    p_complete = sub.add_parser(
        "complete",
        parents=[common],
        help="Mark a target completed (human-only; bypasses the completion gates).",
    )
    p_complete.add_argument("id", metavar="TARGET", help="Target id or label.")
    p_complete.add_argument("--reason")

    p_accept_blocked = sub.add_parser(
        "accept-blocked",
        parents=[common],
        help=(
            "Accept a blocked target's result as complete "
            "(human-only; no revision bump)."
        ),
    )
    p_accept_blocked.add_argument("id", metavar="TARGET", help="Target id or label.")
    p_accept_blocked.add_argument("reason", help="Why the blocker is acceptable.")

    p_bless = sub.add_parser("bless-dispatch", parents=[common],
                             help="Allow the dispatch named by an attention item.")
    p_bless.add_argument("id", metavar="TARGET", help="Target id or label.")
    p_bless.add_argument("refusal_id")

    p_resume = sub.add_parser(
        "resume",
        parents=[common],
        help=(
            "Resume a blocked or completed target on the same revision "
            "(human-only; no bump)."
        ),
    )
    p_resume.add_argument("id", metavar="TARGET", help="Target id or label.")
    p_resume.add_argument("reason", help="What the resume answers.")


def run(args: argparse.Namespace) -> int:
    root = resolve_project_root(args, "target_project_root")
    try:
        with daemon_endpoint(root) as endpoint:
            _resolve_ref_arg(args, endpoint)
            _read_edit_token(args, endpoint)
            method, path, body, query, formatter = _route(args)
            result = request(endpoint, method, path, body=body, query=query)
    except DaemonUnavailableError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except LookupError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except DaemonHTTPError as exc:
        print(f"HTTP {exc.status}: {exc.detail}", file=sys.stderr)
        return 1
    return render_result(result, formatter=formatter, as_json=args.json_output)


def _resolve_ref_arg(args: argparse.Namespace, endpoint: Any) -> None:
    """Resolve an id-or-label ``id`` positional to an internal target id.

    Targets are referenced by label; ids are internal. A ``target-<hex>`` value
    is used verbatim, anything else is matched (case/spacing-insensitively)
    against the target list fetched over the daemon HTTP API — keeping label
    resolution server-adjacent without threading a label through the URL path."""
    ref = getattr(args, "id", None)
    if ref is None or _TARGET_ID_RE.fullmatch(ref):
        return
    rows = request(endpoint, "GET", "/targets", body=None, query=None)
    key = _label_key(ref)
    matches = [r for r in rows if _label_key(str(r.get("label", ""))) == key]
    if not matches:
        raise LookupError(f"No target with label {ref!r}.")
    args.id = matches[0]["id"]


def _read_edit_token(args: argparse.Namespace, endpoint: Any) -> None:
    """Before ``pending-edit accept``, read the target and keep the
    ``edit_token`` of the staged edit it holds, which the accept then carries:
    an edit staged again between the read and the post is refused rather than
    accepted in the place of the one read. With nothing staged the accept
    carries none, and the engine's own answer says so. A reject reads nothing
    and discards what is staged."""
    args.edit_token = None
    if getattr(args, "target_command", None) != "pending-edit" or args.decision != "accept":
        return
    row = request(endpoint, "GET", f"/target/{args.id}", body=None, query=None)
    pending = row.get("pending_edit") if isinstance(row, dict) else None
    token = pending.get("edit_token") if isinstance(pending, dict) else None
    if isinstance(token, str):
        args.edit_token = token


def _content_body(args: argparse.Namespace, *, partial: bool) -> dict[str, Any]:
    """Assemble a create/propose (full) or update (partial) content body.

    For ``update`` (partial), only fields the user passed are included — argparse
    defaults them to ``None`` so an omitted list field is not sent as ``[]``
    (which would clear the collection).
    """
    fields = (
        "label",
        "type",
        "deliverables",
        "suggested_stages",
        "dependencies",
        "one_off_instructions",
    )
    body: dict[str, Any] = {}
    for field in fields:
        value = getattr(args, field, None)
        if partial:
            if value is not None:
                body[field] = value
        else:
            body[field] = value
    return body


def _route(args: argparse.Namespace):
    cmd = args.target_command
    if cmd == "list":
        query: dict[str, Any] = {}
        if args.state:
            query["state"] = args.state
        if args.active:
            query["active"] = "true"
        return "GET", "/targets", None, query or None, formatting.format_target_list
    if cmd == "get":
        return "GET", f"/target/{args.id}", None, None, formatting.format_target_get_target
    if cmd == "create":
        body = _content_body(args, partial=False)
        body["state"] = "ready" if getattr(args, "ready", False) else "draft"
        return "POST", "/target/create", body, None, formatting.format_target_create
    if cmd == "propose":
        return "POST", "/target/propose", _content_body(args, partial=False), None, formatting.format_target_propose
    if cmd == "update":
        return "POST", f"/target/{args.id}/update", _content_body(args, partial=True), None, formatting.format_target_update_target
    if cmd == "transition":
        body = {"to_state": args.to_state}
        if args.reason:
            body["reason"] = args.reason
        return "POST", f"/target/{args.id}/transition", body, None, formatting.format_target_transition
    if cmd == "pending-edit":
        body = {"accept": args.decision == "accept"}
        if getattr(args, "edit_token", None) is not None:
            body["edit_token"] = args.edit_token
        return "POST", f"/target/{args.id}/pending-edit", body, None, formatting.format_target_pending_edit
    if cmd == "active":
        return "POST", f"/target/{args.id}/active", {"active": args.value == "true"}, None, formatting.format_target_active
    if cmd == "delete":
        return "POST", f"/target/{args.id}/delete", {}, None, formatting.format_target_delete
    if cmd == "complete":
        body = {"reason": args.reason} if args.reason else {}
        return (
            "POST",
            f"/target/{args.id}/complete",
            body,
            None,
            formatting.format_target_transition,
        )
    if cmd == "accept-blocked":
        return (
            "POST",
            f"/target/{args.id}/accept-blocked",
            {"reason": args.reason},
            None,
            formatting.format_target_transition,
        )
    if cmd == "bless-dispatch":
        return "POST", f"/target/{args.id}/bless-dispatch", {"refusal_id": args.refusal_id}, None, None
    if cmd == "resume":
        return (
            "POST",
            f"/target/{args.id}/resume",
            {"reason": args.reason},
            None,
            formatting.format_target_transition,
        )
    raise AssertionError(f"unhandled target command: {cmd}")

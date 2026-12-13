"""Layer-2 ``openphysics status`` observability group.

The dashboard's read surface for a headless human: workflow status, readiness,
the change-log/activity pulse, the attention inbox, sessions, communications,
and the capability reports. The workflow reads render through the
``both`` workflow formatters; the rest print the daemon JSON.
"""

from __future__ import annotations

import argparse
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
    stream_events,
)

# SSE frames that are not state changes — never trigger a re-render.
_WATCH_IGNORE: frozenset[str] = frozenset({"hello", "heartbeat"})

# Per-read channel hints: the events most specific to each watchable read. A read
# re-renders on its own channels OR the coarse `state_changed` fallback. `show`
# spans the whole dashboard, so it re-renders on any non-keepalive event. Names
# are the events the daemon actually emits (see `daemon.py` `_sse(...)`), not the
# full documented taxonomy — several taxonomy names have no emitter yet.
_WATCH_CHANNELS: dict[str, frozenset[str]] = {
    "attention": frozenset({"attention_changed", "nodes_changed", "targets_changed", "guidance_changed"}),
    "changes": frozenset({"changes_changed", "nodes_changed", "targets_changed", "guidance_changed"}),
    "sessions": frozenset({"liveness_changed"}),
}


def add_parser(subparsers: Any) -> None:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--project-root", dest="status_project_root", default=None, help="Workspace root."
    )
    common.add_argument("--json", action="store_true", dest="json_output")

    parser = subparsers.add_parser(
        "dashboard", help="Workflow status and observability reads (the dashboard surface)."
    )
    sub = parser.add_subparsers(dest="status_command", required=True)

    # The watchable live reads accept --watch (re-render on the relevant SSE event).
    watch = argparse.ArgumentParser(add_help=False)
    watch.add_argument(
        "--watch", action="store_true", help="Re-render live on daemon state changes (Ctrl-C to stop)."
    )

    p_show = sub.add_parser("show", parents=[common, watch], help="The curated workflow dashboard.")
    p_show.add_argument("--scope", default=None)

    sub.add_parser("readiness", parents=[common], help="Provider/capability readiness.")

    p_changes = sub.add_parser("changes", parents=[common, watch], help="The change-log / activity pulse.")
    p_changes.add_argument("--limit", type=int, default=100)
    p_changes.add_argument("--operations", default=None)
    p_changes.add_argument("--actors", default=None)
    p_changes.add_argument("--target-kinds", dest="target_kinds", default=None)

    sub.add_parser("attention", parents=[common, watch], help="The attention inbox.")
    sub.add_parser("sessions", parents=[common, watch], help="Observed provider sessions.")
    sub.add_parser("capabilities", parents=[common], help="Capability reports.")
    sub.add_parser("provider-capabilities", parents=[common], help="Provider capabilities.")

    p_comm = sub.add_parser("communications", parents=[common], help="Briefs/reports search.")
    p_comm.add_argument("--target-id", dest="target_id", default=None)
    p_comm.add_argument("--role-set", dest="role_set", default=None)
    p_comm.add_argument("--kind", choices=("brief", "report"), default=None)
    p_comm.add_argument("--limit", type=int, default=50)


def _render(result: Any, args: argparse.Namespace, formatter: Callable | None) -> None:
    # render_result flushes stdout, so a watch loop's renders appear immediately
    # even through a block-buffered pipe/file. (These are reads — the exit-code
    # return value is unused here.)
    render_result(result, formatter=formatter, as_json=args.json_output)


def run(args: argparse.Namespace) -> int:
    path, query, formatter = _route(args)
    watch = getattr(args, "watch", False)
    try:
        with daemon_endpoint(resolve_project_root(args, "status_project_root")) as endpoint:
            _render(request(endpoint, "GET", path, query=query), args, formatter)
            if not watch:
                return 0
            # `show` spans the whole dashboard → re-render on any non-keepalive
            # event; the narrower reads use their channel hints (+ state_changed).
            channels = _WATCH_CHANNELS.get(args.status_command)
            print("— watching for updates (Ctrl-C to stop) —", file=sys.stderr)
            try:
                for event in stream_events(endpoint):
                    if event in _WATCH_IGNORE:
                        continue
                    if channels is None or event in channels or event == "state_changed":
                        _render(request(endpoint, "GET", path, query=query), args, formatter)
            except KeyboardInterrupt:
                return 0
    except DaemonUnavailableError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except DaemonHTTPError as exc:
        print(f"HTTP {exc.status}: {exc.detail}", file=sys.stderr)
        return 1
    return 0


def _route(args: argparse.Namespace) -> tuple[str, dict[str, Any] | None, Callable | None]:
    cmd = args.status_command
    if cmd == "show":
        query = {"scope": args.scope} if args.scope else None
        return "/workflow-status", query, formatting.format_workflow_get_status
    if cmd == "readiness":
        return "/readiness", None, formatting.format_workflow_get_readiness
    if cmd == "changes":
        query = {
            "limit": args.limit,
            "operations": args.operations,
            "actors": args.actors,
            "target_kinds": args.target_kinds,
        }
        return "/changes", query, formatting.format_workflow_get_changes
    if cmd == "attention":
        return "/attention", None, None
    if cmd == "sessions":
        return "/sessions", None, None
    if cmd == "capabilities":
        return "/capabilities", None, None
    if cmd == "provider-capabilities":
        return "/provider/capabilities", None, None
    if cmd == "communications":
        query = {
            "target_id": args.target_id,
            "role_set": args.role_set,
            "kind": args.kind,
            "limit": args.limit,
        }
        return "/communications", query, None
    raise AssertionError(f"unhandled status command: {cmd}")

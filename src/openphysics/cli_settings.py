"""Layer-2 ``openphysics settings`` command group.

Read and write project settings headlessly. Reads (`get`, `get-resolved`) print
the config; writes cover the scalar toggles plus the generic scoped
`patch`/`reset`. `patch` takes a JSON value: a setting's, a mapping for a group of
settings, which writes the settings it names, or the `staff` member patch.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from .cli_client import (
    DaemonHTTPError,
    DaemonUnavailableError,
    daemon_endpoint,
    render_result,
    request,
    resolve_project_root,
)


def _bool(value: str) -> bool:
    return value == "true"


def add_parser(subparsers: Any) -> None:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--project-root", dest="settings_project_root", default=None, help="Workspace root."
    )
    common.add_argument("--json", action="store_true", dest="json_output")

    parser = subparsers.add_parser("settings", help="Read and write project settings.")
    sub = parser.add_subparsers(dest="settings_command", required=True)

    sub.add_parser("get", parents=[common], help="Print the project config.")
    sub.add_parser(
        "get-resolved",
        parents=[common],
        help="Print the effective config + cascade layers + provenance.",
    )

    p_patch = sub.add_parser("patch", parents=[common], help="Write a setting or a group of settings.")
    p_patch.add_argument("path", help="Dotted config path, e.g. workflow.max_rounds.")
    p_patch.add_argument("value", help="JSON value (falls back to a string).")
    p_patch.add_argument("--scope", choices=("user", "project"), default="project")

    p_reset = sub.add_parser(
        "reset", parents=[common],
        help="Clear overrides for a setting or a group of settings at a scope.",
    )
    p_reset.add_argument("path")
    p_reset.add_argument("--scope", choices=("user", "project"), default="project")

    for toggle in ("flag-repair-mode", "agent-flag-clearing", "labels-locked"):
        p = sub.add_parser(toggle, parents=[common], help=f"Set {toggle}.")
        p.add_argument("value", choices=("true", "false"))

    p_provider = sub.add_parser("provider", parents=[common], help="Set the active provider.")
    p_provider.add_argument("provider")


def run(args: argparse.Namespace) -> int:
    try:
        with daemon_endpoint(resolve_project_root(args, "settings_project_root")) as endpoint:
            method, path, body = _route(args)
            result = request(endpoint, method, path, body=body)
    except DaemonUnavailableError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except DaemonHTTPError as exc:
        print(f"HTTP {exc.status}: {exc.detail}", file=sys.stderr)
        return 1
    # Settings have no compact human rendering distinct from the structured
    # config itself — indented JSON is the readable form.
    return render_result(result, as_json=True)


def _parse_value(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def _route(args: argparse.Namespace):
    cmd = args.settings_command
    if cmd == "get":
        return "GET", "/settings", None
    if cmd == "get-resolved":
        return "GET", "/settings/resolved", None
    if cmd == "patch":
        return "POST", "/settings/patch", {
            "path": args.path,
            "value": _parse_value(args.value),
            "scope": args.scope,
        }
    if cmd == "reset":
        return "POST", "/settings/reset", {"path": args.path, "scope": args.scope}
    if cmd == "flag-repair-mode":
        return "POST", "/settings/flag-repair-mode", {"enabled": _bool(args.value)}
    if cmd == "agent-flag-clearing":
        return "POST", "/settings/agent-flag-clearing", {"enabled": _bool(args.value)}
    if cmd == "labels-locked":
        return "POST", "/settings/labels-locked", {"enabled": _bool(args.value)}
    if cmd == "provider":
        return "POST", "/settings/provider", {"provider": args.provider}
    raise AssertionError(f"unhandled settings command: {cmd}")

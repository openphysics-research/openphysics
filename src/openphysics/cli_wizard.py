"""``openphysics project`` — the headless project-setup command group.

Bootstrap (Step 1 + init) is ``openphysics init``. This group covers the rest a
headless user needs: reading bootstrap state, Finish Setup, and validating a
payload without writing. Step-2 field *values* are ordinary settings — write them
with ``openphysics settings`` (or ``call``), not here.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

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
        "--project-root", dest="project_project_root", default=None, help="Workspace root."
    )
    common.add_argument("--json", action="store_true", dest="json_output")

    parser = subparsers.add_parser("project", help="Project setup: bootstrap state, Finish Setup, payload validation.")
    sub = parser.add_subparsers(dest="project_command", required=True)

    sub.add_parser("state", parents=[common], help="Read bootstrap state (wizard_active + onboarded material).")

    p_commit = sub.add_parser("commit", parents=[common], help="Commit Step-2 fields from a JSON file.")
    p_commit.add_argument("--file", required=True, help="JSON Step-2 payload.")

    p_validate = sub.add_parser("validate", parents=[common], help="Validate a wizard payload (no write).")
    p_validate.add_argument("--file", required=True, help="JSON wizard payload.")


def run(args: argparse.Namespace) -> int:
    try:
        method, path, body = _route(args)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    try:
        with daemon_endpoint(resolve_project_root(args, "project_project_root")) as endpoint:
            result = request(endpoint, method, path, body=body)
    except DaemonUnavailableError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except DaemonHTTPError as exc:
        print(f"HTTP {exc.status}: {exc.detail}", file=sys.stderr)
        return 1
    return render_result(result, as_json=args.json_output)


def _read_text_file(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"Could not read {path}: {exc}") from exc


def _read_json_file(path: str) -> Any:
    try:
        return json.loads(_read_text_file(path))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Could not read {path}: {exc}") from exc


def _route(args: argparse.Namespace) -> tuple[str, str, Any]:
    cmd = args.project_command
    if cmd == "state":
        return "GET", "/project/wizard-state", None
    if cmd == "commit":
        return "POST", "/project/wizard-step2/commit", _read_json_file(args.file)
    if cmd == "validate":
        return "POST", "/project/wizard", _read_json_file(args.file)
    raise AssertionError(f"unhandled project command: {cmd}")

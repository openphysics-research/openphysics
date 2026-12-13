"""The daemon's two command lines, shared by startup and process inspection."""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path


def add_global_arguments(parser: argparse.ArgumentParser, version: str) -> None:
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {version}",
    )
    parser.add_argument("--project-root", help="OpenPhysics project root. Defaults to the current project.")


def _add_serving_arguments(parser: argparse.ArgumentParser, root_dest: str) -> None:
    parser.add_argument("--project-root", dest=root_dest)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--idle-timeout-seconds", type=float, default=900.0)
    parser.add_argument("--lock-check-interval-seconds", type=float, default=2.0)
    parser.add_argument("--log-level", default="warning")


def add_daemon_command(subparsers) -> None:
    daemon_parser = subparsers.add_parser("daemon", help="Run the per-project daemon.")
    daemon_sub = daemon_parser.add_subparsers(dest="daemon_command")
    _add_serving_arguments(daemon_parser, "daemon_project_root")
    daemon_stop = daemon_sub.add_parser(
        "stop", help="Stop the running daemon and wait until it has finished."
    )
    daemon_stop.add_argument(
        "--project-root", dest="stop_project_root", default=".", help="Workspace root."
    )
    daemon_stop.add_argument(
        "--no-wait",
        dest="no_wait",
        action="store_true",
        help="Return as soon as the daemon accepts the request.",
    )


def module_parser(parser_type=argparse.ArgumentParser) -> argparse.ArgumentParser:
    parser = parser_type(description="Run the OpenPhysics per-project daemon.")
    _add_serving_arguments(parser, "project_root")
    parser.add_argument(
        "--selfcheck",
        action="store_true",
        help="Verify the installed backend serves its bundled resources, "
        "print a JSON version report, and exit (no port, no lockfile).",
    )
    parser.add_argument(
        "--authoring-check",
        action="store_true",
        help="Report user edits to the installed backend's bundled skill-source "
        "and schemas as JSON, and exit (no port, no lockfile).",
    )
    parser.add_argument(
        "--authoring-backup",
        metavar="DIR",
        help="Copy the user-edited bundled skill-source/schemas into DIR "
        "(before an override update), print JSON, and exit.",
    )
    parser.add_argument(
        "--authoring-restore",
        metavar="DIR",
        help="Copy a backup directory's skill-source/schemas back into the "
        "installed package (after an override update), print JSON, and exit.",
    )
    parser.add_argument(
        "--migrate",
        action="store_true",
        help="Bring the project's database to this build's schema version, and "
        "exit (no port, no daemon.json).",
    )
    return parser


class _NotServing(ValueError):
    pass


class _InspectionParser(argparse.ArgumentParser):
    """Help, version and syntax errors terminate parsing without writing to a stream."""

    def _print_message(self, message, file=None):
        pass

    def exit(self, status=0, message=None):
        raise _NotServing

    def error(self, message):
        raise _NotServing


def _launch_target(argv: list[str], executable: str) -> tuple[str, list[str]]:
    """Read the interpreter's execution target before considering its arguments."""
    if not argv:
        raise _NotServing
    console_names = {"openphysics", "openphysics.exe"}
    image = os.path.normcase(Path(executable).name)
    if image in console_names:
        return "cli", argv[1:]
    if not re.fullmatch(r"(?:pythonw?|pypy)(?:\d+(?:\.\d+)*)?t?(?:\.exe)?", image):
        if not os.path.samefile(executable, sys.executable):
            raise _NotServing
    # Some console launchers retain their script's name as argv[0].
    if os.path.normcase(Path(argv[0]).name) in console_names:
        return "cli", argv[1:]
    args = iter(argv[1:])
    for arg in args:
        if arg == "--":
            arg = next(args, "")
        elif arg.startswith("-") and arg != "-":
            if arg == "--check-hash-based-pycs":
                next(args, None)
                continue
            # The first -c, -m or script ends interpreter option processing.
            for index, flag in enumerate(arg[1:], 2):
                if flag in "WXm":
                    value = arg[index:] or next(args, "")
                    if flag == "m":
                        if value not in {"openphysics.daemon", "openphysics.cli"}:
                            raise _NotServing
                        return value.split(".")[1], list(args)
                    break
                if flag not in "bBdEiIOPqRsSuvx":
                    raise _NotServing
            continue
        if os.path.normcase(Path(arg).name) in console_names:
            return "cli", list(args)
        break
    raise _NotServing


def serving_project_argument(argv: list[str], executable: str | None = None) -> str | None:
    try:
        if not argv:
            return None
        target, tail = _launch_target(argv, executable or os.path.realpath(argv[0]))
        if target == "daemon":
            args = module_parser(_InspectionParser).parse_args(tail)
            if any((args.migrate, args.selfcheck, args.authoring_check,
                    args.authoring_backup, args.authoring_restore)):
                return None
            return args.project_root
        parser = _InspectionParser(prog="openphysics")
        add_global_arguments(parser, "")
        add_daemon_command(parser.add_subparsers(dest="command"))
        args = parser.parse_args(tail)
        if args.command == "daemon" and args.daemon_command is None:
            return args.daemon_project_root
    except _NotServing:
        pass
    return None

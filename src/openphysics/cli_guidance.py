"""Layer-2 ``openphysics guidance`` command group.

Read the project-guidance entries (rendered) and save the entries of a JSON
file. The realistic headless write is editing the entry list as JSON, so
``replace`` takes a file rather than per-entry flags. ``POST /project-guidance``
names what it changes, so ``replace`` reads the list first and posts, over the
same daemon, the file's entries, the ids of the list the file leaves out as
``delete``, and the file's ids as ``order``.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any
from uuid import uuid4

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
        "--project-root", dest="guidance_project_root", default=None, help="Workspace root."
    )
    common.add_argument("--json", action="store_true", dest="json_output")

    parser = subparsers.add_parser("guidance", help="Read and replace project guidance.")
    sub = parser.add_subparsers(dest="guidance_command", required=True)

    sub.add_parser("get", parents=[common], help="Print the guidance entries.")

    p_replace = sub.add_parser(
        "replace",
        parents=[common],
        # The command's help.
        help=(
            "Save the entries of a JSON file, in the file's order. A field the "
            "file leaves out of an existing entry keeps its value, and an entry "
            "the list holds when the command runs that the file leaves out is "
            "deleted."
        ),
    )
    p_replace.add_argument(
        "--file", required=True, help="Path to a JSON array of guidance entries."
    )


def _entry_id(entry: Any) -> str | None:
    """An entry's id as the engine reads it: trimmed, a blank one none."""
    if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
        return None
    return entry["id"].strip() or None


def _replace_body(entries: list[Any], listed: list[Any]) -> dict[str, Any]:
    """The save that makes the list ``listed`` into the file's ``entries``.

    An entry with no id is given one, and an entry whose id the list lacks is
    given ``enabled`` where it has none; an entry the list holds keeps the
    ``enabled`` it has. An entry that is no mapping, or whose id is no string,
    is posted as it is, for the engine to refuse.
    """
    listed_ids = [entry_id for entry in listed if (entry_id := _entry_id(entry)) is not None]
    held = set(listed_ids)
    sent: list[Any] = []
    for entry in entries:
        if not isinstance(entry, dict):
            sent.append(entry)
            continue
        entry = dict(entry)
        if entry.get("id") is None or (isinstance(entry["id"], str) and not entry["id"].strip()):
            entry["id"] = f"guidance-{uuid4().hex[:16]}"
        entry_id = _entry_id(entry)
        if entry_id is not None and entry_id not in held and entry.get("enabled") is None:
            entry["enabled"] = True
        sent.append(entry)
    named = [entry_id for entry in sent if (entry_id := _entry_id(entry)) is not None]
    kept = set(named)
    return {
        "entries": sent,
        "delete": [entry_id for entry_id in listed_ids if entry_id not in kept],
        "order": named,
    }


def _replace(endpoint: Any, entries: list[Any]) -> Any:
    """Read the list and save the file's entries against it; ``None`` where
    the engine's list does not say it takes a save that names what it changes."""
    listed = request(endpoint, "GET", "/project-guidance")
    if not isinstance(listed, dict) or listed.get("named_saves") is not True:
        return None
    body = _replace_body(entries, list(listed.get("entries") or []))
    return request(endpoint, "POST", "/project-guidance", body=body)


def run(args: argparse.Namespace) -> int:
    entries: list[Any] | None = None
    if args.guidance_command == "replace":
        try:
            entries = json.loads(Path(args.file).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"Could not read entries file: {exc}", file=sys.stderr)
            return 1
        if not isinstance(entries, list):
            print("Entries file must be a JSON array of entries.", file=sys.stderr)
            return 1
        seen: set[str] = set()
        for entry in entries:
            entry_id = _entry_id(entry)
            if entry_id is None:
                continue
            if entry_id in seen:
                # The command's refusal of a file that
                # names one id twice.
                print(f"Entry {entry_id} appears twice in the file.", file=sys.stderr)
                return 1
            seen.add(entry_id)

    try:
        with daemon_endpoint(resolve_project_root(args, "guidance_project_root")) as endpoint:
            if entries is not None:
                result = _replace(endpoint, entries)
                if result is None:
                    # The command against an engine that
                    # does not take this save.
                    print(
                        "This engine is older than the command and cannot take "
                        "this save. Restart the engine, then try again.",
                        file=sys.stderr,
                    )
                    return 1
            else:
                result = request(endpoint, "GET", "/project-guidance")
    except DaemonUnavailableError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except DaemonHTTPError as exc:
        print(f"HTTP {exc.status}: {exc.detail}", file=sys.stderr)
        return 1
    return render_result(
        result,
        formatter=formatting.format_guidance_get_guidance,
        as_json=args.json_output,
    )

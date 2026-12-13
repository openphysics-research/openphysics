"""PostToolUse hook entry point — dual-purpose write logger.

Two behaviors:

1. Always record each written path against the subagent session so a
   subsequent ``comm.write_report`` can backend-fill its ``artifacts`` list.
   One event carries several paths where the harness's file tool can touch
   several files (OpenCode's ``apply_patch`` and ``patch``, whose result names
   them; Codex's ``apply_patch``, whose patch text names them). Each path is
   recorded on its own, so one that fails loses no other.
2. When a written path looks like a Digester paper note
   (``literature/<folder>/<note>.md``) **and** the project config
   ``digester.notes_enabled`` is true, insert a ``paper_notes`` row.
   Unresolved ``<folder>`` writes a daemon-log diagnostic and no row.

A file-tool event whose translator could read no path from it
(``NormalizedEnvelope.unread_reason``) writes that reason as one warning to the
project's log and records nothing.

Hooks must not block the underlying Write — exit 0 always, on arguments or
input it cannot read and whatever a translator raises.

Usage:

    python -P -m openphysics.hooks.log_write --harness claude_code
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from ..common import LITERATURE_NOTE_PATTERN, utc_now
from ..project import ProjectPaths, find_project_root
from ._envelopes import load_translator_or_report


def _resolve_project_root(cwd_hint: str | None) -> Path:
    explicit = os.environ.get("OPENPHYSICS_PROJECT_ROOT")
    if explicit:
        return Path(explicit).resolve()
    start = Path(cwd_hint).resolve() if cwd_hint else None
    return find_project_root(start)


def _digester_notes_enabled(config: dict[str, Any]) -> bool:
    digester = config.get("digester")
    if not isinstance(digester, dict):
        return False
    return bool(digester.get("notes_enabled"))


def _relative_literature_path(file_path: str, project_root: Path) -> str | None:
    path = Path(file_path)
    if path.is_absolute():
        try:
            rel = path.relative_to(project_root)
        except ValueError:
            return None
        return rel.as_posix()
    return Path(file_path).as_posix()


def _lookup_paper_id_by_folder(store: Any, folder: str) -> int | None:
    # Direct connection — there's no list_papers_by_folder helper today.
    with store._connect() as conn:
        row = conn.execute(
            "SELECT paper_id FROM papers WHERE folder = ?",
            (folder,),
        ).fetchone()
    return int(row["paper_id"]) if row is not None else None


def _written_paths(envelope: Any) -> tuple[str, ...]:
    """Every path this event wrote, one or many.

    A harness whose file tool touches one file per call fills ``file_path``
    only; OpenCode's ``apply_patch`` and ``patch`` report a list of touched
    files in the tool result and Codex's ``apply_patch`` names them in its
    patch, and their translators fill ``file_paths``.
    """
    if envelope.file_paths:
        return tuple(envelope.file_paths)
    return (envelope.file_path,) if envelope.file_path else ()


def _insert_paper_note(
    store: Any,
    logger: Any,
    *,
    file_path: str,
    project_root: Path,
    recorded_at: str,
) -> None:
    """Insert the Digester ``paper_notes`` row for one written path, if it is one.

    Called only with ``digester.notes_enabled`` on. A path that is not a paper
    note is silently skipped; a paper-note-shaped path whose folder resolves to
    no paper writes a diagnostic and no row, so the operator can surface the
    malformed path without the underlying write ever being blocked.
    """
    relative_path = _relative_literature_path(file_path, project_root)
    if relative_path is None:
        return
    match = LITERATURE_NOTE_PATTERN.match(relative_path)
    if match is None:
        return

    folder = match.group(1)
    paper_id = _lookup_paper_id_by_folder(store, folder)
    if paper_id is None:
        logger.warning(
            "hook",
            "digester_paper_note_unknown_folder",
            f"Digester paper-note hook saw write to {relative_path!r} "
            f"but no papers.folder matches {folder!r}.",
            context={"file_path": relative_path, "folder": folder},
        )
        return

    store.insert_paper_note(
        paper_id=paper_id,
        author_role="digester",
        file_path=relative_path,
        created_at=recorded_at,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OpenPhysics PostToolUse hook.")
    parser.add_argument("--harness", required=True)
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return 0
    try:
        raw = json.load(sys.stdin) if not sys.stdin.isatty() else {}
    except Exception:
        # Input that is not UTF-8, not JSON, or nested past the interpreter's
        # recursion limit records nothing.
        return 0
    if not isinstance(raw, dict):
        return 0

    translator = load_translator_or_report(args.harness)
    if translator is None:
        return 0
    try:
        envelope = translator.translate(raw)
    except Exception:
        # A translator that cannot read the event records nothing; the tool
        # call it observed has already run.
        return 0
    unread_reason = envelope.unread_reason
    written = _written_paths(envelope) if envelope.subagent_session_id else ()
    if not written and unread_reason is None:
        return 0

    try:
        project_root = _resolve_project_root(envelope.cwd)
        paths = ProjectPaths(project_root)
        if not paths.exists():
            return 0

        from ..store import OpenPhysicsStore
        from ..logging import ProjectLogger

        logger = ProjectLogger(paths, process="hook")
        if unread_reason is not None:
            logger.warning(
                "hook",
                "file_tool_event_unread",
                unread_reason,
                context={"harness": args.harness},
            )
        if not written:
            return 0
        store = OpenPhysicsStore(paths, logger=logger)
        recorded_at = envelope.occurred_at or utc_now()
        notes_enabled = _digester_notes_enabled(paths.load_config())

        for file_path in written:
            try:
                store.record_session_artifact(
                    subagent_session_id=envelope.subagent_session_id,
                    artifact_kind="file",
                    artifact_ref=file_path,
                    recorded_at=recorded_at,
                )
                if notes_enabled:
                    _insert_paper_note(
                        store,
                        logger,
                        file_path=file_path,
                        project_root=project_root,
                        recorded_at=recorded_at,
                    )
            except Exception:
                # One path that cannot be recorded loses no other.
                continue
    except Exception:
        # Hooks must not block the underlying Write.
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

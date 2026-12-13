"""Codex physical rollout storage and bounded logical history.

HistoryPosition.thread_id names an immutable *rollout*, not its owner's
stable thread ID. All byte positions address decoded JSONL, including zstd
files. Only the selected rollout's metadata identifies the observed session.
"""

from __future__ import annotations

import io
import json
import re
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterator


class RolloutHistoryError(ValueError):
    """Persisted history cannot be reconstructed without inventing evidence."""


_NAME = re.compile(r"rollout-(\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d)-([^_]+)(?:_(.+))?\.jsonl$")


def plain_name(path: Path) -> str:
    return path.name.removesuffix(".zst")


def session_thread_id(metadata: dict) -> str | None:
    """The owning thread; older headers may carry only session_id."""
    for key in ("id", "session_id"):
        value = metadata.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def rollout_identity(path: Path) -> tuple[str, str, str] | None:
    match = _NAME.fullmatch(plain_name(path))
    if match is None:
        return None
    timestamp, thread_id, rollout_id = match.groups()
    return timestamp, thread_id, rollout_id or thread_id


def rollout_paths(roots: tuple[Path, ...]) -> list[Path]:
    """Prefer plain during a compression transition, then live over archive."""
    paths: list[Path] = []
    for root in roots:
        if not root.exists():
            continue
        representations: dict[str, Path] = {}
        for path in sorted(root.rglob("*.jsonl*")):
            if path.name.endswith((".jsonl", ".jsonl.zst")):
                key = str(path).removesuffix(".zst")
                previous = representations.get(key)
                if previous is None or path.suffix != ".zst":
                    representations[key] = path
        paths.extend(representations.values())
    return paths


@contextmanager
def open_rollout(path: Path) -> Iterator[BinaryIO]:
    with path.open("rb") as source:
        if path.suffix == ".zst":
            import zstandard

            try:
                with zstandard.ZstdDecompressor().stream_reader(source) as decoded:
                    with io.BufferedReader(decoded) as buffered:
                        yield buffered
            except zstandard.ZstdError as exc:
                raise RolloutHistoryError(f"invalid compressed rollout: {path}") from exc
        else:
            yield source


def read_header(path: Path) -> dict:
    with open_rollout(path) as source:
        scanned = 0
        for _ in range(100):
            line = source.readline(1024 * 1024 + 1)
            scanned += len(line)
            if scanned > 1024 * 1024:
                break
            if not line:
                break
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise RolloutHistoryError(f"invalid rollout header: {path}") from exc
            if isinstance(record, dict) and record.get("type") == "session_meta":
                if isinstance(record.get("payload"), dict):
                    return record
                break
    raise RolloutHistoryError(f"missing rollout session metadata: {path}")


def storage_roots(path: Path) -> tuple[Path, ...]:
    for parent in path.parents:
        if parent.name in {"sessions", "archived_sessions"}:
            return parent.parent / "sessions", parent.parent / "archived_sessions"
    # A rollout outside Codex's session folders keeps its history below its own.
    return (path.parent,)


@dataclass(frozen=True)
class RolloutSegment:
    path: Path
    end_byte_offset: int | None = None
    end_ordinal_exclusive: int | None = None


def resolve_history(
    path: Path, roots: tuple[Path, ...] | None = None, *,
    rollout_index: dict[str, Path] | None = None,
) -> list[RolloutSegment]:
    """Oldest prefix first, selected suffix last; fail explicitly on bad lineage."""
    roots = roots or storage_roots(path)
    indexed = rollout_index
    segments: list[RolloutSegment] = []
    seen: set[Path] = set()
    segment = RolloutSegment(path)
    while True:
        canonical = segment.path.resolve(strict=True)
        if canonical in seen:
            raise RolloutHistoryError(f"cycle in rollout history: {segment.path}")
        if len(seen) >= 256:
            raise RolloutHistoryError("rollout history exceeds 256 dependencies")
        seen.add(canonical)
        segments.append(segment)
        meta = read_header(segment.path)["payload"]
        identity = rollout_identity(segment.path)
        if identity is not None and session_thread_id(meta) != identity[1]:
            raise RolloutHistoryError(f"rollout filename/header owner mismatch: {segment.path}")
        base = meta.get("history_base")
        if base is None:
            break
        if not isinstance(base, dict):
            raise RolloutHistoryError(f"invalid history_base: {segment.path}")
        rollout_id = base.get("thread_id")
        ordinal = base.get("end_ordinal_exclusive")
        byte_offset = base.get("end_byte_offset")
        if (
            not isinstance(rollout_id, str) or not rollout_id
            or type(ordinal) is not int or ordinal <= 0
            or type(byte_offset) is not int or byte_offset <= 0
        ):
            raise RolloutHistoryError(f"invalid history prefix position: {segment.path}")
        if indexed is None:
            indexed = {}
            for candidate in rollout_paths(roots):
                identity = rollout_identity(candidate)
                if identity is not None:
                    indexed.setdefault(identity[2], candidate)
        ancestor = indexed.get(rollout_id)
        if ancestor is None:
            raise RolloutHistoryError(f"missing history rollout {rollout_id} for {path}")
        # A reference must stay inside managed storage, even through symlinks.
        if not any(ancestor.resolve().is_relative_to(root.resolve()) for root in roots):
            raise RolloutHistoryError(f"history rollout escapes managed storage: {ancestor}")
        segment = RolloutSegment(ancestor, byte_offset, ordinal)
    segments.reverse()
    return segments


def read_segment(segment: RolloutSegment, *, complete_only: bool = True) -> tuple[list[str], int]:
    """Read one range and validate both sides of its exclusive prefix position."""
    with open_rollout(segment.path) as source:
        data = source.read(segment.end_byte_offset) if segment.end_byte_offset is not None else source.read()
    if segment.end_byte_offset is not None:
        if len(data) != segment.end_byte_offset or not data.endswith(b"\n"):
            raise RolloutHistoryError(f"incomplete history byte prefix: {segment.path}")
    consumed = len(data)
    if complete_only:
        consumed = data.rfind(b"\n") + 1
        data = data[:consumed]
    try:
        # JSONL boundaries are physical LFs. Unicode separators inside valid
        # JSON strings are content; a CR before LF remains legal whitespace.
        lines = data.decode("utf-8").split("\n")
    except UnicodeDecodeError as exc:
        raise RolloutHistoryError(f"invalid UTF-8 rollout: {segment.path}") from exc
    if lines[-1] == "":
        lines.pop()  # The final delimiter does not create another record.
    if segment.end_ordinal_exclusive is not None:
        ordinals = []
        for line in lines:
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise RolloutHistoryError(f"invalid history prefix JSON: {segment.path}") from exc
            ordinal = record.get("ordinal") if isinstance(record, dict) else None
            if type(ordinal) is not int or ordinal < 0:
                raise RolloutHistoryError(f"missing history prefix ordinal: {segment.path}")
            ordinals.append(ordinal)
        if (
            not ordinals or ordinals[-1] + 1 != segment.end_ordinal_exclusive
            or any(right != left + 1 for left, right in zip(ordinals, ordinals[1:]))
        ):
            raise RolloutHistoryError(f"history byte/ordinal boundary mismatch: {segment.path}")
    return lines, consumed


def logical_lines(
    path: Path, *, projected: bool = True, complete_only: bool = True,
    roots: tuple[Path, ...] | None = None,
) -> tuple[list[str], int, list[RolloutSegment]]:
    segments = resolve_history(path, roots)
    header = read_header(path)
    boundary = header["payload"].get("subagent_history_start_ordinal") if projected else None
    if boundary is not None and (type(boundary) is not int or boundary < 0):
        raise RolloutHistoryError(f"invalid subagent history boundary: {path}")
    lines = [json.dumps(header)]
    consumed = 0
    for segment in segments:
        physical, consumed = read_segment(segment, complete_only=complete_only)
        skipped_local_header = False
        for line in physical:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                # Local malformed lines remain the parser's diagnostic responsibility.
                lines.append(line)
                continue
            if isinstance(record, dict) and record.get("type") == "session_meta":
                if segment.path != path or not skipped_local_header:
                    skipped_local_header = True
                    continue
            if boundary is not None:
                ordinal = record.get("ordinal") if isinstance(record, dict) else None
                if type(ordinal) is not int:
                    raise RolloutHistoryError(f"missing ordinal in projected subagent history: {path}")
                if ordinal < boundary:
                    continue
            lines.append(line)
    return lines, consumed, segments

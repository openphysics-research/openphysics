"""Transcript watcher facade for provider adapters."""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Literal

from openphysics.logging import ProjectLogger
from openphysics.project import ProjectPaths
from openphysics.providers.base import (
    ObservedSession,
    ProviderAdapter,
    ToolCallObservation,
    TranscriptDiscovery,
    TranscriptSource,
    trim_held_session,
)

#: Seconds after a restore's read failed on an I/O error or a locked database
#: (``OSError``, ``sqlite3.OperationalError``) before the restore is tried
#: again, counted on ``time.monotonic``. Any other failure is tried again only
#: once the source's stat moves.
RESTORE_RETRY_SECONDS = 60.0


@dataclass(slots=True)
class TranscriptCursor:
    size: int
    mtime_ns: int
    offset: int = 0
    pending_text: str = ""
    session_id: str | None = None
    parent_session_id: str | None = None
    device: int | None = None
    inode: int | None = None


@dataclass(slots=True)
class TranscriptPollResult:
    """What one :meth:`TranscriptWatcher.poll` reports: the delta since the
    last poll whose report was not handed back
    (:meth:`TranscriptWatcher.report_again`), and the cursor state that delta
    reaches."""

    #: The sources whose parse moved since the last poll, whichever reader
    #: moved it, and the session each one left behind. A restore — the whole
    #: read of a source unchanged since its persisted cursor — moves a parse
    #: and is not listed. Empty while transcript reading is switched off; a
    #: source a stopped pass did not reach is listed by the pass that reads it.
    changed_sources: list[Path] = field(default_factory=list)
    sessions: list[ObservedSession] = field(default_factory=list)
    discovery: TranscriptDiscovery = field(default_factory=TranscriptDiscovery)
    #: What this poll saw, as a comparable value: per accepted source, the stat
    #: it read and the cursor the last completed parse left behind, plus how
    #: every rejected candidate was classified. Two polls with equal
    #: fingerprints bracket a window in which no transcript gained bytes,
    #: changed identity, appeared, or vanished — so a caller holding the
    #: earlier value knows this poll parsed nothing new and saw no new
    #: ownership rejection, and can skip whatever work it does with the result.
    fingerprint: tuple[Any, ...] = ()
    #: One ``(earliest, latest)`` span per changed source, over the tool calls
    #: this poll saw for the first time. The attribution pass above turns each
    #: span into the window of ``change_log`` rows the new evidence could
    #: possibly move, which is what keeps a tick's cost proportional to what
    #: grew rather than to the whole backlog. ``(None, None)`` is an unbounded
    #: span: a new call carrying no timestamp could match any row.
    new_call_spans: list[tuple[datetime | None, datetime | None]] = field(
        default_factory=list
    )
    #: The watcher's cursor state as this poll left it (:meth:`TranscriptWatcher.export_state`),
    #: taken once the report was drained, so every cursor in it is covered by
    #: this report or an earlier one. A caller that stores the report persists
    #: this state, never a later export, which may hold parses no report has
    #: carried yet. ``None`` while transcript reading is switched off.
    cursor_state: dict[str, Any] | None = None


@dataclass(slots=True)
class TranscriptReadStatus:
    """Consent and coverage of the sessions returned by a single read."""

    reading_enabled: bool = True
    complete: bool = True


@dataclass(slots=True)
class _LegacySpan:
    """One (session, comm.get_brief → comm.write_report) span on a single brief_id.

    Used by ``TranscriptWatcher._check_legacy_slot`` to detect temporal
    overlap between sessions for the same brief, which contradicts the
    sequential-dispatch assumption that legacy-slot attribution relies
    on. ``end=None`` means the span was still open at end-of-transcript.
    """

    session_id: str
    start: Any  # datetime | None — using Any to avoid extra imports
    end: Any


#: One call an index holds: its session's place in the check's sessions, its
#: place in that session's calls, the session and the call.
_IndexedCall = tuple[int, int, ObservedSession, ToolCallObservation]


class _ToolCallIndex:
    """The calls of one drift check's sessions, by tool and by brief.

    A tool's entry is built the first time the check asks for that tool, by
    one pass over every call that asks :meth:`ToolCallObservation.
    matches_tool_id`, so a tool is told by the rule every reader of a call
    uses and not by its name as text. A call is filed under the ``brief_id``
    of its parsed arguments where that is text; one whose arguments are no
    mapping, or whose ``brief_id`` is anything else, is under no brief, as no
    row's brief can equal it. Calls keep the order the sessions and their
    turns give them.
    """

    def __init__(self, sessions: list[ObservedSession]) -> None:
        self._sessions = sessions
        self._tools: dict[str, tuple[list[_IndexedCall], dict[str, list[_IndexedCall]]]] = {}

    def calls(self, tool_id: str, brief_id: str | None) -> list[_IndexedCall]:
        """The calls of ``tool_id``: every one where ``brief_id`` is
        ``None``, else those whose arguments name that brief."""
        built = self._tools.get(tool_id)
        if built is None:
            every: list[_IndexedCall] = []
            by_brief: dict[str, list[_IndexedCall]] = {}
            for session_place, session in enumerate(self._sessions):
                for call_place, call in enumerate(session.all_tool_calls()):
                    if not call.matches_tool_id(tool_id):
                        continue
                    entry = (session_place, call_place, session, call)
                    every.append(entry)
                    arguments = call.parsed_arguments
                    named = arguments.get("brief_id") if isinstance(arguments, dict) else None
                    if isinstance(named, str):
                        by_brief.setdefault(named, []).append(entry)
            built = (every, by_brief)
            self._tools[tool_id] = built
        every, by_brief = built
        return every if brief_id is None else by_brief.get(brief_id, [])


@dataclass(slots=True)
class AttributionAssumptionFinding:
    """Attribution-assumption check result.

    The watcher emits one finding per report row it cross-checks. ``ok``
    findings are still recorded against ``session_id_from_transcript``
    so the audit trail is consistent; ``drift`` findings additionally
    populate ``attribution_drift_diagnostic`` and trigger a daemon-log
    diagnostic. The watcher never overwrites committed report state.
    """

    report_id: str
    attribution_layer: Literal["1", "legacy"]
    subagent_session_id_stamped: str | None
    subagent_session_id_from_transcript: str | None
    status: Literal["ok", "drift", "unobserved"]
    diagnostic: str | None = None


class TranscriptWatcher:
    """One reader over the project's transcripts, with two views of its state.

    Every source is brought up to date by one step, :meth:`_refresh`: a stat,
    and where the file grew, a parse of the appended tail onto the cached
    session; a source the watcher holds no session for is read whole. The
    sessions it holds are trimmed to what their readers read
    (:func:`~openphysics.providers.base.trim_held_session`). :meth:`poll` runs
    that step and reports what it moved since the last poll — the sync
    cycle's delta. :meth:`observe_sessions` runs the same
    step and returns the sessions it maintains — the snapshot the attribution
    matcher and the session readers consume. Both hold :attr:`_lock`, so a
    reader never sees a source half-updated by the other.
    :meth:`pending_sessions` answers what the next poll will report without
    running the step or draining the report.

    ``reading_enabled`` is asked at the start of each view: while it answers
    false the watcher reads nothing and serves nothing (without one, reading
    is on). ``should_stop`` is asked before each source of a pass: once it
    answers true the pass ends there, and the sources it did not reach keep
    their cursors and held sessions for the next pass.
    """

    def __init__(
        self,
        adapter: ProviderAdapter,
        project_root: Path,
        *,
        cursor_state: dict[str, Any] | None = None,
        logger: ProjectLogger | None = None,
        reading_enabled: Callable[[], bool] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> None:
        self.adapter = adapter
        self.project_root = project_root.resolve()
        self.logger = logger
        self._reading_enabled = reading_enabled
        self._should_stop = should_stop
        self._cursor_state: dict[str, TranscriptCursor] = {}
        self._session_cache: dict[str, ObservedSession] = {}
        #: The identities of the tool calls the last parse of each source left
        #: behind (:meth:`_call_identity`), so a parse reports as new evidence
        #: exactly the calls it holds that the last one did not — wherever they
        #: sit, since a harness's undo can drop calls before them and a reader
        #: then reads the session whole. Process-local: after a restart the set
        #: starts empty. A source unchanged since its persisted cursor fills it
        #: from the read that restores its session, which reports nothing; a
        #: source that changed reports every call its first parse holds — a
        #: wider span than necessary, never a narrower one.
        self._seen_calls: dict[str, Counter[tuple[Any, ...]]] = {}
        #: Where restoring a source's session failed: the stat it failed at,
        #: and the ``time.monotonic`` instant from which a read that failed on
        #: I/O or a locked database is tried again (``None`` for any other
        #: failure, which waits for the stat to move).
        self._failed_restores: dict[str, tuple[tuple[Any, ...] | None, float | None]] = {}
        self._eligible_paths: set[str] = set()
        self._lock = threading.RLock()
        #: What :meth:`_refresh` moved since the last :meth:`poll` drained it,
        #: keyed by source: the delta a poll reports is relative to the last
        #: poll whose report was not handed back (:meth:`report_again`), not
        #: to the last refresh, so a tail a snapshot parsed first still
        #: reaches the sync cycle as new evidence.
        self._pending: dict[str, tuple[Path, ObservedSession]] = {}
        self._pending_spans: list[tuple[datetime | None, datetime | None]] = []
        if (
            cursor_state
            and cursor_state.get("schema") == 2
            and cursor_state.get("ownership_policy") == 1
            and isinstance(cursor_state.get("sources"), dict)
        ):
            for key, value in cursor_state["sources"].items():
                if not isinstance(key, str) or not isinstance(value, dict):
                    continue
                try:
                    self._cursor_state[key] = TranscriptCursor(
                        size=int(value.get("size", 0)),
                        mtime_ns=int(value.get("mtime_ns", 0)),
                        offset=int(value.get("offset", value.get("size", 0))),
                        pending_text=str(value.get("pending_text", "")),
                        session_id=self._optional_string(value.get("session_id")),
                        parent_session_id=self._optional_string(value.get("parent_session_id")),
                        device=self._optional_int(value.get("device")),
                        inode=self._optional_int(value.get("inode")),
                    )
                except (TypeError, ValueError):
                    # Corrupt cursor metadata is never evidence of membership;
                    # discard the entry and force a fresh classification/parse.
                    continue

    def poll(self) -> TranscriptPollResult:
        """Bring every source up to date and report what moved since the last
        poll whose report was not handed back (:meth:`report_again`).

        The result carries the cursor state taken once the report is drained:
        nothing is pending at that instant, so every cursor in it is covered
        by this report or an earlier one, and it is the state a caller that
        stores the report persists. A restore is read and kept and not
        reported: it adds no changed source, no session and no new-call span,
        and leaves the fingerprint as the cursor it was read under. While
        transcript reading is switched off the poll discovers, stats and
        parses nothing and returns an empty result with no cursor state. A
        pass the stop ends reports what it moved before the stop.
        """
        if not self._reading_on():
            return TranscriptPollResult(discovery=TranscriptDiscovery(complete=False))
        with self._lock:
            discovery = self._discover()
            fingerprint, rejections, _ = self._refresh(discovery)
            result = TranscriptPollResult(
                changed_sources=[path for path, _ in self._pending.values()],
                sessions=[session for _, session in self._pending.values()],
                discovery=discovery,
                fingerprint=(discovery.complete, tuple(fingerprint), tuple(rejections)),
                new_call_spans=list(self._pending_spans),
            )
            self._pending.clear()
            self._pending_spans.clear()
            result.cursor_state = self.export_state()
            return result

    def pending_sessions(self) -> list[ObservedSession]:
        """The sessions the update step moved since the last :meth:`poll`,
        whichever view moved them: what the next poll reports, answered
        without draining it. While transcript reading is switched off, none."""
        if not self._reading_on():
            return []
        with self._lock:
            return [session for _, session in self._pending.values()]

    def report_again(self, result: TranscriptPollResult) -> None:
        """Hand back a poll's report that its caller could not store.

        Each of its sessions is pending again under its source, unless a
        newer parse of that source is pending already, which holds it; its
        new-call spans go back in front of the pending ones. The next poll
        reports them with whatever moved since.
        """
        with self._lock:
            restored: dict[str, tuple[Path, ObservedSession]] = {}
            for path, session in zip(result.changed_sources, result.sessions):
                key = str(path)
                if key not in self._pending:
                    restored[key] = (path, session)
            restored.update(self._pending)
            self._pending = restored
            self._pending_spans[:0] = result.new_call_spans

    def observe_sessions(
        self,
        discovery: TranscriptDiscovery | None = None,
        *,
        status: TranscriptReadStatus | None = None,
        retry_failed_restores: bool = False,
    ) -> list[ObservedSession]:
        """Bring every source up to date and return the sessions, in source order.

        A source whose file could not be stat-ed this round is left out, as is
        one whose parse failed; what the step moved stays pending for the next
        :meth:`poll`, except a restore, which is returned here and reported to
        no poll. A source a stopped pass did not reach is returned as the
        watcher holds it. While transcript reading is switched off nothing is
        discovered, stat-ed or parsed and no session is returned, whatever the
        watcher holds.

        ``status`` receives consent and coverage from this read. A drift batch
        can request a fresh attempt at restores waiting on the usual backoff.
        """
        reading_enabled = self._reading_on()
        if status is not None:
            status.reading_enabled = reading_enabled
            status.complete = False
        if not reading_enabled:
            return []
        with self._lock:
            discovery = discovery or self._discover()
            _, _, unavailable = self._refresh(
                discovery, retry_failed_restores=retry_failed_restores,
            )
            if status is not None:
                status.complete = discovery.complete and not unavailable
            sessions: list[ObservedSession] = []
            for source in discovery.sources:
                source_key = str(source.path)
                if source_key in unavailable:
                    continue
                cached = self._session_cache.get(source_key)
                if cached is not None:
                    sessions.append(cached)
            return sessions

    def _refresh(
        self, discovery: TranscriptDiscovery, *, retry_failed_restores: bool = False,
    ) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]], set[str]]:
        """The update step: stat each accepted source and parse what grew.

        Returns the poll fingerprint's two halves — one entry per source and
        the sorted rejections — and the keys of the admitted sources this pass
        could not read. A source whose identity changed is removed from
        ``discovery.sources`` and reported among its classifications; it is
        parsed afresh on the next round.

        A source whose stat equals its cursor's is skipped only while the
        watcher holds its session. Without one — a cursor persisted by an
        earlier watcher — the source is read whole and its session kept
        without being reported: no pending session, no new-call span, its
        calls recorded as seen so a later tail reports only its own. A
        restore whose read failed on I/O or a locked database is tried again
        once :data:`RESTORE_RETRY_SECONDS` have passed; one that failed
        otherwise is not tried again until the source's stat moves.

        ``should_stop`` is asked before each source; once it answers true the
        pass ends there, leaving the sources it did not reach as they were.
        """
        fingerprint: list[tuple[Any, ...]] = []
        unavailable: set[str] = set()
        # One batch for the pass's database sources: an adapter whose sources
        # are sessions in a database answers them all from one connection. A
        # file source is stat-ed at its own turn, just before its parse, as
        # it always was. Each entry is that source's stat or its own error.
        stats = self._source_stats(
            [source for source in discovery.sources if source.kind == "database"]
        )

        for source in list(discovery.sources):
            if self._should_stop is not None and self._should_stop():
                break
            try:
                if source.kind == "database":
                    stat = stats.get(str(source.path))
                    if stat is None:
                        raise FileNotFoundError(str(source.path))
                else:
                    stat = self._source_stat(source)
                if isinstance(stat, BaseException):
                    raise self._as_os_error(stat)
            except FileNotFoundError:
                unavailable.add(str(source.path))
                fingerprint.append(self._fingerprint_entry(source, None, None))
                self._logger().degraded(
                    "warning",
                    "transcripts",
                    "transcript_source_missing",
                    "Transcript source could not be found.",
                    context={
                        "provider": source.provider,
                        "path": source.path,
                        "source_id": source.source_id,
                    },
                    dedupe_key={"path": str(source.path), "event": "missing"},
                )
                continue
            except OSError as exc:
                unavailable.add(str(source.path))
                fingerprint.append(self._fingerprint_entry(source, None, None))
                self._logger().degraded(
                    "warning",
                    "transcripts",
                    "transcript_source_discovery_failed",
                    "Transcript source could not be stat-ed.",
                    context={
                        "provider": source.provider,
                        "path": source.path,
                        "source_id": source.source_id,
                        "exception_type": type(exc).__name__,
                        "exception": str(exc),
                    },
                    dedupe_key={"path": str(source.path), "event": "stat"},
                )
                continue

            self._logger().recovered(
                "transcripts",
                "transcript_source_recovered",
                "Transcript source became available again.",
                context={
                    "provider": source.provider,
                    "path": source.path,
                    "source_id": source.source_id,
                },
                dedupe_key={"path": str(source.path), "event": "missing"},
            )

            source_key = str(source.path)
            current = TranscriptCursor(
                size=stat.st_size,
                mtime_ns=stat.st_mtime_ns,
                session_id=source.session_id,
                parent_session_id=source.parent_session_id,
                device=getattr(stat, "st_dev", None),
                inode=getattr(stat, "st_ino", None),
            )
            previous = self._cursor_state.get(source_key)
            fingerprint.append(self._fingerprint_entry(source, current, previous))
            if (
                previous
                and source.kind == "database"
                and previous.session_id == source.session_id
                and previous.parent_session_id == source.parent_session_id
                and self._identity_changed(previous, current)
            ):
                # A replaced database file — a restore, or OpenCode recreating
                # it — names the same session at the same path: read it again
                # from its first row rather than rejecting it, so nothing the
                # project observed is cleared. An export-era cursor under the
                # same path is retired the same way.
                self._forget(source_key)
                previous = None
            if previous and (
                previous.session_id != source.session_id
                or previous.parent_session_id != source.parent_session_id
                or self._identity_changed(previous, current)
            ):
                self._forget(source_key)
                discovery.sources.remove(source)
                discovery.classifications.append(
                    self._reclassified_source(source, "source_identity_changed")
                )
                self._eligible_paths.discard(source_key)
                unavailable.add(source_key)
                continue
            unchanged = (
                previous is not None
                and previous.size == current.size
                and previous.mtime_ns == current.mtime_ns
            )
            # The unchanged-stat shortcut holds only for a source whose session
            # the watcher holds. Under a cursor an earlier watcher left, with
            # no session held, the source is read whole: what it holds is in
            # the store already, so the read restores the session and reports
            # nothing.
            restore = unchanged and source_key not in self._session_cache
            if unchanged and not restore:
                continue
            if restore and not retry_failed_restores and self._restore_waits(source_key, current):
                unavailable.add(source_key)
                continue

            try:
                previous_session = self._session_cache.get(source_key)
                if (
                    restore
                    or previous is None
                    or current.size < previous.offset
                    # A file source whose size equals the consumed offset was
                    # rewritten in place; a database source's parse returns the
                    # size it was bounded by, so equality there is up to date.
                    or (source.kind != "database" and current.size == previous.offset)
                    # Nothing cached to extend (a restart): a database source is
                    # read whole, whatever offset the cursor carried.
                    or (source.kind == "database" and previous_session is None)
                ):
                    # A source parsed from cursor 0 — new, or reclassified —
                    # carries no known tail: every call it holds is new
                    # evidence, unless the read restores a session.
                    self._seen_calls.pop(source_key, None)
                    session, offset, pending_text = self._parse_and_recheck(
                        source,
                        stat,
                        previous_session=None,
                        offset=0,
                        pending_text="",
                    )
                else:
                    session, offset, pending_text = self._parse_and_recheck(
                        source,
                        stat,
                        previous_session=previous_session,
                        offset=previous.offset,
                        pending_text=previous.pending_text,
                    )
                # What the watcher holds is what its readers read: the parse's
                # message text, raw arguments and unread outputs go here,
                # before the session is kept or handed on.
                trim_held_session(session)
                self._accept_session(source, session)
            except Exception as exc:
                unavailable.add(source_key)
                self._logger().degraded(
                    "warning",
                    "transcripts",
                    "transcript_parse_failed",
                    "Failed to parse transcript source.",
                    context={
                        "provider": source.provider,
                        "path": source.path,
                        "source_id": source.source_id,
                        "exception_type": type(exc).__name__,
                        "exception": str(exc),
                    },
                    dedupe_key={"path": str(source.path), "event": "parse"},
                )
                if restore:
                    self._failed_restores[source_key] = (
                        self._cursor_signature(current),
                        time.monotonic() + RESTORE_RETRY_SECONDS
                        if isinstance(exc, (OSError, sqlite3.OperationalError))
                        else None,
                    )
                continue
            self._failed_restores.pop(source_key, None)
            self._cursor_state[source_key] = TranscriptCursor(
                size=current.size,
                mtime_ns=current.mtime_ns,
                offset=offset,
                pending_text=pending_text,
                session_id=source.session_id,
                parent_session_id=source.parent_session_id,
                device=current.device,
                inode=current.inode,
            )
            if previous is not None and session is previous_session and offset == previous.offset:
                # The file gained bytes but no complete line: nothing moved.
                continue
            span = self._new_call_span(source, source_key, session)
            self._session_cache[source_key] = session
            if not restore:
                if span is not None:
                    self._pending_spans.append(span)
                self._pending[source_key] = (source.path, session)
            self._logger().recovered(
                "transcripts",
                "transcript_source_recovered",
                "Transcript parsing recovered for a previously failing source.",
                context={
                    "provider": source.provider,
                    "path": source.path,
                    "source_id": source.source_id,
                },
                dedupe_key={"path": str(source.path), "event": "parse"},
            )

        fingerprint.sort(key=lambda entry: entry[0])
        # Rejections are part of what the poll saw: a newly appeared foreign
        # transcript moves nothing on the accepted side, yet changes how the
        # pass classified its candidates.
        rejections = sorted(
            (
                (
                    str(source.path),
                    source.session_id,
                    source.membership_status,
                    source.membership_reason,
                )
                for source in discovery.classifications
            ),
            key=lambda entry: entry[0],
        )
        return fingerprint, rejections, unavailable

    def _reading_on(self) -> bool:
        """Whether transcript reading is switched on, asked once per view."""
        return self._reading_enabled is None or bool(self._reading_enabled())

    def _forget(self, source_key: str) -> None:
        """Drop everything the watcher keeps per source for ``source_key``."""
        self._cursor_state.pop(source_key, None)
        self._session_cache.pop(source_key, None)
        self._seen_calls.pop(source_key, None)
        self._failed_restores.pop(source_key, None)

    def _restore_waits(self, source_key: str, current: TranscriptCursor) -> bool:
        """Whether a restore of ``source_key`` failed at this stat and is not
        yet due again: a failure on I/O or a locked database is due once its
        retry instant has passed, any other only when the stat moves."""
        failed = self._failed_restores.get(source_key)
        if failed is None:
            return False
        signature, retry_at = failed
        if signature != self._cursor_signature(current):
            return False
        return retry_at is None or time.monotonic() < retry_at

    def _new_call_span(
        self, source: TranscriptSource, source_key: str, session: ObservedSession
    ) -> tuple[datetime | None, datetime | None] | None:
        """The time span of the tool calls this parse saw for the first time.

        ``None`` when the parse added no calls. ``(None, None)`` — an unbounded
        span — when a new call carries no timestamp, since nothing then bounds
        which rows it could have written. A call is new when the last parse
        of the source did not hold it, matched by identity, never by position.
        """
        calls = session.all_tool_calls()
        unmatched = Counter(self._seen_calls.get(source_key, Counter()))
        fresh: list[ToolCallObservation] = []
        for call in calls:
            identity = self._call_identity(call)
            if unmatched[identity] > 0:
                unmatched[identity] -= 1
            else:
                fresh.append(call)
        self._seen_calls[source_key] = Counter(
            self._call_identity(call) for call in calls
        )
        if not fresh:
            return None
        timestamps = [call.timestamp for call in fresh if call.timestamp is not None]
        if len(timestamps) != len(fresh):
            self._logger().degraded(
                "warning",
                "transcripts",
                "transcript_call_without_timestamp",
                "A transcript tool call carries no timestamp; attribution "
                "cannot bound which change rows it could have written.",
                context={
                    "provider": source.provider,
                    "path": source.path,
                    "source_id": source.source_id,
                },
                dedupe_key={"path": str(source.path), "event": "call_timestamp"},
            )
            return (None, None)
        return (min(timestamps), max(timestamps))

    @staticmethod
    def _call_identity(call: ToolCallObservation) -> tuple[Any, ...]:
        """What one tool call is across two parses of its source: its call id,
        or, where the harness wrote none, its timestamp and name."""
        if call.call_id:
            return ("id", call.call_id)
        return ("at", call.timestamp, call.name)

    def _parse_and_recheck(
        self,
        source: TranscriptSource,
        stat_before: Any,
        *,
        previous_session: ObservedSession | None,
        offset: int,
        pending_text: str,
    ) -> tuple[ObservedSession, int, str]:
        """Parse a transcript source, then re-check the file underneath it.

        A live transcript gains bytes while it is being parsed. That leaves the
        parse valid as far as it read: the returned offset stops at the last
        complete line, and the next poll resumes from there. Two outcomes do
        invalidate it — the path now naming a different file (device/inode),
        which raises, and the file having been truncated in place below what
        the parse consumed, which re-reads from the start.
        """
        session, parsed_offset, parsed_pending = self.adapter.parse_transcript_incrementally(
            source.path,
            previous_session=previous_session,
            offset=offset,
            pending_text=pending_text,
            **self._database_keywords(source, stat_before),
        )
        after_stat = self.adapter.transcript_source_stat(source)
        if not self._same_file_stat(stat_before, after_stat):
            raise ValueError("transcript source identity changed during parse")
        if after_stat.st_size >= parsed_offset:
            return session, parsed_offset, parsed_pending

        session, parsed_offset, parsed_pending = self.adapter.parse_transcript_incrementally(
            source.path,
            previous_session=None,
            offset=0,
            pending_text="",
            **self._database_keywords(source, after_stat),
        )
        after_stat = self.adapter.transcript_source_stat(source)
        if not self._same_file_stat(stat_before, after_stat):
            raise ValueError("transcript source identity changed during parse")
        return session, parsed_offset, parsed_pending

    def _source_stats(
        self, sources: list[TranscriptSource]
    ) -> dict[str, Any]:
        """The pass's database-source stats, or each source's error when the
        batch itself fails — whatever the adapter raised."""
        if not sources:
            return {}
        try:
            return self.adapter.transcript_source_stats(list(sources))
        except Exception as exc:
            error = self._as_os_error(exc)
            return {str(source.path): error for source in sources}

    def _source_stat(self, source: TranscriptSource) -> Any:
        """One source's stat, or its error — whatever the adapter raised."""
        try:
            return self.adapter.transcript_source_stat(source)
        except Exception as exc:
            return self._as_os_error(exc)

    @staticmethod
    def _as_os_error(exc: BaseException) -> OSError:
        """An adapter's stat failure as the ``OSError`` the refresh branches on:
        one source's failure, never the pass's."""
        if isinstance(exc, OSError):
            return exc
        error = OSError(f"{type(exc).__name__}: {exc}")
        error.__cause__ = exc
        return error

    @staticmethod
    def _database_keywords(source: TranscriptSource, stat: Any) -> dict[str, Any]:
        """``source`` and ``upto`` for a database source, nothing for a file:
        the read is bounded by the stat the decision to parse was made on, and
        an adapter that reads files keeps its fixed signature."""
        if source.kind != "database":
            return {}
        return {"source": source, "upto": stat.st_size}

    def _discover(self) -> TranscriptDiscovery:
        try:
            discovery = self.adapter.discover_transcripts(self.project_root)
        except Exception as exc:
            self._logger().error(
                "transcripts",
                "transcript_source_discovery_failed",
                "Failed to classify transcript sources.",
                context={
                    "provider": getattr(self.adapter, "provider_name", None),
                    "exception_type": type(exc).__name__,
                },
            )
            return TranscriptDiscovery(complete=False)

        accepted: list[TranscriptSource] = []
        rejected = list(discovery.classifications)
        for source in discovery.sources:
            if source.membership_status != "member" or source.project_root is None:
                rejected.append(
                    self._reclassified_source(source, "member_evidence_incomplete")
                )
                continue
            try:
                exact_project = self._same_path(
                    source.project_root.resolve(strict=True),
                    self.project_root.resolve(strict=True),
                )
            except OSError:
                exact_project = False
            if not exact_project:
                rejected.append(
                    self._reclassified_source(source, "project_identity_mismatch")
                )
                continue
            accepted.append(source)

        self._eligible_paths = {str(source.path) for source in accepted}
        if discovery.complete:
            for path in list(self._cursor_state):
                if path not in self._eligible_paths:
                    self._forget(path)

        counts = Counter(
            (source.membership_status, source.membership_reason)
            for source in rejected
        )
        if counts:
            self._logger().info(
                "transcripts",
                "transcript_ownership_classified",
                "Transcript candidates were excluded by project ownership policy.",
                context={
                    "provider": getattr(self.adapter, "provider_name", None),
                    "counts": {
                        f"{status}:{reason}": count
                        for (status, reason), count in sorted(counts.items())
                    },
                    "complete": discovery.complete,
                },
                profile="verbose",
            )
        return TranscriptDiscovery(
            sources=accepted,
            classifications=rejected,
            complete=discovery.complete,
        )

    def _accept_session(
        self,
        source: TranscriptSource,
        session: ObservedSession,
    ) -> None:
        if source.membership_status != "member" or source.project_root is None:
            raise ValueError("transcript source lacks positive project membership")
        if not self._same_path(source.project_root, self.project_root):
            raise ValueError("transcript source belongs to another project")
        if source.session_id is not None and session.session_id != source.session_id:
            raise ValueError("parsed session id disagrees with immutable discovery")
        if session.parent_session_id != source.parent_session_id:
            raise ValueError("parsed parent session id disagrees with immutable discovery")
        if source.initial_cwd is not None and session.initial_cwd != source.initial_cwd:
            raise ValueError("parsed origin cwd disagrees with immutable discovery")
        session.project_root = source.project_root
        session.membership_status = "member"
        session.membership_reason = source.membership_reason

    @staticmethod
    def _reclassified_source(
        source: TranscriptSource,
        reason: str,
    ) -> TranscriptSource:
        return TranscriptSource(
            provider=source.provider,
            source_id=source.source_id,
            path=source.path,
            kind=source.kind,
            session_id=source.session_id,
            parent_session_id=source.parent_session_id,
            initial_cwd=source.initial_cwd,
            project_root=source.project_root,
            membership_status="conflicting",
            membership_reason=reason,
            database=source.database,
        )

    @staticmethod
    def _same_path(left: Path, right: Path) -> bool:
        try:
            return left.samefile(right)
        except OSError:
            return os.path.normcase(str(left.resolve())) == os.path.normcase(
                str(right.resolve())
            )

    @classmethod
    def _fingerprint_entry(
        cls,
        source: TranscriptSource,
        current: TranscriptCursor | None,
        previous: TranscriptCursor | None,
    ) -> tuple[Any, ...]:
        """One source's contribution to :attr:`TranscriptPollResult.fingerprint`.

        Both halves are load-bearing. On-disk state alone would call a source
        quiet the tick after an identity change dropped its cursor without
        parsing it; cursor state alone would miss the file growing under a
        cursor that stayed put.
        """
        return (
            str(source.path),
            source.session_id,
            source.parent_session_id,
            cls._cursor_signature(current),
            cls._cursor_signature(previous),
        )

    @staticmethod
    def _cursor_signature(cursor: TranscriptCursor | None) -> tuple[Any, ...] | None:
        """The identity/size/mtime a cursor comparison turns on, or ``None``."""
        if cursor is None:
            return None
        return (
            cursor.size,
            cursor.mtime_ns,
            cursor.device,
            cursor.inode,
            cursor.session_id,
            cursor.parent_session_id,
        )

    @staticmethod
    def _same_file_stat(before: Any, after: Any) -> bool:
        """Whether two stats name the same file, on the same terms as
        :meth:`_identity_changed`: device and inode identify a file across a
        replacement, while size and mtime move on every append."""
        before_fingerprint = (
            getattr(before, "st_dev", None),
            getattr(before, "st_ino", None),
        )
        after_fingerprint = (
            getattr(after, "st_dev", None),
            getattr(after, "st_ino", None),
        )
        return before_fingerprint == after_fingerprint

    @staticmethod
    def _identity_changed(previous: TranscriptCursor, current: TranscriptCursor) -> bool:
        if None in (previous.device, previous.inode, current.device, current.inode):
            return False
        return (previous.device, previous.inode) != (current.device, current.inode)

    @staticmethod
    def _optional_string(value: Any) -> str | None:
        return str(value) if value is not None else None

    @staticmethod
    def _optional_int(value: Any) -> int | None:
        return int(value) if value is not None else None

    def check_attribution_assumptions(
        self,
        report_rows: list[dict[str, Any]],
        observed_sessions: list[ObservedSession] | None = None,
    ) -> list[AttributionAssumptionFinding]:
        """Attribution-assumption alarm (assumption-drift watch).

        For each report row, compare the stamped ``_attribution_layer``
        and the brief's ``subagent_session_id`` against the harness
        transcript:

        - **Layer-1 case**: confirm that the transcript shows the
          stamped subagent firing the ``comm.write_report`` MCP call; a
          mismatch indicates the adapter under investigation has begun
          dispatching with a different per-subagent id than the one its
          PreToolUse hook injected.
        - **Legacy-slot case**: confirm that exactly one subagent was
          active in the transcript at the moment of the
          ``comm.get_brief`` → ``comm.write_report`` span; overlap indicates the
          harness has started dispatching in parallel where the
          capability matrix assumed sequential.

        Diagnostics are returned to the caller as
        :class:`AttributionAssumptionFinding` rows; the caller persists
        them via the store's transcript-observation methods and emits
        ``provider.<harness>`` warnings through the project logger.
        The watcher never silently overwrites committed report state.
        """
        sessions = observed_sessions if observed_sessions is not None else self.observe_sessions()
        # Built once a check, a tool when first asked: each row reads its
        # calls from it rather than walking every call of every session.
        index = _ToolCallIndex(sessions)
        findings: list[AttributionAssumptionFinding] = []
        for row in report_rows:
            payload = row.get("payload") or {}
            if not isinstance(payload, dict):
                payload = {}
            layer_raw = payload.get("_attribution_layer")
            layer: Literal["1", "legacy"]
            if layer_raw == "1":
                layer = "1"
            elif layer_raw == "legacy":
                layer = "legacy"
            else:
                continue  # Not a layer-stamped row; nothing to verify.

            stamped_subagent = row.get("subagent_session_id")
            if not isinstance(stamped_subagent, str):
                stamped_subagent = None

            report_id = str(row.get("id") or row.get("report_id") or "")
            if not report_id:
                continue

            if layer == "1":
                # Layer-1 verification requires a transcript-visible firing
                # subagent for THIS report row's specific call — identified
                # by the report row's brief_id, so we don't conflate calls
                # this subagent made for other briefs. If no such call
                # surfaces, the row is ``unobserved`` (watcher logs).
                tool_id = row.get("tool_id") or "comm.write_report"
                row_brief_id = payload.get("brief_id") or row.get("brief_id")
                if not isinstance(row_brief_id, str):
                    row_brief_id = None
                calls: list[tuple[ObservedSession, Any]] = [
                    (session, call) for _, _, session, call in index.calls(tool_id, row_brief_id)
                ]
                if not calls:
                    findings.append(
                        AttributionAssumptionFinding(
                            report_id=report_id,
                            attribution_layer=layer,
                            subagent_session_id_stamped=stamped_subagent,
                            subagent_session_id_from_transcript=None,
                            status="unobserved",
                            diagnostic=(
                                f"comm.write_report row {report_id!r} has _attribution_layer={layer!r} "
                                f"with brief_id={row_brief_id!r} but no matching transcript call was observed."
                            ),
                        )
                    )
                    continue
                finding = self._check_layer_1(
                    report_id=report_id,
                    stamped_subagent=stamped_subagent,
                    sessions_with_calls=calls,
                )
            else:
                # Legacy-slot drift is detected from the comm.get_brief overlap
                # pattern regardless of whether the comm.write_report transcript
                # call surfaced (sequential harnesses may have committed
                # the report row before the watcher saw the call).
                brief_id = payload.get("brief_id") or row.get("brief_id")
                finding = self._check_legacy_slot(
                    report_id=report_id,
                    stamped_subagent=stamped_subagent,
                    brief_id=str(brief_id) if isinstance(brief_id, str) else None,
                    index=index,
                )
            findings.append(finding)
        return findings

    def _check_layer_1(
        self,
        *,
        report_id: str,
        stamped_subagent: str | None,
        sessions_with_calls: list[tuple[ObservedSession, Any]],
    ) -> AttributionAssumptionFinding:
        """Layer-1 check: transcript subagent id must match the stamp.

        The comparison is against each firing session's
        ``attribution_identity()`` — the harness's per-subagent id where the
        transcript exposes one, the session id otherwise. A subagent
        transcript's ``session_id`` may legitimately be the *parent* thread's
        (Claude Code records the parent in the envelope ``sessionId`` and the
        subagent in ``agentId``), so comparing the stamp against it would
        report drift on every correctly-attributed report.
        """
        firing_subagent_ids = {
            session.attribution_identity() for session, _ in sessions_with_calls
        }
        if stamped_subagent and stamped_subagent in firing_subagent_ids:
            return AttributionAssumptionFinding(
                report_id=report_id,
                attribution_layer="1",
                subagent_session_id_stamped=stamped_subagent,
                subagent_session_id_from_transcript=stamped_subagent,
                status="ok",
            )
        observed = next(iter(sorted(firing_subagent_ids))) if firing_subagent_ids else None
        diagnostic = (
            f"comm.write_report row {report_id!r} stamped subagent={stamped_subagent!r} "
            f"under Layer-1 attribution but transcript fired the call from "
            f"subagent_session_id={observed!r}. The PreToolUse hook may be "
            "injecting a different id than the harness reports in transcripts; "
            "check the adapter's envelope translator."
        )
        return AttributionAssumptionFinding(
            report_id=report_id,
            attribution_layer="1",
            subagent_session_id_stamped=stamped_subagent,
            subagent_session_id_from_transcript=observed,
            status="drift",
            diagnostic=diagnostic,
        )

    def _check_legacy_slot(
        self,
        *,
        report_id: str,
        stamped_subagent: str | None,
        brief_id: str | None,
        index: _ToolCallIndex,
    ) -> AttributionAssumptionFinding:
        """Legacy-slot check: at most one subagent active in the
        ``comm.get_brief → comm.write_report`` span at any moment.

        Sequential brief reuse across sessions is explicitly allowed for
        a strictly-sequential, id-less harness — the same
        brief may be replayed in a later session. Drift is the
        *temporal overlap* case: two sessions both have an open
        ``comm.get_brief → comm.write_report`` span on the same brief_id at the
        same instant, contradicting the capability-matrix assumption
        that the harness dispatches sequentially.

        We compute each session's open span(s) for the brief_id from
        call timestamps and look for span pairs that intersect in time.
        Sessions without timestamps fall back to per-session call
        counts as a degraded signal but never flag drift on their own.
        """
        if brief_id is None:
            return AttributionAssumptionFinding(
                report_id=report_id,
                attribution_layer="legacy",
                subagent_session_id_stamped=stamped_subagent,
                subagent_session_id_from_transcript=None,
                status="ok",
            )

        spans = self._collect_legacy_spans(brief_id, index)
        overlapping = self._find_overlapping_spans(spans)
        if not overlapping:
            sole = spans[0].session_id if spans else None
            return AttributionAssumptionFinding(
                report_id=report_id,
                attribution_layer="legacy",
                subagent_session_id_stamped=stamped_subagent,
                subagent_session_id_from_transcript=sole,
                status="ok",
            )
        overlap_sessions = sorted({s for pair in overlapping for s in pair})
        diagnostic = (
            f"comm.write_report row {report_id!r} (brief_id={brief_id!r}) under "
            f"legacy-slot attribution but {len(overlap_sessions)} subagent "
            f"sessions observed temporally-overlapping comm.get_brief → comm.write_report "
            f"spans on the same brief_id "
            f"({overlap_sessions!r}). The harness assumed sequential by the "
            "capability matrix may now dispatch in parallel; update the matrix row "
            "and consider promoting this harness to Layer 1."
        )
        return AttributionAssumptionFinding(
            report_id=report_id,
            attribution_layer="legacy",
            subagent_session_id_stamped=stamped_subagent,
            subagent_session_id_from_transcript=overlap_sessions[0],
            status="drift",
            diagnostic=diagnostic,
        )

    def _collect_legacy_spans(
        self, brief_id: str, index: _ToolCallIndex
    ) -> list["_LegacySpan"]:
        """Compute one ``_LegacySpan`` per (session, comm.get_brief→comm.write_report)
        pair on the given brief_id.

        A session may have multiple spans if it re-fetched the brief
        (each ``comm.get_brief`` opens a span; the next ``comm.write_report`` for
        that brief closes it; a still-open span at end-of-transcript
        runs to ``None`` end). The two tools' calls on the brief are read from
        ``index`` and taken in the order the sessions and their calls stand.
        """
        events: dict[tuple[int, int], tuple[ObservedSession, ToolCallObservation, bool]] = {}
        for session_place, call_place, session, call in index.calls("comm.write_report", brief_id):
            events[(session_place, call_place)] = (session, call, False)
        for session_place, call_place, session, call in index.calls("comm.get_brief", brief_id):
            events[(session_place, call_place)] = (session, call, True)
        spans: list[_LegacySpan] = []
        open_session: ObservedSession | None = None
        open_place: int | None = None
        open_start: Any = None
        for (session_place, _), (session, call, opens) in sorted(
            events.items(), key=lambda item: item[0]
        ):
            if open_session is not None and open_place != session_place:
                if open_start is not None:
                    spans.append(_LegacySpan(open_session.session_id, open_start, None))
                open_start = None
            open_session, open_place = session, session_place
            if opens:
                if open_start is not None:
                    # Re-fetch without a closing comm.write_report — close
                    # the previous span at the new comm.get_brief time.
                    spans.append(_LegacySpan(session.session_id, open_start, call.timestamp))
                open_start = call.timestamp
            elif open_start is not None:
                spans.append(_LegacySpan(session.session_id, open_start, call.timestamp))
                open_start = None
        if open_session is not None and open_start is not None:
            spans.append(_LegacySpan(open_session.session_id, open_start, None))
        return spans

    @staticmethod
    def _find_overlapping_spans(
        spans: list["_LegacySpan"],
    ) -> list[tuple[str, str]]:
        """Return distinct cross-session span pairs that intersect in time.

        Two spans intersect when each starts before the other ends.
        Spans without a start timestamp are skipped (insufficient data
        to claim overlap). Open-ended spans (no end) are treated as
        running to infinity.
        """
        overlapping: set[tuple[str, str]] = set()
        for i, a in enumerate(spans):
            if a.start is None:
                continue
            for b in spans[i + 1 :]:
                if b.start is None or a.session_id == b.session_id:
                    continue
                a_end = a.end if a.end is not None else None
                b_end = b.end if b.end is not None else None
                a_before_b_ends = b_end is None or a.start < b_end
                b_before_a_ends = a_end is None or b.start < a_end
                if a_before_b_ends and b_before_a_ends:
                    overlapping.add(
                        tuple(sorted((a.session_id, b.session_id)))
                    )
        return sorted(overlapping)

    def export_state(self) -> dict[str, Any]:
        return {
            "schema": 2,
            "ownership_policy": 1,
            "sources": {
                path: {
                    "session_id": cursor.session_id,
                    "parent_session_id": cursor.parent_session_id,
                    "size": cursor.size,
                    "mtime_ns": cursor.mtime_ns,
                    "offset": cursor.offset,
                    "pending_text": cursor.pending_text,
                    "device": cursor.device,
                    "inode": cursor.inode,
                }
                for path, cursor in self._cursor_state.items()
                if path in self._eligible_paths
            },
        }

    def _logger(self) -> ProjectLogger:
        if self.logger is None:
            self.logger = ProjectLogger(ProjectPaths(self.project_root), process="daemon")
        return self.logger

"""The transcript watcher over database sources, and its failure isolation.

A database source is one session inside a provider's database: its `path` is a
logical path the watcher keys its cursor on, and the adapter answers its stat
(`transcript_source_stats`, one batch per pass). These tests drive the watcher
with a stub adapter whose stats and parses they control.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from openphysics.providers.base import (
    ObservedSession,
    ObservedTurn,
    ProviderAdapter,
    ProviderCapabilities,
    ToolCallObservation,
    TranscriptDiscovery,
    TranscriptSource,
    TranscriptStat,
)
from openphysics.transcripts import TranscriptWatcher


class _DatabaseAdapter(ProviderAdapter):
    """Database sources whose stats the test sets; every parse is recorded."""

    provider_name = "stub"

    def __init__(self, root: Path, database: Path, session_ids: list[str]) -> None:
        self.root = root.resolve()
        self.database = database
        self.session_ids = session_ids
        self.stats: dict[str, TranscriptStat | OSError] = {}
        self.parses: list[dict[str, Any]] = []
        self.batch_error: OSError | None = None

    def path(self, session_id: str) -> Path:
        return self.root / ".openphysics" / "generated" / "stub" / f"{session_id}.json"

    def set_stat(self, session_id: str, size: int, *, mtime: int | None = None, inode: int = 7) -> None:
        self.stats[str(self.path(session_id))] = TranscriptStat(
            st_size=size, st_mtime_ns=mtime if mtime is not None else size * 1000, st_dev=1, st_ino=inode
        )

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(skills="exact", native_delegation="exact", transcript_observation="exact")

    def discover_transcripts(self, project_root: Path | None = None) -> TranscriptDiscovery:
        return TranscriptDiscovery(
            sources=[
                TranscriptSource(
                    provider=self.provider_name,
                    source_id=session_id,
                    path=self.path(session_id),
                    kind="database",
                    database=self.database,
                    session_id=session_id,
                    project_root=self.root,
                    membership_status="member",
                    membership_reason="test",
                )
                for session_id in self.session_ids
            ]
        )

    def transcript_source_stats(self, sources):
        if self.batch_error is not None:
            raise self.batch_error
        return {
            str(source.path): self.stats.get(str(source.path), FileNotFoundError(str(source.path)))
            for source in sources
        }

    def transcript_source_stat(self, source):
        stat = self.stats.get(str(source.path), FileNotFoundError(str(source.path)))
        if isinstance(stat, OSError):
            raise stat
        return stat

    def parse_transcript(self, path_or_source_id):  # pragma: no cover - not used
        raise AssertionError("the watcher parses database sources incrementally")

    def parse_transcript_incrementally(
        self, path_or_source_id, *, previous_session=None, offset=0, pending_text="", source=None, upto=None
    ):
        session_id = Path(path_or_source_id).stem
        self.parses.append(
            {
                "session_id": session_id,
                "previous": previous_session,
                "offset": offset,
                "source": source,
                "upto": upto,
            }
        )
        session = ObservedSession(
            session_id=session_id,
            provider=self.provider_name,
            transcript_path=Path(path_or_source_id),
            transcript_source_id=session_id,
            turns=[ObservedTurn(turn_id=f"{session_id}:{upto}")],
        )
        return session, upto, ""

    def readiness_checks(self, project_root):
        return []

    def setup_actions(self):
        return []

    def run_setup_action(self, action_id, project_root):  # pragma: no cover
        raise NotImplementedError

    def match_change_attribution(self, change_rows, observed_sessions, *, should_stop=None):
        return []


class _FileAdapter(_DatabaseAdapter):
    """File sources, and a parse with the fixed signature the Claude Code and
    Codex overrides share: no ``source`` or ``upto`` keyword is accepted."""

    def discover_transcripts(self, project_root: Path | None = None) -> TranscriptDiscovery:
        discovery = super().discover_transcripts(project_root)
        for source in discovery.sources:
            source.kind = "file"
            source.database = None
        return discovery

    def transcript_source_stats(self, sources):
        return ProviderAdapter.transcript_source_stats(self, sources)

    def transcript_source_stat(self, source):
        return ProviderAdapter.transcript_source_stat(self, source)

    def parse_transcript_incrementally(self, path_or_source_id, *, previous_session=None, offset=0, pending_text=""):
        path = Path(path_or_source_id)
        self.parses.append({"session_id": path.stem, "offset": offset})
        session = ObservedSession(
            session_id=path.stem,
            provider=self.provider_name,
            transcript_path=path,
            transcript_source_id=path.stem,
        )
        return session, path.stat().st_size, ""


def _watcher(tmp_path: Path, session_ids: list[str], **kwargs) -> tuple[_DatabaseAdapter, TranscriptWatcher]:
    root = tmp_path / "project"
    root.mkdir(exist_ok=True)
    adapter = _DatabaseAdapter(root, tmp_path / "harness.db", session_ids)
    return adapter, TranscriptWatcher(adapter, root, **kwargs)


def test_a_database_source_is_parsed_up_to_its_stat_and_grows_from_there(tmp_path: Path) -> None:
    adapter, watcher = _watcher(tmp_path, ["s1"])
    adapter.set_stat("s1", 5)

    watcher.poll()
    adapter.set_stat("s1", 9)
    result = watcher.poll()

    first, second = adapter.parses
    assert (first["previous"], first["offset"], first["upto"]) == (None, 0, 5)
    assert first["source"].kind == "database" and first["source"].database == adapter.database
    assert second["previous"] is not None and (second["offset"], second["upto"]) == (5, 9)
    assert [session.session_id for session in result.sessions] == ["s1"]


def test_a_database_source_whose_size_equals_its_offset_is_up_to_date(tmp_path: Path) -> None:
    """The parse returns the bound it read to, so equality is not the in-place
    rewrite it is for a file: a moved mtime alone extends the cached session."""
    adapter, watcher = _watcher(tmp_path, ["s1"])
    adapter.set_stat("s1", 5, mtime=100)
    watcher.poll()

    assert watcher.poll().changed_sources == []
    adapter.set_stat("s1", 5, mtime=200)
    watcher.poll()

    assert len(adapter.parses) == 2
    assert adapter.parses[1]["previous"] is not None
    assert (adapter.parses[1]["offset"], adapter.parses[1]["upto"]) == (5, 5)


def test_a_sequence_that_goes_backwards_is_read_from_zero(tmp_path: Path) -> None:
    adapter, watcher = _watcher(tmp_path, ["s1"])
    adapter.set_stat("s1", 9)
    watcher.poll()
    adapter.set_stat("s1", 4)

    watcher.poll()

    assert (adapter.parses[1]["previous"], adapter.parses[1]["offset"], adapter.parses[1]["upto"]) == (
        None,
        0,
        4,
    )


def test_a_replaced_database_re_reads_the_session_rather_than_rejecting_it(tmp_path: Path) -> None:
    adapter, watcher = _watcher(tmp_path, ["s1"])
    adapter.set_stat("s1", 9, inode=7)
    watcher.poll()
    adapter.set_stat("s1", 9, inode=8)

    result = watcher.poll()

    assert (adapter.parses[1]["previous"], adapter.parses[1]["offset"]) == (None, 0)
    assert [source.session_id for source in result.discovery.sources] == ["s1"]
    assert not any(
        row.membership_reason == "source_identity_changed" for row in result.discovery.classifications
    )
    assert [session.session_id for session in result.sessions] == ["s1"]


def test_an_export_era_cursor_under_the_same_path_is_retired_the_same_way(tmp_path: Path) -> None:
    """The export file's own device and inode under the session's path: the
    first database stat differs, and the session is read whole."""
    root = tmp_path / "project"
    root.mkdir()
    adapter = _DatabaseAdapter(root, tmp_path / "harness.db", ["s1"])
    state = {
        "schema": 2,
        "ownership_policy": 1,
        "sources": {
            str(adapter.path("s1")): {
                "size": 48000, "mtime_ns": 1, "offset": 48000, "session_id": "s1",
                "parent_session_id": None, "device": 99, "inode": 4242,
            }
        },
    }
    watcher = TranscriptWatcher(adapter, root, cursor_state=state)
    adapter.set_stat("s1", 27)

    result = watcher.poll()

    assert (adapter.parses[0]["previous"], adapter.parses[0]["offset"], adapter.parses[0]["upto"]) == (
        None,
        0,
        27,
    )
    assert [session.session_id for session in result.sessions] == ["s1"]


def test_after_a_restart_a_moved_database_source_is_read_whole(tmp_path: Path) -> None:
    """No cached session to extend, whatever offset the persisted cursor
    carries."""
    adapter, watcher = _watcher(tmp_path, ["s1"])
    adapter.set_stat("s1", 5)
    watcher.poll()
    state = watcher.export_state()

    restarted = TranscriptWatcher(adapter, watcher.project_root, cursor_state=state)
    adapter.set_stat("s1", 9)
    restarted.poll()

    assert (adapter.parses[-1]["previous"], adapter.parses[-1]["offset"], adapter.parses[-1]["upto"]) == (
        None,
        0,
        9,
    )


def test_a_database_source_deleted_after_discovery_takes_the_missing_branch_alone(
    tmp_path: Path,
) -> None:
    adapter, watcher = _watcher(tmp_path, ["gone", "here"])
    adapter.set_stat("here", 3)

    result = watcher.poll()

    assert [session.session_id for session in result.sessions] == ["here"]
    assert [parse["session_id"] for parse in adapter.parses] == ["here"]
    assert {session.session_id for session in watcher.observe_sessions()} == {"here"}


def test_an_unreadable_database_source_is_unavailable_alone(tmp_path: Path) -> None:
    adapter, watcher = _watcher(tmp_path, ["broken", "here"])
    adapter.stats[str(adapter.path("broken"))] = OSError("database is locked")
    adapter.set_stat("here", 3)

    assert [session.session_id for session in watcher.poll().sessions] == ["here"]


def test_a_failing_batch_leaves_every_source_unavailable_without_raising(tmp_path: Path) -> None:
    adapter, watcher = _watcher(tmp_path, ["s1", "s2"])
    adapter.batch_error = OSError("disk I/O error")

    result = watcher.poll()

    assert result.sessions == [] and adapter.parses == []


def test_a_missing_file_source_leaves_the_others_refreshed(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    adapter = _FileAdapter(root, tmp_path / "unused.db", ["missing", "present"])
    adapter.path("present").parent.mkdir(parents=True)
    adapter.path("present").write_text("{}\n", encoding="utf-8")
    watcher = TranscriptWatcher(adapter, root)

    result = watcher.poll()

    assert [session.session_id for session in result.sessions] == ["present"]


def test_a_file_source_is_parsed_without_the_database_keywords(tmp_path: Path) -> None:
    """The fixed-signature parse of the Claude Code and Codex adapters is
    called as before: `source` and `upto` are for database sources only."""
    root = tmp_path / "project"
    root.mkdir()
    adapter = _FileAdapter(root, tmp_path / "unused.db", ["present"])
    adapter.path("present").parent.mkdir(parents=True)
    adapter.path("present").write_text("{}\n", encoding="utf-8")

    TranscriptWatcher(adapter, root).poll()

    assert adapter.parses == [{"session_id": "present", "offset": 0}]


def test_a_reclassified_source_keeps_its_database(tmp_path: Path) -> None:
    adapter, watcher = _watcher(tmp_path, ["s1"])
    adapter.set_stat("s1", 5)
    watcher.poll()
    original = adapter.discover_transcripts

    def reparented(project_root=None):
        discovery = original(project_root)
        discovery.sources[0].parent_session_id = "someone-else"
        return discovery

    adapter.discover_transcripts = reparented  # type: ignore[method-assign]
    result = watcher.poll()

    [row] = [row for row in result.discovery.classifications if row.session_id == "s1"]
    assert row.membership_reason == "source_identity_changed"
    assert (row.kind, row.database) == ("database", adapter.database)


def test_a_file_source_is_stat_ed_at_its_own_turn(tmp_path: Path) -> None:
    """Only database sources share the pass's batch: a file that grows while
    an earlier source is parsed is stat-ed after that parse, so the next pass
    does not read it again from zero."""
    root = tmp_path / "project"
    root.mkdir()
    adapter = _FileAdapter(root, tmp_path / "unused.db", ["a", "b"])
    for name in ("a", "b"):
        adapter.path(name).parent.mkdir(parents=True, exist_ok=True)
        adapter.path(name).write_text("{}\n", encoding="utf-8")
    original = _FileAdapter.parse_transcript_incrementally

    def parse_a_while_b_grows(self, path_or_source_id, **kwargs):
        if Path(path_or_source_id).stem == "a":
            with adapter.path("b").open("a", encoding="utf-8") as handle:
                handle.write("{}\n")
        return original(self, path_or_source_id, **kwargs)

    adapter.parse_transcript_incrementally = parse_a_while_b_grows.__get__(adapter)  # type: ignore[method-assign]
    watcher = TranscriptWatcher(adapter, root)
    watcher.poll()
    adapter.parses.clear()

    assert watcher.poll().changed_sources == []
    assert adapter.parses == []


class _RaisingAdapter(_DatabaseAdapter):
    """A batch that raises something other than ``OSError``, or one entry
    that is such an error."""

    def __init__(self, *args, raise_batch: bool, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.raise_batch = raise_batch

    def transcript_source_stats(self, sources):
        if self.raise_batch:
            raise ValueError("invalid literal for int() with base 10: 'x'")
        stats = super().transcript_source_stats(sources)
        stats[str(self.path("bad"))] = ValueError("a corrupt column")
        return stats


def test_any_exception_from_the_batch_is_each_sources_error_not_the_passs(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    adapter = _RaisingAdapter(root, tmp_path / "harness.db", ["here"], raise_batch=True)
    adapter.set_stat("here", 3)

    result = TranscriptWatcher(adapter, root).poll()

    assert result.sessions == [] and adapter.parses == []


def test_an_exception_in_one_entry_costs_that_source_alone(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    adapter = _RaisingAdapter(root, tmp_path / "harness.db", ["bad", "here"], raise_batch=False)
    adapter.set_stat("here", 3)

    result = TranscriptWatcher(adapter, root).poll()

    assert [session.session_id for session in result.sessions] == ["here"]


def test_the_base_batch_turns_any_stat_exception_into_that_sources_error(tmp_path: Path) -> None:
    """The default batch wraps each source's stat on its own: a non-OSError
    becomes that source's OSError (its cause kept), the others are stat-ed."""
    root = tmp_path / "project"
    root.mkdir()
    adapter = _FileAdapter(root, tmp_path / "unused.db", ["good", "bad"])
    adapter.path("good").parent.mkdir(parents=True)
    adapter.path("good").write_text("{}\n", encoding="utf-8")
    sources = adapter.discover_transcripts(root).sources
    original = ProviderAdapter.transcript_source_stat

    def stat(self, source):
        if source.session_id == "bad":
            raise ValueError("a corrupt column")
        return original(self, source)

    adapter.transcript_source_stat = stat.__get__(adapter)  # type: ignore[method-assign]

    stats = ProviderAdapter.transcript_source_stats(adapter, sources)

    bad = stats[str(adapter.path("bad"))]
    assert isinstance(bad, OSError) and isinstance(bad.__cause__, ValueError)
    assert stats[str(adapter.path("good"))].st_size == 3


# --- the calls a poll reports as new ----------------------------------------------


_T0 = datetime(2026, 11, 1, tzinfo=UTC)


class _CallsAdapter(_DatabaseAdapter):
    """Each read returns the session with the calls the test last set, the
    way a reader that reads the session whole after an undo returns it."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.calls: list[ToolCallObservation] = []

    def parse_transcript_incrementally(self, path_or_source_id, **kwargs):
        session, offset, pending = super().parse_transcript_incrementally(path_or_source_id, **kwargs)
        session.turns[0].tool_calls = list(self.calls)
        return session, offset, pending


def _call(call_id: str, minute: int, name: str = "openphysics_graph_store_node") -> ToolCallObservation:
    return ToolCallObservation(
        call_id=call_id, name=name, arguments=None, timestamp=_T0 + timedelta(minutes=minute)
    )


def _calls_watcher(tmp_path: Path) -> tuple[_CallsAdapter, TranscriptWatcher]:
    root = tmp_path / "project"
    root.mkdir(exist_ok=True)
    adapter = _CallsAdapter(root, tmp_path / "harness.db", ["s1"])
    return adapter, TranscriptWatcher(adapter, root)


def test_the_calls_that_replaced_undone_ones_are_reported_as_new(tmp_path: Path) -> None:
    """Three calls observed; an undo takes the last two and two replacement
    calls follow, so the session read whole holds three calls again. The two
    replacements are new evidence, wherever they sit."""
    adapter, watcher = _calls_watcher(tmp_path)
    adapter.calls = [_call("call_1", 1), _call("call_2", 2), _call("call_3", 3)]
    adapter.set_stat("s1", 5)
    assert watcher.poll().new_call_spans == [(_T0 + timedelta(minutes=1), _T0 + timedelta(minutes=3))]

    adapter.calls = [_call("call_1", 1), _call("call_4", 40), _call("call_5", 50)]
    adapter.set_stat("s1", 9)

    assert watcher.poll().new_call_spans == [
        (_T0 + timedelta(minutes=40), _T0 + timedelta(minutes=50))
    ]


def test_a_read_that_only_lost_calls_reports_none_as_new(tmp_path: Path) -> None:
    adapter, watcher = _calls_watcher(tmp_path)
    adapter.calls = [_call("call_1", 1), _call("call_2", 2)]
    adapter.set_stat("s1", 5)
    watcher.poll()

    adapter.calls = [_call("call_1", 1)]
    adapter.set_stat("s1", 9)

    assert watcher.poll().new_call_spans == []


@pytest.mark.parametrize(
    ("replacement", "new"),
    [
        (_call("", 5), [(_T0 + timedelta(minutes=5), _T0 + timedelta(minutes=5))]),
        (_call("", 2, name="openphysics_graph_store_prenode"),
         [(_T0 + timedelta(minutes=2), _T0 + timedelta(minutes=2))]),
        (_call("", 2), []),
    ],
    ids=["a later call", "another tool at the same moment", "the same call"],
)
def test_a_call_without_an_id_is_known_by_its_time_and_name(
    tmp_path: Path, replacement: ToolCallObservation, new: list
) -> None:
    adapter, watcher = _calls_watcher(tmp_path)
    adapter.calls = [_call("", 1), _call("", 2)]
    adapter.set_stat("s1", 5)
    watcher.poll()

    adapter.calls = [_call("", 1), replacement]
    adapter.set_stat("s1", 9)

    assert watcher.poll().new_call_spans == new


def test_a_source_read_from_its_first_row_again_reports_every_call(tmp_path: Path) -> None:
    """A sequence that goes backwards reads the session from its first row,
    which carries no known tail: every call it holds is new evidence again."""
    adapter, watcher = _calls_watcher(tmp_path)
    adapter.calls = [_call("call_1", 1), _call("call_2", 2)]
    adapter.set_stat("s1", 5)
    watcher.poll()

    adapter.set_stat("s1", 2)

    assert watcher.poll().new_call_spans == [(_T0 + timedelta(minutes=1), _T0 + timedelta(minutes=2))]
    assert adapter.parses[-1]["offset"] == 0


def test_a_repeated_identity_counts_once_per_call(tmp_path: Path) -> None:
    """Two calls under one id, then three: the third is new."""
    adapter, watcher = _calls_watcher(tmp_path)
    adapter.calls = [_call("call_1", 1), _call("call_1", 1)]
    adapter.set_stat("s1", 5)
    watcher.poll()

    adapter.calls = [_call("call_1", 1), _call("call_1", 1), _call("call_1", 1)]
    adapter.set_stat("s1", 9)

    assert watcher.poll().new_call_spans == [(_T0 + timedelta(minutes=1), _T0 + timedelta(minutes=1))]


def test_a_call_with_an_id_is_known_by_it_over_its_time_and_name(tmp_path: Path) -> None:
    """Two calls at one moment to one tool, the second replaced by a third:
    the ids tell them apart."""
    adapter, watcher = _calls_watcher(tmp_path)
    adapter.calls = [_call("call_1", 1), _call("call_2", 1)]
    adapter.set_stat("s1", 5)
    watcher.poll()

    adapter.calls = [_call("call_1", 1), _call("call_3", 1)]
    adapter.set_stat("s1", 9)

    assert watcher.poll().new_call_spans == [(_T0 + timedelta(minutes=1), _T0 + timedelta(minutes=1))]


def test_the_calls_are_compared_with_the_last_read_alone(tmp_path: Path) -> None:
    """A call one read lost and the next read holds again is new to that
    read: what counts as seen is what the last read held, not every read's."""
    adapter, watcher = _calls_watcher(tmp_path)
    adapter.calls = [_call("call_1", 1), _call("call_2", 2)]
    adapter.set_stat("s1", 5)
    watcher.poll()
    adapter.calls = [_call("call_1", 1)]
    adapter.set_stat("s1", 9)
    assert watcher.poll().new_call_spans == []

    adapter.calls = [_call("call_1", 1), _call("call_2", 2)]
    adapter.set_stat("s1", 12)

    assert watcher.poll().new_call_spans == [(_T0 + timedelta(minutes=2), _T0 + timedelta(minutes=2))]


def test_a_source_gone_from_a_complete_discovery_leaves_nothing_behind(tmp_path: Path) -> None:
    adapter, watcher = _calls_watcher(tmp_path)
    adapter.calls = [_call("call_1", 1)]
    adapter.set_stat("s1", 5)
    watcher.poll()
    key = str(adapter.path("s1"))
    assert key in watcher._seen_calls

    adapter.session_ids = []
    watcher.poll()

    assert key not in watcher._cursor_state
    assert key not in watcher._session_cache
    assert key not in watcher._seen_calls

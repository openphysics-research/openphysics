"""A daemon restarted in the middle of a history stores what one that ran all
along stores.

One synthetic history, played twice into two projects of the same shape: once
under a service that syncs throughout, once under a service replaced by a new
one in the middle, which starts from the cursors the first left. The history
has a session that grows, a delegation, Wolfram evaluations, and a quiet
session — its transcript complete before the restart and never touched after —
whose node is written only after the restart, so its change row and its
provenance rest on a session the new service holds only by restoring it. The
stored sessions, turns, delegation events, the attribution of every change
row, the provenance rows and the cursor file are the same in both, timestamps
of the store's own clock, generated ids and compose hashes aside.

The same histories hold what one tick stores before it attributes: a turn
that lands after the tick's poll, read by the tick after its selection of
change rows or first by another reader, is stored before the matcher can
name it, stays pending for the next poll, and survives a tick that ends
there. A tick that selects no change row checks its reports against every
session the watcher maintains.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import pytest

import openphysics.store  # noqa: F401  (the store modules whose clock the test sets)
from openphysics.logging import read_log_records
from openphysics.providers.claude_code.adapter import ClaudeCodeAdapter
from openphysics.providers.claude_code_paths import project_transcript_dir
from openphysics.service import BackendService

_MAIN = "11111111-1111-4111-8111-111111111111"
_QUIET = "22222222-2222-4222-8222-222222222222"
_CHILD = "33333333-3333-4333-8333-333333333333"
_WOLFRAM_OUTPUT = {"output": "x^3/3", "backend": "mathematica"}


def _stamp(base: datetime, seconds: int) -> str:
    return (base + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")


# --- the histories ------------------------------------------------------------


class _Claude:
    """Claude Code transcripts under the ``.claude`` folder of the world's own home."""

    provider = "claude_code"

    def __init__(self, world: Path, root: Path, base: datetime, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("HOME", str(world / "home"))
        self.directory = project_transcript_dir(ClaudeCodeAdapter().claude_paths, root)
        self.base = base

    def _envelope(self, session: str, kind: str, second: int, prompt: str, message: dict) -> dict:
        return {
            "type": kind,
            "message": message,
            "promptId": prompt,
            "uuid": f"{session[:8]}-{kind}-{prompt}-{second}",
            "timestamp": _stamp(self.base, second),
            "sessionId": session,
        }

    def _turn(self, session: str, prompt: str, second: int, blocks: list[tuple[dict, Any]]) -> list[dict]:
        rows = [self._envelope(session, "user", second, prompt, {"role": "user", "content": f"work on {prompt}"})]
        for offset, (block, result) in enumerate(blocks, start=1):
            at = second + 2 * offset
            rows.append(
                self._envelope(
                    session, "assistant", at - 1, prompt,
                    {"model": "claude-opus-4-6", "role": "assistant", "content": [block]},
                )
            )
            rows.append(
                self._envelope(
                    session, "user", at, prompt,
                    {"role": "user", "content": [{"type": "tool_result", "tool_use_id": block["id"], "content": result}]},
                )
            )
        rows.append(
            self._envelope(
                session, "assistant", second + 2 * len(blocks) + 1, prompt,
                {"model": "claude-opus-4-6", "role": "assistant", "content": [{"type": "text", "text": "Done."}],
                 "stop_reason": "end_turn"},
            )
        )
        return rows

    @staticmethod
    def _store(call_id: str, label: str) -> tuple[dict, Any]:
        return (
            {"type": "tool_use", "id": call_id, "name": "mcp__openphysics__graph_store_node",
             "input": {"label": label, "content": "x"}},
            "ok",
        )

    @staticmethod
    def _wolfram(call_id: str) -> tuple[dict, Any]:
        return (
            {"type": "tool_use", "id": call_id, "name": "mcp__openphysics__cap_mathematica_evaluate",
             "input": {"expression": "Integrate[x^2, x]", "libraries": ["ScalarPkg`"]}},
            [{"type": "text", "text": json.dumps(_WOLFRAM_OUTPUT)}],
        )

    def first(self) -> None:
        delegate = (
            {"type": "tool_use", "id": "toolu_agent", "name": "Agent",
             "input": {"subagent_type": "openphysics-curator", "prompt": "curate NODE_M1"}},
            "done",
        )
        _write(self.directory / f"{_MAIN}.jsonl",
               self._turn(_MAIN, "m-1", 0, [delegate, self._wolfram("toolu_m1_w"), self._store("toolu_m1", "NODE_M1")]))
        _write(self.directory / f"{_QUIET}.jsonl",
               self._turn(_QUIET, "q-1", 20, [self._wolfram("toolu_q_w"), self._store("toolu_q", "NODE_Q")]))

    def grow(self, turn: int, *, label: str | None = None, second: int | None = None) -> None:
        _write(self.directory / f"{_MAIN}.jsonl",
               self._turn(_MAIN, f"m-{turn}", 20 * turn if second is None else second,
                          [self._store(f"toolu_m{turn}", label or f"NODE_M{turn}")]))


class _Codex:
    """Codex rollouts under ``<world>/.codex``."""

    provider = "codex"

    def __init__(self, world: Path, root: Path, base: datetime, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("HOME", str(world / "home"))
        codex_home = world / ".codex"
        monkeypatch.setenv("CODEX_HOME", str(codex_home))
        self.sessions = codex_home / "sessions" / "2026" / "11" / "05"
        self.root = root
        self.base = base

    def _header(self, session: str, second: int, **extra: Any) -> dict:
        return {
            "timestamp": _stamp(self.base, second),
            "type": "session_meta",
            "payload": {
                "id": session,
                "timestamp": _stamp(self.base, second),
                "cwd": str(self.root),
                "originator": "codex_vscode",
                "model": "gpt-5.4",
                **extra,
            },
        }

    def _turn(self, turn: str, second: int, calls: list[tuple[str, str, dict, str]]) -> list[dict]:
        rows = [{"timestamp": _stamp(self.base, second), "type": "event_msg",
                 "payload": {"type": "task_started", "turn_id": turn}}]
        for offset, (call_id, name, arguments, output) in enumerate(calls, start=1):
            at = second + 2 * offset
            rows.append({"timestamp": _stamp(self.base, at - 1), "type": "response_item",
                         "payload": {"type": "function_call", "name": name, "namespace": "mcp__openphysics__",
                                     "arguments": json.dumps(arguments), "call_id": call_id}})
            rows.append({"timestamp": _stamp(self.base, at), "type": "response_item",
                         "payload": {"type": "function_call_output", "call_id": call_id, "output": output}})
        rows.append({"timestamp": _stamp(self.base, second + 2 * len(calls) + 1), "type": "event_msg",
                     "payload": {"type": "task_complete", "turn_id": turn}})
        return rows

    @staticmethod
    def _store(call_id: str, label: str) -> tuple[str, str, dict, str]:
        return (call_id, "graph_store_node", {"label": label, "content": "x"}, "ok")

    @staticmethod
    def _wolfram(call_id: str) -> tuple[str, str, dict, str]:
        return (call_id, "evaluate_wolfram", {"expression": "Integrate[x^2, x]", "libraries": ["ScalarPkg`"]},
                json.dumps(_WOLFRAM_OUTPUT))

    def first(self) -> None:
        _write(self.sessions / f"rollout-{_MAIN}.jsonl",
               [self._header(_MAIN, 0), *self._turn("m-1", 0, [self._wolfram("m1-w"), self._store("m1", "NODE_M1")])])
        spawn = {"subagent": {"thread_spawn": {"parent_thread_id": _MAIN, "depth": 1, "agent_path": "/root/curator_r0",
                                               "agent_nickname": "Zeno", "agent_role": "openphysics-curator"}}}
        _write(self.sessions / f"rollout-{_CHILD}.jsonl",
               [self._header(_CHILD, 8, parent_thread_id=_MAIN, source=spawn, thread_source="subagent",
                             agent_nickname="Zeno", agent_role="openphysics-curator")])
        _write(self.sessions / f"rollout-{_QUIET}.jsonl",
               [self._header(_QUIET, 20),
                *self._turn("q-1", 20, [self._wolfram("q-w"), self._store("q", "NODE_Q")])])

    def grow(self, turn: int, *, label: str | None = None, second: int | None = None) -> None:
        _write(self.sessions / f"rollout-{_MAIN}.jsonl",
               self._turn(f"m-{turn}", 20 * turn if second is None else second,
                          [self._store(f"m{turn}", label or f"NODE_M{turn}")]))


# --- one world -------------------------------------------------------------------


class _StoreClock:
    """The store's own clock, set by the history: a change row's time decides
    which calls are near enough to have written it, so the two worlds write
    every row at the same instant."""

    def __init__(self, base: datetime, monkeypatch: pytest.MonkeyPatch) -> None:
        self.base = base
        self.seconds = 0
        for name, module in list(sys.modules.items()):
            if name.startswith("openphysics.store") and callable(getattr(module, "utc_now", None)):
                monkeypatch.setattr(module, "utc_now", self.now)

    def now(self) -> str:
        return _stamp(self.base, self.seconds)


def _settle(service: BackendService) -> None:
    for _ in range(6):
        if service.sync_transcripts().get("skipped"):
            return
    raise AssertionError("transcript sync never settled")


def _store_node(service: BackendService, label: str) -> None:
    service.store.store_node(
        label=label,
        description=label,
        content=r"\frac{x^3}{3}",
        variables_introduced=[],
        variables_used=[],
        assumptions=[],
        actor="agent",
    )


def _play(
    world: Path,
    history_class: Callable[..., Any],
    base: datetime,
    monkeypatch: pytest.MonkeyPatch,
    *,
    restart: bool,
) -> dict[str, Any]:
    root = world / "project"
    (root / ".git").mkdir(parents=True)
    history = history_class(world, root, base, monkeypatch)
    clock = _StoreClock(base, monkeypatch)
    history.first()
    clock.seconds = 10
    service = BackendService(root)
    service.initialize_project()
    if history.provider != "claude_code":
        service.update_provider_setting(history.provider)
    _store_node(service, "NODE_M1")
    _settle(service)

    history.grow(2)
    clock.seconds = 50
    _store_node(service, "NODE_M2")
    _settle(service)

    if restart:
        service = BackendService(root)

    clock.seconds = 70
    _store_node(service, "NODE_Q")
    history.grow(3)
    _store_node(service, "NODE_M3")
    _settle(service)
    return _dump(service, world)


_STORE_CLOCK = {"created_at"}
_COMPOSE = {"staffing_snapshot_hash", "composed_bundle_hash"}


def _dump(service: BackendService, world: Path) -> dict[str, Any]:
    encoded = project_transcript_dir(
        ClaudeCodeAdapter(claude_home=world / "home" / ".claude").claude_paths, world / "project"
    ).name

    def normal(value: Any) -> Any:
        if isinstance(value, str):
            return value.replace(encoded, "<project>").replace(str(world), "<world>")
        return value

    connection = sqlite3.connect(service.paths.db_path)
    connection.row_factory = sqlite3.Row
    try:
        def rows(sql: str, skip: set[str] = frozenset()) -> list[dict[str, Any]]:
            return [
                {key: normal(row[key]) for key in row.keys() if key not in skip}
                for row in connection.execute(sql)
            ]

        dump = {
            "agent_sessions": rows("SELECT * FROM agent_sessions ORDER BY session_id", _COMPOSE),
            "turns": rows("SELECT * FROM turns ORDER BY turn_id"),
            "delegation_events": rows("SELECT * FROM delegation_events ORDER BY delegation_event_id"),
            "change_log": rows(
                "SELECT id, target_kind, target_label_snapshot, operation, field, session_id, turn_id,"
                " attribution_status FROM change_log ORDER BY id"
            ),
            "provenance": rows(
                "SELECT n.label, p.backend, p.input, p.output, p.libraries_json, p.session_id"
                " FROM provenance p JOIN nodes n ON n.node_id = p.node_id ORDER BY n.label, p.input"
            ),
        }
    finally:
        connection.close()
    cursors = service.paths.load_transcript_cursors()
    dump["cursors"] = {
        normal(path): {key: value for key, value in entry.items() if key not in {"mtime_ns", "device", "inode"}}
        for path, entry in cursors["sources"].items()
    }
    return dump


@pytest.mark.parametrize("history_class", [_Claude, _Codex], ids=["claude_code", "codex"])
def test_a_restart_in_the_middle_stores_what_a_service_that_ran_all_along_stores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, history_class: Callable[..., Any]
) -> None:
    base = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)

    continuous = _play(tmp_path / "a", history_class, base, monkeypatch, restart=False)
    restarted = _play(tmp_path / "b", history_class, base, monkeypatch, restart=True)

    # The history did what it is for: the quiet session's write is attributed
    # to its turn, and its evaluation is the provenance of its node.
    quiet = [row for row in continuous["change_log"] if row["target_label_snapshot"] == "NODE_Q"]
    assert [(row["session_id"], row["turn_id"]) for row in quiet] == [(_QUIET, "q-1")]
    assert {row["label"] for row in continuous["provenance"]} == {"NODE_M1", "NODE_Q"}
    assert continuous["delegation_events"]
    assert len(continuous["cursors"]) >= 2
    assert sum(row["session_id"] == _MAIN for row in continuous["turns"]) == 3

    for table in continuous:
        assert restarted[table] == continuous[table], table


# --- a turn that lands after a tick's poll ------------------------------------------


def _a_world(
    world: Path,
    history_class: Callable[..., Any],
    base: datetime,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Any, _StoreClock, BackendService]:
    """The history up to the main session's second turn, stored and settled,
    with the store's clock at 70 s."""
    root = world / "project"
    (root / ".git").mkdir(parents=True)
    history = history_class(world, root, base, monkeypatch)
    clock = _StoreClock(base, monkeypatch)
    history.first()
    clock.seconds = 10
    service = BackendService(root)
    service.initialize_project()
    if history.provider != "claude_code":
        service.update_provider_setting(history.provider)
    _store_node(service, "NODE_M1")
    history.grow(2)
    _store_node(service, "NODE_M2")
    _settle(service)
    clock.seconds = 70
    return root, history, clock, service


def _land_once(
    monkeypatch: pytest.MonkeyPatch, owner: Any, name: str, land: Callable[[], None]
) -> Callable[[], bool]:
    """Wrap ``owner.name`` so that its first call runs ``land`` first. The
    returned function puts the original back and answers whether ``land``
    ran."""
    original = getattr(owner, name)
    landed: list[bool] = []

    def wrapped(*args: Any, **kwargs: Any) -> Any:
        if not landed:
            landed.append(True)
            land()
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, name, wrapped)

    def restore() -> bool:
        monkeypatch.setattr(owner, name, original)
        return bool(landed)

    return restore


def _play_a_late_turn(
    world: Path,
    history_class: Callable[..., Any],
    base: datetime,
    monkeypatch: pytest.MonkeyPatch,
    *,
    restart: bool,
    during: str = "provenance",
) -> dict[str, Any]:
    """The history up to the quiet session's write, whose tick sees the main
    session's third turn land after its poll — appended, with the node its
    call wrote, from inside the tick: from its provenance record, after the
    matcher, or from its selection of change rows, before the matcher's read.
    Then the service runs on, or a new one starts over the cursor file that
    tick wrote."""
    root, history, _, service = _a_world(world, history_class, base, monkeypatch)
    _store_node(service, "NODE_Q")

    def a_turn_lands() -> None:
        history.grow(3)
        _store_node(service, "NODE_M3")

    owner, name = {
        "provenance": (service, "_record_passive_provenance"),
        "selection": (service.store, "list_change_rows_for_attribution"),
    }[during]
    restore = _land_once(monkeypatch, owner, name, a_turn_lands)
    service.sync_transcripts()
    assert restore()

    if restart:
        service = BackendService(root)
    _settle(service)
    return _dump(service, world)


@pytest.mark.parametrize("history_class", [_Claude, _Codex], ids=["claude_code", "codex"])
def test_a_turn_that_lands_after_a_tick_s_poll_is_stored_by_a_restarted_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, history_class: Callable[..., Any]
) -> None:
    """The cursor file holds what the store holds: the tick that saw the late
    turn wrote the cursor its poll reported up to, so a new service reads the
    turn as new, stores it and attributes its node, as the first service's
    own next tick does."""
    base = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)

    ran_on = _play_a_late_turn(tmp_path / "a", history_class, base, monkeypatch, restart=False)
    restarted = _play_a_late_turn(tmp_path / "b", history_class, base, monkeypatch, restart=True)

    late = [row for row in ran_on["change_log"] if row["target_label_snapshot"] == "NODE_M3"]
    assert [(row["session_id"], row["turn_id"]) for row in late] == [(_MAIN, "m-3")]
    assert "m-3" in {row["turn_id"] for row in ran_on["turns"]}

    for table in ran_on:
        assert restarted[table] == ran_on[table], table


@pytest.mark.parametrize("history_class", [_Claude, _Codex], ids=["claude_code", "codex"])
def test_a_tick_that_stored_a_turn_its_read_found_is_followed_by_a_restart_as_by_a_run_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, history_class: Callable[..., Any]
) -> None:
    """The late turn lands before the tick's read: the tick stores it and
    attributes its node, and writes the cursor its poll reported up to, so the
    store leads the cursor file by that turn. A new service reads the turn
    again and stores what the first service's next tick stores. Guards the
    early store; today's tree raises at that tick."""
    base = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)

    ran_on = _play_a_late_turn(
        tmp_path / "a", history_class, base, monkeypatch, restart=False, during="selection"
    )
    restarted = _play_a_late_turn(
        tmp_path / "b", history_class, base, monkeypatch, restart=True, during="selection"
    )

    late = [row for row in ran_on["change_log"] if row["target_label_snapshot"] == "NODE_M3"]
    assert [(row["session_id"], row["turn_id"]) for row in late] == [(_MAIN, "m-3")]
    for table in ran_on:
        assert restarted[table] == ran_on[table], table


# --- what a tick stores before it attributes ----------------------------------------


def _rows_of(service: BackendService, label: str) -> list[tuple[Any, ...]]:
    connection = sqlite3.connect(service.paths.db_path)
    try:
        return [
            tuple(row)
            for row in connection.execute(
                "SELECT operation, session_id, turn_id FROM change_log"
                " WHERE target_label_snapshot = ? ORDER BY id",
                (label,),
            )
        ]
    finally:
        connection.close()


def _main_turns(service: BackendService) -> list[str]:
    return [row["turn_id"] for row in service.store.list_session_turns(_MAIN)]


def _a_third_turn_lands_in_the_selection(
    monkeypatch: pytest.MonkeyPatch, service: BackendService, history: Any, *, read: bool = False
) -> Callable[[], bool]:
    """The main session's third turn, and the node its call wrote, land from
    inside the tick's selection of change rows, after its poll; with ``read``,
    a reader of a route then parses the turn before the tick's own read."""

    def a_turn_lands() -> None:
        history.grow(3)
        _store_node(service, "NODE_M3")
        if read:
            service.transcripts.observe_sessions()

    return _land_once(monkeypatch, service.store, "list_change_rows_for_attribution", a_turn_lands)


@pytest.mark.parametrize("history_class", [_Claude, _Codex], ids=["claude_code", "codex"])
def test_a_turn_the_tick_reads_after_its_poll_is_stored_before_its_change_is_attributed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, history_class: Callable[..., Any]
) -> None:
    """Fails where the tick attributes a change to a turn only its read after
    the selection parsed, without storing that turn: the attribution's write
    fails on the foreign key to ``turns``, the tick raises and logs
    ``change_attribution_apply_failed``, and the row waits for the next
    tick."""
    base = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
    _, history, _, service = _a_world(tmp_path, history_class, base, monkeypatch)
    _store_node(service, "NODE_Q")
    restore = _a_third_turn_lands_in_the_selection(monkeypatch, service, history)

    service.sync_transcripts()
    assert restore()

    assert "m-3" in _main_turns(service)
    assert _rows_of(service, "NODE_M3") == [("create", _MAIN, "m-3")]
    events = [record.get("event") for record in read_log_records(service.paths)]
    assert "change_attribution_apply_failed" not in events


@pytest.mark.parametrize("history_class", [_Claude, _Codex], ids=["claude_code", "codex"])
def test_a_write_whose_call_lands_after_the_poll_is_not_given_to_an_earlier_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, history_class: Callable[..., Any]
) -> None:
    """A node the third turn created is written again by a fourth turn, whose
    call and row land after the tick's poll. Fails where the tick does not
    store the fourth turn before it attributes the row to it (the tick raises
    on the foreign key to ``turns``), and where the matcher reads the sessions
    as the poll left them: the third turn's call is then the only one that
    names the node, and the row is given to it for good."""
    base = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=5)
    _, history, clock, service = _a_world(tmp_path, history_class, base, monkeypatch)
    history.grow(3)
    clock.seconds = 62
    _store_node(service, "NODE_M3")
    _settle(service)
    clock.seconds = 160
    _store_node(service, "NODE_W")

    def a_later_write_lands() -> None:
        history.grow(4, label="NODE_M3", second=160)
        clock.seconds = 162
        service.store.store_node(
            label="NODE_M3",
            description="NODE_M3",
            content=r"\frac{x^4}{4}",
            variables_introduced=[],
            variables_used=[],
            assumptions=[],
            may_update=True,
            actor="agent",
        )

    restore = _land_once(
        monkeypatch, service.store, "list_change_rows_for_attribution", a_later_write_lands
    )
    service.sync_transcripts()
    assert restore()

    assert _rows_of(service, "NODE_M3") == [("create", _MAIN, "m-3"), ("update", _MAIN, "m-4")]


def test_a_tail_another_reader_parsed_after_the_poll_is_stored_and_reported_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A route's reader parses the late turn between the tick's poll and its
    read. The tick stores it all the same, and the next poll reports the
    session with the span of its new call, as it would have. Guards the
    design; today's tree raises at that tick."""
    base = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
    _, history, _, service = _a_world(tmp_path, _Claude, base, monkeypatch)
    _store_node(service, "NODE_Q")
    restore = _a_third_turn_lands_in_the_selection(monkeypatch, service, history, read=True)

    service.sync_transcripts()
    assert restore()

    assert "m-3" in _main_turns(service)
    assert _rows_of(service, "NODE_M3") == [("create", _MAIN, "m-3")]
    result = service.transcripts.poll()
    assert [path.name for path in result.changed_sources] == [f"{_MAIN}.jsonl"]
    assert result.new_call_spans


@pytest.mark.parametrize("ending", ["the matcher fails", "a stop"])
def test_a_tick_that_ends_after_its_early_store_leaves_the_session_for_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    """The tick has stored the late turn and then ends before it attributes:
    its matcher raises, or a stop is asked for while it scores. The session is
    still pending, and the next ticks attribute the row. Guards the design;
    today's tree raises at that tick."""
    base = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
    _, history, _, service = _a_world(tmp_path, _Claude, base, monkeypatch)
    _store_node(service, "NODE_Q")
    restore = _a_third_turn_lands_in_the_selection(monkeypatch, service, history)

    def fails(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the matcher failed")

    def stops(*args: Any, **kwargs: Any) -> Any:
        service._stop_requested.set()
        return []

    provider = service.provider
    original = provider.match_change_attribution
    monkeypatch.setattr(
        provider, "match_change_attribution", fails if ending == "the matcher fails" else stops
    )
    if ending == "the matcher fails":
        with pytest.raises(RuntimeError, match="the matcher failed"):
            service.sync_transcripts()
    else:
        service.sync_transcripts()
        service._stop_requested.clear()
    assert restore()
    monkeypatch.setattr(provider, "match_change_attribution", original)

    assert "m-3" in _main_turns(service)
    assert [session.session_id for session in service.transcripts.pending_sessions()] == [_MAIN]
    _settle(service)
    assert _rows_of(service, "NODE_M3") == [("create", _MAIN, "m-3")]


_REPORTER = "44444444-4444-4444-8444-444444444444"
_OTHER = "55555555-5555-4555-8555-555555555555"


@pytest.mark.parametrize("woken_by", ["its revision alone", "a changed source"])
def test_a_tick_that_selects_no_change_row_checks_a_report_against_every_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, woken_by: str
) -> None:
    """A report row stamped with the session whose transcript holds its call,
    checked by a tick that selects no change row: one woken by the report's
    revision alone, or by another session's new turn as well. Fails where the
    drift check is handed only the sessions the tick read for the matcher,
    none here, or only those that changed: the report's session is missing,
    and the row is marked ``unobserved`` and its watermark passed for good."""
    base = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=3)
    root = tmp_path / "project"
    (root / ".git").mkdir(parents=True)
    history = _Codex(tmp_path, root, base, monkeypatch)
    clock = _StoreClock(base, monkeypatch)
    _write(
        history.sessions / f"rollout-{_REPORTER}.jsonl",
        [history._header(_REPORTER, 0),
         *history._turn("r-1", 0, [("r1", "comm_write_report", {"brief_id": "brief-1"}, "ok")])],
    )
    _write(
        history.sessions / f"rollout-{_OTHER}.jsonl",
        [history._header(_OTHER, 20),
         *history._turn("o-1", 20, [("o1", "comm_get_brief", {"brief_id": "brief-2"}, "ok")])],
    )
    clock.seconds = 5
    service = BackendService(root)
    service.initialize_project()
    service.update_provider_setting("codex")
    _settle(service)

    clock.seconds = 60
    service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=None,
        round=1,
        payload={
            "summary": "s",
            "success_criteria": [],
            "failure_modes": [],
            "open_questions": [],
            "brief_id": "brief-1",
            "_attribution_layer": "1",
            "_subagent_session_id": _REPORTER,
        },
    )
    if woken_by == "a changed source":
        _write(
            history.sessions / f"rollout-{_OTHER}.jsonl",
            history._turn("o-2", 7200, [("o2", "comm_get_brief", {"brief_id": "brief-2"}, "ok")]),
        )
    selected: list[int] = []
    select = service.store.list_change_rows_for_attribution

    def counted(**kwargs: Any) -> Any:
        rows = select(**kwargs)
        selected.append(len(rows))
        return rows

    monkeypatch.setattr(service.store, "list_change_rows_for_attribution", counted)

    summary = service.sync_transcripts()

    assert selected == [0]
    assert summary["changed_sources"] == (1 if woken_by == "a changed source" else 0)
    assert summary["attribution_drift_findings"] == {"checked": 1, "drift": 0, "unobserved": 0}


# --- reading switched off, or the watcher rebuilt, while a tick runs ---------------


def _set_reading(service: BackendService, enabled: bool) -> None:
    service.paths.update_config(
        lambda config: {
            **config,
            "integration": {**(config.get("integration") or {}), "transcript_reading": enabled},
        }
    )


def _after_the_reads_first_call(
    monkeypatch: pytest.MonkeyPatch, watcher: Any, then: Callable[[], None]
) -> None:
    """Run ``then`` once, right after the watcher's first ``observe_sessions``."""
    original = watcher.observe_sessions
    ran: list[bool] = []

    def observe(*args: Any, **kwargs: Any) -> Any:
        sessions = original(*args, **kwargs)
        if not ran:
            ran.append(True)
            then()
        return sessions

    monkeypatch.setattr(watcher, "observe_sessions", observe)


def test_a_tick_whose_reading_goes_off_between_its_read_and_its_peek_ends_idle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The peek then answers nothing, so the turn the read found is not stored.
    Fails where the tick goes on to attribute: the attribution's write fails on
    the foreign key to ``turns`` and the tick raises. Switched on again, the
    row is attributed."""
    base = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
    _, history, _, service = _a_world(tmp_path, _Claude, base, monkeypatch)
    _store_node(service, "NODE_Q")
    restore = _a_third_turn_lands_in_the_selection(monkeypatch, service, history)
    _after_the_reads_first_call(
        monkeypatch, service.transcripts, lambda: _set_reading(service, False)
    )

    summary = service.sync_transcripts()
    assert restore()

    assert summary["attributions_updated"] == 0
    assert _rows_of(service, "NODE_M3") == [("create", None, None)]
    _set_reading(service, True)
    _settle(service)
    assert _rows_of(service, "NODE_M3") == [("create", _MAIN, "m-3")]


def test_a_watcher_rebuilt_between_the_tick_s_read_and_its_peek_is_not_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A settings change drops the watcher while the tick runs, and the next
    build is a new one. Fails where the tick asks the service for its watcher
    again: the new watcher's peek holds nothing of the read, the turn is not
    stored, and the tick raises on the foreign key to ``turns``."""
    base = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
    _, history, _, service = _a_world(tmp_path, _Claude, base, monkeypatch)
    _store_node(service, "NODE_Q")
    restore = _a_third_turn_lands_in_the_selection(monkeypatch, service, history)
    first = service.transcripts

    def rebuilt() -> None:
        service.invalidate_runtime_state("transcripts")
        service._retired_transcripts = None

    _after_the_reads_first_call(monkeypatch, first, rebuilt)

    service.sync_transcripts()
    assert restore()

    assert service.transcripts is not first
    assert "m-3" in _main_turns(service)
    assert _rows_of(service, "NODE_M3") == [("create", _MAIN, "m-3")]


def _a_reporting_world(
    world: Path, monkeypatch: pytest.MonkeyPatch, *, calls: bool, ago: timedelta,
    known_source: bool = True,
) -> tuple[Any, _StoreClock, BackendService]:
    """A Codex project with a reporter session, its call already written where
    ``calls``, and settled, its history starting ``ago``: a change row the
    store writes a minute in is young, and a tick selects it, where ``ago`` is
    two minutes."""
    base = datetime.now(UTC).replace(microsecond=0) - ago
    root = world / "project"
    (root / ".git").mkdir(parents=True)
    history = _Codex(world, root, base, monkeypatch)
    clock = _StoreClock(base, monkeypatch)
    rows = [history._header(_REPORTER, 0)]
    if calls:
        rows += history._turn("r-1", 0, [("r1", "comm_write_report", {"brief_id": "brief-1"}, "ok")])
    if known_source:
        _write(history.sessions / f"rollout-{_REPORTER}.jsonl", rows)
    clock.seconds = 5
    service = BackendService(root)
    service.initialize_project()
    service.update_provider_setting("codex")
    _settle(service)
    return history, clock, service


def _a_report(
    service: BackendService, *, brief_id: str = "brief-1", stamped_session: str = _REPORTER,
) -> str:
    return service.store.upsert_communication(
        kind="report",
        role_set="calculator",
        target_id=None,
        round=1,
        payload={
            "summary": "s",
            "success_criteria": [],
            "failure_modes": [],
            "open_questions": [],
            "brief_id": brief_id,
            "_attribution_layer": "1",
            "_subagent_session_id": stamped_session,
        },
    )["id"]


def test_the_tick_uses_one_watcher_for_kind_backfill_and_drift_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, clock, service = _a_reporting_world(
        tmp_path, monkeypatch, calls=True, ago=timedelta(hours=3)
    )
    watcher = service.transcripts
    assert service.store.update_session_kind(_REPORTER, "unknown")
    service.store.upsert_session_record(
        {"session_id": "unobserved", "session_kind": "unknown", "provider": "codex"}
    )
    clock.seconds = 60
    _a_report(service)
    lookups = []
    get_watcher = BackendService.transcripts.fget
    assert get_watcher is not None

    def tracked(instance: BackendService) -> Any:
        current = get_watcher(instance)
        lookups.append(current)
        return current

    def rebuild() -> None:
        service.invalidate_runtime_state("transcripts")
        service._retired_transcripts = None

    monkeypatch.setattr(BackendService, "transcripts", property(tracked))
    _after_the_reads_first_call(monkeypatch, watcher, rebuild)

    summary = service.sync_transcripts()

    assert lookups == [watcher]
    assert summary["session_kind_backfilled"] == 1
    assert summary["attribution_drift_findings"] == {"checked": 1, "drift": 0, "unobserved": 0}


@pytest.mark.parametrize("known_source", [True, False], ids=["known source", "new source"])
def test_a_report_written_while_the_matcher_scores_is_checked_against_the_later_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, known_source: bool,
) -> None:
    """A tick that selects a change row reads the sessions for its matcher;
    the report's call line and its row land while the matcher scores. Fails
    where the drift check is handed the matcher's read: the call is not in it,
    and the report is marked ``unobserved`` with its watermark passed for good."""
    history, clock, service = _a_reporting_world(
        tmp_path, monkeypatch, calls=False, ago=timedelta(minutes=2), known_source=known_source
    )
    clock.seconds = 60
    _store_node(service, "NODE_Q")
    provider = service.provider
    original = provider.match_change_attribution
    landed: list[bool] = []

    def a_report_lands(*args: Any, **kwargs: Any) -> Any:
        if not landed:
            landed.append(True)
            _write(
                history.sessions / f"rollout-{_REPORTER}.jsonl",
                ([] if known_source else [history._header(_REPORTER, 80)])
                + history._turn("r-1", 80, [("r1", "comm_write_report", {"brief_id": "brief-1"}, "ok")]),
            )
            clock.seconds = 90
            _a_report(service)
        return original(*args, **kwargs)

    monkeypatch.setattr(provider, "match_change_attribution", a_report_lands)

    summary = service.sync_transcripts()

    assert landed
    assert summary["attribution_drift_findings"] == {"checked": 1, "drift": 0, "unobserved": 0}


@pytest.mark.parametrize("selects", ["no change row", "a change row"])
def test_a_tick_whose_reading_goes_off_before_its_later_read_leaves_the_report_unchecked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, selects: str
) -> None:
    """The later read then returns no session, so the drift check would find
    no report's call. With no change row, fails where the tick goes on to the
    check: the report is marked ``unobserved`` and its watermark passed for
    good. With one, a guard: the check once read the matcher's sessions, and
    is now handed the later read, which the tick does not check while reading
    is off. The tick after reading resumes checks and finds the report."""
    ago = timedelta(hours=3) if selects == "no change row" else timedelta(minutes=2)
    _, clock, service = _a_reporting_world(tmp_path, monkeypatch, calls=True, ago=ago)
    clock.seconds = 60
    _a_report(service)
    if selects == "a change row":
        _store_node(service, "NODE_Q")
    watcher = service.transcripts
    original = watcher.observe_sessions
    reads: list[bool] = []
    # The read before which reading goes off: the tick's one read with no
    # change row, its second with one (the first is the matcher's).
    off_at = 1 if selects == "no change row" else 2

    def off_then_observe(*args: Any, **kwargs: Any) -> Any:
        reads.append(True)
        if len(reads) == off_at:
            _set_reading(service, False)
        return original(*args, **kwargs)

    monkeypatch.setattr(watcher, "observe_sessions", off_then_observe)

    summary = service.sync_transcripts()

    assert len(reads) == off_at
    empty = {"checked": 0, "drift": 0, "unobserved": 0}
    assert summary.get("attribution_drift_findings", empty) == empty
    assert service.store.get_state_value(service._ATTRIBUTION_DRIFT_WATERMARK_KEY) is None
    monkeypatch.setattr(watcher, "observe_sessions", original)
    _set_reading(service, True)
    later = service.sync_transcripts()
    assert later["attribution_drift_findings"] == {"checked": 1, "drift": 0, "unobserved": 0}


def test_a_tick_whose_discovery_fails_leaves_a_new_report_for_a_tick_that_discovers_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The provider's discovery raises for one tick, so the sessions that tick
    reads are none. Fails where the drift check runs over them: the report
    written meanwhile is marked ``unobserved`` and its watermark passed, so no
    later tick checks it. Here the check waits, and the next tick, whose
    discovery is whole, finds the report's call."""
    _, clock, service = _a_reporting_world(
        tmp_path, monkeypatch, calls=True, ago=timedelta(hours=3)
    )
    clock.seconds = 60
    _a_report(service)
    adapter = service.provider

    def fails(*args: Any, **kwargs: Any) -> Any:
        raise OSError("the transcript folder cannot be read for a moment")

    with monkeypatch.context() as patch:
        patch.setattr(adapter, "discover_transcripts", fails)
        failed = service.sync_transcripts()
    later = service.sync_transcripts()

    assert failed["attribution_drift_findings"] == {"checked": 0, "drift": 0, "unobserved": 0}
    assert later["attribution_drift_findings"] == {"checked": 1, "drift": 0, "unobserved": 0}


_NO_FINDINGS = {"checked": 0, "drift": 0, "unobserved": 0}
_ONE_CONFIRMATION = {"checked": 1, "drift": 0, "unobserved": 0}


def _append_report_call(history: _Codex, brief_id: str = "brief-1", second: int = 80) -> None:
    _write(
        history.sessions / f"rollout-{_REPORTER}.jsonl",
        history._turn("late-report", second, [("late", "comm_write_report", {"brief_id": brief_id}, "ok")]),
    )


def _observation(service: BackendService, session_id: str = _REPORTER) -> str | None:
    with sqlite3.connect(service.paths.db_path) as db:
        row = db.execute(
            "SELECT session_id_from_transcript FROM agent_sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
    return row[0] if row else None


def test_a_report_committed_after_the_last_read_waits_for_the_next_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    history, clock, service = _a_reporting_world(
        tmp_path, monkeypatch, calls=False, ago=timedelta(hours=3),
    )
    clock.seconds = 60
    _store_node(service, "NODE_Q")

    def land() -> None:
        _append_report_call(history)
        _a_report(service)

    _after_the_reads_first_call(monkeypatch, service.transcripts, land)

    assert service.sync_transcripts()["attribution_drift_findings"] == _NO_FINDINGS
    assert service.store.get_state_value(service._ATTRIBUTION_DRIFT_WATERMARK_KEY) is None
    assert service.sync_transcripts()["attribution_drift_findings"] == _ONE_CONFIRMATION
    assert _observation(service) == _REPORTER


@pytest.mark.parametrize("failure", ["stat", "parse", "restore"])
def test_an_unreadable_source_leaves_its_report_retryable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str,
) -> None:
    history, clock, service = _a_reporting_world(
        tmp_path, monkeypatch, calls=failure == "restore", ago=timedelta(hours=3),
    )
    clock.seconds = 60
    if failure == "restore":
        service = BackendService(service.paths.root)
    else:
        _append_report_call(history)
    _a_report(service)
    method = "_source_stat" if failure == "stat" else "_parse_and_recheck"

    def fail(*args: Any, **kwargs: Any) -> Any:
        raise OSError("test read failure")

    with monkeypatch.context() as patch:
        patch.setattr(service.transcripts, method, fail)
        assert service.sync_transcripts()["attribution_drift_findings"] == _NO_FINDINGS
        assert service.store.get_state_value(service._ATTRIBUTION_DRIFT_WATERMARK_KEY) is None

    assert service.sync_transcripts()["attribution_drift_findings"] == _ONE_CONFIRMATION
    assert _observation(service) == _REPORTER


def test_incomplete_discovery_records_matches_and_bounds_retries_across_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, clock, service = _a_reporting_world(
        tmp_path, monkeypatch, calls=True, ago=timedelta(hours=3),
    )
    clock.seconds = 60
    unstamped_match = "wrong-session"
    missing = _a_report(service, brief_id="missing")
    confirmed = _a_report(service)
    drift = _a_report(service, stamped_session=unstamped_match)
    batches: list[list[str]] = []

    def incomplete(service: BackendService) -> None:
        watcher = service.transcripts
        discover = watcher.adapter.discover_transcripts
        check = watcher.check_attribution_assumptions

        def partial(*args: Any, **kwargs: Any) -> Any:
            result = discover(*args, **kwargs)
            result.complete = False
            return result

        def observe(rows: list[dict[str, Any]], **kwargs: Any) -> Any:
            batches.append([row["id"] for row in rows])
            return check(rows, **kwargs)

        monkeypatch.setattr(watcher.adapter, "discover_transcripts", partial)
        monkeypatch.setattr(watcher, "check_attribution_assumptions", observe)

    incomplete(service)
    assert service.sync_transcripts()["attribution_drift_findings"] == {
        "checked": 2, "drift": 1, "unobserved": 0,
    }
    assert _observation(service) == _REPORTER
    assert _observation(service, unstamped_match) == _REPORTER
    assert service.store.get_state_value(service._ATTRIBUTION_DRIFT_WATERMARK_KEY) is None

    restarted = BackendService(service.paths.root)
    incomplete(restarted)
    for _ in range(2):
        assert restarted.sync_transcripts()["attribution_drift_findings"] == _NO_FINDINGS
    assert restarted.sync_transcripts()["attribution_drift_findings"] == {
        "checked": 1, "drift": 0, "unobserved": 1,
    }
    _settle(restarted)
    assert batches == [[missing, confirmed, drift], [missing], [missing], [missing]]
    assert restarted.store.get_state_value(service._ATTRIBUTION_DRIFT_WATERMARK_KEY) is not None


def test_a_quiet_drift_backlog_drains_across_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, clock, service = _a_reporting_world(
        tmp_path, monkeypatch, calls=False, ago=timedelta(hours=3),
    )
    clock.seconds = 60
    cap = service._ATTRIBUTION_DRIFT_SYNC_CAP
    with service.store.atomic_write_batch():
        for number in range(cap + 1):
            _a_report(service, brief_id=f"brief-{number}")

    assert service.sync_transcripts()["attribution_drift_findings"]["checked"] == cap
    assert service.sync_transcripts()["attribution_drift_findings"]["checked"] == 1
    assert service.sync_transcripts().get("skipped") is True


def test_a_failed_observation_write_keeps_its_report_before_the_watermark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, clock, service = _a_reporting_world(
        tmp_path, monkeypatch, calls=True, ago=timedelta(hours=3),
    )
    clock.seconds = 60
    _a_report(service)

    def fail(*args: Any, **kwargs: Any) -> None:
        raise OSError("test observation write failure")

    with monkeypatch.context() as patch:
        patch.setattr(service.store, "record_session_transcript_observation", fail)
        assert service.sync_transcripts()["attribution_drift_findings"] == _NO_FINDINGS
        assert service.store.get_state_value(service._ATTRIBUTION_DRIFT_WATERMARK_KEY) is None
    assert _observation(service) is None

    assert service.sync_transcripts()["attribution_drift_findings"] == _ONE_CONFIRMATION
    assert _observation(service) == _REPORTER


def test_a_final_read_that_sampled_disabled_consent_does_not_settle_a_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, clock, service = _a_reporting_world(
        tmp_path, monkeypatch, calls=True, ago=timedelta(hours=3),
    )
    clock.seconds = 60
    _a_report(service)
    watcher = service.transcripts
    observe = watcher.observe_sessions

    def during_disabled_read(*args: Any, **kwargs: Any) -> Any:
        with monkeypatch.context() as patch:
            patch.setattr(watcher, "_reading_enabled", lambda: False)
            return observe(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(watcher, "observe_sessions", during_disabled_read)
        first = service.sync_transcripts()

    assert first.get("attribution_drift_findings", _NO_FINDINGS) == _NO_FINDINGS
    assert service.store.get_state_value(service._ATTRIBUTION_DRIFT_WATERMARK_KEY) is None
    assert service.sync_transcripts()["attribution_drift_findings"] == _ONE_CONFIRMATION

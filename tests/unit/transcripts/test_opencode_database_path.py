"""Which session database the OpenCode adapter observes.

OpenCode names the file ``opencode-<channel>.db`` off the release channels, so
an install built from source writes ``opencode-local.db`` while the channel
rule names ``opencode.db``. Reading the wrong file is silent — every session in
the workspace is classified absent and change attribution matches nothing — so
the adapter asks the binary (``opencode db path``, no model call) and observes
what it answers.

Nothing here spawns a process: every adapter is built with an injected runner,
and the tests that must not probe assert the runner was never called.
"""

from __future__ import annotations

import json
from pathlib import Path

from openphysics.authoring_mode import MARKER_KIND, marker_path
from openphysics.providers.opencode import probe
from openphysics.providers.opencode.adapter import OpenCodeAdapter
from openphysics.providers.opencode_paths import (
    DATABASE_FROM_BINARY,
    DATABASE_FROM_RULE,
    DATABASE_FROM_RULE_SILENT,
    IN_MEMORY_DB,
    OpenCodePaths,
)
from openphysics.providers.opencode.transcripts import reset_change_gate

from opencode_fixture import MAIN_PARENT, build_opencode_database, stage_checkouts


def _runner(answer: str | None):
    """A fake ``opencode`` runner, recording every subcommand it was asked."""
    calls: list[tuple[str, ...]] = []

    def run(args, *, executable, timeout=probe.PROBE_TIMEOUT_SECONDS):
        calls.append(tuple(args))
        return probe.ProbeResult(
            args=tuple(args),
            returncode=0 if answer is not None else 1,
            stdout="" if answer is None else f"{answer}\n",
            stderr="",
            timed_out=False,
        )

    run.calls = calls  # type: ignore[attr-defined]
    return run


def _from_source_install(tmp_path: Path, monkeypatch) -> tuple[Path, Path]:
    """A project, and a database under the name a from-source build opens.

    The environment is staged too: a data directory inside ``tmp_path`` (so the
    channel rule names ``<tmp>/opencode/opencode.db``, which does not exist) and
    a binary the lookup finds, since a probe only runs when one is installed.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.delenv("OPENCODE_DB", raising=False)
    monkeypatch.delenv("OPENCODE_DISABLE_CHANNEL_DB", raising=False)
    monkeypatch.setenv("OPENPHYSICS_OPENCODE_PATH", "/bin/echo")
    root = stage_checkouts(tmp_path / "checkouts")
    data = tmp_path / "data"
    data.mkdir()
    database = build_opencode_database(data / "opencode-local.db", root)
    return root / "main", database


def _rule_database(tmp_path: Path) -> Path:
    """What the channel rule names once ``_from_source_install`` has staged the
    environment — the file OpenCode does not write on a from-source build."""
    return tmp_path / "opencode" / "opencode.db"


def test_the_reader_observes_the_database_the_binary_names(
    tmp_path: Path, monkeypatch
) -> None:
    reset_change_gate()
    project_root, database = _from_source_install(tmp_path, monkeypatch)
    runner = _runner(str(database))

    adapter = OpenCodeAdapter(probe_runner=runner)
    discovery = adapter.discover_transcripts(project_root)

    assert adapter.opencode_paths.database == database
    assert adapter.opencode_paths.database_source == DATABASE_FROM_BINARY
    assert MAIN_PARENT in {str(source.session_id) for source in discovery.sources}
    assert runner.calls == [("db", "path")]  # type: ignore[attr-defined]


def test_the_probe_is_asked_once_per_adapter_not_once_per_call(
    tmp_path: Path, monkeypatch
) -> None:
    """Discovery is polled for the daemon's whole lifetime; a probe per poll
    would spawn a process every few seconds."""
    reset_change_gate()
    project_root, database = _from_source_install(tmp_path, monkeypatch)
    runner = _runner(str(database))

    adapter = OpenCodeAdapter(probe_runner=runner)
    adapter.discover_transcripts(project_root)
    reset_change_gate()
    adapter.discover_transcripts(project_root)
    adapter.parse_transcript(MAIN_PARENT)

    assert runner.calls == [("db", "path")]  # type: ignore[attr-defined]


def test_a_binary_that_does_not_answer_leaves_the_rule_in_charge(
    tmp_path: Path, monkeypatch
) -> None:
    """The fallback is exactly where the adapter stood before the probe: the
    rule's path, named in the classification so the miss is visible."""
    reset_change_gate()
    project_root, database = _from_source_install(tmp_path, monkeypatch)
    runner = _runner(None)

    adapter = OpenCodeAdapter(probe_runner=runner)
    discovery = adapter.discover_transcripts(project_root)

    assert adapter.opencode_paths.database == _rule_database(tmp_path)
    assert adapter.opencode_paths.database_source == DATABASE_FROM_RULE_SILENT
    assert discovery.sources == []
    assert [
        (row.membership_reason, row.path) for row in discovery.classifications
    ] == [("database_missing", _rule_database(tmp_path))]
    assert runner.calls == [("db", "path")]  # type: ignore[attr-defined]
    assert database.exists()


def test_an_in_memory_answer_is_no_file_to_observe(tmp_path: Path, monkeypatch) -> None:
    reset_change_gate()
    project_root, _database = _from_source_install(tmp_path, monkeypatch)
    runner = _runner(IN_MEMORY_DB)

    adapter = OpenCodeAdapter(probe_runner=runner)
    discovery = adapter.discover_transcripts(project_root)

    assert adapter.opencode_paths.database is None
    assert [row.membership_reason for row in discovery.classifications] == [
        "database_in_memory"
    ]
    assert discovery.complete is False


def test_the_authoring_checkout_is_never_probed(tmp_path: Path, monkeypatch) -> None:
    """The OpenPhysics source checkout is not a research project — OpenCode is
    not running against it — so the adapter spawns nothing there."""
    reset_change_gate()
    project_root, database = _from_source_install(tmp_path, monkeypatch)
    marker = marker_path(project_root)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"kind": MARKER_KIND, "version": 1}), encoding="utf-8")
    runner = _runner(str(database))

    adapter = OpenCodeAdapter(probe_runner=runner)
    adapter.discover_transcripts(project_root)

    assert runner.calls == []  # type: ignore[attr-defined]
    assert adapter.opencode_paths.database_source == DATABASE_FROM_RULE


def test_a_caller_that_says_not_to_probe_is_obeyed(tmp_path: Path, monkeypatch) -> None:
    _from_source_install(tmp_path, monkeypatch)
    runner = _runner("/never/asked.db")
    adapter = OpenCodeAdapter(probe_database=False, probe_runner=runner)

    assert adapter.opencode_paths.database_source == DATABASE_FROM_RULE
    assert runner.calls == []  # type: ignore[attr-defined]


def test_paths_handed_in_are_the_answer_already(tmp_path: Path, monkeypatch) -> None:
    _from_source_install(tmp_path, monkeypatch)
    runner = _runner("/never/asked.db")
    given = OpenCodePaths(
        home=tmp_path,
        data=tmp_path / "data",
        config=tmp_path / "config",
        database=tmp_path / "data" / "opencode-local.db",
    )
    adapter = OpenCodeAdapter(opencode_paths=given, probe_runner=runner)

    assert adapter.opencode_paths is given
    assert runner.calls == []  # type: ignore[attr-defined]

"""The test suite's OpenCode version seam (``tests/conftest.py``).

No test depends on the machine's ``opencode``: every test starts with no binary
to find, ``OPENCODE_DB=:memory:``, a reset memo and a wildcard OpenCode 1
verdict, so the OpenCode 1 test modules run against the OpenCode 1 class
unchanged — including the probe-call pins, which hold because the wildcard
answers every executable those tests name and the OpenCode 1 class asks
``db path`` alone.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from openphysics.providers.opencode import OpenCodeAdapter, probe
from openphysics.providers.opencode_paths import find_opencode_executable


def _counting_runner(answer: str):
    calls: list[tuple[str, ...]] = []

    def runner(args, *, executable, timeout=probe.PROBE_TIMEOUT_SECONDS):
        calls.append(tuple(args))
        return probe.ProbeResult(
            args=tuple(args), returncode=0, stdout=f"{answer}\n", stderr="", timed_out=False
        )

    runner.calls = calls  # type: ignore[attr-defined]
    return runner


def test_no_binary_is_found_and_no_database_is_read() -> None:
    assert find_opencode_executable() is None
    assert os.environ["OPENCODE_DB"] == ":memory:"
    assert probe.ladder_verdict() == (probe.DEFAULT_MAJOR, probe.EVIDENCE_DEFAULT)


def test_the_default_seed_is_a_wildcard_opencode_1_verdict() -> None:
    entry = probe.installed_entry()
    assert (entry.version, entry.evidence) == ((1, 18, 26), probe.EVIDENCE_TEST)
    assert probe.installed_major() == 1
    assert type(OpenCodeAdapter()) is OpenCodeAdapter


@pytest.mark.opencode_major(2)
def test_the_marker_selects_the_opencode_2_seed() -> None:
    assert probe.installed_major() == 2
    assert OpenCodeAdapter().harness_major == 2


@pytest.mark.parametrize("executable", ["/bin/echo", "/nowhere/opencode"])
def test_the_wildcard_answers_the_executables_the_pins_name(executable: str) -> None:
    runner = _counting_runner("opencode v2.1.2")
    entry = probe.resolve_version(executable, runner=runner)
    assert entry.major == 1
    assert runner.calls == []  # type: ignore[attr-defined]


def test_the_opencode_1_class_resolves_its_paths_with_db_path_alone(
    tmp_path: Path, monkeypatch
) -> None:
    """The shape of the database-path pins: one probe call, OpenCode 1's."""
    monkeypatch.setattr(probe, "find_opencode_executable", lambda env=None: "/bin/echo")
    runner = _counting_runner(str(tmp_path / "opencode.db"))
    OpenCodeAdapter(probe_runner=runner).opencode_paths
    assert runner.calls == [probe.DATABASE_PATH_ARGS]  # type: ignore[attr-defined]


def test_a_stub_s_own_entry_wins_over_the_wildcard(opencode_stub) -> None:
    stub = opencode_stub(2)
    assert find_opencode_executable() == str(stub.executable)
    assert probe.installed_major() == 2
    assert type(OpenCodeAdapter()).__name__ == "OpenCode2Adapter"


def test_an_unseeded_stub_is_probed_once_the_wildcard_is_gone(opencode_stub) -> None:
    probe.reset_version_memo()
    stub = opencode_stub(1, seed=False)
    assert probe.resolve_version().version == (1, 18, 26)
    assert stub.calls == [probe.VERSION_ARGS]

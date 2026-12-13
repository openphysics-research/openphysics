"""The ``PATH`` the server-process tests hand a server: an entry holding a
harness binary and one the user may not search are dropped, nothing raised.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.integration.server.server_process import _child_env


def test_an_entry_the_user_may_not_search_and_one_holding_a_harness_binary_are_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shut = tmp_path / "shut"
    unsearchable = shut / "bin"
    unsearchable.mkdir(parents=True)
    harness = tmp_path / "harness"
    harness.mkdir()
    (harness / "opencode").write_text("#!/bin/sh\n")
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.setenv("PATH", os.pathsep.join([str(unsearchable), str(harness), str(plain)]))
    shut.chmod(0)
    try:
        if os.access(shut, os.X_OK):
            pytest.skip("this user may search every directory")
        env = _child_env()
    finally:
        shut.chmod(0o700)

    assert env["PATH"].split(os.pathsep) == [str(plain)]

"""The ``project`` readiness check closes the connections it opens.

The check reads the database's stamp and its shape on two direct connections.
``sqlite3.Connection``'s context manager commits or rolls back and does not
close, so each is closed explicitly by the time the check returns.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from openphysics.service import BackendService
from openphysics.store import ensure_project


class _Recorded(sqlite3.Connection):
    closed = False

    def close(self) -> None:
        self.closed = True
        super().close()


def test_the_project_check_has_closed_both_connections_when_it_returns(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ensure_project(project_root)
    service = BackendService(project_root)
    db_path = service.paths.db_path
    opened: list[_Recorded] = []
    real_connect = sqlite3.connect

    def connect(database: Any, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        if Path(str(database)) != db_path:
            return real_connect(database, *args, **kwargs)
        connection = real_connect(database, *args, factory=_Recorded, **kwargs)
        opened.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, "connect", connect)

    (row,) = service._project_readiness_checks()

    assert row.status == "ready", row
    assert len(opened) == 2
    assert all(connection.closed for connection in opened)

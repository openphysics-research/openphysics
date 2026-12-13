"""The graph webview's errors reach the project's operational log.

The webview reports a failure to its extension host, which owns an Output
channel and nothing else — so a dead or reorganized graph view would leave
nothing in ``logs/openphysics.jsonl`` about it.
``POST /log/viewer-error`` is the seam that closes that: the client supplies
the message it already showed the user, and the daemon owns the record.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openphysics import daemon as daemon_module
from openphysics.daemon import create_app
from openphysics.logging import read_log_records
from openphysics.service import BackendService


@pytest.fixture()
def initialized(project_root: Path) -> tuple[BackendService, TestClient]:
    service = BackendService(project_root, process="daemon")
    service.initialize_project()
    return service, TestClient(create_app(service=service))


def _viewer_errors(service: BackendService) -> list[dict]:
    return [
        record
        for record in read_log_records(service.paths)
        if record.get("event") == "graph_viewer_error"
    ]


def test_the_route_writes_one_record_per_report(initialized) -> None:
    service, client = initialized

    response = client.post("/log/viewer-error", json={"message": "renderer threw"})

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    records = _viewer_errors(service)
    assert len(records) == 1
    record = records[0]
    assert record["level"] == "warning"
    assert record["process"] == "daemon"
    assert record["component"] == "extension"
    assert record["context"]["detail"] == "renderer threw"
    # The message is the daemon's; the client cannot write log prose.
    assert record["message"] == "The graph webview reported an error."


def test_a_long_message_is_capped_rather_than_stored_whole(initialized) -> None:
    """Log redaction keeps short explanations. A webview error is a JS
    ``Error.message``, which can carry whatever the throwing site interpolated
    into it."""
    service, client = initialized
    cap = daemon_module._VIEWER_ERROR_DETAIL_CHARS

    client.post("/log/viewer-error", json={"message": "x" * (cap + 500)})

    detail = _viewer_errors(service)[0]["context"]["detail"]
    assert detail == "x" * cap


@pytest.mark.parametrize("body", [{}, {"message": ""}, {"message": "   "}, {"message": None}])
def test_a_report_with_nothing_to_say_is_refused(initialized, body: dict) -> None:
    service, client = initialized

    response = client.post("/log/viewer-error", json=body)

    assert response.status_code == 400
    assert _viewer_errors(service) == []


def test_the_route_is_not_a_store_write(initialized) -> None:
    """It reaches the logging system alone: no change row, so a viewer failure
    never reads as research activity."""
    service, client = initialized
    before = service.store.get_change_log(limit=100)

    client.post("/log/viewer-error", json={"message": "renderer threw"})

    assert service.store.get_change_log(limit=100) == before

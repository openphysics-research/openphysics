"""A capability whose host probe raised degrades its own row.

The probe runs per capability and can fail for reasons local to that one
capability. What the failure establishes is a gap in what we know about it —
not that the software is missing, and not anything at all about the
capabilities probed beside it. So the failure is reported on its own row and
every other answer is served intact.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService


def _row(report: list[dict[str, Any]], capability_id: str) -> dict[str, Any]:
    return next(row for row in report if row["capability_id"] == capability_id)


def _check_ids(row: dict[str, Any]) -> list[str]:
    return [check["id"] for check in row["readiness_checks"]]


def _broken_python(service: BackendService):
    """Make the python capability's host probe raise on the next rebuild."""
    return patch.object(
        type(service.capabilities.get("python")),
        "host_readiness_checks",
        side_effect=RuntimeError("probe exploded"),
    )


def test_the_capabilities_report_serves_an_errored_row_beside_intact_ones(
    project_root: Path,
) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    healthy = service.capabilities_for_ui()
    client = TestClient(create_app(service=service))

    with _broken_python(service):
        service.invalidate_host_topology()
        response = client.get("/capabilities")

    assert response.status_code == 200, response.text
    report = response.json()
    row = _row(report, "python")
    assert row["enabled"] is True
    assert _check_ids(row) == ["capability_python_probe_error"]
    assert row["readiness_checks"][0]["status"] == "warning"
    assert "probe exploded" in row["readiness_checks"][0]["message"]
    # A crashed probe did not establish that Python is missing.
    assert row["available"] is True

    # Every capability whose probe answered still carries its own answer.
    for other in healthy:
        if other["capability_id"] == "python":
            continue
        assert _check_ids(_row(report, other["capability_id"])) == _check_ids(other)


def test_readiness_keeps_every_other_capability_when_one_probe_errors(
    project_root: Path,
) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    baseline = [check.id for check in service._capability_readiness_checks()]
    assert len(baseline) > 1

    with _broken_python(service):
        service.invalidate_host_topology()
        degraded = [check.id for check in service._capability_readiness_checks()]

    assert "capability_python_probe_error" in degraded
    # Only python's own rows are replaced; nothing else is discarded.
    survivors = [
        check_id for check_id in baseline if not check_id.startswith("capability_python")
    ]
    assert [check_id for check_id in degraded if check_id in survivors] == survivors


def test_an_errored_probe_does_not_block_overall_readiness(
    project_root: Path,
) -> None:
    """The row is a warning: what one capability could not report is not a
    reason to tell the user the project cannot be worked on."""
    service = BackendService(project_root)
    service.initialize_project()

    with _broken_python(service):
        service.invalidate_host_topology()
        checks = service._capability_readiness_checks()

    errored = next(
        check for check in checks if check.id == "capability_python_probe_error"
    )
    assert errored.status == "warning"
    assert not any(check.status == "blocking" for check in checks)


def test_each_errored_capability_is_logged_once(
    project_root: Path, monkeypatch
) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    logged: list[dict[str, Any]] = []
    monkeypatch.setattr(
        service.logger,
        "error",
        lambda *args, **kwargs: logged.append(kwargs.get("context") or {}),
    )

    with _broken_python(service):
        service.invalidate_host_topology()
        service._capability_readiness_checks()

    assert [entry.get("capability_id") for entry in logged] == ["python"]
    assert logged[0]["exception_type"] == "RuntimeError"
    assert logged[0]["exception"] == "probe exploded"

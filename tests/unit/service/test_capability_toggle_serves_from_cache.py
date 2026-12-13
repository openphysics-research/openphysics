"""Toggling a capability re-renders from the retained machine facts.

Epoch deltas say which caches advanced; these say what the caller then reads.
A capability's ``enabled`` flag chooses between the machine probes and the
disabled placeholder at assembly time, so a toggle changes the rows without
re-running a single subprocess.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from openphysics.service import BackendService


def _row(report: list[dict[str, Any]], capability_id: str) -> dict[str, Any]:
    return next(row for row in report if row["capability_id"] == capability_id)


def _check_ids(row: dict[str, Any]) -> list[str]:
    return [check["id"] for check in row["readiness_checks"]]


def _count_probes(
    service: BackendService, monkeypatch: pytest.MonkeyPatch
) -> list[int]:
    """Record one entry per host probe taken from here on."""
    probes: list[int] = []
    original = service._capability_host_snapshot_uncached

    def counted() -> dict[str, Any]:
        probes.append(1)
        return original()

    monkeypatch.setattr(service, "_capability_host_snapshot_uncached", counted)
    return probes


def _set_enabled(service: BackendService, capability_id: str, value: bool) -> None:
    service.patch_config_setting(
        path=f"capabilities.{capability_id}.enabled", value=value, actor="human"
    )


def test_initialize_project_probes_the_host_once(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Init screens the host, disables what it cannot find, sets the provider up
    and composes. Every one of those reads the same machine facts, so exactly one
    probe pass answers the whole initialization."""
    service = BackendService(project_root)
    probes = _count_probes(service, monkeypatch)

    service.initialize_project()

    assert len(probes) == 1


def _warmed(project_root: Path) -> BackendService:
    """An initialized project whose host snapshot is current.

    Initialization creates the project's Python environment after the host
    screen has already run, and that changes what the Python rows report — so
    the first read after init legitimately re-probes. These tests are about
    what a *toggle* costs, so they start from the warm snapshot.
    """
    service = BackendService(project_root)
    service.initialize_project()
    service.capabilities_for_ui()
    return service


def test_disabling_a_capability_serves_the_placeholder_without_a_fresh_probe(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _warmed(project_root)
    probes = _count_probes(service, monkeypatch)

    enabled = _row(service.capabilities_for_ui(), "python")
    assert enabled["enabled"] is True
    assert "capability_python_executable" in _check_ids(enabled)

    _set_enabled(service, "python", False)

    disabled = _row(service.capabilities_for_ui(), "python")
    assert disabled["enabled"] is False
    assert _check_ids(disabled) == ["capability_python_disabled"]

    readiness_ids = [check.id for check in service._capability_readiness_checks()]
    assert "capability_python_disabled" in readiness_ids
    assert "capability_python_executable" not in readiness_ids

    assert probes == []


def test_re_enabling_within_the_ttl_returns_the_cached_machine_checks(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _warmed(project_root)
    probes = _count_probes(service, monkeypatch)

    _set_enabled(service, "python", False)
    assert _check_ids(_row(service.capabilities_for_ui(), "python")) == [
        "capability_python_disabled"
    ]

    _set_enabled(service, "python", True)

    re_enabled = _row(service.capabilities_for_ui(), "python")
    assert re_enabled["enabled"] is True
    assert "capability_python_executable" in _check_ids(re_enabled)
    assert probes == []


def test_a_disabled_capabilitys_probe_error_never_reaches_the_report(
    project_root: Path,
) -> None:
    """A probe failure recorded while the capability was on is retained on the
    snapshot. Switching the capability off is a legitimate answer to that
    failure, and the row that follows says only that it is off."""
    service = BackendService(project_root)
    service.initialize_project()
    python = service.capabilities.get("python")

    with patch.object(
        type(python),
        "host_readiness_checks",
        side_effect=RuntimeError("probe exploded"),
    ):
        service.invalidate_host_topology()
        service.capabilities_for_ui()

        _set_enabled(service, "python", False)
        report = service.capabilities_for_ui()

    row = _row(report, "python")
    assert row["enabled"] is False
    assert _check_ids(row) == ["capability_python_disabled"]


def test_readiness_keeps_other_capabilities_when_a_disabled_ones_probe_errors(
    project_root: Path,
) -> None:
    """A switched-off capability contributes its placeholder and nothing else,
    so a probe failure retained from when it was on adds no row at all — the
    readiness section reads exactly as it does with no failure recorded."""
    service = BackendService(project_root)
    service.initialize_project()
    _set_enabled(service, "python", False)
    service.invalidate_host_topology()
    baseline = {check.id for check in service._capability_readiness_checks()}
    assert len(baseline) > 1

    python = service.capabilities.get("python")
    with patch.object(
        type(python),
        "host_readiness_checks",
        side_effect=RuntimeError("probe exploded"),
    ):
        service.invalidate_host_topology()
        with_error = {check.id for check in service._capability_readiness_checks()}

    assert with_error == baseline
    assert "capabilities_runtime" not in with_error


def test_a_disabled_but_installed_capability_never_composes_as_active(
    project_root: Path,
) -> None:
    """The snapshot now reports the real machine answer for a disabled
    capability. The compose gate conjoins live ``enabled``, so a present but
    switched-off capability composes nothing."""
    service = BackendService(project_root)
    service.initialize_project()
    host_snapshot = service._capability_host_snapshot_for_ui()
    assert service._derive_capability_active(
        service.get_settings(), _host_snapshot=host_snapshot
    )["state.python_active"] is True

    _set_enabled(service, "python", False)

    settings = service.get_settings()
    record = service._capability_availability(settings, host_snapshot)["python"]
    assert record["available"] is True
    assert record["active"] is False
    assert service._derive_capability_active(
        settings, _host_snapshot=host_snapshot
    )["state.python_active"] is False

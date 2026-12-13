"""A readiness result served past the cache's lifetime says how old it is.

``readiness_for_agent`` serves the envelope it last stored whatever its age, so
an agent reading a five-hour-old verdict must be told it is five hours old, and
that a re-check has started: in ``workflow.get_readiness``, in the status block
of ``workflow.get_status`` (either form), and in the readiness sentence of a
brief's start-up state (either form). A result inside the lifetime, and the
envelope ``GET /readiness`` serves, carry no age.

The service's clock is replaced in this module's tests, so an age is exact
whatever the test's own pace.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import openphysics.service as service_module
from openphysics.daemon import create_app
from openphysics.formatting import (
    format_comm_get_brief,
    format_workflow_get_readiness,
    format_workflow_get_status,
)
from openphysics.formatting.subscriptions import render_subscription
from openphysics.formatting.workflow import readiness_age, readiness_age_clause
from openphysics.service import _READINESS_CACHE_TTL_SECONDS, BackendService
from openphysics.store import ensure_project

_FIVE_HOURS = 5 * 3600

_READINESS_LINE = (
    "Checked 5 h ago; a re-check has started. "
    "Call again in about 10 seconds for the current result."
)
_STATUS_HEADING = (
    "Failing environment checks (checked 5 h ago; a re-check has started):"
)
_CLAUSE = "(checked 5 h ago; a re-check has started)"


class _Clock:
    """The service module's ``time``, with ``monotonic`` set by the test."""

    def __init__(self) -> None:
        self.now = 1_000_000.0

    def monotonic(self) -> float:
        return self.now

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    replaced = _Clock()
    monkeypatch.setattr(service_module, "time", replaced)
    return replaced


def _backend(project_root: Path) -> BackendService:
    """Split-AO mains and a Calculator subagent, composed."""
    ensure_project(project_root)
    backend = BackendService(project_root)
    config = backend.store.load_config()
    config["staff"] = [
        {
            "uid": f"main-{role}",
            "slot": "main",
            "enabled": True,
            "roles": [role],
            "model": None,
            "effort": None,
        }
        for role in ("orchestrator", "assistant")
    ] + [
        {
            "uid": "sub-calculator",
            "slot": "subagent",
            "enabled": True,
            "roles": ["calculator"],
            "model": None,
            "effort": None,
        }
    ]
    backend.store.save_config(config)
    backend.compose_skills()
    return backend


def _calculator_check_id(backend: BackendService) -> str:
    """A check id inside the Calculator's capability scope."""
    wielded, is_main = backend._role_set_capability_scope(["calculator"])
    assert wielded and not is_main
    return f"capability_{sorted(wielded)[0]}_executable"


def _envelope(*failing: str) -> dict[str, Any]:
    checks = [
        {
            "id": "project",
            "label": "Project",
            "status": "ready",
            "severity": "info",
            "message": ".openphysics/ initialized.",
        }
    ]
    checks.extend(
        {
            "id": check_id,
            "label": f"Label of {check_id}",
            "status": "warning",
            "severity": "warning",
            "message": f"{check_id} is not answering.",
        }
        for check_id in failing
    )
    return {
        "project_root": "/p",
        "provider": "claude_code",
        "overall_status": "warning" if failing else "ready",
        "checks": checks,
        "setup_actions": [],
    }


def _store(
    backend: BackendService, envelope: dict[str, Any], *, age: float, clock: _Clock
) -> None:
    backend._store_readiness(envelope)
    clock.now += age


@pytest.fixture
def scheduled(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []
    monkeypatch.setattr(
        BackendService, "_schedule_readiness_refresh", lambda self: calls.append(1)
    )
    return calls


def _brief_text(backend: BackendService) -> str:
    startup = backend.get_startup_brief("calculator")
    return format_comm_get_brief({"brief": {"payload": {}}, "startup": startup})


def _full_form_lines(backend: BackendService) -> list[str]:
    """The ``readiness`` id's result as a brief's start-up state renders it."""
    result = backend._produce_subscription(
        "readiness", role="orchestrator", targets=[], scope=None
    )
    return render_subscription(result)


def _status_text(backend: BackendService, role_set: str) -> str:
    return format_workflow_get_status(backend.get_workflow_status(role_set=role_set))


# ---------------------------------------------------------------------- helper


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (95, "95 s"),
        (119, "119 s"),
        (120, "2 min"),
        (12 * 60, "12 min"),
        (12 * 60 + 59, "12 min"),
        (7199, "119 min"),
        (7200, "2 h"),
        (_FIVE_HOURS, "5 h"),
        (_FIVE_HOURS + 3599, "5 h"),
    ],
)
def test_the_age_is_written_in_seconds_minutes_or_hours_rounded_down(
    seconds: int, text: str
) -> None:
    assert readiness_age(seconds) == text
    assert readiness_age_clause(seconds) == f"checked {text} ago; a re-check has started"


# ----------------------------------------------------------------- the envelope


def test_an_expired_envelope_carries_its_age_and_schedules_one_refresh(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    scheduled: list[int],
    clock: _Clock,
) -> None:
    backend = _backend(project_root)
    _store(
        backend,
        _envelope("capability_literature_arxiv_reachable"),
        age=_FIVE_HOURS,
        clock=clock,
    )
    # The advanced clock also ages out the host snapshot, which moves the
    # epoch; held at the stored one, the refresh can come from the age alone.
    stored_epoch, _stored_at = backend._readiness_cache_signature()
    monkeypatch.setattr(backend, "readiness_epoch", lambda: stored_epoch)

    served = backend.readiness_for_agent()

    assert served["checked_seconds_ago"] == _FIVE_HOURS
    assert scheduled == [1]
    # Only the copy carries the age; the stored envelope is unchanged.
    assert "checked_seconds_ago" not in backend.cached_readiness_envelope()


def test_an_envelope_inside_its_lifetime_carries_no_age(
    project_root: Path, scheduled: list[int], clock: _Clock
) -> None:
    backend = _backend(project_root)
    _store(backend, _envelope("capability_literature_arxiv_reachable"), age=30, clock=clock)

    assert "checked_seconds_ago" not in backend.readiness_for_agent()
    assert scheduled == []


def test_a_young_envelope_whose_epoch_moved_carries_no_age_and_schedules_a_refresh(
    project_root: Path, scheduled: list[int], clock: _Clock
) -> None:
    backend = _backend(project_root)
    _store(backend, _envelope("capability_literature_arxiv_reachable"), age=30, clock=clock)
    backend.invalidate_readiness_report()

    assert "checked_seconds_ago" not in backend.readiness_for_agent()
    assert scheduled == [1]


def test_the_age_is_the_whole_seconds_rounded_down(
    project_root: Path, scheduled: list[int], clock: _Clock
) -> None:
    backend = _backend(project_root)
    _store(backend, _envelope(), age=_READINESS_CACHE_TTL_SECONDS + 5.7, clock=clock)

    assert backend.readiness_for_agent()["checked_seconds_ago"] == int(
        _READINESS_CACHE_TTL_SECONDS
    ) + 5


def test_the_age_appears_at_the_lifetime_and_not_just_below_it(
    project_root: Path, scheduled: list[int], clock: _Clock
) -> None:
    backend = _backend(project_root)
    _store(backend, _envelope(), age=_READINESS_CACHE_TTL_SECONDS - 1e-6, clock=clock)

    assert "checked_seconds_ago" not in backend.readiness_for_agent()
    assert scheduled == []

    clock.now += 1e-6
    assert backend.readiness_for_agent()["checked_seconds_ago"] == int(
        _READINESS_CACHE_TTL_SECONDS
    )
    assert scheduled == [1]


def test_a_refresh_that_completes_clears_the_age(
    project_root: Path, monkeypatch: pytest.MonkeyPatch, clock: _Clock
) -> None:
    backend = _backend(project_root)
    monkeypatch.setattr(
        backend, "_capability_host_snapshot_uncached", lambda: {"capabilities": {}}
    )
    monkeypatch.setattr(
        backend,
        "_readiness_uncached",
        lambda _snapshot: _envelope("capability_literature_arxiv_reachable"),
    )
    backend.readiness_for_ui()
    clock.now += _FIVE_HOURS

    assert backend.readiness_for_agent()["checked_seconds_ago"] == _FIVE_HOURS

    deadline = time.monotonic() + 30
    while backend._readiness_refreshing and time.monotonic() < deadline:
        time.sleep(0.01)
    assert backend._readiness_refreshing is False
    assert "checked_seconds_ago" not in backend.readiness_for_agent()


# ------------------------------------------------------------------ the renders


@pytest.mark.parametrize("role_set", ["orchestrator", "assistant"])
def test_a_five_hour_old_result_says_so_in_every_agent_render(
    project_root: Path, scheduled: list[int], clock: _Clock, role_set: str
) -> None:
    """The Orchestrator's status block is the full form, the split Assistant's
    the summary form."""
    backend = _backend(project_root)
    failing = _calculator_check_id(backend)
    _store(backend, _envelope(failing), age=_FIVE_HOURS, clock=clock)

    readiness = format_workflow_get_readiness(backend.readiness_for_agent())
    assert readiness.splitlines()[2] == _READINESS_LINE

    assert _STATUS_HEADING in _status_text(backend, role_set).splitlines()

    summary_sentence = (
        f"- 1 provider/capability readiness issue(s): Label of {failing} "
        f"[warning] {_CLAUSE}."
    )
    assert summary_sentence in _brief_text(backend).splitlines()

    assert _full_form_lines(backend)[0] == (
        f"- readiness: 1 provider/capability readiness issue(s): Label of "
        f"{failing} [warning] {_CLAUSE}."
    )


def test_a_brief_carries_the_age_where_no_check_fails(
    project_root: Path, scheduled: list[int], clock: _Clock
) -> None:
    backend = _backend(project_root)
    _store(backend, _envelope(), age=_FIVE_HOURS, clock=clock)

    assert (
        f"- 0 provider/capability readiness issue(s) {_CLAUSE}."
        in _brief_text(backend).splitlines()
    )


@pytest.mark.parametrize("role_set", ["orchestrator", "assistant"])
def test_an_old_all_pass_envelope_renders_no_status_block(
    project_root: Path, scheduled: list[int], clock: _Clock, role_set: str
) -> None:
    backend = _backend(project_root)
    _store(backend, _envelope(), age=_FIVE_HOURS, clock=clock)

    status = _status_text(backend, role_set)

    assert "Failing environment checks" not in status
    assert "checked" not in status


def test_a_thirty_second_old_result_carries_none_of_the_three_texts(
    project_root: Path, scheduled: list[int], clock: _Clock
) -> None:
    backend = _backend(project_root)
    failing = _calculator_check_id(backend)
    _store(backend, _envelope(failing), age=30, clock=clock)

    readiness = format_workflow_get_readiness(backend.readiness_for_agent())
    brief = _brief_text(backend)

    assert "Checked" not in readiness
    for role_set in ("orchestrator", "assistant"):
        status = _status_text(backend, role_set)
        assert "Failing environment checks:" in status.splitlines()
        assert "a re-check has started" not in status
    assert (
        f"- 1 provider/capability readiness issue(s): Label of {failing} [warning]."
        in brief.splitlines()
    )
    assert "a re-check has started" not in brief
    assert "a re-check has started" not in "\n".join(_full_form_lines(backend))


# ------------------------------------------------------------- GET /readiness


def test_get_readiness_serves_no_age(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    scheduled: list[int],
    clock: _Clock,
) -> None:
    backend = _backend(project_root)
    monkeypatch.setattr(
        backend, "_capability_host_snapshot_uncached", lambda: {"capabilities": {}}
    )
    monkeypatch.setattr(
        backend,
        "_readiness_uncached",
        lambda _snapshot: _envelope("capability_literature_arxiv_reachable"),
    )
    client = TestClient(create_app(project_root=project_root, service=backend))

    first = client.get("/readiness")
    assert first.status_code == 200
    clock.now += _FIVE_HOURS
    assert backend.readiness_for_agent()["checked_seconds_ago"] == _FIVE_HOURS

    second = client.get("/readiness")
    assert second.status_code == 200
    assert "checked_seconds_ago" not in first.json()
    assert "checked_seconds_ago" not in second.json()
    assert "checked_seconds_ago" not in backend.readiness_for_ui()

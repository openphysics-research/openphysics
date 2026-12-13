"""Unit tests for the ``openphysics dashboard`` observability group routing."""

from __future__ import annotations

import argparse

from openphysics import formatting
from openphysics.cli_status import _WATCH_CHANNELS, _WATCH_IGNORE, _route


def _ns(**kw) -> argparse.Namespace:
    return argparse.Namespace(**kw)


def test_route_show_uses_status_formatter() -> None:
    path, query, fmt = _route(_ns(status_command="show", scope=None))
    assert path == "/workflow-status"
    assert query is None
    assert fmt is formatting.format_workflow_get_status


def test_route_show_with_scope() -> None:
    _, query, _ = _route(_ns(status_command="show", scope="active"))
    assert query == {"scope": "active"}


def test_route_readiness_and_changes_formatters() -> None:
    path, _, fmt = _route(_ns(status_command="readiness"))
    assert path == "/readiness" and fmt is formatting.format_workflow_get_readiness
    path, query, fmt = _route(
        _ns(status_command="changes", limit=5, operations="flag", actors=None, target_kinds=None)
    )
    assert path == "/changes"
    assert query["limit"] == 5 and query["operations"] == "flag"
    assert fmt is formatting.format_workflow_get_changes


def test_route_json_only_reads_have_no_formatter() -> None:
    for ns in (
        _ns(status_command="attention"),
        _ns(status_command="sessions"),
        _ns(status_command="capabilities"),
        _ns(status_command="provider-capabilities"),
    ):
        _, _, fmt = _route(ns)
        assert fmt is None


def test_watch_keepalive_frames_are_ignored() -> None:
    assert "hello" in _WATCH_IGNORE
    assert "heartbeat" in _WATCH_IGNORE


def test_watch_channels_cover_the_narrow_reads() -> None:
    # `show` is absent (re-renders on any non-keepalive event); the narrow reads
    # name their channels so an unrelated event does not churn them.
    assert "show" not in _WATCH_CHANNELS
    assert "attention_changed" in _WATCH_CHANNELS["attention"]
    assert "changes_changed" in _WATCH_CHANNELS["changes"]
    # `sessions` keys on the real emitted event (liveness), not the phantom
    # `sessions_changed` (in the documented taxonomy but never emitted).
    assert _WATCH_CHANNELS["sessions"] == frozenset({"liveness_changed"})


def test_route_communications_query() -> None:
    path, query, _ = _route(
        _ns(
            status_command="communications",
            target_id="T1",
            role_set="calculator",
            kind="report",
            limit=10,
        )
    )
    assert path == "/communications"
    assert query == {
        "target_id": "T1",
        "role_set": "calculator",
        "kind": "report",
        "limit": 10,
    }

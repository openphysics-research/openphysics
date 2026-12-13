"""Unit tests for the ``openphysics settings`` Layer-2 group routing."""

from __future__ import annotations

import argparse

import pytest

from openphysics.cli_settings import _parse_value, _route, add_parser


def _ns(**kw) -> argparse.Namespace:
    return argparse.Namespace(**kw)


def test_group_help_names_the_paths_patch_and_reset_accept(capsys: pytest.CaptureFixture) -> None:
    parser = argparse.ArgumentParser()
    add_parser(parser.add_subparsers())
    with pytest.raises(SystemExit) as exited:
        parser.parse_args(["settings", "--help"])
    assert exited.value.code == 0
    help_text = capsys.readouterr().out
    assert "Write a setting or a group of settings." in help_text
    assert "Clear overrides for a setting or a group of settings at a scope." in " ".join(
        help_text.split()
    )


def test_route_get_and_resolved() -> None:
    assert _route(_ns(settings_command="get")) == ("GET", "/settings", None)
    assert _route(_ns(settings_command="get-resolved")) == (
        "GET",
        "/settings/resolved",
        None,
    )


def test_route_patch_parses_json_value_and_scope() -> None:
    method, path, body = _route(
        _ns(settings_command="patch", path="workflow.max_rounds", value="6", scope="project")
    )
    assert (method, path) == ("POST", "/settings/patch")
    assert body == {"path": "workflow.max_rounds", "value": 6, "scope": "project"}


def test_route_patch_string_value_falls_back() -> None:
    _, _, body = _route(
        _ns(settings_command="patch", path="provider", value="claude_code", scope="user")
    )
    assert body == {"path": "provider", "value": "claude_code", "scope": "user"}


def test_route_reset() -> None:
    assert _route(_ns(settings_command="reset", path="workflow.max_rounds", scope="project")) == (
        "POST",
        "/settings/reset",
        {"path": "workflow.max_rounds", "scope": "project"},
    )


def test_route_toggles_use_enabled_key() -> None:
    for cmd, route in (
        ("flag-repair-mode", "/settings/flag-repair-mode"),
        ("agent-flag-clearing", "/settings/agent-flag-clearing"),
        ("labels-locked", "/settings/labels-locked"),
    ):
        m, p, b = _route(_ns(settings_command=cmd, value="true"))
        assert (m, p, b) == ("POST", route, {"enabled": True})
    # false maps to enabled=False
    _, _, b_false = _route(_ns(settings_command="flag-repair-mode", value="false"))
    assert b_false == {"enabled": False}


def test_route_provider() -> None:
    assert _route(_ns(settings_command="provider", provider="codex")) == (
        "POST",
        "/settings/provider",
        {"provider": "codex"},
    )


def test_parse_value_json_vs_string() -> None:
    assert _parse_value("6") == 6
    assert _parse_value("true") is True
    assert _parse_value("[1, 2]") == [1, 2]
    assert _parse_value("claude_code") == "claude_code"

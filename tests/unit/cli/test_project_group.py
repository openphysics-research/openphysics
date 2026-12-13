"""Unit tests for the ``openphysics project`` (wizard mid-flow) group routing."""

from __future__ import annotations

import argparse

import pytest

from openphysics.cli_wizard import _route


def _ns(**kw) -> argparse.Namespace:
    return argparse.Namespace(**kw)


def test_route_state() -> None:
    assert _route(_ns(project_command="state")) == ("GET", "/project/wizard-state", None)




def test_route_commit_and_validate_read_files(tmp_path) -> None:
    payload = tmp_path / "p.json"
    payload.write_text('{"research_question": "Q", "max_rounds": 4}', encoding="utf-8")
    method, path, body = _route(_ns(project_command="commit", file=str(payload)))
    assert (method, path) == ("POST", "/project/wizard-step2/commit")
    assert body == {"research_question": "Q", "max_rounds": 4}

    _, v_path, _ = _route(_ns(project_command="validate", file=str(payload)))
    assert v_path == "/project/wizard"


def test_route_commit_missing_file_raises(tmp_path) -> None:
    with pytest.raises(ValueError):
        _route(_ns(project_command="commit", file=str(tmp_path / "absent.json")))




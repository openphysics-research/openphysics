"""``--selfcheck``: the installed-backend verification path."""

from __future__ import annotations

import json

import pytest

from openphysics.daemon import main
from openphysics.skills.library import SourceLibrary


def test_selfcheck_reports_version_root_and_blocks(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["--selfcheck"]) == 0
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["ok"] is True
    assert payload["skill_source_provenance"] == "checkout"
    assert payload["skill_blocks"] > 0
    assert isinstance(payload["version"], str) and payload["version"]
    # The bootstrap records this as the provisioned interpreter's version.
    assert payload["python"].count(".") == 2


def test_selfcheck_reports_both_architecture_readings(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The bootstrap journals both, and their disagreement is the only signal
    that the provisioned interpreter is a foreign build under translation. This
    process is the one that can measure the interpreter it is."""
    from openphysics.oscompat.arch import hardware_architecture, process_architecture

    assert main(["--selfcheck"]) == 0
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["machine"] == process_architecture()
    assert payload["hardware"] == hardware_architecture()


def test_selfcheck_fails_on_empty_library(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A backend that composes zero skills is broken; the bootstrap must not
    # swap it live.
    monkeypatch.setattr(
        "openphysics.skills.library.load_builtin_source_library",
        lambda: SourceLibrary(root="empty", blocks=(), diagnostics=()),
    )
    assert main(["--selfcheck"]) == 1
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["ok"] is False
    assert payload["skill_blocks"] == 0
    assert "zero blocks" in payload["error"]


def test_selfcheck_surfaces_exceptions_as_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def _boom() -> SourceLibrary:
        raise RuntimeError("resource layer unavailable")

    monkeypatch.setattr(
        "openphysics.skills.library.load_builtin_source_library", _boom
    )
    assert main(["--selfcheck"]) == 1
    payload = json.loads(capsys.readouterr().out.strip())
    assert payload["ok"] is False
    assert "RuntimeError" in payload["error"]

"""UI-level executability gate behind ``POST /capabilities/validate-executable``.

A first-gate check for a user-picked binary or routing command — POSIX keys on
the execute bit, Windows on PATHEXT. The user-global layer is redirected by the
autouse ``_isolate_global_config`` fixture."""

import os

import pytest

from openphysics.service import BackendService
from tests.unit.render.hostile_files import failing_stat, locked, loop, needs_enforced_modes


def _service(project_root) -> BackendService:
    return BackendService(project_root)


def test_validate_executable_accepts_runnable_file(project_root, tmp_path):
    tool = tmp_path / "route.sh"
    tool.write_text("#!/bin/sh\n", encoding="utf-8")
    os.chmod(tool, 0o755)

    result = _service(project_root).validate_executable(path=str(tool))
    assert result["ok"] is True
    assert result["path"] == str(tool)
    assert result["reason"] is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX exec-bit semantics")
def test_validate_executable_rejects_non_executable_posix(project_root, tmp_path):
    plain = tmp_path / "notes.txt"
    plain.write_text("data", encoding="utf-8")

    result = _service(project_root).validate_executable(path=str(plain))
    assert result["ok"] is False
    assert "not executable" in result["reason"]


def test_validate_executable_rejects_missing_and_empty(project_root, tmp_path):
    svc = _service(project_root)

    missing = svc.validate_executable(path=str(tmp_path / "nope"))
    assert missing["ok"] is False
    assert "does not exist" in missing["reason"]

    empty = svc.validate_executable(path="   ")
    assert empty["ok"] is False
    assert empty["reason"] == "No file selected."


def test_validate_executable_rejects_directory(project_root, tmp_path):
    result = _service(project_root).validate_executable(path=str(tmp_path))
    assert result["ok"] is False
    assert "Not a file" in result["reason"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX account lookup")
def test_validate_executable_checks_an_unexpanded_path_as_written(project_root, monkeypatch):
    import pwd

    def unknown_user(user):
        raise KeyError(user)

    monkeypatch.setattr(pwd, "getpwnam", unknown_user)
    monkeypatch.chdir(project_root)
    written = "~openphysics-no-such-user/bin/tool"
    result = _service(project_root).validate_executable(path=written)

    assert result == {
        "ok": False,
        "path": written,
        "reason": f"File does not exist: {written}",
    }


@needs_enforced_modes
def test_validate_executable_tells_a_path_under_a_directory_that_cannot_be_searched(
    project_root, tmp_path
):
    tool = tmp_path / "locked" / "route.sh"
    tool.parent.mkdir()
    tool.write_text("#!/bin/sh\n", encoding="utf-8")
    os.chmod(tool, 0o755)

    with locked(tmp_path / "locked"):
        result = _service(project_root).validate_executable(path=str(tool))

    assert result == {
        "ok": False,
        "path": str(tool),
        "reason": f"{tool} could not be accessed (Permission denied).",
    }


def test_validate_executable_tells_a_name_too_long(project_root, tmp_path):
    tool = tmp_path / ("n" * 300) / "route.sh"

    result = _service(project_root).validate_executable(path=str(tool))

    assert result["ok"] is False
    assert result["reason"] == f"{tool} could not be accessed (File name too long)."


def test_validate_executable_names_the_expanded_candidate_it_could_not_inspect(
    project_root, tmp_path, monkeypatch
):
    service = _service(project_root)
    monkeypatch.setenv("HOME", str(tmp_path))
    failing_stat(monkeypatch, tmp_path / "tools" / "route.sh")

    result = service.validate_executable(path="~/tools/route.sh")

    assert result == {
        "ok": False,
        "path": "~/tools/route.sh",
        "reason": f"{tmp_path / 'tools' / 'route.sh'} could not be accessed (Input/output error).",
    }


def test_validate_executable_reads_a_loop_of_links_as_missing(project_root, tmp_path):
    tool = loop(tmp_path / "route.sh")

    result = _service(project_root).validate_executable(path=str(tool))

    assert result["ok"] is False
    assert result["reason"] == f"File does not exist: {tool}"

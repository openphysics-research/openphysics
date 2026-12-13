"""A harness that fails to render, in the regeneration aggregator and its
three callers.

A harness whose render raises an ``OSError``, ``ValueError``,
``RecursionError`` or ``OpenPhysicsError`` gets a result with no targets and
the diagnostic ``<harness>: the render failed: <error>``, and the pass goes on
to the next harness; any other exception is a defect and ends the pass. The
idempotence check raises on a harness diagnostic of either pass, ``openphysics
adapters`` exits 1 with each diagnostic in both modes, and ``openphysics
upgrade`` puts the project back and answers ``render_failed``.
"""

from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace

import pytest

import openphysics.adapters as adapters_module
from openphysics import cli
from openphysics.adapters import generate as gen
from openphysics.adapters.generate import (
    AdapterDriftError,
    HarnessAdapterResult,
    RegenerationResult,
    check_idempotent,
    regenerate,
)
from openphysics.errors import OpenPhysicsError
from openphysics.project import DEFAULT_CONFIG
from openphysics.service import BackendService


def _staff() -> tuple[list[dict], dict]:
    config = copy.deepcopy(DEFAULT_CONFIG)
    return [m for m in config["staff"] if m.get("slot") == "main"], config["capabilities"]


def _failing(exc: BaseException):
    def render(*_args, **_kwargs):
        raise exc

    return render


@pytest.mark.parametrize(
    "exc",
    [
        OSError(28, "No space left on device"),
        ValueError("bad value"),
        RecursionError("too deep"),
        OpenPhysicsError("refused"),
    ],
)
def test_a_pass_goes_on_past_a_harness_that_raises(
    tmp_path: Path, monkeypatch, exc: BaseException
) -> None:
    monkeypatch.setitem(gen._RENDERERS, "claude_code", _failing(exc))
    staff, capabilities = _staff()

    result = regenerate(
        tmp_path, staff=staff, capabilities=capabilities, harnesses=("claude_code", "codex")
    )

    failed = result.per_harness["claude_code"]
    assert failed.targets == [] and failed.written_files == {}
    assert failed.diagnostics == [f"claude_code: the render failed: {exc}"]
    assert result.per_harness["codex"].targets
    assert result.per_harness["codex"].diagnostics == []
    assert result.composition.ok and not result.ok


def test_any_other_exception_still_ends_the_pass(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setitem(gen._RENDERERS, "claude_code", _failing(KeyError("defect")))
    staff, capabilities = _staff()
    with pytest.raises(KeyError):
        regenerate(
            tmp_path,
            staff=staff,
            capabilities=capabilities,
            harnesses=("claude_code", "codex"),
        )


def test_the_check_raises_naming_the_harness_once(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setitem(gen._RENDERERS, "codex", _failing(OSError(13, "Permission denied")))
    staff, capabilities = _staff()
    with pytest.raises(AdapterDriftError) as raised:
        check_idempotent(
            tmp_path,
            staff=staff,
            capabilities=capabilities,
            harnesses=("claude_code", "codex"),
        )
    assert str(raised.value) == "codex: the render failed: [Errno 13] Permission denied"


def _stub_passes(monkeypatch, *passes: RegenerationResult) -> None:
    results = iter(passes)
    monkeypatch.setattr(
        gen, "_compose_for_harnesses", lambda **kwargs: {"claude_code": object()}
    )
    monkeypatch.setattr(gen, "_render_compositions", lambda *a, **k: next(results))


def _pass(files: dict[str, str], diagnostics: list[str]) -> RegenerationResult:
    return RegenerationResult(
        composition=SimpleNamespace(ok=True, diagnostics=[]),  # type: ignore[arg-type]
        per_harness={
            "claude_code": HarnessAdapterResult(
                harness="claude_code",
                targets=[],
                written_files=dict(files),
                diagnostics=list(diagnostics),
            )
        },
    )


def test_each_distinct_diagnostic_once_ahead_of_the_drift(
    tmp_path: Path, monkeypatch
) -> None:
    unreadable = "unreadable adapter output /p/a.md: [Errno 5] Input/output error"
    _stub_passes(
        monkeypatch,
        _pass({"a.md": "one"}, [unreadable]),
        _pass({"a.md": "two"}, [unreadable, "claude_code: the render failed: x"]),
    )
    with pytest.raises(AdapterDriftError) as raised:
        check_idempotent(tmp_path, staff=[], capabilities={})
    assert str(raised.value) == (
        f"{unreadable}; claude_code: the render failed: x; Adapter regeneration is "
        "not idempotent; drift detected at: claude_code:a.md"
    )


def test_an_output_that_cannot_be_read_back_fails_the_check(
    tmp_path: Path, monkeypatch
) -> None:
    unreadable = "unreadable adapter output /p/a.md: [Errno 5] Input/output error"
    _stub_passes(monkeypatch, _pass({}, [unreadable]), _pass({}, []))
    with pytest.raises(AdapterDriftError) as raised:
        check_idempotent(tmp_path, staff=[], capabilities={})
    assert str(raised.value) == unreadable


# --- openphysics adapters ----------------------------------------------------------


@pytest.fixture
def initialized(project_root: Path) -> Path:
    BackendService(project_root).initialize_project()
    return project_root


@pytest.mark.parametrize("check", [True, False])
def test_adapters_exits_one_and_names_the_failed_harness(
    initialized: Path, monkeypatch, capsys, check: bool
) -> None:
    monkeypatch.setitem(gen._RENDERERS, "codex", _failing(OSError(28, "No space left on device")))
    argv = ["adapters", "--project-root", str(initialized), "--harness", "claude_code"]
    argv += ["--harness", "codex"]
    if check:
        argv.append("--check")

    code = cli.main(argv)

    captured = capsys.readouterr()
    assert code == 1
    assert "codex: the render failed: [Errno 28] No space left on device" in captured.err
    assert "idempotent" not in captured.out
    if not check:
        assert (
            "ERROR: codex: the render failed: [Errno 28] No space left on device"
            in captured.err.splitlines()
        )


@pytest.mark.parametrize("check", [True, False])
def test_adapters_exits_one_for_a_failed_composition(
    initialized: Path, monkeypatch, capsys, check: bool
) -> None:
    failed = RegenerationResult(
        composition=SimpleNamespace(  # type: ignore[arg-type]
            ok=False,
            diagnostics=[SimpleNamespace(severity="error", message="no such role")],
        )
    )
    monkeypatch.setattr(adapters_module, "check_idempotent", lambda *a, **k: failed)
    monkeypatch.setattr(adapters_module, "regenerate", lambda *a, **k: failed)
    argv = ["adapters", "--project-root", str(initialized)]
    if check:
        argv.append("--check")

    code = cli.main(argv)

    captured = capsys.readouterr()
    assert code == 1
    assert captured.err.splitlines() == ["ERROR: no such role"]
    assert captured.out == ""


# --- openphysics upgrade -------------------------------------------------------------


#: A file the Claude Code render writes, whatever stands there.
_RENDERED = Path(".claude") / "skills" / "openphysics-wizard" / "SKILL.md"


@pytest.mark.parametrize("backup", [False, True])
def test_an_upgrade_with_a_failed_harness_puts_the_project_back(
    initialized: Path, monkeypatch, backup: bool
) -> None:
    rendered = initialized / _RENDERED
    rendered.parent.mkdir(parents=True, exist_ok=True)
    edited = "<!-- USER HAND EDIT -->\n"
    rendered.write_text(edited, encoding="utf-8")
    monkeypatch.setitem(gen._RENDERERS, "codex", _failing(OpenPhysicsError("refused")))

    result = BackendService(initialized).upgrade_project(
        backup=backup, harnesses=["claude_code", "codex"]
    )

    assert result["ok"] is False
    assert result["error"] == "render_failed"
    assert result["diagnostics"] == ["codex: the render failed: refused"]
    # The Claude Code render overwrote the hand edit; the restore put it back.
    assert rendered.read_text(encoding="utf-8") == edited
    assert not (initialized / ".openphysics" / "upgrade-backup").exists() or not any(
        (initialized / ".openphysics" / "upgrade-backup").iterdir()
    )


def test_the_file_the_restore_puts_back_is_one_the_render_writes(initialized: Path) -> None:
    rendered = initialized / _RENDERED
    rendered.parent.mkdir(parents=True, exist_ok=True)
    rendered.write_text("<!-- USER HAND EDIT -->\n", encoding="utf-8")

    result = BackendService(initialized).upgrade_project(backup=True, harnesses=["claude_code"])

    assert result["ok"] is True
    assert rendered.read_text(encoding="utf-8") != "<!-- USER HAND EDIT -->\n"


def test_the_upgrade_report_of_a_failed_harness(capsys) -> None:
    code = cli._report_upgrade_result(
        {
            "ok": False,
            "error": "render_failed",
            "diagnostics": ["codex: the render failed: refused"],
            "version": "0.1.0",
        }
    )
    assert code == 1
    assert capsys.readouterr().err.splitlines() == [
        "upgrade: a harness failed to render; the files the regeneration wrote or "
        "removed were put back as they were.",
        "  - codex: the render failed: refused",
    ]

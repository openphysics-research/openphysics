"""``openphysics upgrade`` CLI shim — result rendering and exit codes.

The shim is a thin driver over ``POST /project/upgrade`` (mirroring
``openphysics init``); its human-facing contract is the exit code: nonzero when
drift blocked the upgrade, zero when regeneration applied. The daemon round-trip
itself is covered by the upgrade integration suite.
"""

from __future__ import annotations

import pytest

from openphysics.cli import _build_parser, _report_upgrade_result


def test_parser_accepts_upgrade_flags() -> None:
    args = _build_parser().parse_args(
        ["upgrade", "--backup", "--project-root", "/tmp/proj", "--harness", "claude_code"]
    )
    assert args.command == "upgrade"
    assert args.backup is True
    assert args.upgrade_project_root == "/tmp/proj"
    assert args.harness == ["claude_code"]


def test_upgrade_defaults() -> None:
    args = _build_parser().parse_args(["upgrade"])
    assert args.backup is False
    assert args.upgrade_project_root is None
    assert args.harness is None


def test_report_applied_exits_zero(capsys) -> None:
    code = _report_upgrade_result(
        {
            "ok": True,
            "blocked": False,
            "drift": [],
            "regenerated": ["a.md", "b.md"],
            "backup_dir": None,
            "version": "0.1.0",
        }
    )
    assert code == 0
    assert "Upgraded OpenPhysics" in capsys.readouterr().out


def test_report_blocked_exits_one(capsys) -> None:
    code = _report_upgrade_result(
        {
            "ok": False,
            "blocked": True,
            "drift": [".openphysics/generated/claude_code/CLAUDE.md"],
            "regenerated": [],
            "backup_dir": None,
            "version": "0.1.0",
        }
    )
    assert code == 1
    err = capsys.readouterr().err
    assert "blocked" in err
    assert "--backup" in err


def test_report_backup_applied_mentions_stage_dir(capsys) -> None:
    code = _report_upgrade_result(
        {
            "ok": True,
            "blocked": False,
            "drift": ["x.md"],
            "regenerated": ["x.md"],
            "backup_dir": ".openphysics/upgrade-backup/20260101T000000Z",
            "backup": ["x.md"],
            "version": "0.1.0",
        }
    )
    assert code == 0
    assert "upgrade-backup" in capsys.readouterr().out


def test_report_composition_failed_exits_one(capsys) -> None:
    code = _report_upgrade_result(
        {"error": "composition_failed", "diagnostics": ["boom"], "version": "0.1.0"}
    )
    assert code == 1
    assert "composition failed" in capsys.readouterr().err


def test_the_backup_help_says_what_is_copied_and_what_is_kept() -> None:
    parser = _build_parser()
    upgrade = parser._subparsers._group_actions[0].choices["upgrade"]  # type: ignore[union-attr]
    (action,) = [action for action in upgrade._actions if "--backup" in action.option_strings]
    assert action.help == (
        "Copy the files the regeneration can write or remove to "
        ".openphysics/upgrade-backup/<timestamp>/, then regenerate past the default "
        "drift block; the copy of what drifted and of what was removed is kept."
    )


_ROUTE_400 = (
    "The regeneration ended in an error:\n"
    "  - KeyError: 'a defect'\n"
    "The files it had written or removed were put back as they were."
)


def test_guard_the_command_line_prints_the_routes_400_and_exits_one(monkeypatch, capsys) -> None:
    """The route's 400 from a stand-in engine on a loopback port, in place of
    the transient engine."""
    import contextlib
    import json
    from pathlib import Path

    from openphysics import cli
    from tests.unit.daemon.engine_stand_ins import listening, respond

    answer_400 = respond("400 Bad Request", json.dumps({"detail": _ROUTE_400}).encode("utf-8"))
    with listening(answer_400) as listener:

        @contextlib.contextmanager
        def stand_in_daemon(project_root, *, extra_env=None):  # type: ignore[no-untyped-def]
            yield f"http://127.0.0.1:{listener.port}", {}

        monkeypatch.setattr(cli, "_transient_daemon", stand_in_daemon)

        code = cli._drive_upgrade_via_daemon(Path("/nonexistent/project"), {"backup": False})

    assert [r.path for r in listener.requests] == ["/project/upgrade"]
    assert code == 1
    captured = capsys.readouterr()
    assert captured.err == _ROUTE_400 + "\n"
    assert captured.out == ""



@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (
            {"ok": False, "error": "composition_failed", "diagnostics": ["boom"]},
            ["upgrade: composition failed; no changes applied.", "  - boom"],
        ),
        (
            {"ok": False, "error": "render_failed", "diagnostics": ["codex: refused"]},
            [
                "upgrade: a harness failed to render; the files the regeneration "
                "wrote or removed were put back as they were.",
                "  - codex: refused",
            ],
        ),
        (
            {"ok": False, "blocked": True, "drift": ["a.md"]},
            [
                "upgrade blocked: regeneration would overwrite 1 file(s) that differ "
                "from the current backend (v0.1.0). No changes were made.",
                "  ~ a.md",
                "Re-run with --backup to stage these files to "
                ".openphysics/upgrade-backup/<timestamp>/ and regenerate.",
            ],
        ),
        (
            {"ok": False, "error": "compose_lock_timeout"},
            ["upgrade: compose_lock_timeout; no changes applied."],
        ),
    ],
    ids=["composition_failed", "render_failed", "blocked", "compose_lock_timeout"],
)
def test_guard_each_answer_that_is_not_ok_is_printed_and_exits_one(capsys, answer, said) -> None:
    code = _report_upgrade_result({"version": "0.1.0", "regenerated": [], **answer})
    assert code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.splitlines() == said


@pytest.mark.parametrize("outcome", [{"blocked": True}, {"error": "render_failed"}])
def test_report_failed_upgrade_names_the_shared_codex_config_change(capsys, outcome) -> None:
    notice = "The upgrade changed the shared Codex configuration at /scratch/config.toml. Those changes remain."

    code = _report_upgrade_result({"ok": False, "warnings": [notice], **outcome})

    assert code == 1
    output = capsys.readouterr().err
    assert "The project files were put back as they were." in output
    assert notice in output


@pytest.mark.parametrize(
    ("ok", "problem"), [(True, "discard"), (False, "discard"), (True, "finish pruning")]
)
def test_report_upgrade_prints_the_backup_cleanup_warning(capsys, ok, problem) -> None:
    backup_dir = ".openphysics/upgrade-backup/20261206T150000Z"
    warning = f"The upgrade could not {problem} the copy at {backup_dir}."

    code = _report_upgrade_result(
        {"ok": ok, "backup_dir": backup_dir, "warnings": [warning]}
    )

    assert code == (0 if ok else 1)
    assert capsys.readouterr().err.splitlines().count(warning) == 1

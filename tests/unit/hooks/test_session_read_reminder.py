"""Unit tests for the fresh-project session-start read reminder (UserPromptSubmit).

Pins the ``is_fresh_project`` predicate (wizard-incomplete OR no target begun work),
the hook's inject-on-fresh / silent-otherwise behavior, its inertness outside an
OpenPhysics project, and the never-raise contract on bad input.
"""

from __future__ import annotations

import io
import json
import sqlite3
from pathlib import Path

from openphysics.hooks import session_read_reminder
from openphysics.store import ensure_project


def _set_config(store, **fields) -> None:
    config = store.paths.load_config()
    config.update(fields)
    (store.paths.root / ".openphysics" / "config.json").write_text(json.dumps(config))


def _set_target_state(store, target_id: str, state: str) -> None:
    with sqlite3.connect(store.paths.db_path) as conn:
        conn.execute("UPDATE targets SET state = ? WHERE id = ?", (state, target_id))
        conn.commit()


def _store_node(store, label: str = "N1") -> None:
    store.store_node(
        label=label, description="d", content="c", status="provisional",
        variables_introduced=[], variables_used=[], assumptions=[],
        dependencies=[], paper_references=[], actor="agent",
    )


# --- is_fresh_project predicate ---------------------------------------------

def test_fresh_while_the_wizard_is_still_active(project_root: Path) -> None:
    store = ensure_project(project_root)
    assert session_read_reminder.is_fresh_project(store.paths) is True


def test_fresh_when_wizard_done_but_no_work_has_happened(project_root: Path) -> None:
    # Bootstrap finished but nothing produced yet — including with a
    # draft/ready target present (a plan without any node or brief is still fresh).
    store = ensure_project(project_root)
    _set_config(store, wizard_active=False)
    assert session_read_reminder.is_fresh_project(store.paths) is True
    store.target_create(label="T")
    assert session_read_reminder.is_fresh_project(store.paths) is True


def test_not_fresh_once_a_node_exists(project_root: Path) -> None:
    # A graph node is work, and it persists through any target reopen.
    store = ensure_project(project_root)
    _set_config(store, wizard_active=False)
    _store_node(store)
    assert session_read_reminder.is_fresh_project(store.paths) is False


def test_not_fresh_once_a_brief_exists(project_root: Path) -> None:
    store = ensure_project(project_root)
    _set_config(store, wizard_active=False)
    store.upsert_communication(
        kind="brief", role_set="analyst", target_id=None, payload={"objective": "x"}
    )
    assert session_read_reminder.is_fresh_project(store.paths) is False


def test_reopen_does_not_re_flip_to_fresh(project_root: Path) -> None:
    # The monotonic signal survives a completed→ready reopen: a node produced during
    # the loop keeps the project non-fresh even after every target is back to ready.
    store = ensure_project(project_root)
    _set_config(store, wizard_active=False)
    target = store.target_create(label="T")
    _store_node(store)
    _set_target_state(store, target["id"], "completed")
    assert session_read_reminder.is_fresh_project(store.paths) is False
    _set_target_state(store, target["id"], "ready")  # user reopens
    assert session_read_reminder.is_fresh_project(store.paths) is False


def test_authoring_mode_install_repo_is_never_fresh(tmp_path: Path) -> None:
    # The OpenPhysics source repo (authoring mode, marked by
    # .openphysics-marker/marker.json) has no research project; it is
    # short-circuited before any config read and must NOT read as fresh.
    from openphysics.project import ProjectPaths

    (tmp_path / ".openphysics-marker").mkdir()
    (tmp_path / ".openphysics-marker" / "marker.json").write_text(
        json.dumps({"kind": "openphysics-source-root", "marker_version": 1})
    )
    paths = ProjectPaths(tmp_path)
    assert paths.authoring_mode is True
    assert session_read_reminder.is_fresh_project(paths) is False


# --- hook main() ------------------------------------------------------------

def _run(raw, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(raw)))
    rc = session_read_reminder.main(["--harness", "claude_code"])
    return rc, capsys.readouterr().out


def test_hook_injects_reminder_on_a_fresh_project(project_root, monkeypatch, capsys) -> None:
    ensure_project(project_root)
    rc, out = _run({"cwd": str(project_root), "session_id": "s1"}, monkeypatch, capsys)
    assert rc == 0
    payload = json.loads(out)
    hso = payload["hookSpecificOutput"]
    assert hso["hookEventName"] == "UserPromptSubmit"
    assert "read your role and skill files" in hso["additionalContext"]


def test_hook_is_silent_on_an_established_project(project_root, monkeypatch, capsys) -> None:
    store = ensure_project(project_root)
    _set_config(store, wizard_active=False)
    _store_node(store)  # work has happened
    rc, out = _run({"cwd": str(project_root), "session_id": "s1"}, monkeypatch, capsys)
    assert rc == 0
    assert out.strip() == ""


def test_hook_is_inert_outside_an_openphysics_project(tmp_path, monkeypatch, capsys) -> None:
    # tmp_path has no .openphysics — the hook must emit nothing and exit 0.
    rc, out = _run({"cwd": str(tmp_path), "session_id": "s1"}, monkeypatch, capsys)
    assert rc == 0
    assert out.strip() == ""


def test_hook_never_raises_on_bad_input(monkeypatch, capsys) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    assert session_read_reminder.main(["--harness", "claude_code"]) == 0
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(["not", "a", "dict"])))
    assert session_read_reminder.main(["--harness", "claude_code"]) == 0

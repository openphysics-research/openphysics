"""The write hook on Codex's ``apply_patch`` envelope, end to end.

``log_write --harness codex`` is run as Codex runs it: a process with the
``PostToolUse`` envelope on stdin and no ``OPENPHYSICS_PROJECT_ROOT``, so the
project is found from the envelope's ``cwd``. The envelope takes the shape Codex
gives the hook for ``apply_patch``: the patch text under ``tool_input.command``
and no path. The registered ``PostToolUse`` matcher is the one Codex users
approved, and Codex reaches ``apply_patch`` through its ``Write`` and ``Edit``
aliases.
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from openphysics.hooks import log_write
from openphysics.hooks._envelopes import codex
from openphysics.logging import read_log_records
from openphysics.store import OpenPhysicsStore, ensure_project


SRC = Path(__file__).resolve().parents[4] / "src"


def _patch(*body: str) -> str:
    return "\n".join(("*** Begin Patch", *body, "*** End Patch")) + "\n"


def _envelope(cwd: Path, tool_input, *, tool_name: str = "apply_patch") -> dict:
    return {
        "session_id": "thread-1",
        "turn_id": "turn-1",
        "agent_id": "agent-A",
        "agent_type": "digester",
        "transcript_path": str(cwd / "rollout.jsonl"),
        "cwd": str(cwd),
        "hook_event_name": "PostToolUse",
        "model": "gpt-test",
        "permission_mode": "default",
        "tool_name": tool_name,
        "tool_input": tool_input,
        "tool_response": "Success.",
        "tool_use_id": "call-1",
    }


def _project(project_root: Path) -> tuple[OpenPhysicsStore, dict]:
    store = ensure_project(project_root)
    config = store.paths.load_config()
    config.setdefault("digester", {})["notes_enabled"] = True
    store.paths.save_config(config)
    paper = store.upsert_paper_metadata(
        {"inspire_texkey": "Weinberg:1967tq", "title": "A Model of Leptons"}
    )
    return store, paper


def _run_hook(
    envelope: dict, scratch: Path, harness: str = "codex"
) -> subprocess.CompletedProcess:
    env = {
        "PYTHONPATH": str(SRC),
        "PATH": "/usr/bin:/bin",
        "HOME": str(scratch),
        "XDG_CONFIG_HOME": str(scratch / "config"),
        "CODEX_HOME": str(scratch / "codex"),
    }
    return subprocess.run(
        [sys.executable, "-m", "openphysics.hooks.log_write", "--harness", harness],
        input=json.dumps(envelope),
        capture_output=True,
        text=True,
        env=env,
        cwd=str(scratch),
        check=False,
        timeout=60,
    )


def _recorded(store: OpenPhysicsStore, session: str = "agent-A") -> list[str]:
    return [row["ref"] for row in store.list_session_artifacts(session) if row["kind"] == "file"]


def _unread_warnings(store: OpenPhysicsStore) -> list[dict]:
    return [
        record
        for record in read_log_records(store.paths)
        if record.get("event") == "file_tool_event_unread"
    ]


def test_each_written_path_is_recorded_under_the_subagents_session(
    project_root: Path, tmp_path: Path
) -> None:
    store, paper = _project(project_root)
    note = f"literature/{paper['folder']}/digest.md"
    patch = _patch(
        f"*** Add File: {note}", "+a digest",
        "*** Update File: write-up/section.md", "@@", "-old", "+new",
        "*** Add File: scratch/gone.md", "+x",
        "*** Delete File: scratch/gone.md",
        "*** Delete File: scratch/old.md",
    )
    result = _run_hook(_envelope(project_root, {"command": patch}), tmp_path)

    assert result.returncode == 0, result.stderr
    root = project_root.resolve()
    assert _recorded(store) == [str(root / note), str(root / "write-up/section.md")]
    (row,) = store.list_paper_notes(limit=None)
    assert (row["file_path"], row["paper_id"], row["author_role"]) == (
        note, paper["paper_id"], "digester",
    )
    assert row["target_id"] is None
    assert _unread_warnings(store) == []


def test_a_relative_patch_path_from_a_working_directory_below_the_project(
    project_root: Path, tmp_path: Path
) -> None:
    store, paper = _project(project_root)
    below = project_root / "literature"
    below.mkdir(exist_ok=True)
    patch = _patch(f"*** Add File: {paper['folder']}/digest.md", "+a")
    result = _run_hook(_envelope(below, {"command": patch}), tmp_path)

    assert result.returncode == 0, result.stderr
    assert _recorded(store) == [
        str(project_root.resolve() / "literature" / paper["folder"] / "digest.md")
    ]
    (row,) = store.list_paper_notes(limit=None)
    assert row["file_path"] == f"literature/{paper['folder']}/digest.md"


def test_a_patch_that_only_deletes_records_nothing_and_writes_no_warning(
    project_root: Path, tmp_path: Path
) -> None:
    store, _paper = _project(project_root)
    patch = _patch("*** Delete File: scratch/old.md")
    result = _run_hook(_envelope(project_root, {"command": patch}), tmp_path)

    assert result.returncode == 0, result.stderr
    assert _recorded(store) == []
    assert _unread_warnings(store) == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
def test_a_working_directory_that_is_a_link_to_the_project_gives_a_note_its_row(
    project_root: Path, tmp_path: Path
) -> None:
    """The note's row is written as the hook records the note, before any
    report: the project found through the link is the project."""
    store, paper = _project(project_root)
    link = tmp_path / "link-to-project"
    link.symlink_to(project_root, target_is_directory=True)
    note = f"literature/{paper['folder']}/digest.md"
    patch = _patch(f"*** Add File: {note}", "+a digest")
    result = _run_hook(_envelope(link, {"command": patch}), tmp_path)

    assert result.returncode == 0, result.stderr
    assert _recorded(store) == [str(project_root.resolve() / note)]
    (row,) = store.list_paper_notes(limit=None)
    assert (row["file_path"], row["paper_id"]) == (note, paper["paper_id"])


def test_a_patch_path_that_climbs_out_of_the_project_is_recorded_and_dropped_by_the_report(
    project_root: Path, tmp_path: Path
) -> None:
    from openphysics.mcp import comm_tools
    from openphysics.service import BackendService

    from tests.conftest import compose_staffing

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    target = backend.store.target_create(label="Compute")
    brief = backend.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target["id"],
        revision=target["revision"], round=0,
        payload={"success_criteria": ["did the work"], "failure_modes": ["DO NOT guess"]},
    )
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="agent-A")
    outside = project_root.parent / "outside.md"
    outside.write_text("x", encoding="utf-8")
    (project_root / "notes").mkdir()
    (project_root / "notes" / "inside.md").write_text("x", encoding="utf-8")
    patch = _patch("*** Add File: ../outside.md", "+x", "*** Add File: notes/inside.md", "+x")
    result = _run_hook(_envelope(project_root, {"command": patch}), tmp_path)
    assert result.returncode == 0, result.stderr
    assert _recorded(backend.store) == [
        os.path.realpath(outside), str(project_root.resolve() / "notes" / "inside.md")
    ]

    pinned = backend.store.get_communication(brief["id"])["payload"]
    comm_tools.write_report(
        backend,
        payload={
            "summary": "done",
            "success_criteria": [
                {"text": text, "checked": True} for text in pinned["resolved_success_criteria"]
            ],
            "failure_modes": [
                {"text": text, "checked": True} for text in pinned["resolved_failure_modes"]
            ],
        },
        subagent_session_id="agent-A",
    )
    (report,) = [
        row for row in backend.store.list_communications(kind="report", limit=100)
        if row.get("brief_id") == brief["id"]
    ]
    assert [
        entry["ref"] for entry in report["payload"]["artifacts"] if entry["kind"] == "file"
    ] == ["notes/inside.md"]
    assert [
        record["context"]["ref"]
        for record in read_log_records(backend.store.paths)
        if record.get("event") == "artifact_dropped"
    ] == [os.path.realpath(outside)]


@pytest.mark.parametrize(
    ("harness", "envelope"),
    [
        ("claude_code", {"tool_name": "Write", "tool_input": {}}),
        ("claude_code", {"tool_name": "Edit", "tool_input": {"command": "x"}}),
        ("claude_code", {"tool_name": "Write", "tool_input": {"file_path": "WRITTEN"}}),
        ("opencode", {"harness": "opencode", "tool_name": "apply_patch", "tool_input": {}}),
        (
            "opencode",
            {"harness": "opencode", "tool_name": "patch", "tool_input": {},
             "tool_result": {"metadata": {"files": []}}},
        ),
        ("opencode", {"harness": "opencode", "tool_name": "write", "tool_input": {"filePath": "WRITTEN"}}),
    ],
    ids=["cc-no-path", "cc-other-input", "cc-write", "oc-no-path", "oc-no-files", "oc-write"],
)
def test_a_claude_code_or_opencode_event_writes_no_unread_warning(
    project_root: Path, tmp_path: Path, harness: str, envelope: dict
) -> None:
    store, _paper = _project(project_root)
    written = project_root / "notes" / "a.md"
    raw = json.loads(json.dumps(envelope).replace("WRITTEN", str(written)))
    raw.update({
        "hook_event_name": "PostToolUse", "session_id": "thread-1", "agent_id": "agent-A",
        "cwd": str(project_root),
    })
    result = _run_hook(raw, tmp_path, harness=harness)

    assert result.returncode == 0, result.stderr
    assert _recorded(store) == ([str(written)] if "WRITTEN" in json.dumps(envelope) else [])
    assert _unread_warnings(store) == []


@pytest.mark.parametrize(
    "tool_input",
    [{"command": "ls -la", "workdir": "x"}, {}, None, "no patch here"],
    ids=["no-patch", "empty", "none", "string"],
)
def test_an_input_with_no_path_and_no_patch_writes_the_warning(
    project_root: Path, tmp_path: Path, tool_input
) -> None:
    store, _paper = _project(project_root)
    result = _run_hook(_envelope(project_root, tool_input, tool_name="Edit"), tmp_path)

    assert result.returncode == 0, result.stderr
    assert _recorded(store) == []
    (warning,) = _unread_warnings(store)
    message = warning["message"]
    assert re.search(r"\bEdit\b", message)
    if isinstance(tool_input, dict) and tool_input:
        assert set(re.findall(r"\b(?:command|workdir)\b", message)) == {"command", "workdir"}
        assert "ls -la" not in message
    if isinstance(tool_input, str):
        assert "no patch here" not in message


def test_the_warning_names_no_value_of_a_large_input(
    project_root: Path, tmp_path: Path
) -> None:
    """Of fifty keys the warning names the first twenty and counts the rest."""
    store, _paper = _project(project_root)
    tool_input = {f"key{index}": "secret value" for index in range(50)}
    result = _run_hook(_envelope(project_root, tool_input), tmp_path)

    assert result.returncode == 0, result.stderr
    (warning,) = _unread_warnings(store)
    message = warning["message"]
    assert "secret value" not in json.dumps(warning)
    assert re.search(r"\bapply_patch\b", message)
    assert re.findall(r"\bkey\d+\b", message) == [f"key{index}" for index in range(20)]
    assert re.search(r"\b30\b", message)


def test_a_reader_that_raises_leaves_exit_zero(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _paper = _project(project_root)

    def broken(_raw):
        raise RuntimeError("the reader broke")

    monkeypatch.delenv("OPENPHYSICS_PROJECT_ROOT", raising=False)
    monkeypatch.setattr(codex, "translate", broken)
    patch = _patch("*** Add File: a.md", "+a")
    monkeypatch.setattr(
        sys, "stdin", io.StringIO(json.dumps(_envelope(project_root, {"command": patch})))
    )

    assert log_write.main(["--harness", "codex"]) == 0
    assert _recorded(store) == []


@pytest.mark.parametrize(
    "stdin",
    [
        b'{"hook_event_name": "PostToolUse", "cwd": "\xff\xfe"}',
        b"[" * 100_000 + b"]" * 100_000,
        b"not json",
    ],
    ids=["not-utf-8", "nested-past-the-recursion-limit", "not-json"],
)
def test_input_the_hook_cannot_read_leaves_exit_zero(tmp_path: Path, stdin: bytes) -> None:
    env = {
        "PYTHONPATH": str(SRC),
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "CODEX_HOME": str(tmp_path / "codex"),
        "PYTHONIOENCODING": "utf-8:strict",
    }
    result = subprocess.run(
        [sys.executable, "-m", "openphysics.hooks.log_write", "--harness", "codex"],
        input=stdin, capture_output=True, env=env, cwd=str(tmp_path),
        check=False, timeout=60,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("argv", [[], ["--harness"], ["--unknown", "x"]], ids=repr)
def test_arguments_the_hook_cannot_read_leave_exit_zero(argv: list[str]) -> None:
    assert log_write.main(argv) == 0


def test_one_path_that_cannot_be_recorded_loses_no_other(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _paper = _project(project_root)
    record = OpenPhysicsStore.record_session_artifact
    failing = str(project_root.resolve() / "b.md")

    def record_or_fail(self, **kwargs):
        if kwargs["artifact_ref"] == failing:
            raise RuntimeError("cannot record")
        return record(self, **kwargs)

    monkeypatch.delenv("OPENPHYSICS_PROJECT_ROOT", raising=False)
    monkeypatch.setattr(OpenPhysicsStore, "record_session_artifact", record_or_fail)
    patch = _patch("*** Add File: a.md", "+a", "*** Add File: b.md", "+b", "*** Add File: c.md", "+c")
    monkeypatch.setattr(
        sys, "stdin", io.StringIO(json.dumps(_envelope(project_root, {"command": patch})))
    )

    assert log_write.main(["--harness", "codex"]) == 0
    root = project_root.resolve()
    assert _recorded(store) == [str(root / "a.md"), str(root / "c.md")]


# ---- the registered matcher ----------------------------------------------------


def test_the_registered_post_tool_use_matcher_is_unchanged_and_reaches_the_aliases(
    tmp_path: Path,
) -> None:
    """Codex reaches ``apply_patch`` through its ``Write`` and ``Edit`` aliases;
    the matcher the user approved is kept byte for byte, since a changed one
    would ask every Codex user to approve the hook again."""
    from openphysics.providers.codex_hooks_settings import write_codex_hooks_settings

    write_codex_hooks_settings(codex_home=tmp_path)
    config = tomllib.loads((tmp_path / "config.toml").read_text(encoding="utf-8"))
    (entry,) = config["hooks"]["PostToolUse"]
    assert "-m openphysics.hooks.log_write --harness codex" in entry["hooks"][0]["command"]
    matcher = entry["matcher"]
    assert matcher == "^(Write|Edit|NotebookEdit)$"
    assert re.search(matcher, "Write") and re.search(matcher, "Edit")
    assert not re.search(matcher, "mcp__openphysics__comm_write_report")


# ---- what a Codex author's patch is to its report ------------------------------


def test_a_codex_authors_patched_files_are_artifacts_and_a_judged_one_is_owed_a_verdict(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file outside the author's own directories is an artifact of its
    report; one under a judged location (``write-up/``) is a product its Critic
    owes a verdict, as on the other harnesses."""
    from openphysics.mcp import comm_tools
    from openphysics.service import BackendService

    from tests.conftest import compose_staffing

    ensure_project(project_root)
    backend = BackendService(project_root, process="mcp")
    compose_staffing(backend, "calculator")
    target = backend.store.target_create(label="Compute")
    brief = backend.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=target["id"],
        revision=target["revision"], round=0,
        payload={
            "success_criteria": ["did the work"],
            "failure_modes": ["DO NOT guess"],
            "shared_directory": "calculations/compute.0",
        },
    )
    comm_tools.get_brief(backend, brief_id=brief["id"], subagent_session_id="agent-A")
    for relative in ("notes/aside.md", "write-up/sketch.md"):
        (project_root / relative).parent.mkdir(parents=True, exist_ok=True)
        (project_root / relative).write_text("x", encoding="utf-8")
    patch = _patch(
        "*** Add File: notes/aside.md", "+x", "*** Add File: write-up/sketch.md", "+x"
    )
    monkeypatch.delenv("OPENPHYSICS_PROJECT_ROOT", raising=False)
    monkeypatch.setattr(
        sys, "stdin", io.StringIO(json.dumps(_envelope(project_root, {"command": patch})))
    )
    assert log_write.main(["--harness", "codex"]) == 0

    pinned = backend.store.get_communication(brief["id"])["payload"]
    comm_tools.write_report(
        backend,
        payload={
            "summary": "done",
            "success_criteria": [
                {"text": text, "checked": True} for text in pinned["resolved_success_criteria"]
            ],
            "failure_modes": [
                {"text": text, "checked": True} for text in pinned["resolved_failure_modes"]
            ],
        },
        subagent_session_id="agent-A",
    )
    (report,) = [
        row for row in backend.store.list_communications(kind="report", limit=100)
        if row.get("brief_id") == brief["id"]
    ]
    assert [
        entry["ref"] for entry in report["payload"]["artifacts"] if entry["kind"] == "file"
    ] == ["notes/aside.md", "write-up/sketch.md"]
    owed = backend.unapproved_products(target["id"], "calculator-critic")
    assert "write-up/sketch.md" in owed
    assert "notes/aside.md" not in owed

"""Auto-commit #3: `_auto_commit_round` — the round-close commit made in the
MCP `comm.write_report` path when a Critic report closes a round.

Reach by role family: Calculator/Coder → the per-(target, revision) shared dir
(located by its hidden identity stamp, hook-independent); Writer/Digester → the
author report's file artifacts. The SHA is stamped back on the author report for
the daemon's completion tag."""

from __future__ import annotations

import subprocess
from pathlib import Path

from openphysics.mcp.comm_tools import (
    _auto_commit_round,
    _resolve_shared_dir,
)
from openphysics.service import BackendService


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True
    ).stdout


def _repo(root: Path) -> None:
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "t"], check=True)
    subprocess.run(
        ["git", "-C", str(root), "commit", "-q", "--allow-empty", "-m", "base"], check=True
    )


def test_round_commit_stages_calc_shared_dir(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    _repo(project_root)
    tid = service.store.target_create(
        label="My Target", deliverables=["d"], state="draft", actor="human"
    )["id"]
    # The Calculator's shared dir for (target, revision 0), created+stamped the way
    # the real dispatch does, with a Bash-created file (never in the artifact hook,
    # so only the stamp-located dir reach captures it).
    shared = _resolve_shared_dir(
        project_root / "calculations", tid, 0, "My Target"
    )
    (shared / "calculation.md").write_text("derivation")
    shared_rel = shared.relative_to(project_root).as_posix()

    # An author report (round 1) — its brief is the critic brief we pass.
    author = service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=tid, revision=0, round=1,
        payload={"summary": "s", "target_label": "My Target"},
    )
    critic_brief = {
        "target_id": tid, "revision": 0, "round": 1,
        "payload": {"author_report_id": author["id"]},
    }
    _auto_commit_round(service, critic_brief)

    committed = _git(project_root, "show", "--stat", "--name-only", "--format=", "HEAD").split()
    assert f"{shared_rel}/calculation.md" in committed
    # SHA stamped on the author report.
    stamped = service.store.get_communication(author["id"])["payload"].get("git_commit")
    assert stamped and stamped == _git(project_root, "rev-parse", "HEAD").strip()


def test_round_commit_stages_writer_file_artifacts(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    _repo(project_root)
    tid = service.store.target_create(
        label="W", deliverables=["d"], state="draft", actor="human"
    )["id"]
    # Writer work lives in flat write-up/, captured via the author report artifacts.
    (project_root / "write-up").mkdir()
    (project_root / "write-up" / "intro.tex").write_text("section")
    author = service.store.upsert_communication(
        kind="report", role_set="writer", target_id=tid, revision=0, round=1,
        payload={
            "summary": "s",
            "artifacts": [{"kind": "file", "ref": "write-up/intro.tex"}],
        },
    )
    critic_brief = {
        "target_id": tid, "revision": 0, "round": 1,
        "payload": {"author_report_id": author["id"]},
    }
    _auto_commit_round(service, critic_brief)
    committed = _git(project_root, "show", "--stat", "--name-only", "--format=", "HEAD").split()
    assert "write-up/intro.tex" in committed


def test_round_commit_anchors_tag_when_author_self_committed(project_root: Path) -> None:
    """When the author already committed the round's work by hand, the round-close
    commit is a no-op — but the SHA stamped on the author
    report anchors on the newest commit touching the reach, so the completion tag
    still has a target."""
    service = BackendService(project_root)
    service.initialize_project()
    _repo(project_root)
    tid = service.store.target_create(
        label="S", deliverables=["d"], state="draft", actor="human"
    )["id"]
    shared = _resolve_shared_dir(project_root / "calculations", tid, 0, "S")
    (shared / "calculation.md").write_text("derivation")
    # The author self-commits (policy compliance).
    subprocess.run(["git", "-C", str(project_root), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(project_root), "commit", "-q", "-m", "author round"], check=True)
    self_sha = _git(project_root, "rev-parse", "HEAD").strip()

    author = service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=tid, revision=0, round=1,
        payload={"summary": "s"},
    )
    from openphysics.mcp.comm_tools import _auto_commit_round
    _auto_commit_round(service, {
        "target_id": tid, "revision": 0, "round": 1,
        "payload": {"author_report_id": author["id"]},
    })
    stamped = service.store.get_communication(author["id"])["payload"].get("git_commit")
    assert stamped == self_sha  # anchored on the author's own commit


def test_round_commit_drops_out_of_repo_artifact(project_root: Path, tmp_path: Path) -> None:
    """A hook-recorded absolute out-of-repo artifact ref does not break the round
    commit — the in-repo artifact still commits."""
    service = BackendService(project_root)
    service.initialize_project()
    _repo(project_root)
    tid = service.store.target_create(
        label="O", deliverables=["d"], state="draft", actor="human"
    )["id"]
    (project_root / "write-up").mkdir()
    (project_root / "write-up" / "s.tex").write_text("section")
    outside = tmp_path.parent / "scratch.txt"
    outside.write_text("x")
    author = service.store.upsert_communication(
        kind="report", role_set="writer", target_id=tid, revision=0, round=1,
        payload={"summary": "s", "artifacts": [
            {"kind": "file", "ref": str((project_root / "write-up" / "s.tex").resolve())},
            {"kind": "file", "ref": str(outside)},  # absolute, out of repo
        ]},
    )
    from openphysics.mcp.comm_tools import _auto_commit_round
    _auto_commit_round(service, {
        "target_id": tid, "revision": 0, "round": 1,
        "payload": {"author_report_id": author["id"]},
    })
    committed = _git(project_root, "show", "--stat", "--name-only", "--format=", "HEAD").split()
    assert committed == ["write-up/s.tex"]


def test_round_commit_noop_when_nothing_written(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    _repo(project_root)
    tid = service.store.target_create(
        label="Z", deliverables=["d"], state="draft", actor="human"
    )["id"]
    author = service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=tid, revision=0, round=1,
        payload={"summary": "s"},
    )
    critic_brief = {
        "target_id": tid, "revision": 0, "round": 1,
        "payload": {"author_report_id": author["id"]},
    }
    head_before = _git(project_root, "rev-parse", "HEAD").strip()
    _auto_commit_round(service, critic_brief)  # no files → no commit, no raise
    assert _git(project_root, "rev-parse", "HEAD").strip() == head_before
    assert "git_commit" not in service.store.get_communication(author["id"])["payload"]

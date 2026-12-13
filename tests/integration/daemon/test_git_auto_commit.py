"""Auto-commit surface: the target-completion tag (#4) landing on the round
commit SHA the MCP process stamped on the author report (#3), plus the Slice-2
later-enable path (git flips on via a settings write → workspace setup + initial
commit).

The round commit itself (#3, in `comm.write_report`) is exercised at the unit
level in `tests/unit/mcp/test_git_round_commit.py`; here the daemon reads a
stamped author report and tags it."""

from __future__ import annotations

import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.project import target_dir_id
from openphysics.service import BackendService
from openphysics.store.product_judgments import Product
from openphysics.workflow.transitions import (
    draft_to_ready,
    queued_to_inflight,
    ready_to_queued,
)


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True
    ).stdout


def _make_repo_with_commit(root: Path) -> str:
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "t"], check=True)
    (root / "calculations").mkdir(exist_ok=True)
    (root / "calculations" / "work.md").write_text("round work")
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(root), "commit", "-q", "-m", "round 1"], check=True)
    return _git(root, "rev-parse", "HEAD").strip()


def _inflight_target(service: BackendService) -> tuple[str, str]:
    target = service.store.target_create(
        label="T", deliverables=["thing"], state="draft", actor="human"
    )
    tid = target["id"]
    draft_to_ready.apply(service.store, tid, actor="human")
    ready_to_queued.apply(service.store, tid, actor="system")
    queued_to_inflight.apply(service.store, tid, actor="system")
    brief = service.store.upsert_communication(
        kind="brief", role_set="calculator", target_id=tid, revision=0, round=1
    )
    return tid, brief["id"]


def _close_with_critic(service: BackendService, tid: str) -> str:
    """Conclude the loop in review: the critic's brief + closing report.
    Returns the critic's brief id — the stop event that completes the target."""
    critic_brief = service.store.upsert_communication(
        kind="brief", role_set="calculator-critic", target_id=tid, revision=0, round=1
    )
    # A target completes only when the target-completion verdict counts and
    # passes, so the round that closes the loop casts it.
    service.store.judge_product(
        product_kind="target_completion",
        product_ref=tid,
        hash=service.store.live_product_hash(
            Product(kind="target_completion", ref=tid)
        ),
        critic_role_set="calculator-critic",
        verdict="NOISSUE",
        feedback="the deliverables are met",
        round=1,
        target_id=tid,
        revision=0,
    )
    report = service.store.upsert_communication(
        kind="report", role_set="calculator-critic", target_id=tid, revision=0,
        round=1, brief_id=critic_brief["id"],
    )
    service.store.close_round_judgments(
        critic_role_set="calculator-critic", round=1,
        target_id=tid, revision=0, report_id=report["id"],
    )
    return critic_brief["id"]


def test_completion_tags_the_round_commit(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    sha = _make_repo_with_commit(project_root)
    tid, brief_id = _inflight_target(service)
    # The author report carries the round commit SHA (stamped by #3 in the real
    # flow); the loop then concludes in review and the critic's stop
    # completes — the tag still reads the author's stamped SHA.
    service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=tid, revision=0, round=1,
        payload={"summary": "done", "incomplete": False, "git_commit": sha},
        brief_id=brief_id,
    )
    critic_brief_id = _close_with_critic(service, tid)
    client = TestClient(create_app(service=service))
    resp = client.post("/subagent/stop", json={"target_id": tid, "brief_id": critic_brief_id})
    assert resp.status_code == 200 and resp.json()["new_state"] == "completed"

    expected_tag = f"target/{target_dir_id(tid)}.0"
    assert expected_tag in _git(project_root, "tag", "--points-at", sha)


def test_later_enable_sets_up_workspace_and_initial_commit(project_root: Path) -> None:
    """Slice 2: git disabled at init, then enabled via a config setter → the
    workspace is set up and the initial commit lands (the previously-dead
    later-enable path). Exercised through patch_config_setting."""
    service = BackendService(project_root)
    service.initialize_project()
    service.patch_config_setting(path="capabilities.git.enabled", value=False)
    # No real repo yet (the fixture pre-creates a bare `.git` dir marker, but it is
    # not an initialized work tree until ensure_git_workspace runs).
    assert _git(project_root, "rev-parse", "--is-inside-work-tree").strip() != "true"
    (project_root / "calculations").mkdir()
    (project_root / "calculations" / "w.md").write_text("brought-in work")

    service.patch_config_setting(path="capabilities.git.enabled", value=True)
    assert _git(project_root, "rev-parse", "--is-inside-work-tree").strip() == "true"
    log = _git(project_root, "log", "--oneline")
    assert "initialize research workspace" in log
    tracked = set(_git(project_root, "ls-files").split())
    assert "calculations/w.md" in tracked
    assert ".openphysics/config.json" in tracked


def test_config_write_snapshots_config(project_root: Path) -> None:
    """Slice 3 #2: a config write on an already-set-up workspace commits config.json."""
    service = BackendService(project_root)
    service.initialize_project()
    # Establish the workspace + initial commit (git is on by default).
    from openphysics.capabilities.git import ensure_git_workspace_and_initial_commit
    ensure_git_workspace_and_initial_commit(service.paths)
    before = _git(project_root, "rev-parse", "HEAD").strip()
    service.patch_config_setting(path="workflow.max_rounds", value=7)
    after = _git(project_root, "rev-parse", "HEAD").strip()
    assert after != before
    assert "update project config" in _git(project_root, "log", "-1", "--format=%s")


def test_completion_without_stamped_sha_does_not_tag(project_root: Path) -> None:
    """No round commit was made (git disabled, or the commit was skipped) → the
    author report carries no git_commit → completion still succeeds, no tag."""
    service = BackendService(project_root)
    service.initialize_project()
    service.compose_skills()
    _make_repo_with_commit(project_root)
    tid, brief_id = _inflight_target(service)
    service.store.upsert_communication(
        kind="report", role_set="calculator", target_id=tid, revision=0, round=1,
        payload={"summary": "done", "incomplete": False},  # no git_commit
        brief_id=brief_id,
    )
    critic_brief_id = _close_with_critic(service, tid)
    client = TestClient(create_app(service=service))
    resp = client.post("/subagent/stop", json={"target_id": tid, "brief_id": critic_brief_id})
    assert resp.status_code == 200 and resp.json()["new_state"] == "completed"
    assert _git(project_root, "tag").strip() == ""  # no tags at all


def _hostless(monkeypatch) -> None:
    """A host supplying no git identity, so the project falls back to the
    placeholder deterministically wherever these tests run."""
    import os

    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    for var in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(var, raising=False)


def test_placeholder_identity_raises_and_clears_the_attention_item(
    tmp_path: Path, monkeypatch
) -> None:
    """The inbox notice is a derivation over the repo's actual identity: it raises
    while the project commits under the placeholder and stops deriving the moment a
    real identity is set — no ack needed for the fix path."""
    from openphysics.capabilities.git import ensure_git_workspace_and_initial_commit

    _hostless(monkeypatch)
    service = BackendService(tmp_path)
    service.initialize_project()
    ensure_git_workspace_and_initial_commit(service.paths)

    def raised() -> bool:
        return any(
            item["id"] == "git_identity:placeholder"
            for item in service._derive_attention_items()
        )

    assert raised()
    item = [i for i in service._derive_attention_items()
            if i["id"] == "git_identity:placeholder"][0]
    # Tier 4 (FYI) and dismissible: nothing is broken, the authorship is just wrong.
    assert item["tier"] == 4 and item["ackable"] is True
    # Fixed id, so no timestamp to re-mint on every recompute.
    assert item["created_at"] is None

    service.patch_config_setting(
        path="capabilities.git.user_name", value="Jane Physicist", actor="human"
    )
    service.patch_config_setting(
        path="capabilities.git.user_email", value="jane@example.com", actor="human"
    )
    assert not raised()
    assert _git(tmp_path, "config", "--get", "user.email").strip() == "jane@example.com"


def test_missing_repo_points_identity_attention_to_project_setup(
    tmp_path: Path, monkeypatch
) -> None:
    _hostless(monkeypatch)
    service = BackendService(tmp_path)
    service.initialize_project()
    assert not _git(tmp_path, "rev-parse", "--show-toplevel")

    item = next(i for i in service.get_attention()["items"] if i["type"] == "git_identity")
    assert "main worktree" not in item["body"]
    assert "Finish Setup" in item["body"]
    assert item["deep_link"] == {"kind": "settings", "path": "capabilities.git.user_name"}


def test_use_global_identity_is_refused_when_the_host_has_none(
    tmp_path: Path, monkeypatch
) -> None:
    """Turning the flag on with nothing to inherit would unset the repo's keys and
    leave it unable to commit at all. The refusal sits on the one method every
    config write funnels through, and a reset asks it of the value the reset
    falls back to, so the agent path is bound like the panel. The gate judges a
    change: a write that leaves the flag on where it stands is none."""
    from openphysics.capabilities.git import ensure_git_workspace_and_initial_commit
    from openphysics.errors import ValidationError

    _hostless(monkeypatch)
    service = BackendService(tmp_path)
    service.initialize_project()
    ensure_git_workspace_and_initial_commit(service.paths)

    # The flag stands on by default, so restating it changes nothing.
    service.patch_config_setting(
        path="capabilities.git.use_global_identity", value=True, actor="agent"
    )
    # Turning it off is never gated.
    service.patch_config_setting(
        path="capabilities.git.use_global_identity", value=False, actor="agent"
    )

    try:
        service.patch_config_setting(
            path="capabilities.git.use_global_identity", value=True, actor="agent"
        )
    except ValidationError as exc:
        assert "no git identity" in str(exc)
    else:
        raise AssertionError("the write should have been refused")


def test_identity_is_reconciled_for_a_project_that_predates_the_mechanism(
    tmp_path: Path, monkeypatch
) -> None:
    """Setup writes the identity once, at project creation. A project that already
    existed when this landed never ran it, so without a per-boot reconcile it would
    carry no resolvable identity and fail every commit with nothing repairing it."""
    from openphysics.capabilities.git import current_committer_identity, git_commit_paths

    _hostless(monkeypatch)
    service = BackendService(tmp_path)
    service.initialize_project()
    # A repo set up the old way: no identity ever written.
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / ".gitignore").write_text(".openphysics/\n")
    assert current_committer_identity(service.paths) == (None, None)

    service.reconcile_git_identity()

    assert current_committer_identity(service.paths) == (
        "OpenPhysics", "openphysics@localhost",
    )
    (tmp_path / "work.md").write_text("x")
    assert git_commit_paths(
        service.paths, message="round", add_paths=["work.md"]
    )["status"] == "committed"


def test_identity_report_is_cached_and_invalidated_on_write(
    tmp_path: Path, monkeypatch
) -> None:
    """`capabilities_report` costs five git subprocesses, and the Settings panel
    refetches it on every `settings_changed` — which any config write raises. The
    TTL absorbs that; the write-through invalidates it so the user never reads a
    stale value off the row they just edited."""
    import openphysics.capabilities.git as git_module
    from openphysics.capabilities.git import ensure_git_workspace_and_initial_commit

    _hostless(monkeypatch)
    service = BackendService(tmp_path)
    service.initialize_project()
    ensure_git_workspace_and_initial_commit(service.paths)
    service._git_identity_cache = None

    calls: list[object] = []
    real = git_module._run_git

    def counting(*args, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(git_module, "_run_git", counting)
    service.capabilities_report()
    assert calls, "the first report must actually probe"
    calls.clear()
    service.capabilities_report()
    assert calls == [], "the second report must be served from the cache"

    # A write invalidates, so the panel sees its own edit immediately.
    monkeypatch.undo()
    _hostless(monkeypatch)
    service.patch_config_setting(
        path="capabilities.git.user_name", value="Jane", actor="human"
    )
    service.patch_config_setting(
        path="capabilities.git.user_email", value="jane@example.com", actor="human"
    )
    identity = [
        c.get("identity") for c in service.capabilities_report()
        if c["capability_id"] == "git"
    ][0]
    assert identity["effective_name"] == "Jane"
    assert identity["effective_email"] == "jane@example.com"


def test_workspace_setup_invalidates_the_identity_cache(
    tmp_path: Path, monkeypatch
) -> None:
    """Setup writes a project's *first* identity — the moment the panel most needs
    to read it correctly. The three setup call sites route through one helper so
    the invalidation cannot be forgotten by a fourth."""
    _hostless(monkeypatch)
    service = BackendService(tmp_path)
    service.initialize_project()

    # Populate the cache with the pre-repo state.
    before = [
        c.get("identity") for c in service.capabilities_report()
        if c["capability_id"] == "git"
    ][0]
    assert before["effective_name"] is None

    service._ensure_git_workspace()

    after = [
        c.get("identity") for c in service.capabilities_report()
        if c["capability_id"] == "git"
    ][0]
    assert after["effective_name"] == "OpenPhysics"
    assert after["effective_email"] == "openphysics@localhost"


def test_inbox_remedy_matches_what_the_project_can_actually_do(
    tmp_path: Path, monkeypatch
) -> None:
    """The remedy is per-topology, and there are three. `own` and `enclosing` both
    accept an identity typed into Settings — the enclosing case by the deliberate
    carve-out — so both keep that link. Only a linked worktree genuinely cannot be
    fixed from here, and pointing its user at Settings would send them to a control
    that does nothing: worse than silence, since it looks like advice."""
    from openphysics.capabilities.git import ensure_git_workspace_and_initial_commit

    _hostless(monkeypatch)

    # A project that owns its config keeps the Settings remedy.
    own = tmp_path / "own"
    own.mkdir()
    service = BackendService(own)
    service.initialize_project()
    ensure_git_workspace_and_initial_commit(service.paths)
    item = [
        i for i in service._derive_attention_items()
        if i["id"] == "git_identity:placeholder"
    ][0]
    assert item["deep_link"] == {
        "kind": "settings", "path": "capabilities.git.user_name",
    }
    assert "Settings" in item["body"]

    # A project inside someone else's checkout keeps the Settings remedy: the
    # enclosing carve-out means a typed identity really does land there, so
    # removing the link would delete a fix that works.
    enclosing_parent = tmp_path / "parent"
    enclosing_parent.mkdir()
    _init_repo_with_placeholder(enclosing_parent)
    nested = enclosing_parent / "proj"
    nested.mkdir()
    enclosing_service = BackendService(nested)
    enclosing_service.initialize_project()
    enclosing_item = [
        i for i in enclosing_service._derive_attention_items()
        if i["id"] == "git_identity:placeholder"
    ][0]
    assert enclosing_item["deep_link"] == {
        "kind": "settings", "path": "capabilities.git.user_name",
    }
    # There is no main worktree here; saying so would be false.
    assert "main worktree" not in enclosing_item["body"]

    # A linked worktree whose main carries the placeholder gets the true remedy.
    main = tmp_path / "main"
    main.mkdir()
    _init_repo_with_placeholder(main)
    linked = tmp_path / "linked"
    subprocess.run(
        ["git", "-C", str(main), "worktree", "add", "-q", str(linked)],
        check=True, capture_output=True,
    )
    shared_service = BackendService(linked)
    shared_service.initialize_project()
    shared_item = [
        i for i in shared_service._derive_attention_items()
        if i["id"] == "git_identity:placeholder"
    ][0]
    assert shared_item["deep_link"] == {"kind": "none"}
    assert "main worktree" in shared_item["body"]
    assert "Settings" not in shared_item["body"]


def _init_repo_with_placeholder(root: Path) -> None:
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=s", "-c", "user.email=s@s",
         "commit", "-q", "--allow-empty", "-m", "base"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(root), "config", "user.name", "OpenPhysics"], check=True
    )
    subprocess.run(
        ["git", "-C", str(root), "config", "user.email", "openphysics@localhost"],
        check=True,
    )

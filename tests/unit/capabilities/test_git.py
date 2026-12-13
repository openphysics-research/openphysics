"""Git capability: the auto-commit helper (`git_commit_paths`), the initial-commit
setup (`ensure_git_workspace_and_initial_commit`), and the tag helper.

The helper is best-effort and path-scoped: it filters git-ignored paths before
staging (a mixed `git add` rejects the whole list), commits with `--only` so a
concurrent peer's staged files are never swept, and treats a clean-path commit as a
no-op rather than a failure. These are the behaviors the auto-commit surface rests
on. The committer identity is the repo's own (`apply_committer_identity`), so a
commit here carries whatever that wrote."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from openphysics.capabilities.git import (
    GitConfig,
    apply_committer_identity,
    current_committer_identity,
    ensure_git_workspace_and_initial_commit,
    git_commit_paths,
    inheritable_identity_present,
    newest_commit_for_paths,
    tag_commit,
)
from openphysics.project import ProjectPaths


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True
    ).stdout


def _init_repo(root: Path, *, identity: bool = True) -> None:
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    if identity:
        subprocess.run(["git", "-C", str(root), "config", "user.email", "t@t"], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.name", "t"], check=True)
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.email=s@s", "-c", "user.name=s",
         "commit", "-q", "--allow-empty", "-m", "base"],
        check=True,
    )


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    _init_repo(tmp_path)
    (tmp_path / ".gitignore").write_text(
        ".openphysics/\n.claude/\n.codex/\n.opencode/\n"
    )
    return tmp_path


def test_commit_filters_ignored_paths(repo: Path) -> None:
    """A mixed add-list (tracked + git-ignored) commits only the tracked path; the
    ignored one is filtered so `git add` does not reject the whole list."""
    (repo / "calculations").mkdir()
    (repo / "calculations" / "work.md").write_text("result")
    (repo / ".openphysics" / "record").mkdir(parents=True)
    (repo / ".openphysics" / "record" / "r.txt").write_text("audit")  # git-ignored
    # A harness-native tree is rendered output on the same footing: filtered by
    # prefix before git ever sees the list.
    (repo / ".opencode" / "agent").mkdir(parents=True)
    (repo / ".opencode" / "agent" / "openphysics-analyst.md").write_text("rendered")

    res = git_commit_paths(
        ProjectPaths(repo),
        message="chore(openphysics): round 1",
        add_paths=[
            "calculations/work.md",
            ".openphysics/record/r.txt",
            ".opencode/agent/openphysics-analyst.md",
        ],
    )
    assert res["status"] == "committed"
    files = _git(repo, "show", "--stat", "--name-only", "--format=", "HEAD").split()
    assert files == ["calculations/work.md"]


def test_commit_only_does_not_sweep_a_staged_peer(repo: Path) -> None:
    """`git commit --only` captures only the named paths; a peer process's staged
    file is left staged, not swept into this commit."""
    (repo / "mine.txt").write_text("mine")
    (repo / "peer.txt").write_text("peer")
    subprocess.run(["git", "-C", str(repo), "add", "peer.txt"], check=True)

    res = git_commit_paths(
        ProjectPaths(repo), message="mine", add_paths=["mine.txt"]
    )
    assert res["status"] == "committed"
    committed = _git(repo, "show", "--stat", "--name-only", "--format=", "HEAD").split()
    assert committed == ["mine.txt"]
    assert _git(repo, "diff", "--cached", "--name-only").split() == ["peer.txt"]


def test_commit_nothing_to_commit_is_not_a_failure(repo: Path) -> None:
    (repo / "a.txt").write_text("a")
    first = git_commit_paths(ProjectPaths(repo), message="a", add_paths=["a.txt"])
    assert first["status"] == "committed"
    again = git_commit_paths(ProjectPaths(repo), message="a", add_paths=["a.txt"])
    assert again["status"] == "nothing_to_commit"


def test_all_ignored_list_is_nothing_to_commit(repo: Path) -> None:
    res = git_commit_paths(
        ProjectPaths(repo), message="x", add_paths=[".openphysics/x", ".claude/y"]
    )
    assert res["status"] == "nothing_to_commit"


def test_force_paths_stage_past_gitignore(repo: Path) -> None:
    (repo / ".openphysics").mkdir(exist_ok=True)
    (repo / ".openphysics" / "config.json").write_text("{}")
    res = git_commit_paths(
        ProjectPaths(repo), message="cfg", add_paths=[],
        force_paths=(".openphysics/config.json",),
    )
    assert res["status"] == "committed"
    assert ".openphysics/config.json" in _git(repo, "ls-files")


def test_commit_succeeds_on_a_repo_inheriting_the_host_identity(tmp_path: Path) -> None:
    """A repo with no *local* identity commits under the host's. There is no
    ephemeral fallback any more: the auto-commit passes no `-c user.*`, so what it
    commits under is whatever git resolves — here, the host's own identity, which
    the workspace setup deliberately leaves in place."""
    _init_repo(tmp_path, identity=False)
    if inheritable_identity_present(ProjectPaths(tmp_path)) is not True:
        pytest.skip("host supplies no git identity to inherit")
    (tmp_path / "a.txt").write_text("a")
    res = git_commit_paths(ProjectPaths(tmp_path), message="a", add_paths=["a.txt"])
    assert res["status"] == "committed"


def test_identity_repairs_asymmetric_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A *partial* identity is as unusable as none: git aborts a commit with
    "empty ident name" when ``user.email`` resolves but ``user.name`` does not. The
    probe therefore reads a partial host identity as absent, and
    ``apply_committer_identity`` writes the project's own — after which an ordinary
    commit works."""
    # The partial identity must sit in the *host* (global) config: the probe runs
    # from a repo-free directory and by design never reads the project's local
    # config, so setting it there would prove nothing. `useConfigOnly` suppresses
    # gecos autodetection so the state reproduces on any test machine.
    globalcfg = tmp_path / "globalcfg"
    globalcfg.write_text("[user]\n\temail = e@e\n\tuseConfigOnly = true\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(globalcfg))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    for var in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(var, raising=False)
    repo_root = tmp_path / "proj"
    repo_root.mkdir()
    _init_repo(repo_root, identity=False)
    paths = _project(repo_root)

    assert inheritable_identity_present(paths) is False
    assert apply_committer_identity(paths)["status"] == "written"

    (repo_root / "a.txt").write_text("a")
    res = git_commit_paths(paths, message="a", add_paths=["a.txt"])
    assert res["status"] == "committed"
    assert current_committer_identity(paths) == (
        "OpenPhysics",
        "openphysics@localhost",
    )


def test_commit_and_tag(repo: Path) -> None:
    (repo / "a.txt").write_text("a")
    res = git_commit_paths(
        ProjectPaths(repo), message="a", add_paths=["a.txt"], tag="target/abc.0"
    )
    assert res["status"] == "committed" and res.get("tagged") is True
    assert "target/abc.0" in _git(repo, "tag", "--points-at", "HEAD")


def test_tag_commit_applies_to_existing_sha(repo: Path) -> None:
    (repo / "a.txt").write_text("a")
    res = git_commit_paths(ProjectPaths(repo), message="a", add_paths=["a.txt"])
    tagged = tag_commit(ProjectPaths(repo), tag="target/xyz.0", commit=res["commit"])
    assert tagged["status"] == "tagged"
    assert "target/xyz.0" in _git(repo, "tag", "--points-at", res["commit"])


def test_tag_commit_rejects_non_sha_commit_without_deleting(repo: Path) -> None:
    """An agent-stamped ``git_commit`` of ``-d`` must neither delete a tag
    (option injection into ``git tag``) nor crash — it is skipped as invalid."""
    (repo / "a.txt").write_text("a")
    res = git_commit_paths(ProjectPaths(repo), message="a", add_paths=["a.txt"])
    subprocess.run(["git", "-C", str(repo), "tag", "victim", res["commit"]], check=True)

    skipped = tag_commit(ProjectPaths(repo), tag="victim", commit="-d")
    assert skipped == {"status": "skipped", "reason": "invalid_commit"}
    # The `-d` never reached `git tag` as an option: the victim tag survives.
    assert "victim" in _git(repo, "tag", "--list").split()

    # A valid sha still tags normally.
    ok = tag_commit(ProjectPaths(repo), tag="target/ok.0", commit=res["commit"])
    assert ok["status"] == "tagged"
    assert "target/ok.0" in _git(repo, "tag", "--points-at", res["commit"])


def test_disabled_git_skips(repo: Path) -> None:
    cfg = GitConfig(enabled=False)
    res = git_commit_paths(
        ProjectPaths(repo), message="x", add_paths=["a"], config=cfg
    )
    assert res["status"] == "skipped" and res["reason"] == "disabled"


def test_initial_commit_captures_tree_plus_config(tmp_path: Path) -> None:
    """The init commit tracks the whole tree (`git add -A`) plus config.json
    force-added past the ignore, but nothing else under `.openphysics/`."""
    (tmp_path / ".openphysics").mkdir()
    (tmp_path / ".openphysics" / "config.json").write_text(
        '{"capabilities": {"git": {"enabled": true}}}'
    )
    (tmp_path / ".openphysics" / "logs").mkdir()
    (tmp_path / ".openphysics" / "logs" / "op.jsonl").write_text("{}")  # must stay ignored
    (tmp_path / "calculations").mkdir()
    (tmp_path / "calculations" / "work.md").write_text("brought-in work")

    res = ensure_git_workspace_and_initial_commit(ProjectPaths(tmp_path))
    assert res["status"] == "initialized"
    assert res["initial_commit"]["status"] == "committed"
    tracked = set(_git(tmp_path, "ls-files").split())
    assert ".openphysics/config.json" in tracked
    assert "calculations/work.md" in tracked
    assert ".gitignore" in tracked
    assert ".openphysics/logs/op.jsonl" not in tracked


def test_the_project_environment_is_ignored_and_never_committed(tmp_path: Path) -> None:
    """The environment exists from initialization and the initial commit is a
    `git add -A`, so without the ignore every new project would commit its
    whole `.venv`. The `.python-version` pin beside it is committed: it is what
    rebuilds the environment to the same minor elsewhere."""
    (tmp_path / ".openphysics").mkdir()
    (tmp_path / ".openphysics" / "config.json").write_text("{}")
    (tmp_path / ".python-version").write_text("3.12\n")
    venv_python = tmp_path / ".venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("#!/bin/sh\n")

    ensure_git_workspace_and_initial_commit(ProjectPaths(tmp_path))

    assert ".venv/" in (tmp_path / ".gitignore").read_text(encoding="utf-8")
    tracked = set(_git(tmp_path, "ls-files").split())
    assert ".python-version" in tracked
    assert not [path for path in tracked if path.startswith(".venv/")]


def test_a_gitignore_predating_a_template_line_still_gains_it(tmp_path: Path) -> None:
    """A directory being re-initialized with a `.gitignore` already in it — one
    an older OpenPhysics build wrote, or a template a user brought — carries
    `.openphysics/` and not `.venv/`. Reading the first as proof of the whole
    block put the project's Python environment in the initial `git add -A`.
    """
    (tmp_path / ".openphysics").mkdir()
    (tmp_path / ".openphysics" / "config.json").write_text("{}")
    (tmp_path / ".gitignore").write_text(
        "# mine\n*.log\n\n# OpenPhysics runtime\n.openphysics/\n", encoding="utf-8"
    )
    venv_python = tmp_path / ".venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("#!/bin/sh\n")

    ensure_git_workspace_and_initial_commit(ProjectPaths(tmp_path))

    written = (tmp_path / ".gitignore").read_text(encoding="utf-8")
    assert ".venv/" in written
    # The user's own entries survive, and nothing they already had is doubled.
    assert "*.log" in written
    assert written.count(".openphysics/") == 1
    assert not [path for path in _git(tmp_path, "ls-files").split() if path.startswith(".venv/")]


def test_initial_commit_idempotent(tmp_path: Path) -> None:
    (tmp_path / ".openphysics").mkdir()
    (tmp_path / ".openphysics" / "config.json").write_text("{}")
    first = ensure_git_workspace_and_initial_commit(ProjectPaths(tmp_path))
    assert first["initial_commit"]["status"] == "committed"
    second = ensure_git_workspace_and_initial_commit(ProjectPaths(tmp_path))
    assert second["initial_commit"]["status"] == "nothing_to_commit"


def test_empty_or_all_ignored_dir_in_list_does_not_break_commit(repo: Path) -> None:
    """A dir pathspec that matches no git-known file (empty, or all-ignored
    contents) must not fail the whole commit — the real file still commits."""
    (repo / "calc").mkdir()
    (repo / "calc" / "work.md").write_text("real")
    (repo / "code_empty").mkdir()  # pre-created sibling dir, still empty
    (repo / "pyc_only").mkdir()
    (repo / "pyc_only" / "__pycache__").mkdir()
    (repo / "pyc_only" / "__pycache__" / "x.pyc").write_text("ignored")
    (repo / ".gitignore").write_text(
        (repo / ".gitignore").read_text() + "__pycache__/\n*.pyc\n"
    )
    res = git_commit_paths(
        ProjectPaths(repo), message="round",
        add_paths=["calc/work.md", "code_empty", "pyc_only"],
    )
    assert res["status"] == "committed"
    committed = _git(repo, "show", "--stat", "--name-only", "--format=", "HEAD").split()
    assert committed == ["calc/work.md"]


def test_ignored_file_in_list_does_not_break_commit(repo: Path) -> None:
    """NEW-1: an ignored *file* (not just a dir) in the reach — e.g. a build.log
    matching a `*.log` rule — is filtered via `check-ignore --stdin`, so `git add`
    does not fail fatally and skip the whole commit. Also covers a non-ASCII
    ignored filename (the C-quoting case)."""
    (repo / ".gitignore").write_text(
        (repo / ".gitignore").read_text() + "*.log\n"
    )
    (repo / "write-up").mkdir()
    (repo / "write-up" / "intro.tex").write_text("section")
    (repo / "write-up" / "build.log").write_text("noise")  # ignored file
    (repo / "café.log").write_text("x")  # ignored + non-ASCII
    res = git_commit_paths(
        ProjectPaths(repo), message="round",
        add_paths=["write-up/intro.tex", "write-up/build.log", "café.log"],
    )
    assert res["status"] == "committed"
    committed = _git(repo, "show", "--stat", "--name-only", "--format=", "HEAD").split()
    assert committed == ["write-up/intro.tex"]


def test_out_of_repo_absolute_path_is_dropped(repo: Path, tmp_path: Path) -> None:
    """An out-of-repo artifact ref (a hook records absolute paths) is filtered
    rather than making `git add` fail fatally and skip the whole commit."""
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("scratch")
    (repo / "in.txt").write_text("in")
    res = git_commit_paths(
        ProjectPaths(repo), message="round",
        add_paths=["in.txt", str(outside), str((repo / "in.txt").resolve())],
    )
    assert res["status"] == "committed"
    committed = _git(repo, "show", "--stat", "--name-only", "--format=", "HEAD").split()
    assert committed == ["in.txt"]


def test_initial_commit_does_not_sweep_parent_checkout(tmp_path: Path) -> None:
    """When the project sits inside a user's existing checkout, the initial
    commit stays inside the project subtree — the parent's WIP is untouched."""
    parent = tmp_path
    _init_repo(parent)
    (parent / "user_wip.txt").write_text("user work")
    (parent / "user_staged.txt").write_text("user staged")
    subprocess.run(["git", "-C", str(parent), "add", "user_staged.txt"], check=True)
    project = parent / "project"
    (project / ".openphysics").mkdir(parents=True)
    (project / ".openphysics" / "config.json").write_text("{}")
    (project / "calc.md").write_text("project work")

    res = ensure_git_workspace_and_initial_commit(ProjectPaths(project))
    assert res["status"] == "already_repo"
    assert res["initial_commit"]["status"] == "committed"
    committed = _git(parent, "show", "--stat", "--name-only", "--format=", "HEAD").split()
    assert "project/calc.md" in committed
    assert "project/.openphysics/config.json" in committed
    assert "user_wip.txt" not in committed and "user_staged.txt" not in committed
    # the user's staged file survives, still staged
    assert "user_staged.txt" in _git(parent, "diff", "--cached", "--name-only")


def test_auto_commit_in_a_project_nested_in_an_outer_repo(tmp_path: Path) -> None:
    """The nested layout: a project directory with no `.git` of its own, inside a
    user's repository. Every git call runs from the project root, so the pathspecs
    the commit receives have to be the project's own — `git diff --cached` names
    staged files from the repository top level, and handing those back verbatim
    made every settings write fail with "pathspec ... did not match any file(s)".
    The ignore rules live in the outer repository here, so the `check-ignore` pass
    and the forced `.openphysics/config.json` are resolved against them."""
    outer = tmp_path
    _init_repo(outer)
    (outer / ".gitignore").write_text(".openphysics/\n*.log\n")
    subprocess.run(["git", "-C", str(outer), "add", ".gitignore"], check=True)
    subprocess.run(["git", "-C", str(outer), "commit", "-q", "-m", "ignores"], check=True)
    (outer / "user_wip.txt").write_text("user work")

    project = outer / "Banks-Zaks"
    (project / ".openphysics").mkdir(parents=True)
    (project / ".openphysics" / "config.json").write_text("{}")
    (project / "write-up").mkdir()
    (project / "write-up" / "intro.tex").write_text("section")
    (project / "write-up" / "build.log").write_text("noise")  # ignored by the outer repo
    assert not (project / ".git").exists()

    res = git_commit_paths(
        ProjectPaths(project),
        message="chore(openphysics): update project config",
        add_paths=["write-up/intro.tex", "write-up/build.log"],
        force_paths=(".openphysics/config.json",),
    )
    assert res["status"] == "committed"
    committed = _git(outer, "show", "--stat", "--name-only", "--format=", "HEAD").split()
    assert sorted(committed) == [
        "Banks-Zaks/.openphysics/config.json",
        "Banks-Zaks/write-up/intro.tex",
    ]
    # The outer repo's own working tree is left alone.
    assert "user_wip.txt" not in _git(outer, "ls-files")
    # Idempotent in this layout too, rather than failing on every later write.
    again = git_commit_paths(
        ProjectPaths(project),
        message="chore(openphysics): update project config",
        add_paths=[],
        force_paths=(".openphysics/config.json",),
    )
    assert again["status"] == "nothing_to_commit"


def test_newest_commit_for_paths(repo: Path) -> None:
    (repo / "a.txt").write_text("a")
    git_commit_paths(ProjectPaths(repo), message="a", add_paths=["a.txt"])
    (repo / "a.txt").write_text("a2")
    r2 = git_commit_paths(ProjectPaths(repo), message="a2", add_paths=["a.txt"])
    found = newest_commit_for_paths(ProjectPaths(repo), reach=["a.txt"])
    assert found == r2["commit"]
    assert newest_commit_for_paths(ProjectPaths(repo), reach=["never.txt"]) is None


# --- Committer identity -----------------------------------------------------
#
# The identity is written to the repo's own config so every commit carries it —
# OpenPhysics's, an agent's through Bash, the user's by hand. The tests below pin
# the three things that make that safe: which repositories are off-limits, that
# the environment cannot spoof the answer, and that a shim host runs no git.


@pytest.fixture()
def hostless(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A host that supplies no git identity of its own, reproducibly: no global or
    system config files, and none of the identity environment variables."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    for var in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(var, raising=False)


def _project(root: Path) -> ProjectPaths:
    (root / ".openphysics").mkdir(parents=True, exist_ok=True)
    (root / ".openphysics" / "config.json").write_text("{}")
    return ProjectPaths(root)


def test_identity_written_when_host_supplies_none(tmp_path: Path, hostless: None) -> None:
    """The point of the feature: on a host with no identity, an ordinary
    `git commit` — the call an agent or the user makes — succeeds and carries the
    placeholder, because it is in the repo's own config."""
    _init_repo(tmp_path, identity=False)
    paths = _project(tmp_path)
    assert inheritable_identity_present(paths) is False
    assert apply_committer_identity(paths)["status"] == "written"

    (tmp_path / "a.txt").write_text("a")
    subprocess.run(["git", "-C", str(tmp_path), "add", "a.txt"], check=True)
    done = subprocess.run(
        ["git", "-C", str(tmp_path), "commit", "-m", "plain"],
        capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stderr
    author = _git(tmp_path, "log", "-1", "--format=%an <%ae>").strip()
    assert author == "OpenPhysics <openphysics@localhost>"


def test_identity_inherits_a_host_identity_without_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A host that has an identity keeps it: the repo's local keys are left unset
    so git falls through, rather than snapshotting the value (which would go stale
    when the user changes their global identity)."""
    globalcfg = tmp_path / "globalcfg"
    globalcfg.write_text("[user]\n\tname = Real Person\n\temail = real@example.com\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(globalcfg))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    project = tmp_path / "proj"
    project.mkdir()
    _init_repo(project, identity=False)
    paths = _project(project)

    assert inheritable_identity_present(paths) is True
    assert apply_committer_identity(paths)["status"] == "unset"
    assert "user" not in (project / ".git" / "config").read_text()
    assert current_committer_identity(paths) == ("Real Person", "real@example.com")


def test_identity_left_alone_in_a_parent_checkout(tmp_path: Path, hostless: None) -> None:
    """A project inside someone else's checkout: `--local` there writes the
    enclosing project's config, which is not ours to write."""
    _init_repo(tmp_path, identity=False)
    before = (tmp_path / ".git" / "config").read_text()
    inner = tmp_path / "proj"
    inner.mkdir()

    res = apply_committer_identity(_project(inner))

    assert res == {"status": "skipped", "reason": "foreign_repo"}
    assert (tmp_path / ".git" / "config").read_text() == before


def test_identity_left_alone_in_a_linked_worktree(tmp_path: Path, hostless: None) -> None:
    """A linked worktree shares the *main* worktree's `.git/config`, so a
    `--local` write there reconfigures every other worktree of that repository.
    `--show-toplevel` reports the linked root, so the obvious guard passes; the
    giveaway is `--git-dir` differing from `--git-common-dir`."""
    main = tmp_path / "main"
    main.mkdir()
    _init_repo(main)
    linked = tmp_path / "linked"
    subprocess.run(
        ["git", "-C", str(main), "worktree", "add", "-q", str(linked)],
        check=True, capture_output=True,
    )
    before = (main / ".git" / "config").read_text()

    res = apply_committer_identity(_project(linked))

    assert res == {"status": "skipped", "reason": "shared_repo"}
    assert (main / ".git" / "config").read_text() == before


def test_worktree_guard_survives_an_inherited_git_dir(
    tmp_path: Path, hostless: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`GIT_DIR` in the environment makes every git call answer about *that*
    repository, which would make the two `rev-parse` reads above compare equal and
    let the write through. The scrub in `_run_git` is what keeps the guard honest,
    so the guard must hold with the variable set."""
    main = tmp_path / "main"
    main.mkdir()
    _init_repo(main)
    linked = tmp_path / "linked"
    subprocess.run(
        ["git", "-C", str(main), "worktree", "add", "-q", str(linked)],
        check=True, capture_output=True,
    )
    before = (main / ".git" / "config").read_text()
    monkeypatch.setenv("GIT_DIR", str(main / ".git"))

    res = apply_committer_identity(_project(linked))

    assert res == {"status": "skipped", "reason": "shared_repo"}
    assert (main / ".git" / "config").read_text() == before


@pytest.mark.parametrize(
    "poison",
    [
        {"GIT_COMMITTER_NAME": "EnvName", "GIT_COMMITTER_EMAIL": "env@example.com"},
        {"GIT_CONFIG_COUNT": "2",
         "GIT_CONFIG_KEY_0": "user.name", "GIT_CONFIG_VALUE_0": "CfgEnv",
         "GIT_CONFIG_KEY_1": "user.email", "GIT_CONFIG_VALUE_1": "cfg@example.com"},
    ],
    ids=["committer-vars", "config-count-vars"],
)
def test_probe_is_not_spoofed_by_identity_env_vars(
    tmp_path: Path, hostless: None, monkeypatch: pytest.MonkeyPatch, poison: dict[str, str]
) -> None:
    """Both families outrank every config file, so an inherited one would report
    "this host has an identity" — the project's local keys would then be unset and
    the next clean process would fail every commit, with no config change to point
    at."""
    _init_repo(tmp_path, identity=False)
    for key, value in poison.items():
        monkeypatch.setenv(key, value)

    assert inheritable_identity_present(_project(tmp_path)) is False


def test_probe_honors_an_explicit_global_config_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scrub must not over-strip: `GIT_CONFIG_GLOBAL` names a file git would
    genuinely consult at commit time, so an identity there is inheritable."""
    globalcfg = tmp_path / "globalcfg"
    globalcfg.write_text("[user]\n\tname = Alt Global\n\temail = alt@example.com\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(globalcfg))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    project = tmp_path / "proj"
    project.mkdir()
    _init_repo(project, identity=False)

    assert inheritable_identity_present(_project(project)) is True


def test_identity_round_trips_between_global_and_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Turning the flag off writes the project values; turning it back on unsets
    them. The unset is idempotent — git exits 5 for a key that is already absent,
    which is the state we wanted."""
    globalcfg = tmp_path / "globalcfg"
    globalcfg.write_text("[user]\n\tname = Real Person\n\temail = real@example.com\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(globalcfg))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    project = tmp_path / "proj"
    project.mkdir()
    _init_repo(project, identity=False)
    paths = _project(project)

    project_cfg = GitConfig(
        use_global_identity=False, user_name="Jane", user_email="jane@example.com"
    )
    assert apply_committer_identity(paths, config=project_cfg)["status"] == "written"
    assert current_committer_identity(paths) == ("Jane", "jane@example.com")

    assert apply_committer_identity(paths)["status"] == "unset"
    assert apply_committer_identity(paths)["status"] == "unset"
    assert current_committer_identity(paths) == ("Real Person", "real@example.com")


def test_shim_host_runs_no_git_at_all(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The macOS developer-tools stub raises the install dialog on *any*
    invocation, `--version` included. Screening it is filesystem-only, so a shim
    host must reach no subprocess — asserted on the spy, not just on the outcome."""
    calls: list[object] = []

    def _spy(*args: object, **kwargs: object) -> None:
        calls.append(args)
        raise AssertionError("git must not run on a developer-tool-shim host")

    monkeypatch.setattr(
        "openphysics.capabilities.git.is_macos_developer_tool_shim", lambda *a, **k: True
    )
    monkeypatch.setattr("openphysics.capabilities.git.subprocess.run", _spy)
    paths = _project(tmp_path)

    assert apply_committer_identity(paths)["reason"] == "git_not_available"
    assert inheritable_identity_present(paths) is None
    assert current_committer_identity(paths) == (None, None)
    assert calls == []


def test_partial_identity_write_rolls_back(tmp_path: Path, hostless: None,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """A half-written identity breaks every commit exactly as none does — git
    demands both halves — but matches no placeholder, so the inbox notice would
    not raise for it. The failed write rolls back rather than leaving that state."""
    import openphysics.capabilities.git as git_module

    _init_repo(tmp_path, identity=False)
    paths = _project(tmp_path)
    real = git_module._run_git

    def flaky(git: str, root: Path, args: list[str], **kwargs: object):
        if args[:3] == ["config", "--local", "user.email"]:
            return subprocess.CompletedProcess(args, 1, "", "boom")
        return real(git, root, args, **kwargs)

    monkeypatch.setattr(git_module, "_run_git", flaky)
    assert apply_committer_identity(paths)["status"] == "failed"
    # Restore only the stub — `monkeypatch.undo()` would also tear down the
    # `hostless` isolation, letting the read below fall through to the developer's
    # own global identity.
    monkeypatch.setattr(git_module, "_run_git", real)

    # Neither half left behind: the repo is identity-less, not half-configured.
    assert current_committer_identity(paths) == (None, None)
    assert "user" not in (tmp_path / ".git" / "config").read_text()


def test_config_lock_contention_is_retried(tmp_path: Path, hostless: None,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """Identity writes take the same bounded lock retry as staging and committing.
    The `.git/config` lock reports differently from `.git/index.lock`, so a
    retry condition matching only the latter would leave these writes unprotected
    even with the flag set."""
    import openphysics.capabilities.git as git_module

    _init_repo(tmp_path, identity=False)
    calls: list[list[str]] = []
    real_run = subprocess.run

    def locked_once(argv, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(list(argv))
        if len(calls) == 1:
            return subprocess.CompletedProcess(
                argv, 255, "",
                "error: could not lock config file .git/config: File exists",
            )
        return real_run(argv, **kwargs)

    monkeypatch.setattr(git_module.subprocess, "run", locked_once)
    completed = git_module._run_git(
        "git", tmp_path, ["config", "--local", "user.name", "x"], retry_on_lock=True
    )

    # Retried past the lock rather than surfacing it: two invocations, second wins.
    assert completed is not None and completed.returncode == 0
    assert len(calls) == 2


def test_explicit_identity_applies_in_a_foreign_repo(tmp_path: Path, hostless: None) -> None:
    """The guard exists to keep *our* placeholder out of a config other projects
    read — not to stop the user configuring their own project. Refusing an explicit
    identity there would leave a repo that cannot commit with no way to fix it."""
    _init_repo(tmp_path, identity=False)
    parent_before = (tmp_path / ".git" / "config").read_text()
    inner = tmp_path / "proj"
    inner.mkdir()
    paths = _project(inner)

    # The default (placeholder) is still declined.
    assert apply_committer_identity(paths)["reason"] == "foreign_repo"
    assert (tmp_path / ".git" / "config").read_text() == parent_before

    # An identity the user typed applies.
    explicit = GitConfig(
        use_global_identity=False, user_name="Jane", user_email="jane@example.com"
    )
    assert apply_committer_identity(paths, config=explicit)["status"] == "written"
    assert current_committer_identity(paths, config=explicit) == ("Jane", "jane@example.com")


def test_linked_worktree_still_declines_the_default(tmp_path: Path, hostless: None) -> None:
    """The placeholder must never reach a linked worktree's shared config, which
    every sibling worktree of that repository reads."""
    main = tmp_path / "main"
    main.mkdir()
    _init_repo(main)
    linked = tmp_path / "linked"
    subprocess.run(
        ["git", "-C", str(main), "worktree", "add", "-q", str(linked)],
        check=True, capture_output=True,
    )
    before = (main / ".git" / "config").read_text()

    assert apply_committer_identity(_project(linked))["reason"] == "shared_repo"
    assert (main / ".git" / "config").read_text() == before


def test_probe_ignores_a_gecos_derived_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`git var` also succeeds by deriving `Full Name <user@host.fqdn>` from the
    passwd entry. That is not a *configured* identity worth inheriting — git treats
    the address as low-confidence — so the probe must not report one, or a host with
    a populated gecos field would silently keep the project off a durable identity.

    Asserted through the probe's own contract rather than by manipulating the
    passwd entry: with no config identity anywhere, the answer must be False. Note
    this passes with or without the flag on a host whose gecos field is empty or
    whose hostname is not domain-qualified — git cannot derive an identity there
    either way — so it pins the contract, not the mechanism."""
    globalcfg = tmp_path / "globalcfg"
    globalcfg.write_text("")  # a real file, no [user] section
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(globalcfg))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    for var in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(var, raising=False)
    _init_repo(tmp_path, identity=False)

    assert inheritable_identity_present(_project(tmp_path)) is False


def test_explicit_identity_never_reaches_a_shared_worktree_config(
    tmp_path: Path, hostless: None
) -> None:
    """A linked worktree's `--local` config is read by every sibling worktree of
    that repository — projects the user never named and cannot see from here. The
    enclosing-checkout carve-out does not transfer: no value, however explicitly
    typed, is a decision about those repositories."""
    main = tmp_path / "main"
    main.mkdir()
    _init_repo(main)
    linked = tmp_path / "linked"
    subprocess.run(
        ["git", "-C", str(main), "worktree", "add", "-q", str(linked)],
        check=True, capture_output=True,
    )
    before = (main / ".git" / "config").read_text()

    explicit = GitConfig(
        use_global_identity=False, user_name="Bob", user_email="bob@example.com"
    )
    res = apply_committer_identity(_project(linked), config=explicit)

    assert res["reason"] == "shared_repo"
    assert (main / ".git" / "config").read_text() == before
    # The sibling project reads its own identity, not the writer's.
    assert current_committer_identity(_project(main), config=explicit) != (
        "Bob", "bob@example.com",
    )


def test_typed_identity_applies_when_the_flag_cannot_be_turned_off(
    tmp_path: Path, hostless: None
) -> None:
    """On a host with nothing to inherit the panel withholds the toggle, so the
    flag stands `true` and the user cannot clear it. What they *can* do is type an
    identity — which must apply, or they are stuck in the dead end the foreign-repo
    carve-out exists to relieve. The write decides on the effective mode, not the
    raw flag."""
    _init_repo(tmp_path, identity=False)
    inner = tmp_path / "proj"
    inner.mkdir()
    paths = _project(inner)

    stuck = GitConfig(
        use_global_identity=True, user_name="Jane", user_email="jane@example.com"
    )
    assert apply_committer_identity(paths, config=stuck)["status"] == "written"
    assert current_committer_identity(paths, config=stuck) == (
        "Jane", "jane@example.com",
    )


def test_concurrent_writers_never_leave_a_torn_identity(
    tmp_path: Path, hostless: None
) -> None:
    """An identity is a pair, and git has no two-key write. Two callers racing
    would otherwise leave one writer's name beside another's email — an identity
    matching nothing either intended, and silent, since both writes succeed."""
    import concurrent.futures

    configs = [
        GitConfig(use_global_identity=False, user_name=f"N{i}", user_email=f"e{i}@x")
        for i in range(8)
    ]
    # Repeated because a single round often interleaves cleanly by luck: without
    # the lock this tears in roughly half of them, so one trial would pass against
    # a broken implementation.
    for trial in range(12):
        root = tmp_path / f"t{trial}"
        root.mkdir()
        _init_repo(root, identity=False)
        paths = _project(root)

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda c: apply_committer_identity(paths, config=c), configs))

        name, email = current_committer_identity(paths, config=configs[0])
        assert name and email
        # Whichever writer won, the pair must be *its* pair: N<i> with e<i>@x.
        assert name[1:] == email.split("@")[0][1:], (
            f"torn identity on trial {trial}: {name} / {email}"
        )


def test_contended_lock_degrades_instead_of_raising(
    tmp_path: Path, hostless: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`FileLock` raises `TimeoutError`, and this function promises never to. One
    caller (`patch_config_setting`) has already durably written the config by the
    time it gets here, so an exception would surface as a failed settings edit that
    actually succeeded."""
    import openphysics.capabilities.git as git_module

    _init_repo(tmp_path, identity=False)
    paths = _project(tmp_path)

    class _Contended:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def acquire(self):  # type: ignore[no-untyped-def]
            raise TimeoutError("held by a peer")

    monkeypatch.setattr(git_module, "FileLock", _Contended)

    result = apply_committer_identity(paths)

    assert result == {"status": "failed", "reason": "lock_unavailable"}


def test_a_project_nested_inside_a_linked_worktree_is_still_shared(
    tmp_path: Path, hostless: None
) -> None:
    """The two scope tests are independent: a project can be nested inside another
    checkout *and* inside a linked worktree. Answering "which is true first" rather
    than "which refuses harder" classifies this as merely `enclosing`, where the
    explicit-value carve-out applies and the write reaches the shared config after
    all — the same harm the worktree guard exists to prevent, one directory down."""
    main = tmp_path / "main"
    main.mkdir()
    _init_repo(main)
    linked = tmp_path / "linked"
    subprocess.run(
        ["git", "-C", str(main), "worktree", "add", "-q", str(linked)],
        check=True, capture_output=True,
    )
    nested = linked / "subproject"
    nested.mkdir()
    before = (main / ".git" / "config").read_text()

    explicit = GitConfig(
        use_global_identity=False, user_name="Bob", user_email="bob@example.com"
    )
    res = apply_committer_identity(_project(nested), config=explicit)

    assert res["reason"] == "shared_repo"
    assert (main / ".git" / "config").read_text() == before
    assert current_committer_identity(_project(main), config=explicit) != (
        "Bob", "bob@example.com",
    )


@pytest.mark.parametrize(
    ("relative", "tracked"),
    [("src/bad.py", False), ("output/bad.txt", False), ("src/bad.py", True)],
)
def test_a_commit_keeps_readable_work_beside_an_unreadable_file(
    repo: Path, chmod, relative: str, tracked: bool,
) -> None:
    from unittest.mock import Mock

    bad = repo / "code" / relative
    bad.parent.mkdir(parents=True)
    bad.write_text("original")
    if tracked:
        _git(repo, "add", "code")
        _git(repo, "commit", "-m", "original")
        bad.write_text("modified")
    (repo / "code" / "good.txt").write_text("readable")
    chmod(bad, 0)
    logger = Mock()

    result = git_commit_paths(ProjectPaths(repo), message="round", add_paths=["code"], logger=logger)

    assert result["status"] == "committed"
    assert _git(repo, "show", "HEAD:code/good.txt") == "readable"
    assert _git(repo, "show", f"HEAD:code/{relative}") == ("original" if tracked else "")
    assert relative in logger.warning.call_args.kwargs["context"]["error"]


def test_an_add_that_cannot_read_any_file_fails(repo: Path, chmod) -> None:
    path = repo / "secret.txt"
    path.write_text("secret")
    chmod(path, 0)
    head = _git(repo, "rev-parse", "HEAD")

    result = git_commit_paths(ProjectPaths(repo), message="round", add_paths=["secret.txt"])

    assert (result["status"], result["reason"]) == ("failed", "add_failed")
    assert _git(repo, "rev-parse", "HEAD") == head


def test_a_fatal_add_commits_no_previously_staged_path_in_its_scope(repo: Path) -> None:
    path = repo / "staged.txt"
    path.write_text("prepared earlier")
    _git(repo, "add", "staged.txt")
    head = _git(repo, "rev-parse", "HEAD")

    result = git_commit_paths(ProjectPaths(repo), message="round", add_paths=["staged.txt", "gone.txt"])

    assert (result["status"], result["reason"]) == ("failed", "add_failed")
    assert _git(repo, "rev-parse", "HEAD") == head
    assert _git(repo, "diff", "--cached", "--name-only").splitlines() == ["staged.txt"]


@pytest.mark.parametrize("fatal", [False, True])
def test_auto_commit_logs_successful_add_warnings_and_fatal_add_errors(
    repo: Path, chmod, fatal: bool,
) -> None:
    from unittest.mock import Mock

    (repo / "code").mkdir()
    (repo / "code/good.txt").write_text("readable")
    reach = ["code"]
    if fatal:
        reach.append("missing.txt")
        diagnostic = "missing.txt"
    else:
        hidden = repo / "code/hidden"
        hidden.mkdir()
        (hidden / "omitted.txt").write_text("unreadable")
        chmod(hidden, 0)
        diagnostic = "could not open directory"

    logger = Mock()
    result = git_commit_paths(ProjectPaths(repo), message="round", add_paths=reach, logger=logger)

    assert result["status"] == ("failed" if fatal else "committed")
    assert diagnostic in logger.warning.call_args.kwargs["context"]["error"]

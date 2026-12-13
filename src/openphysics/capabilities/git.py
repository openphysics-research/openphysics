"""Git capability — sets the user's research project up as a git workspace.

Info-only in the Julia/LaTeX-version sense: no ``ComputeBackend`` and no MCP
tool surface — the agent runs git through the harness-native ``Bash`` tool.
What this capability adds over the pure-info ones is a one-shot *workspace
setup* (:func:`ensure_git_workspace`), run once the git enablement choice is
final (see :meth:`BackendService.commit_wizard_step2` and
:meth:`BackendService.initialize_project`): when git is enabled and available,
ensure a ``.gitignore`` that keeps the daemon-owned ``.openphysics/`` runtime
and the provider-native skill dirs out of version control and, when the project
root is not already inside a git work tree, ``git init`` the root. The
``.gitignore`` comes first, so a setup that cannot read or write it makes no
repository; where ``git init`` then fails, the folder keeps the ``.gitignore``
the setup wrote.

Setup also gives the repo a committer identity (:func:`apply_committer_identity`),
written durably with ``git config --local`` so every commit — OpenPhysics's own, an
agent's through ``Bash``, the user's by hand — carries the same author. A host that
supplies one of its own is inherited untouched; otherwise the project commits under
a placeholder and the attention inbox asks the user to set a real one.

Configuration:
- ``capabilities.git.enabled`` — default ``True``.
- ``capabilities.git.executable`` — name resolved on PATH; default ``"git"``.
- ``capabilities.git.use_global_identity`` — inherit the host's identity; default
  ``True``. Wins over the two fields below while it is on.
- ``capabilities.git.user_name`` / ``.user_email`` — the project-specific identity;
  default ``None``, falling back to the placeholder.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
import tempfile
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Iterator
from typing import Any

from openphysics.common import ReadyCheck
from openphysics.logging import ProjectLogger
from openphysics.oscompat import find_executable, is_macos_developer_tool_shim, project_executable_path
from openphysics.oscompat.locks import FileLock
from openphysics.oscompat.regular_files import open_regular_file, path_kind
from openphysics.project import DEFAULT_CONFIG, ProjectPaths

from .base import (
    CapabilityDefinition,
    CapabilityPlugin,
    NamedExecutable,
    host_executable_check,
    inspection_reason,
)


_GIT_TIMEOUT_S = 30

# Bounded retry for `.git/index.lock` contention when the MCP process and the
# daemon (or a parallel agent commit) touch the index at once. Git fails fast on a
# held lock; a few short retries clear the normal case, and we give up rather than
# block a must-call agent tool.
_GIT_LOCK_RETRIES = 3
_GIT_LOCK_BACKOFF_S = 0.2

# Placeholder committer identity, written into the repo's own config when the host
# supplies no identity to inherit. Durable (`git config --local`), so every commit
# — ours, an agent's through Bash, the user's by hand — carries the same author.
_PLACEHOLDER_COMMITTER_NAME = "OpenPhysics"
_PLACEHOLDER_COMMITTER_EMAIL = "openphysics@localhost"

# Environment scrubbed from every git subprocess. Two families, both able to make
# git answer about a repository or an identity other than the one we are asking
# about:
#   - repo location: a `GIT_DIR` inherited from a parent shell makes an in-repo
#     call operate on a different repository, which silently defeats the
#     linked-worktree guard in `apply_committer_identity` (the guard's two
#     `rev-parse` reads would both resolve to the inherited repo and compare equal);
#   - identity: `GIT_COMMITTER_*` / `GIT_AUTHOR_*` and the `GIT_CONFIG_COUNT`
#     key/value family outrank every config file, so an inherited one both spoofs
#     the "can this host supply an identity" probe and silently re-attributes an
#     auto-commit away from the repo's configured author.
# `GIT_CONFIG_GLOBAL` / `GIT_CONFIG_SYSTEM` are deliberately kept: they name the
# very files git would consult at commit time, so honoring them is correct.
_SCRUBBED_GIT_ENV = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_COMMITTER_NAME",
    "GIT_COMMITTER_EMAIL",
    "GIT_AUTHOR_NAME",
    "GIT_AUTHOR_EMAIL",
    "GIT_CONFIG_COUNT",
    # The `-c` form's wire representation. Git exports it into every subprocess it
    # spawns, so a daemon launched from a hook or a `!`-alias inherits it.
    "GIT_CONFIG_PARAMETERS",
)

# Prefixes of the indexed `GIT_CONFIG_KEY_<n>` / `GIT_CONFIG_VALUE_<n>` pairs that
# accompany `GIT_CONFIG_COUNT`; stripped by prefix since the index is unbounded.
_SCRUBBED_GIT_ENV_PREFIXES = ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")


def _scrubbed_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """A copy of the process environment with the git overrides above removed."""
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in _SCRUBBED_GIT_ENV
        and not key.startswith(_SCRUBBED_GIT_ENV_PREFIXES)
    }
    if extra:
        env.update(extra)
    return env

# Managed .gitignore roots. Paths under these never enter an auto-commit: `git add`
# rejects a path list containing an ignored entry wholesale (exit 1, nothing
# staged), so the auto-commit helper filters them out before staging.
_IGNORED_PREFIXES = (".openphysics/", ".claude/", ".codex/", ".opencode/")

# The research project's .gitignore. Tracks the human-readable research layer
# (notes, write-ups, calculation/code working dirs); excludes the daemon-owned
# runtime (the live sqlite graph DB, logs, rendered artifacts) and the
# provider-native skill dirs — both derived, both churn on every daemon write.
_GITIGNORE_TEMPLATE = """\
# OpenPhysics runtime — daemon-owned, regenerated, never committed
.openphysics/

# Provider-native skill artifacts (OpenPhysics-rendered)
.claude/
.codex/
.opencode/

# Python environment and caches
.venv/
__pycache__/
*.pyc

# OS / editor cruft
.DS_Store
*.swp
"""

def _managed_ignore_groups() -> list[tuple[list[str], list[str]]]:
    """The template as ``(comment lines, pattern lines)`` groups.

    Blank-line separated, the way the template is written. Keeping the groups
    means an append carries the template's own headings for whatever it adds,
    so a partially-covered `.gitignore` still reads as one authored file.
    """
    groups: list[tuple[list[str], list[str]]] = []
    for block in _GITIGNORE_TEMPLATE.strip("\n").split("\n\n"):
        comments = [line for line in block.splitlines() if line.startswith("#")]
        patterns = [
            line.strip()
            for line in block.splitlines()
            if line.strip() and not line.startswith("#")
        ]
        if patterns:
            groups.append((comments, patterns))
    return groups


def _git_defaults() -> dict[str, Any]:
    return dict(DEFAULT_CONFIG["capabilities"]["git"])


@dataclass(slots=True)
class GitConfig:
    enabled: bool = True
    executable: str = "git"
    # The committer identity. `use_global_identity` wins: while it is on, the two
    # fields are dormant memory (kept, not applied) and the repo's own identity is
    # unset so git falls through to the host's. Off, the fields apply, each
    # defaulting to the placeholder when null.
    use_global_identity: bool = True
    user_name: str | None = None
    user_email: str | None = None

    @classmethod
    def from_project(cls, paths: ProjectPaths) -> "GitConfig":
        raw = _git_defaults()
        raw.update(paths.load_config().get("capabilities", {}).get("git", {}))
        # Stripped, so a whitespace-only value reads as unset rather than reaching
        # `git config`: git rejects such a name ("consists only of disallowed
        # characters") and every commit in the project would fail.
        name = str(raw.get("user_name") or "").strip()
        email = str(raw.get("user_email") or "").strip()
        return cls(
            enabled=bool(raw.get("enabled", True)),
            executable=str(raw.get("executable", "git")),
            use_global_identity=bool(raw.get("use_global_identity", True)),
            user_name=name or None,
            user_email=email or None,
        )


def _resolve_git(config: GitConfig, root: Path) -> str | None:
    resolved = find_executable(project_executable_path(config.executable, root))
    return str(Path(resolved).absolute()) if resolved else None


def _usable_git(config: GitConfig, root: Path) -> str | None:
    """The resolved git executable, or ``None`` when there is no *usable* one.

    Unusable covers both "not on PATH" and the macOS developer-tools stub, which
    resolves at ``/usr/bin/git`` on a host with no Xcode Command Line Tools and
    raises the install dialog on *any* invocation — including ``--version``. The
    stub check is filesystem-only for exactly that reason, so screening here costs
    no subprocess and cannot raise the dialog. Every git call in this module goes
    through this, so a shim host runs no git at all."""
    resolved = _resolve_git(config, root)
    if resolved is None or is_macos_developer_tool_shim(resolved, name=config.executable):
        return None
    return resolved


def _inside_work_tree(git: str, root: Path) -> bool:
    """True when ``root`` already sits inside a git work tree (this dir or an
    ancestor holds ``.git``). Guards against nesting a second repo when the user
    initialized OpenPhysics inside an existing checkout.

    Runs through :func:`_run_git` for the environment scrub: an inherited
    ``GIT_DIR`` would otherwise report "inside a work tree" for a repository that
    is not ``root`` at all."""
    completed = _run_git(git, root, ["rev-parse", "--is-inside-work-tree"])
    if completed is None:
        return False
    return completed.returncode == 0 and completed.stdout.strip() == "true"


def _ensure_gitignore(root: Path) -> OSError | ValueError | None:
    """Create the project ``.gitignore`` if absent, else append whichever
    managed patterns it does not already carry. Never clobbers a user's
    existing entries, and never duplicates one they already have.

    Per pattern, not per block: the template grows, and a `.gitignore` written
    by an older OpenPhysics build — or a directory being re-initialized with
    one already in it — would otherwise be read as complete because it happens
    to name `.openphysics/`. The pattern that made this matter is `.venv/`:
    the environment exists from initialization and the initial commit is a
    ``git add -A``, so a missing line puts the whole environment in the user's
    history.

    Returns ``None`` once the file carries every managed pattern, and otherwise
    the error that kept it from being inspected, read, decoded or written,
    raising nothing. Something at the path that is no regular file is such an
    error (``NotRegularFileError``) and is not opened. The missing lines are
    appended, and a write that fails is cut back to the size that was read, so
    the file is as it was.
    """
    path = root / ".gitignore"
    found = path_kind(path)
    if found.error is not None:
        return found.error
    if not found.exists:
        try:
            path.write_text(_GITIGNORE_TEMPLATE, encoding="utf-8")
        except OSError as exc:
            return exc
        return None
    try:
        handle, _ = open_regular_file(path)
        with handle:
            read = handle.read()
        existing = read.decode("utf-8")
    except (OSError, ValueError) as exc:
        return exc
    present = {
        line.strip()
        for line in existing.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    appended: list[str] = []
    for comments, patterns in _managed_ignore_groups():
        missing = [pattern for pattern in patterns if pattern not in present]
        if not missing:
            continue
        appended.extend(["", *comments, *missing])
    if not appended:
        return None
    separator = "" if existing.endswith("\n") else "\n"
    try:
        with open(path, "a", encoding="utf-8") as appending:
            appending.write(separator + "\n".join(appended) + "\n")
    except OSError as exc:
        # Whatever part of the lines went in is cut off again.
        with suppress(OSError):
            os.truncate(path, len(read))
        return exc
    return None


def _gitignore_failed(
    root: Path, error: OSError | ValueError, logger: ProjectLogger | None
) -> dict[str, str]:
    """The ``failed`` outcome of a setup whose ``.gitignore`` could not be
    inspected, read, decoded or written, logged once."""
    reason = inspection_reason(error)
    if logger is not None:
        logger.warning(
            "daemon",
            "git_workspace_init_failed",
            "The project's .gitignore could not be read or written; the git setup is left unfinished.",
            context={"project_root": str(root), "error": reason},
        )
    return {"status": "failed", "error": f".gitignore could not be read or written ({reason})"}


def _repo_free_dir_candidates() -> Iterator[Path]:
    """Candidate directories for the identity probe's ``cwd``, best first.

    The probe asks what identity git resolves *without* the project's own
    ``--local`` config, and running outside every work tree is what excludes it —
    blanking the keys with ``-c user.name=`` does not (git reads an empty value as
    set-but-empty, so the probe would fail on a host that has a perfectly good
    global identity). The cache root can itself sit inside a repo — a
    dotfiles-as-repo ``$HOME`` is the common case — so it is verified rather than
    assumed."""
    from openphysics.oscompat import StandardDirs, detect_platform_profile

    # Collected before yielding, so an `OSError` raised by the *caller's* loop
    # body cannot be caught by these guards and silently reinterpreted as "that
    # candidate failed, try the next".
    candidates: list[Path] = []
    # The cache root is preferred (no filesystem churn), but it can itself sit
    # inside a repository — a dotfiles-as-repo `$HOME` is the common case — and
    # answering "unknown" there would write the placeholder over a host identity
    # the project should have inherited.
    try:
        cache = StandardDirs(detect_platform_profile()).app_cache_dir("openphysics")
        cache.mkdir(parents=True, exist_ok=True)
        candidates.append(cache)
    except OSError:
        pass
    # A fixed subdirectory rather than a fresh `mkdtemp` per call: this runs from
    # the report, the inbox derivation and the gate, so a per-call temp dir would
    # accumulate without bound on exactly the hosts the fallback exists for.
    try:
        fallback = Path(tempfile.gettempdir()) / "openphysics-gitprobe"
        fallback.mkdir(parents=True, exist_ok=True)
        candidates.append(fallback)
    except OSError:
        pass
    yield from candidates


def inheritable_identity_present(
    paths: ProjectPaths, *, config: GitConfig | None = None
) -> bool | None:
    """Whether the *host* can supply a committer identity of its own — global or
    system config — ignoring anything this project set locally.

    ``True`` / ``False`` answer it; ``None`` means unknown (no usable git, or no
    repo-free directory to probe from) and is never treated as a confident "no".

    ``git var GIT_COMMITTER_IDENT`` is the probe because it resolves identity
    exactly as a commit does and fails when *any* part is unresolvable — so a lone
    ``user.name`` or a lone ``user.email`` reads as absent, which is correct: git
    refuses to commit under either. It runs under ``user.useConfigOnly`` so only a
    *configured* identity counts (see the call site), and
    ``GIT_CEILING_DIRECTORIES`` stops repo discovery walking upward out of the
    probe directory."""
    cfg = config or GitConfig.from_project(paths)
    git = _usable_git(cfg, paths.root)
    if not git:
        return None
    for probe_dir in _repo_free_dir_candidates():
        if _inside_work_tree(git, probe_dir):
            continue  # this candidate sits inside a repo; its config would leak in
        completed = _run_git(
            git,
            probe_dir,
            # `useConfigOnly` suppresses gecos autodetection. Without it `git var`
            # also succeeds by deriving `Full Name <user@host.fqdn>` from the
            # passwd entry — so on a host with a populated gecos field the probe
            # would report an inheritable identity where no *configured* one
            # exists, and the project would silently commit under an address git
            # itself treats as low-confidence instead of getting a durable one.
            ["-c", "user.useConfigOnly=true", "var", "GIT_COMMITTER_IDENT"],
            env_extra={"GIT_CEILING_DIRECTORIES": str(probe_dir)},
        )
        if completed is None:
            return None
        return completed.returncode == 0 and bool(completed.stdout.strip())
    return None


def _identity_write_scope(git: str, root: Path) -> str:
    """Where ``git config --local`` at ``root`` would actually write.

    Returns ``"own"`` (this project's private config), ``"enclosing"`` (a
    repository the project sits inside), ``"shared"`` (a linked worktree, whose
    ``--local`` config every sibling worktree of that repository reads), or
    ``"unknown"`` when git could not answer.

    The three are kept apart because they warrant different treatment: an
    enclosing checkout is plausibly the user's own repository and an identity they
    typed is their decision to make about it, whereas a shared worktree config
    reaches repositories they never named and cannot see from this project.

    Two repositories are not this project's own:

    - the project sits *inside someone else's checkout* — the work tree's top
      level is not our root, so the config is the enclosing project's;
    - the project is a **linked worktree** — ``--local`` there writes the *main*
      worktree's shared ``.git/config``, which every other worktree of that
      repository reads. ``--show-toplevel`` returns the linked worktree's own root
      so it passes the first test; the giveaway is ``--git-dir`` differing from
      ``--git-common-dir``.

    A submodule passes both: its git dir is private (``.git/modules/<name>``), and
    so is its config. A ``--separate-git-dir`` repo passes too — the relocated dir
    is still this work tree's alone."""
    # The two tests are independent — a project can be both nested inside another
    # checkout *and* inside a linked worktree — so the shared test runs first and
    # wins. Ordering by "which is true first" instead of "which refuses harder"
    # would classify a project one directory below a linked worktree as merely
    # `enclosing`, where the explicit-value carve-out applies and the write lands
    # in the shared config after all.
    dirs = _run_git(git, root, ["rev-parse", "--git-dir", "--git-common-dir"])
    if dirs is None or dirs.returncode != 0:
        return "unknown"
    lines = [line for line in dirs.stdout.splitlines() if line.strip()]
    if len(lines) != 2:
        return "unknown"
    try:
        git_dir = Path(os.path.realpath(root / lines[0]))
        common_dir = Path(os.path.realpath(root / lines[1]))
    except OSError:
        return "unknown"
    if git_dir != common_dir:
        return "shared"

    toplevel = _run_git(git, root, ["rev-parse", "--show-toplevel"])
    if toplevel is None or toplevel.returncode != 0:
        return "unknown"
    try:
        if Path(os.path.realpath(Path(toplevel.stdout.strip()))) != Path(os.path.realpath(root)):
            return "enclosing"
    except OSError:
        return "unknown"
    return "own"


def identity_write_scope(
    paths: ProjectPaths, *, config: GitConfig | None = None
) -> str:
    """Where a ``git config --local`` write would land for this project:
    ``"own"``, ``"enclosing"``, ``"shared"``, or ``"unknown"``.

    The public read over :func:`_identity_write_scope`, for callers that need to
    explain a refusal rather than perform a write. ``"unknown"`` covers an
    unusable git and a root that is not a repo, as well as a repo git could not
    classify — it is the fail-closed answer, never a claim that the project owns
    its config."""
    cfg = config or GitConfig.from_project(paths)
    git = _usable_git(cfg, paths.root)
    if not git or not _inside_work_tree(git, paths.root):
        return "unknown"
    return _identity_write_scope(git, paths.root)


def current_committer_identity(
    paths: ProjectPaths, *, config: GitConfig | None = None
) -> tuple[str | None, str | None]:
    """The identity the repo would actually commit under (``git config --get``,
    honoring local-over-global precedence). ``(None, None)`` when git is unusable
    or the root is not a repo — the filesystem-only bail-out that keeps this cheap
    on the attention-inbox path."""
    cfg = config or GitConfig.from_project(paths)
    git = _usable_git(cfg, paths.root)
    if not git or not _inside_work_tree(git, paths.root):
        return (None, None)

    def _get(key: str) -> str | None:
        got = _run_git(git, paths.root, ["config", "--get", key])
        if got is None or got.returncode != 0:
            return None
        return got.stdout.strip() or None

    return (_get("user.name"), _get("user.email"))


def apply_committer_identity(
    paths: ProjectPaths,
    *,
    config: GitConfig | None = None,
    logger: ProjectLogger | None = None,
) -> dict[str, Any]:
    """Bring the repo's ``--local`` committer identity in line with the project's
    configuration. The single write-through: called at workspace setup and after
    any settings write that touches the three identity leaves.

    ``use_global_identity`` on *and* a host identity to inherit ⇒ unset both local
    keys, so git falls through as an unconfigured repo does. Otherwise write the
    configured values, each falling back to the placeholder. The flag being on with
    nothing to inherit is the fall-back case: the project values apply, because a
    repo with no resolvable identity cannot commit at all.

    Best-effort — every outcome is a status dict, nothing raises — so an identity
    problem can never abort initialization or a settings write."""
    cfg = config or GitConfig.from_project(paths)
    if not cfg.enabled:
        return {"status": "skipped", "reason": "disabled"}
    git = _usable_git(cfg, paths.root)
    if not git:
        return {"status": "skipped", "reason": "git_not_available"}
    if not _inside_work_tree(git, paths.root):
        return {"status": "skipped", "reason": "not_a_repo"}
    # Decided before the scope check, because the scope check consults it: the
    # *effective* mode is what the write does, and the raw flag can disagree with
    # it (the flag stands `true` on a host with nothing to inherit, where the panel
    # withholds the toggle so the user cannot even turn it off).
    inherit = cfg.use_global_identity and inheritable_identity_present(paths, config=cfg) is True
    explicit = not inherit and bool(cfg.user_name and cfg.user_email)

    scope = _identity_write_scope(git, paths.root)
    if scope == "shared":
        # A linked worktree: `--local` writes the config every sibling worktree of
        # this repository reads — repositories the user never named and cannot see
        # from this project. No value, however explicit, is a decision about those.
        return {"status": "skipped", "reason": "shared_repo"}
    if scope != "own" and not explicit:
        # An enclosing checkout, or a repo git could not classify. Our placeholder
        # does not go into a config we do not own — but an identity the user typed
        # is their decision about their own checkout, and refusing it would leave a
        # repo that cannot commit with no way to fix it.
        return {"status": "skipped", "reason": "foreign_repo"}
    # An identity is a *pair*, and git has no two-key write: name and email go in
    # separate `git config` calls. Two callers racing therefore leave one writer's
    # name beside another's email — a torn identity matching nothing either
    # intended, and silent, since both writes report success. `retry_on_lock`
    # makes each call survive `.git/config` contention; this lock makes the pair
    # atomic against our own concurrent callers (workspace setup's two arms, the
    # settings write-through, and the boot reconcile), across processes as well as
    # threads since the daemon and MCP server are separate.
    # Kept under `.openphysics/` rather than `.git/`: on a `--separate-git-dir`
    # repo `.git` is a *file*, so a lock path beneath it cannot be created.
    # `FileLock` raises `TimeoutError` rather than returning, and this function
    # promises never to raise — every caller is best-effort, and one of them
    # (`patch_config_setting`) has already durably written the config by the time
    # it gets here, so an exception would surface as a failed settings edit that
    # actually succeeded. A contended lock degrades to the same `failed` status as
    # any other write problem, and the boot reconcile repairs it.
    try:
        with FileLock(paths.root / ".openphysics" / "git-identity.lock",
                      timeout_seconds=5.0).acquire():
            return _write_identity_pair(git, paths, cfg, inherit=inherit, logger=logger)
    # `TimeoutError` is a subclass of `OSError`, so this one clause covers both a
    # contended lock and a lock file that cannot be opened.
    except OSError as exc:
        if logger is not None:
            logger.warning(
                "daemon",
                "git_identity_write_failed",
                "Could not write the committer identity; commits in this project may fail.",
                context={"project_root": str(paths.root), "error": str(exc)},
            )
        return {"status": "failed", "reason": "lock_unavailable"}


def _write_identity_pair(
    git: str,
    paths: ProjectPaths,
    cfg: GitConfig,
    *,
    inherit: bool,
    logger: ProjectLogger | None,
) -> dict[str, Any]:
    """The identity write itself, under the caller's lock. Split out so the lock
    scope is exactly the name+email pair and nothing else."""
    if inherit:
        results = [
            _run_git(git, paths.root, ["config", "--local", "--unset", key],
                     retry_on_lock=True)
            for key in ("user.name", "user.email")
        ]
        # 5 is "key was not set", which is the state we wanted anyway.
        ok = all(r is not None and r.returncode in (0, 5) for r in results)
        outcome = {"status": "unset" if ok else "failed", "mode": "global"}
    else:
        name = cfg.user_name or _PLACEHOLDER_COMMITTER_NAME
        email = cfg.user_email or _PLACEHOLDER_COMMITTER_EMAIL
        results = [
            _run_git(git, paths.root, ["config", "--local", key, value],
                     retry_on_lock=True)
            for key, value in (("user.name", name), ("user.email", email))
        ]
        ok = all(r is not None and r.returncode == 0 for r in results)
        # A half-written identity (one key set, the other not) breaks every commit
        # just as surely as none at all, and it matches no placeholder, so the
        # inbox notice would not raise for it. Roll the successful key back so the
        # repo lands in a state the notice does cover.
        if not ok:
            for key in ("user.name", "user.email"):
                _run_git(git, paths.root, ["config", "--local", "--unset", key],
                         retry_on_lock=True)
        outcome = {"status": "written" if ok else "failed", "mode": "project",
                   "name": name, "email": email}

    if outcome["status"] == "failed":
        if logger is not None:
            logger.warning(
                "daemon",
                "git_identity_write_failed",
                "Could not write the committer identity; commits in this project may fail.",
                context={"project_root": str(paths.root), "mode": outcome["mode"]},
            )
    elif logger is not None:
        logger.info(
            "daemon",
            "git_identity_applied",
            "Applied the project's committer identity.",
            context={"project_root": str(paths.root), "mode": outcome["mode"]},
        )
    return outcome


def ensure_git_workspace(
    paths: ProjectPaths,
    *,
    config: GitConfig | None = None,
    logger: ProjectLogger | None = None,
) -> dict[str, str]:
    """Idempotently set the research project root up as a git workspace.

    Called once the git enablement choice is final — from
    ``BackendService.commit_wizard_step2`` (wizard) and, for the CLI single-shot
    path, from ``BackendService.initialize_project`` gated on a finalized config.
    Best effort: every outcome is a status dict and no failure propagates, so a
    git problem can never abort project initialization. No-op in authoring mode —
    the install repo is already versioned and is not a research project.

    Returns ``{"status": ...}``: ``initialized`` (repo created), ``already_repo``
    (root already in a work tree; ``.gitignore`` still ensured), ``skipped``
    carrying a ``reason``, or ``failed`` carrying an ``error``. ``failed`` is a
    ``git init`` that failed, or a ``.gitignore`` that could not be inspected,
    read, decoded or written; the ``.gitignore`` is ensured first, so after the
    second no repository is made, no identity is written, and no initial commit
    follows.
    """
    if paths.authoring_mode:
        return {"status": "skipped", "reason": "authoring_mode"}
    cfg = config or GitConfig.from_project(paths)
    if not cfg.enabled:
        return {"status": "skipped", "reason": "disabled"}
    git = _usable_git(cfg, paths.root)
    if not git:
        return {"status": "skipped", "reason": "git_not_available"}
    root = paths.root
    if _inside_work_tree(git, root):
        failure = _ensure_gitignore(root)
        if failure is not None:
            return _gitignore_failed(root, failure, logger)
        apply_committer_identity(paths, config=cfg, logger=logger)
        return {"status": "already_repo"}
    failure = _ensure_gitignore(root)
    if failure is not None:
        return _gitignore_failed(root, failure, logger)
    completed = _run_git(git, root, ["init"])
    if completed is None:
        if logger is not None:
            logger.warning(
                "daemon",
                "git_workspace_init_failed",
                "git init failed; project left without a git workspace.",
                context={"project_root": str(root)},
            )
        return {"status": "failed", "error": "git init could not be launched"}
    if completed.returncode != 0:
        error = completed.stderr.strip()
        if logger is not None:
            logger.warning(
                "daemon",
                "git_workspace_init_failed",
                "git init returned non-zero; project left without a git workspace.",
                context={"project_root": str(root), "error": error},
            )
        return {"status": "failed", "error": error}
    # Before the initial commit: the repo must carry a committer identity, or the
    # commit below fails on a host that supplies none.
    apply_committer_identity(paths, config=cfg, logger=logger)
    if logger is not None:
        logger.info(
            "daemon",
            "git_workspace_initialized",
            "Initialized the research project as a git workspace.",
            context={"project_root": str(root)},
        )
    return {"status": "initialized"}


_INITIAL_COMMIT_MESSAGE = "chore(openphysics): initialize research workspace"


def ensure_git_workspace_and_initial_commit(
    paths: ProjectPaths,
    *,
    config: GitConfig | None = None,
    logger: ProjectLogger | None = None,
) -> dict[str, Any]:
    """Set the project up as a git workspace and, on a repo, capture the current
    state in a single initial commit.

    Runs :func:`ensure_git_workspace`, then — when a repo is present (initialized
    now or already there) — makes ONE commit of the **project subtree** (`git add
    -A -- .` + `git commit --only -- .`) plus the daemon-owned `config.json`
    force-added past the `.gitignore` (the one tracked file under the
    otherwise-ignored `.openphysics/`). The subtree scoping matters in the
    ``already_repo`` case where the project sits inside a *user's* existing
    checkout: an unscoped `git add -A` there would sweep the parent work tree and
    the user's staged files into an OpenPhysics-authored commit. Best-effort and
    idempotent: a second call finds nothing to commit and no-ops (so it is safe to
    call from init, wizard-finish, and later-enable). Returns the workspace status
    dict with an added ``initial_commit`` key."""
    workspace = ensure_git_workspace(paths, config=config, logger=logger)
    if workspace.get("status") not in ("initialized", "already_repo"):
        return workspace
    cfg = config or GitConfig.from_project(paths)
    git = _usable_git(cfg, paths.root)
    commit: dict[str, Any] = {"status": "skipped", "reason": "not_a_repo"}
    if git and _inside_work_tree(git, paths.root):
        add = _run_git(git, paths.root, ["add", "-A", "--", "."], retry_on_lock=True)
        _run_git(git, paths.root, ["add", "-f", "--", ".openphysics/config.json"], retry_on_lock=True)
        if add is None or add.returncode != 0:
            commit = {"status": "failed", "reason": "add_failed"}
        else:
            done = _run_git(
                git,
                paths.root,
                ["commit", "--only", "-m", _INITIAL_COMMIT_MESSAGE, "--", ".", ".openphysics/config.json"],
                retry_on_lock=True,
            )
            commit = _classify_commit(done)
    return {**workspace, "initial_commit": commit}


def _classify_commit(done: subprocess.CompletedProcess[str] | None) -> dict[str, Any]:
    """Map a raw `git commit` result to a status dict, treating the several
    "nothing to commit" phrasings as a no-op rather than a failure."""
    if done is None:
        return {"status": "failed", "reason": "commit_failed"}
    if done.returncode == 0:
        return {"status": "committed"}
    blob = f"{done.stdout}\n{done.stderr}".lower()
    if "nothing to commit" in blob or "nothing added to commit" in blob or "no changes added" in blob:
        return {"status": "nothing_to_commit"}
    return {"status": "failed", "reason": "commit_failed"}


def _run_git(
    git: str, root: Path, args: list[str], *, retry_on_lock: bool = False,
    input: str | None = None, env_extra: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str] | None:
    """Run one git invocation under ``root``. Returns the completed process, or
    ``None`` when git could not be launched at all (OSError / timeout).

    Every invocation runs under :func:`_scrubbed_env`, so an inherited ``GIT_DIR``
    cannot redirect a call to another repository and an inherited
    ``GIT_COMMITTER_*`` cannot re-attribute a commit. The scrub lives here rather
    than at the call sites because a per-call-site scrub is precisely what leaves a
    later-added call unprotected. ``env_extra`` adds variables for one call (the
    identity probe's ``GIT_CEILING_DIRECTORIES``).

    ``input`` is fed to git's stdin (e.g. NUL-delimited paths for
    ``check-ignore --stdin``). ``retry_on_lock`` retries the bounded
    ``_GIT_LOCK_RETRIES`` times when git exits non-zero with an ``index.lock``
    contention message — the two-process (MCP + daemon) and parallel-agent-commit
    case."""
    env = _scrubbed_env(env_extra)
    attempt = 0
    while True:
        try:
            completed = subprocess.run(
                [git, *args],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=_GIT_TIMEOUT_S,
                input=input,
                env=env,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if (
            retry_on_lock
            and completed.returncode != 0
            # `.git/index.lock` for staging/committing, `.git/config` lock for a
            # config write — different files, and git words the config one
            # differently ("could not lock config file"), so matching on
            # `index.lock` alone would leave identity writes unprotected.
            and (
                "index.lock" in (completed.stderr or "")
                or "could not lock config file" in (completed.stderr or "")
            )
            and attempt < _GIT_LOCK_RETRIES
        ):
            attempt += 1
            time.sleep(_GIT_LOCK_BACKOFF_S)
            continue
        return completed


def _repo_relative_in_tree(root: Path, paths: list[str]) -> list[str]:
    """Normalize ``paths`` to project-root-relative POSIX and drop anything outside
    the project root. Artifact refs come from the PostToolUse hook as raw
    ``file_path``s — often absolute, and possibly outside the repo (an agent
    scratch-write to ``/tmp`` or ``~``). Such a path makes ``git add`` /
    ``git check-ignore`` fail *fatally* ("outside repository"), which would skip the
    whole commit — so filter them here before any git call."""
    out: list[str] = []
    root_resolved = Path(os.path.realpath(root))
    for p in paths:
        candidate = Path(p)
        if not candidate.is_absolute():
            candidate = root / candidate
        try:
            rel = Path(os.path.realpath(candidate)).relative_to(root_resolved)
        except (ValueError, OSError):
            continue  # outside the project tree
        as_posix = rel.as_posix()
        if as_posix and as_posix != ".":
            out.append(as_posix)
    return out


def _filter_ignored(git: str, root: Path, paths: list[str]) -> list[str]:
    """Drop git-ignored paths so ``git add`` does not reject the whole list.

    A managed-root prefix check handles the common case cheaply; anything else is
    resolved through ``git check-ignore -z --stdin`` (paths NUL-delimited on stdin,
    NUL-delimited on stdout so non-ASCII names are not C-quoted) so a user-appended
    ``.gitignore`` entry or a pattern rule (`*.log`, `__pycache__/`) is honored too.
    ``-z`` requires ``--stdin`` (it is a fatal error in argv mode), hence the stdin
    form. On a check failure the prefix-filtered list is returned."""
    prefixed = [
        p for p in paths if not any(p == r.rstrip("/") or p.startswith(r) for r in _IGNORED_PREFIXES)
    ]
    if not prefixed:
        return []
    completed = _run_git(
        git, root, ["check-ignore", "-z", "--stdin"], input="\0".join(prefixed)
    )
    if completed is None or completed.returncode not in (0, 1):
        # 0 = some ignored, 1 = none ignored; other codes are errors → best effort.
        return prefixed
    ignored = {chunk for chunk in completed.stdout.split("\0") if chunk}
    return [p for p in prefixed if p not in ignored]


def git_commit_paths(
    paths: ProjectPaths,
    *,
    message: str,
    add_paths: list[str],
    force_paths: tuple[str, ...] = (),
    tag: str | None = None,
    config: GitConfig | None = None,
    logger: ProjectLogger | None = None,
) -> dict[str, Any]:
    """Deterministic, path-scoped auto-commit of ``add_paths`` (+ any
    ``force_paths`` staged with ``-f`` past ``.gitignore``, e.g. ``config.json``).

    Best-effort and non-blocking: every outcome is a status dict and no failure
    propagates, so an auto-commit can never abort the workflow action that
    triggered it. Callers must run this **outside** any SQLite write transaction
    (it shells out — a write transaction must never span subprocess
    execution).

    Reach safety:
    - paths outside the project tree are dropped and absolute paths normalized to
      repo-relative (a hook-recorded scratch-write outside the repo would otherwise
      make ``git add`` fail fatally);
    - git-ignored entries are filtered before staging (a mixed list would make
      ``git add`` reject everything);
    - the commit is scoped to the **actually-staged** file list (``git diff
      --cached`` intersected with our paths), never raw dir pathspecs — so an empty
      or all-ignored dir contributes nothing instead of failing the whole commit
      with "pathspec did not match", and a concurrent peer's staged files are not
      swept in.

    Returns ``{"status": ...}``: ``committed`` (with ``commit`` sha, and
    ``tagged`` when a tag was requested and applied), ``nothing_to_commit`` (no
    tracked change to record), or ``skipped`` / ``failed`` with a ``reason``.
    """
    cfg = config or GitConfig.from_project(paths)
    if not cfg.enabled:
        return {"status": "skipped", "reason": "disabled"}
    git = _usable_git(cfg, paths.root)
    if not git:
        return {"status": "skipped", "reason": "git_not_available"}
    root = paths.root
    if not _inside_work_tree(git, root):
        return {"status": "skipped", "reason": "not_a_repo"}

    in_tree = _repo_relative_in_tree(root, list(add_paths))
    to_stage = _filter_ignored(git, root, in_tree)
    partial_add = False
    add_complaint = ""
    if to_stage:
        add = _run_git(git, root, ["add", "--ignore-errors", "--", *to_stage], retry_on_lock=True)
        if add is None:
            return {"status": "failed", "reason": "add_failed"}
        partial_add = add.returncode == 1
        add_complaint = (add.stderr or "").strip()
        if add_complaint and logger is not None and not partial_add:
            logger.warning(
                "daemon",
                "git_auto_commit_add_diagnostic",
                "Git reported a problem while adding paths for auto-commit.",
                context={"project_root": str(root), "error": add_complaint},
            )
        if add.returncode not in (0, 1):
            return {"status": "failed", "reason": "add_failed"}
        if partial_add:
            if logger is not None:
                logger.warning(
                    "daemon",
                    "git_auto_commit_add_partial",
                    "Git could not add some paths for auto-commit.",
                    context={"project_root": str(root), "error": add_complaint},
                )
    forced_rel = _repo_relative_in_tree(root, list(force_paths))
    for forced in forced_rel:
        fadd = _run_git(git, root, ["add", "-f", "--", forced], retry_on_lock=True)
        if fadd is None or fadd.returncode != 0:
            return {"status": "failed", "reason": "force_add_failed"}

    # Commit the ACTUALLY-staged subset of our paths (never raw pathspecs). This is
    # what defeats the "pathspec did not match" abort (empty/all-ignored dir) and
    # still isolates from a peer's staged files.
    # ``--relative`` reports the staged names relative to ``root`` rather than to
    # the repository top level, which are the same directory only when the project
    # root is the repository root. A project nested inside an outer repository
    # would otherwise get names carrying the project's own prefix and hand them
    # back to a ``commit`` that reads pathspecs relative to ``root``, so every
    # auto-commit there failed with "pathspec ... did not match any file(s)".
    scope = to_stage + forced_rel
    if not scope:
        return {"status": "nothing_to_commit"}
    staged_now = _run_git(
        git, root, ["diff", "--cached", "--name-only", "-z", "--relative", "--", *scope]
    )
    commit_paths = (
        [c for c in staged_now.stdout.split("\0") if c]
        if staged_now is not None and staged_now.returncode == 0
        else []
    )
    if not commit_paths:
        if partial_add:
            return {"status": "failed", "reason": "add_failed"}
        return {"status": "nothing_to_commit"}
    commit = _run_git(
        git, root, ["commit", "--only", "-m", message, "--", *commit_paths],
        retry_on_lock=True,
    )
    classified = _classify_commit(commit)
    if classified["status"] != "committed":
        # A clean-path commit (named paths already committed) is a no-op, not a
        # failure; only a real failure is logged.
        if classified["status"] == "failed" and logger is not None:
            logger.warning(
                "daemon",
                "git_auto_commit_failed",
                "Auto-commit failed; workspace left as-is.",
                context={
                    "project_root": str(root),
                    "error": (commit.stderr or "").strip() if commit is not None else "",
                },
            )
        return classified

    sha = _run_git(git, root, ["rev-parse", "HEAD"])
    commit_sha = sha.stdout.strip() if sha is not None and sha.returncode == 0 else None
    result: dict[str, Any] = {"status": "committed", "commit": commit_sha}
    if partial_add:
        result["add_complaint"] = add_complaint
    if tag and commit_sha:
        # ``--`` separates options from the positional tag/commit so neither can
        # be parsed as a git flag (e.g. a ``-d``-shaped value deleting a tag).
        tagged = _run_git(git, root, ["tag", "--force", "--", tag, commit_sha])
        result["tagged"] = bool(tagged is not None and tagged.returncode == 0)
    return result


def newest_commit_for_paths(
    project_paths: ProjectPaths,
    *,
    reach: list[str],
    config: GitConfig | None = None,
) -> str | None:
    """SHA of the newest commit touching any of ``reach`` (``git log -1``), or
    ``None`` when there is none / git is unavailable. Anchors the completion tag
    when the round's work was already hand-committed by the author."""
    paths = project_paths
    cfg = config or GitConfig.from_project(paths)
    if not cfg.enabled or not reach:
        return None
    git = _usable_git(cfg, paths.root)
    if not git or not _inside_work_tree(git, paths.root):
        return None
    in_tree = _repo_relative_in_tree(paths.root, list(reach))
    if not in_tree:
        return None
    out = _run_git(git, paths.root, ["log", "-1", "--format=%H", "--", *in_tree])
    sha = out.stdout.strip() if out is not None and out.returncode == 0 else ""
    return sha or None


def tag_commit(
    paths: ProjectPaths,
    *,
    tag: str,
    commit: str,
    config: GitConfig | None = None,
) -> dict[str, Any]:
    """Apply ``tag`` to an existing ``commit`` sha (the daemon's target-completion
    tag on a commit the MCP process already made). Best-effort; ``--force`` so a
    re-run is idempotent. Returns ``{"status": tagged | skipped}``."""
    cfg = config or GitConfig.from_project(paths)
    if not cfg.enabled:
        return {"status": "skipped", "reason": "disabled"}
    git = _usable_git(cfg, paths.root)
    if not git or not _inside_work_tree(git, paths.root):
        return {"status": "skipped", "reason": "not_a_repo"}
    # ``commit`` is agent-stamped (a report's ``git_commit``). Constrain it to a
    # hex sha, and pass ``--`` before the positionals, so it can never be read as
    # a git option or a different revision. Skip rather than crash the
    # completion path — matching this function's best-effort skip convention.
    if not re.fullmatch(r"[0-9a-f]{4,40}", commit):
        return {"status": "skipped", "reason": "invalid_commit"}
    tagged = _run_git(git, paths.root, ["tag", "--force", "--", tag, commit])
    if tagged is not None and tagged.returncode == 0:
        return {"status": "tagged"}
    return {"status": "skipped", "reason": "tag_failed"}


class GitCapability(CapabilityPlugin):
    """Built-in Git capability (info-only plus one-shot workspace setup)."""

    definition = CapabilityDefinition(
        capability_id="git",
        display_name="Git",
        description=(
            "Set new research projects up as a git workspace "
            "so notes and derivations can be version-tracked."
        ),
        tool_surface=(),
        instruction_blocks=(),
        provider_constraints=(
            "Requires a local git executable on PATH.",
        ),
    )

    def __init__(
        self,
        paths: ProjectPaths,
        config: GitConfig | None = None,
        *,
        logger: ProjectLogger | None = None,
    ) -> None:
        self.paths = paths
        self.config = config or GitConfig.from_project(paths)
        self.logger = logger or ProjectLogger(paths, process="daemon")

    def enabled(self) -> bool:
        return self.config.enabled

    def disabled_readiness_checks(self) -> list[ReadyCheck]:
        return [
            ReadyCheck(
                id="capability_git_disabled",
                label="Git",
                status="ready",
                message="Git capability is disabled for this project.",
            )
        ]

    def host_readiness_checks(self) -> list[ReadyCheck]:
        resolved = _resolve_git(self.config, self.paths.root)
        # macOS resolves /usr/bin/git even with no developer tools installed — an
        # xcselect stub that fails on every call. Treat it as unresolved so the
        # capability screens out, rather than reporting ready for a git that
        # cannot run. The probe never executes the candidate (that is what raises
        # the install dialog); see `oscompat.is_macos_developer_tool_shim`.
        if resolved is not None and is_macos_developer_tool_shim(
            resolved, name=self.config.executable
        ):
            return [
                ReadyCheck(
                    id="capability_git_executable",
                    label="Git",
                    status="blocking",
                    message=(
                        "Git resolves to the macOS developer-tools stub at "
                        f"{resolved}, which cannot run. Install the Xcode Command "
                        "Line Tools (`xcode-select --install`) or point the "
                        "executable selection at a real git."
                    ),
                )
            ]
        return [
            host_executable_check(
                check_id="capability_git_executable",
                label="Git",
                name=self.config.executable,
                resolved=resolved,
                install_hint="Install git or update the executable selection.",
                named=NamedExecutable.from_project(self.config.executable, self.paths.root),
            )
        ]

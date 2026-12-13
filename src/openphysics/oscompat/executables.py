"""Executable lookup helpers."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Callable, Mapping, Sequence

from .profile import PlatformProfile, detect_platform_profile
from .user_paths import expand_user


def project_executable_path(
    value: str, project_root: str | Path | None, *, explicit: bool = False,
) -> str:
    """Anchor a configured executable path and leave bare selectors intact."""
    if not value or not (explicit or value.startswith("~") or os.path.dirname(value)):
        return value
    root = Path(project_root) if project_root is not None else Path(os.curdir)
    return str((root / expand_user(value)).absolute())


def find_executable(
    names: str | Sequence[str],
    *,
    explicit_path: str | Path | None = None,
    env_var: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve an executable path with OpenPhysics precedence.

    Explicit path wins and fails closed. An environment override wins after that
    and also fails closed. Fallback paths are checked in place and bare fallback
    names are looked up on PATH.
    """

    if explicit_path:
        return _existing_file(explicit_path)

    environment = os.environ if env is None else env
    if env_var and environment.get(env_var):
        value = environment[env_var]
        return _existing_file(value) or shutil.which(value, path=environment.get("PATH"))

    candidates = [names] if isinstance(names, str) else list(names)
    for name in candidates:
        if name.startswith("~"):
            name = str(expand_user(name))
            if not os.path.dirname(name):
                # Keep even an unexpanded standalone tilde out of the PATH search.
                name = os.path.join(os.curdir, name)
        resolved = shutil.which(name, path=environment.get("PATH"))
        if resolved:
            return resolved
    return None


def _existing_file(path: str | Path) -> str | None:
    candidate = expand_user(path)
    if os.path.isfile(candidate):
        return str(candidate)
    return None


def is_executable(
    path: str | Path,
    *,
    profile: PlatformProfile | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Return whether ``path`` is a file the OS can execute directly.

    POSIX keys on the executable bit; Windows has no exec bit, so it keys on the
    file extension being listed in ``PATHEXT``. This is a first-gate check for a
    user-picked binary or routing script — not a guarantee the file runs (a
    shebang may point at a missing interpreter); an actual probe is that proof.
    """
    candidate = expand_user(path)
    if not os.path.isfile(candidate):
        return False
    resolved = profile or detect_platform_profile()
    if resolved.os_name == "windows":
        environment = os.environ if env is None else env
        # PATHEXT is always ';'-delimited on Windows, regardless of the host
        # this check runs on (it may run under an injected profile in tests).
        default_pathext = ".COM;.EXE;.BAT;.CMD;.VBS;.JS;.WS;.MSC;.PS1"
        suffixes = {
            ext.strip().lower()
            for ext in environment.get("PATHEXT", default_pathext).split(";")
            if ext.strip()
        }
        return candidate.suffix.lower() in suffixes
    return os.access(candidate, os.X_OK)


# macOS ships stub binaries under /usr/bin for every Xcode Command Line Tools
# command (git, clang, otool, ...). Each is a hardlink to the same xcselect shim:
# it resolves on PATH and is executable, but every invocation fails with
# "xcode-select: note: No developer tools were found, requesting install." AND
# raises a GUI install dialog. So resolution alone cannot answer "is this usable",
# and the probe below must never execute the candidate — executing it is what
# raises the dialog.
_CLT_DEVELOPER_DIR = "/Library/Developer/CommandLineTools"
_XCODE_SELECT = "/usr/bin/xcode-select"


def is_macos_developer_tool_shim(
    resolved: str | None,
    *,
    name: str | None = None,
    profile: PlatformProfile | None = None,
    env: Mapping[str, str] | None = None,
    developer_dir_probe: Callable[[], str | None] | None = None,
) -> bool:
    """Whether ``resolved`` is the Apple xcode-select stub rather than a real tool.

    Filesystem-only by design: a ``stat`` cannot trigger the developer-tools
    install dialog, whereas running the stub — including ``--version``, and
    including ``otool`` used to inspect it — does. Measured on an affected host:
    ``ls`` of the path and ``xcode-select -p`` raise no dialog; ``otool -L`` does.

    Returns ``False`` (not a shim) for every non-macOS host, for a tool resolved
    outside ``/usr/bin`` (a Homebrew/MacPorts install is real), and whenever the
    real binary is found under the active developer directory. Returns ``True``
    only when the candidate sits in ``/usr/bin`` on macOS with no corresponding
    developer-directory binary — the confirmed shim state.

    ``developer_dir_probe`` is injectable for testing; by default it shells out to
    ``xcode-select -p``, which is only reached when the well-known Command Line
    Tools path misses.
    """
    if not resolved:
        return False
    environment = os.environ if env is None else env
    resolved_profile = profile or detect_platform_profile(env=environment)
    if resolved_profile.os_name != "macos":
        return False
    candidate = Path(resolved)
    if candidate.parent != Path("/usr/bin"):
        # A real install elsewhere on PATH (Homebrew, MacPorts, Nix, ...).
        return False
    # `name` is a free-form config value (`capabilities.git.executable`), so it may
    # be an absolute path. Take its basename: joining an absolute path onto the
    # developer root discards the root and yields the candidate itself, which
    # exists — the shim — so the probe would clear the very stub it exists to catch.
    tool = Path(name).name if name else candidate.name

    # 1. The well-known Command Line Tools root — the check Homebrew's installer
    #    uses, and the one that fires on the confirmed-affected host.
    override = environment.get("DEVELOPER_DIR")
    roots: list[str] = [override] if override else [_CLT_DEVELOPER_DIR]
    for root in roots:
        if is_executable(Path(root) / "usr" / "bin" / tool, profile=resolved_profile, env=environment):
            return False

    # 2. A relocated developer dir (a full Xcode.app). `xcode-select -p` is
    #    dialog-free (measured); branch on zero vs non-zero exit only — the code
    #    is 2 on the affected host and 1 in other implementations.
    probe = developer_dir_probe or _active_developer_dir
    try:
        developer_dir = probe()
    except Exception:  # noqa: BLE001 — a probe failure must never raise into readiness
        developer_dir = None
    if developer_dir and is_executable(
        Path(developer_dir) / "usr" / "bin" / tool, profile=resolved_profile, env=environment
    ):
        return False
    return True


def _active_developer_dir() -> str | None:
    """``xcode-select -p``, or ``None`` when it fails, times out, or is absent.

    Dialog-free: the install request lives in the xcrun invocation path, not in
    the developer-directory read.
    """
    try:
        completed = subprocess.run(
            [_XCODE_SELECT, "-p"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return (completed.stdout or "").strip() or None


def probe_executable_version(
    executable: str | Path,
    *,
    args: Sequence[str] = ("--version",),
    timeout: float = 5.0,
) -> str | None:
    """Run a binary's version probe and return its raw banner.

    Returns stdout (falling back to stderr) stripped of leading/trailing
    whitespace. Returns ``None`` on any failure: missing executable,
    OS error spawning the process, timeout, non-zero exit, or empty output.
    Banner-format parsing is left to callers — each tool surfaces version
    information differently.
    """

    if not executable:
        return None
    try:
        completed = subprocess.run(
            [str(executable), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    raw = (completed.stdout or completed.stderr or "").strip()
    return raw or None

"""Expansion of user paths and validation of environment roots."""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath, PureWindowsPath


def expand_user(path: str | os.PathLike[str]) -> Path:
    """Expand a leading ``~`` or ``~user`` as ``os.path.expanduser`` does.

    An unexpandable path comes back as written. On POSIX this includes unknown
    accounts and account names containing a NUL.
    """
    try:
        return Path(os.path.expanduser(path))
    except ValueError:
        return Path(path)


def absolute_env_path(
    value: str | None, *, windows: bool, home: Path | None = None,
) -> Path | None:
    """Expand a platform root and accept it only if it is absolute."""
    if not value:
        return None
    spelling = value.replace("\\", "/") if windows else value
    head, _, tail = spelling.partition("/")
    if head == "~":
        base = home if home is not None else account_home()
        candidate = Path(f"{base}/{tail.lstrip('/')}")
    else:
        candidate = expand_user(value)
    # Injected profiles also accept paths in the simulated platform's syntax.
    platform_path = PureWindowsPath if windows else PurePosixPath
    if candidate.is_absolute() or platform_path(candidate.as_posix()).is_absolute():
        return candidate
    return None


def account_home() -> Path:
    """The account's home directory independent of environment overrides."""
    if os.name == "nt":
        import ctypes

        # OS-TEST(windows): Account home fallback (checklist, Home / config dirs).
        # CSIDL_PROFILE asks for the current account's profile directory.
        path = ctypes.create_unicode_buffer(260)
        result = ctypes.windll.shell32.SHGetFolderPathW(None, 0x28, None, 0, path)
        if result:
            raise ctypes.WinError(result)
        return Path(path.value)

    import pwd

    try:
        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except KeyError:
        raise RuntimeError("Could not determine home directory.") from None

"""Maple kernel (``cmaple``) and platform resolution.

The ``maple`` launcher on ``PATH`` is a POSIX-shell wrapper that ``eval exec``s
the real kernel, mangling special characters in its arguments. OpenPhysics
therefore drives the ``cmaple`` kernel **directly** with a controlled argv and a
minimal environment. This module resolves that kernel binary and the environment
it needs: the ``MAPLE`` install root and the platform bindir
(e.g. ``bin.X86_64_LINUX``) on the OS library search path.

Resolution order mirrors the Mathematica resolver's "don't trust provider
defaults blindly" stance: explicit config override → the ``MAPLE`` env var
(Maple's own install-root convention) → known per-OS install roots (macOS
only today, where the conventional framework layout has been verified) →
the ``maple`` launcher on ``PATH``. Whatever is found is followed to its real
path; from a launcher/wrapper the install root is the grandparent directory,
and the kernel binary (``cmaple``, or ``cmaple.exe`` on Windows) is located by
searching ``<root>/bin.*/`` and preferring the bindir that matches the host
architecture, then a universal/fat build, then a deterministic order.
"""

from __future__ import annotations

import os
import platform
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from openphysics.oscompat import detect_platform_profile, expand_user, find_executable, is_executable
from openphysics.oscompat.regular_files import path_kind

from .base import directory_entries

# The Maple kernel binary: ``cmaple`` on POSIX (Linux, macOS), ``cmaple.exe`` on
# Windows. Both the direct-file check and the bindir glob accept either name.
_KERNEL_NAMES = ("cmaple", "cmaple.exe")


#: The environment override ``auto`` mode reads first: Maple's own name for its
#: install root.
MAPLE_ENV_VAR = "MAPLE"


class KernelNotExecutable(OSError):
    """A kernel was found but fails the platform's executability check."""


@dataclass(slots=True, frozen=True)
class MapleKernel:
    """A resolved ``cmaple`` kernel plus the environment it must run with."""

    cmaple: str  # absolute path to the cmaple binary
    root: str  # MAPLE install root
    bindir: str  # platform bindir, e.g. <root>/bin.X86_64_LINUX

    def env(self, base: Mapping[str, str] | None = None) -> dict[str, str]:
        """Return the process environment for invoking this kernel.

        Sets ``MAPLE`` to the install root and prepends the platform bindir to
        the OS library search path so the TTY ``cmaple`` finds its shared
        libraries (it needs neither the JRE nor the wrapper's other setup)."""
        from .child_env import child_environment

        environment = child_environment(source=os.environ if base is None else base)
        environment["MAPLE"] = self.root
        # The bindir holds the kernel's shared libraries; each OS searches a
        # different variable for them.
        if sys.platform == "win32":
            # Windows resolves DLLs via PATH (and the .exe's
            # own directory). Reasoned from Maple's layout, not yet run on a
            # Windows install.
            lib_var = "PATH"
        elif sys.platform == "darwin":
            # macOS dyld searches DYLD_LIBRARY_PATH. Not yet
            # run on macOS.
            lib_var = "DYLD_LIBRARY_PATH"
        else:
            lib_var = "LD_LIBRARY_PATH"
        existing = environment.get(lib_var, "")
        environment[lib_var] = (
            self.bindir if not existing else f"{self.bindir}{os.pathsep}{existing}"
        )
        return environment


def resolve_maple_kernel(
    config_path: str | Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    not_inspected: list[tuple[Path, OSError]] | None = None,
) -> MapleKernel | None:
    """Resolve the ``cmaple`` kernel without trusting provider defaults blindly.

    Returns ``None`` when no kernel can be located. ``config_path`` may point at
    the install root, the ``cmaple`` binary, or the ``maple`` launcher.

    A supplied ``config_path`` is the *only* candidate — it names the explicit
    ``binary``-mode source, so it fails closed rather than falling through to
    ``$MAPLE`` / the install-root probe / ``PATH``. Silently running a different
    kernel than the one the user pointed at would report ``ready`` against an
    install they did not choose; a broken path is honestly broken and surfaces
    as a ``blocking`` "not detected" they can act on; only an *empty* backing
    field degrades to auto. The ``$MAPLE`` → known install roots → ``PATH``
    chain below is ``auto`` mode's, reached when no path is configured."""
    environment = os.environ if env is None else env
    if config_path:
        return _kernel_from_candidate(expand_user(str(config_path)), not_inspected)

    root_env = environment.get(MAPLE_ENV_VAR)
    if root_env:
        kernel = _kernel_from_candidate(expand_user(root_env), not_inspected)
        if kernel is not None:
            return kernel

    if sys.platform == "darwin":
        # OS-TEST(macos): a stock macOS install sets neither $MAPLE nor PATH
        # and this conventional-root probe is the only thing that finds it.
        # Unit-pinned against synthetic trees; it still awaits confirmation
        # through the macOS compatibility check.
        for root in _macos_install_roots(environment):
            kernel = _kernel_from_candidate(root, not_inspected)
            if kernel is not None:
                return kernel

    launcher = find_executable(["maple", "cmaple"], env=environment)
    if launcher:
        kernel = _kernel_from_candidate(Path(launcher), not_inspected)
        if kernel is not None:
            return kernel
    return None


def _kernel_from_candidate(
    candidate: Path, not_inspected: list[tuple[Path, OSError]] | None,
) -> MapleKernel | None:
    try:
        real = Path(os.path.realpath(expand_user(candidate)))  # readlink -f
    except (OSError, ValueError):
        # ValueError: a path that holds a null character.
        return None
    if os.path.isdir(real):
        # Candidate is the install root.
        return _kernel_under_root(real, not_inspected)
    if os.path.isfile(real):
        if real.name in _KERNEL_NAMES:
            # Candidate is the kernel itself.
            if not _is_kernel_executable(real, not_inspected):
                return None
            return MapleKernel(
                cmaple=str(real), root=str(real.parent.parent), bindir=str(real.parent)
            )
        # Candidate is the `maple` launcher at <root>/bin/maple; grandparent = root.
        return _kernel_under_root(real.parent.parent, not_inspected)
    return None


def _kernel_under_root(
    root: Path, not_inspected: list[tuple[Path, OSError]] | None,
) -> MapleKernel | None:
    directories = sorted(
        entry for entry in directory_entries(root, not_inspected)
        if entry.name.startswith("bin.")
    )
    inaccessible: dict[Path, OSError] = {}
    for name in _KERNEL_NAMES:
        matches: list[Path] = []
        for directory in directories:
            candidate = directory / name
            found = path_kind(candidate)
            if found.error is not None:
                inaccessible.setdefault(directory, found.error)
            elif found.is_file and _is_kernel_executable(candidate, not_inspected):
                matches.append(candidate)
        if matches:
            chosen = _select_kernel_match(matches)
            return MapleKernel(cmaple=str(chosen), root=str(root), bindir=str(chosen.parent))
    if not_inspected is not None:
        not_inspected.extend(inaccessible.items())
    return None


def _is_kernel_executable(
    candidate: Path, not_inspected: list[tuple[Path, OSError]] | None,
) -> bool:
    profile = detect_platform_profile()
    if is_executable(candidate, profile=profile):
        return True
    if not_inspected is not None:
        if profile.os_name == "windows":
            message = f"Maple kernel {candidate} is not executable (extension not in PATHEXT)."
        else:
            message = f"Maple kernel {candidate} is not executable (no execute permission)."
        not_inspected.append((candidate, KernelNotExecutable(message)))
    return False


# platform.machine() values that don't literally appear in the bindir names
# Maple's installer uses: normalize onto the token that does.
_ARCH_ALIASES: dict[str, str] = {
    "amd64": "x86_64",
    "x64": "x86_64",
    "aarch64": "arm64",
}


def _host_arch_keyword() -> str:
    """The token to look for in a ``bin.*`` name for the running host's CPU."""
    machine = platform.machine().strip().lower()
    return _ARCH_ALIASES.get(machine, machine)


def _select_kernel_match(matches: list[Path]) -> Path:
    """Choose among several ``bin.*`` kernel matches under one install root.

    ``matches`` is already in a deterministic (sorted) order. Prefer a bindir
    naming the host architecture (``platform.machine()``, e.g. ``arm64``
    selects ``bin.APPLE_ARM64_MACOS``), then a universal/fat build
    (``bin.APPLE_UNIVERSAL_OSX``), then the deterministic order as a last
    resort. Applies however the root was found — ``$MAPLE``, an install-root
    probe, or the ``maple``/``cmaple`` launcher on ``PATH`` — since an install
    may ship more than one platform bindir."""
    arch = _host_arch_keyword()
    if arch:
        for match in matches:
            if arch in match.parent.name.lower():
                return match
    for match in matches:
        if "universal" in match.parent.name.lower():
            return match
    return matches[0]


# macOS install roots verified against a real install (macOS 24.6.0,
# Maple 2024): the framework ships at
# /Library/Frameworks/Maple.framework/Versions/<version>; a per-user install
# uses the same layout under ~/Library/Frameworks. A stock install of this
# shape sets neither $MAPLE nor PATH, which is why this probe exists.
_MACOS_VERSION_RE = re.compile(r"^\d+(?:\.\d+)*$")


def _macos_install_roots(environment: Mapping[str, str]) -> list[Path]:
    """Known macOS Maple install roots, newest version first."""
    home = _macos_home(environment)
    bases = (
        Path("/Library/Frameworks/Maple.framework/Versions"),
        home / "Library" / "Frameworks" / "Maple.framework" / "Versions",
    )
    roots: list[Path] = []
    for base in bases:
        roots.extend(_versions_newest_first(base))
    return roots


def _versions_newest_first(versions_dir: Path) -> list[Path]:
    try:
        children = list(versions_dir.iterdir())
    except OSError:
        return []
    parsed = sorted(
        (
            (tuple(int(part) for part in child.name.split(".")), child)
            for child in children
            if os.path.isdir(child) and _MACOS_VERSION_RE.fullmatch(child.name)
        ),
        reverse=True,
    )
    return [child for _, child in parsed]


def _macos_home(environment: Mapping[str, str]) -> Path:
    home = environment.get("HOME")
    return expand_user(home) if home else Path.home()

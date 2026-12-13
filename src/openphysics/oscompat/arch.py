"""CPU-architecture facts, and the uv interpreter key built from them.

Two different questions, deliberately kept apart:

- :func:`process_architecture` — the architecture this process sees. macOS and
  Windows both present a complete foreign machine to a translated process, so
  this is the translation whenever one is running.
- :func:`hardware_architecture` — the architecture of the machine. Each OS
  keeps one reading that sees through its translation layer: ``sysctl
  hw.optional.arm64`` answers ``1`` on Apple Silicon inside a Rosetta process,
  and ``PROCESSOR_ARCHITEW6432`` names the native architecture of an emulated
  Windows process. Linux has no ubiquitous user-mode translation, and inside an
  amd64 container on an arm64 host the whole userland is amd64, so the process
  view is the right answer there.

:func:`python_request` composes the two into the uv key naming exactly one
CPython build. The TypeScript twin is ``bootstrap/paths.ts``
``hardwareArchitecture`` / ``pythonRequest``; the two are pinned equal by
``tests/integration/install/cross-os-shared-venv/``.

Every reading is injectable so a test can exercise every platform on any host.
"""

from __future__ import annotations

import os
import platform as platform_module
import subprocess
from typing import Callable, Mapping

from .profile import _normalize_system

#: Every spelling the platforms use for the two CPU families OpenPhysics
#: provisions for, mapped to uv's.
_ARCHITECTURE_ALIASES = {
    "x64": "x86_64",
    "x86_64": "x86_64",
    "amd64": "x86_64",
    "arm64": "aarch64",
    "aarch64": "aarch64",
}

#: uv's operating-system component, keyed by the profile's OS name.
_UV_OS_NAMES = {"macos": "macos", "linux": "linux", "windows": "windows"}

#: How long the hardware reading may take. It is a single sysctl read.
_SYSCTL_TIMEOUT_S = 5.0


def normalize_architecture(value: str | None) -> str | None:
    """``value`` in uv's spelling, or ``None`` for anything unsupported.

    ``None`` covers the 32-bit and non-x86/ARM families the pinned uv set does
    not carry, so a caller composing a download or interpreter key fails closed
    rather than naming a build that does not exist.
    """
    if not value:
        return None
    return _ARCHITECTURE_ALIASES.get(value.strip().lower())


def _read_sysctl(name: str) -> str | None:
    """``sysctl -n <name>`` trimmed, or ``None`` when it cannot be read.

    No sysctl, no such key, or not a Mac at all: none of them is evidence
    either way, so all three answer ``None`` and the caller falls back to the
    process view.
    """
    try:
        completed = subprocess.run(
            ["sysctl", "-n", name],
            capture_output=True,
            text=True,
            timeout=_SYSCTL_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip() or None


def process_architecture(*, machine: str | None = None) -> str | None:
    """The architecture this process runs as, in uv's spelling."""
    raw = machine if machine is not None else platform_module.machine()
    return normalize_architecture(raw)


def hardware_architecture(
    *,
    system: str | None = None,
    env: Mapping[str, str] | None = None,
    machine: str | None = None,
    sysctl: Callable[[str], str | None] | None = None,
) -> str | None:
    """The architecture of the machine, in uv's spelling."""
    os_name = _normalize_system(system or platform_module.system())
    if os_name == "macos":
        probe = sysctl or _read_sysctl
        if probe("hw.optional.arm64") == "1":
            return "aarch64"
        return process_architecture(machine=machine)
    if os_name == "windows":
        environment = os.environ if env is None else env
        if (environment.get("PROCESSOR_ARCHITEW6432") or "").strip().lower() == "arm64":
            return "aarch64"
        return normalize_architecture(
            environment.get("PROCESSOR_ARCHITECTURE")
        ) or process_architecture(machine=machine)
    return process_architecture(machine=machine)


def python_request(
    minor: str,
    *,
    system: str | None = None,
    env: Mapping[str, str] | None = None,
    machine: str | None = None,
    sysctl: Callable[[str], str | None] | None = None,
) -> str | None:
    """The uv key naming exactly one CPython build for this machine.

    ``cpython-<minor>-<os>-<arch>-<libc>``. Naming the architecture is what
    keeps a translated uv from installing a translated interpreter: with no
    architecture in the request, uv installs the build matching its own binary.
    ``None`` when the platform or CPU family is one the pinned set does not
    cover.
    """
    os_name = _normalize_system(system or platform_module.system())
    uv_os = _UV_OS_NAMES.get(os_name)
    arch = hardware_architecture(
        system=system, env=env, machine=machine, sysctl=sysctl
    )
    if uv_os is None or arch is None:
        return None
    libc = "gnu" if uv_os == "linux" else "none"
    return f"cpython-{minor}-{uv_os}-{arch}-{libc}"

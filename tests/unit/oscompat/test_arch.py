"""The hardware-architecture readings and the uv interpreter key.

`platform.machine()` reports the architecture the *process* sees, and both
macOS and Windows present a complete foreign machine to a translated process.
Every cell below is that distinction: the same process reading under two
different machines, and the per-OS reading that tells them apart.
"""

from __future__ import annotations

import pytest

from openphysics.oscompat.arch import (
    hardware_architecture,
    normalize_architecture,
    process_architecture,
    python_request,
)


def _no_sysctl(_name: str) -> str | None:
    return None


def _apple_silicon(name: str) -> str | None:
    return "1" if name == "hw.optional.arm64" else None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("x86_64", "x86_64"),
        ("AMD64", "x86_64"),
        ("x64", "x86_64"),
        ("arm64", "aarch64"),
        ("aarch64", "aarch64"),
        ("ARM64", "aarch64"),
        ("i686", None),
        ("x86", None),
        ("", None),
        (None, None),
    ],
)
def test_every_platform_spelling_maps_to_uvs(raw: str | None, expected: str | None) -> None:
    assert normalize_architecture(raw) == expected


def test_the_process_reading_is_the_machine_on_linux() -> None:
    """Linux has no ubiquitous user-mode translation, and inside an amd64
    container on an arm64 host the whole userland is amd64 — so the translated
    answer is the right one there."""
    for machine in ("x86_64", "aarch64"):
        assert hardware_architecture(system="Linux", machine=machine) == machine
        assert process_architecture(machine=machine) == machine


def test_rosetta_is_seen_through_by_sysctl_and_not_by_the_process() -> None:
    """A Rosetta Mac: an x86_64 process on Apple Silicon. `sysctl` answers
    `1` inside the translated process, which is the whole evidence."""
    assert (
        hardware_architecture(system="Darwin", machine="x86_64", sysctl=_apple_silicon)
        == "aarch64"
    )
    assert process_architecture(machine="x86_64") == "x86_64"
    # A genuine Intel Mac: no sysctl key, so the process reading stands.
    assert (
        hardware_architecture(system="Darwin", machine="x86_64", sysctl=_no_sysctl)
        == "x86_64"
    )
    # A native Apple Silicon process agrees with the probe.
    assert (
        hardware_architecture(system="Darwin", machine="arm64", sysctl=_apple_silicon)
        == "aarch64"
    )


def test_windows_emulation_is_seen_through_by_architew6432() -> None:
    assert (
        hardware_architecture(
            system="Windows",
            machine="AMD64",
            env={"PROCESSOR_ARCHITECTURE": "AMD64", "PROCESSOR_ARCHITEW6432": "ARM64"},
        )
        == "aarch64"
    )
    # A genuine x64 PC sets no ARCHITEW6432.
    assert (
        hardware_architecture(
            system="Windows", machine="AMD64", env={"PROCESSOR_ARCHITECTURE": "AMD64"}
        )
        == "x86_64"
    )
    assert (
        hardware_architecture(
            system="Windows", machine="ARM64", env={"PROCESSOR_ARCHITECTURE": "ARM64"}
        )
        == "aarch64"
    )


@pytest.mark.parametrize(
    ("system", "machine", "env", "sysctl", "expected"),
    [
        ("Linux", "x86_64", {}, _no_sysctl, "cpython-3.12-linux-x86_64-gnu"),
        ("Linux", "aarch64", {}, _no_sysctl, "cpython-3.12-linux-aarch64-gnu"),
        ("Darwin", "x86_64", {}, _no_sysctl, "cpython-3.12-macos-x86_64-none"),
        ("Darwin", "arm64", {}, _no_sysctl, "cpython-3.12-macos-aarch64-none"),
        # Translated, both OSes: the request names the hardware, not the process.
        ("Darwin", "x86_64", {}, _apple_silicon, "cpython-3.12-macos-aarch64-none"),
        (
            "Windows",
            "AMD64",
            {"PROCESSOR_ARCHITECTURE": "AMD64", "PROCESSOR_ARCHITEW6432": "ARM64"},
            _no_sysctl,
            "cpython-3.12-windows-aarch64-none",
        ),
        (
            "Windows",
            "AMD64",
            {"PROCESSOR_ARCHITECTURE": "AMD64"},
            _no_sysctl,
            "cpython-3.12-windows-x86_64-none",
        ),
    ],
)
def test_the_interpreter_request_names_the_hardware(
    system: str, machine: str, env: dict[str, str], sysctl, expected: str
) -> None:
    assert (
        python_request("3.12", system=system, machine=machine, env=env, sysctl=sysctl)
        == expected
    )


def test_an_unsupported_family_or_platform_composes_no_request() -> None:
    """Fail closed: the pinned set carries x86_64 and aarch64 on three OSes, so
    anything else must not compose a key naming a build that does not exist."""
    assert python_request("3.12", system="Linux", machine="i686") is None
    assert python_request("3.12", system="FreeBSD", machine="x86_64") is None
    assert hardware_architecture(system="Linux", machine="riscv64") is None

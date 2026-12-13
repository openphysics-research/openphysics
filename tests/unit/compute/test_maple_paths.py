"""Kernel resolution and environment construction for the Maple capability.

These exercise ``maple_paths`` directly (the compute suite otherwise injects a
fake kernel). The Windows cases are filesystem/branch logic only — they run on
any OS and pin the ``cmaple.exe`` handling without needing a Windows install;
the parts that genuinely require Windows (DLL loading) are tracked in the
Windows test checklist (windows-checklist.md).
"""

from __future__ import annotations

import os
import platform
import sys
from pathlib import Path

import pytest

from openphysics.capabilities.maple_paths import (
    MapleKernel,
    resolve_maple_kernel,
)


def _make_install(root: Path, bindir_name: str, kernel_name: str) -> Path:
    bindir = root / bindir_name
    bindir.mkdir(parents=True)
    kernel = bindir / kernel_name
    kernel.write_text("", encoding="utf-8")
    kernel.chmod(0o755)
    return kernel


def _make_macos_install(
    home: Path, version: str, bindir_names: list[str], kernel_name: str = "cmaple"
) -> dict[str, Path]:
    """Build ``<home>/Library/Frameworks/Maple.framework/Versions/<version>/``
    with one ``bindir_name/kernel_name`` file per name — the verified per-user
    layout from §2, used as the fake ``HOME`` for the darwin-gated probe."""
    version_dir = home / "Library" / "Frameworks" / "Maple.framework" / "Versions" / version
    kernels: dict[str, Path] = {}
    for bindir_name in bindir_names:
        bindir = version_dir / bindir_name
        bindir.mkdir(parents=True)
        kernel = bindir / kernel_name
        kernel.write_text("", encoding="utf-8")
        kernel.chmod(0o755)
        kernels[bindir_name] = kernel
    return kernels


def test_resolves_linux_kernel_from_root(tmp_path: Path) -> None:
    root = tmp_path / "maple"
    kernel = _make_install(root, "bin.X86_64_LINUX", "cmaple")

    resolved = resolve_maple_kernel(config_path=root, env={})

    assert resolved is not None
    assert resolved.cmaple == str(kernel)
    assert resolved.root == str(root)
    assert resolved.bindir == str(root / "bin.X86_64_LINUX")


def test_resolves_windows_kernel_from_root(tmp_path: Path) -> None:
    # Windows ships the kernel as cmaple.exe under bin.X86_64_WINDOWS; the bare
    # `cmaple` glob used to miss it entirely.
    root = tmp_path / "maple"
    kernel = _make_install(root, "bin.X86_64_WINDOWS", "cmaple.exe")

    resolved = resolve_maple_kernel(config_path=root, env={})

    assert resolved is not None
    assert resolved.cmaple == str(kernel)
    assert resolved.cmaple.endswith("cmaple.exe")
    assert resolved.root == str(root)
    assert resolved.bindir == str(root / "bin.X86_64_WINDOWS")


def test_resolves_windows_kernel_from_direct_exe(tmp_path: Path) -> None:
    root = tmp_path / "maple"
    kernel = _make_install(root, "bin.X86_64_WINDOWS", "cmaple.exe")

    resolved = resolve_maple_kernel(config_path=kernel, env={})

    assert resolved is not None
    assert resolved.cmaple == str(kernel)
    assert resolved.root == str(root)
    assert resolved.bindir == str(kernel.parent)


def test_unresolvable_root_returns_none(tmp_path: Path) -> None:
    (tmp_path / "not-maple").mkdir()
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    # Point PATH at an empty dir: shutil.which falls back to os.environ["PATH"]
    # when given None, which would otherwise find a real Maple on this machine.
    resolved = resolve_maple_kernel(
        config_path=tmp_path / "not-maple", env={"PATH": str(empty_bin)}
    )
    assert resolved is None


def test_configured_path_fails_closed_rather_than_falling_back(tmp_path: Path) -> None:
    """``binary`` mode names an explicit source, so an unresolvable ``maple_path``
    must resolve to nothing — not silently to whatever ``$MAPLE`` or ``PATH``
    happens to hold. Falling through would report the capability ``ready`` against
    a kernel the user never chose (override design §3, §8, §10; Mathematica and
    LaTeX already fail closed here)."""
    other = tmp_path / "some-other-maple"
    _make_install(other, "bin.X86_64_LINUX", "cmaple")

    resolved = resolve_maple_kernel(
        config_path=tmp_path / "nonexistent" / "maple", env={"MAPLE": str(other)}
    )

    assert resolved is None


def test_env_chain_still_applies_when_no_path_is_configured(tmp_path: Path) -> None:
    """auto mode keeps its ``$MAPLE`` → ``PATH`` chain; only an explicitly
    configured path is exclusive."""
    root = tmp_path / "maple"
    kernel = _make_install(root, "bin.X86_64_LINUX", "cmaple")

    resolved = resolve_maple_kernel(env={"MAPLE": str(root)})

    assert resolved is not None
    assert resolved.cmaple == str(kernel)


def _unknown_user() -> str:
    import pwd

    name = "openphysics-no-such-user"

    for suffix in range(1000):
        candidate = f"{name}-{suffix}"
        try:
            pwd.getpwnam(candidate)
        except KeyError:
            return candidate
    raise AssertionError("every candidate name is a user of this host")


@pytest.mark.skipif(sys.platform == "win32", reason="the launcher on PATH is a POSIX script")
def test_paths_under_an_unknown_users_tilde_name_no_kernel(tmp_path: Path) -> None:
    """A configured path under an unknown user's ``~`` names no kernel, and
    ``$MAPLE`` under one finds no install, so the chain goes on to ``PATH``."""
    root = tmp_path / "maple"
    _make_install(root, "bin.X86_64_LINUX", "cmaple")
    launcher = root / "bin" / "maple"
    launcher.parent.mkdir()
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")
    launcher.chmod(0o755)
    unknown = f"~{_unknown_user()}"

    assert (
        resolve_maple_kernel(
            config_path=f"{unknown}/maple", env={"PATH": str(launcher.parent)}
        )
        is None
    )
    resolved = resolve_maple_kernel(
        env={"MAPLE": f"{unknown}/maple", "PATH": str(launcher.parent)}
    )
    assert resolved is not None
    assert resolved.root == str(root.resolve())


@pytest.mark.skipif(sys.platform == "win32", reason="the launcher on PATH is a POSIX script")
@pytest.mark.parametrize("written", ["a\x00b", "/a\x00b", "~no\x00body"])
def test_a_configured_path_that_holds_a_null_character_names_no_kernel(
    tmp_path: Path, written: str
) -> None:
    """The configured path is the only candidate, so the chain does not go
    on to ``PATH``."""
    root = tmp_path / "maple"
    _make_install(root, "bin.X86_64_LINUX", "cmaple")
    launcher = root / "bin" / "maple"
    launcher.parent.mkdir()
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")
    launcher.chmod(0o755)
    env = {"PATH": str(launcher.parent)}

    assert resolve_maple_kernel(env=env) is not None
    assert resolve_maple_kernel(config_path=f"{written}/maple", env=env) is None


@pytest.mark.skipif(sys.platform == "win32", reason="a user's home is looked up on POSIX")
def test_a_home_under_an_unknown_users_tilde_holds_no_macos_install(monkeypatch) -> None:
    from openphysics.capabilities import maple_paths

    monkeypatch.setattr(sys, "platform", "darwin")
    unknown = f"~{_unknown_user()}"

    assert maple_paths._macos_home({"HOME": unknown}) == Path(unknown)
    assert resolve_maple_kernel(env={"HOME": unknown, "PATH": ""}) is None


def test_env_uses_ld_library_path_on_linux(monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    kernel = MapleKernel(cmaple="/m/bin.X/cmaple", root="/m", bindir="/m/bin.X")

    env = kernel.env(base={})

    assert env["MAPLE"] == "/m"
    assert env["LD_LIBRARY_PATH"] == "/m/bin.X"
    assert "DYLD_LIBRARY_PATH" not in env


def test_env_uses_path_on_windows(monkeypatch) -> None:
    # The branch only swaps which variable receives the bindir, not how paths
    # are formatted, so colon-free paths keep the os.pathsep split unambiguous.
    monkeypatch.setattr(sys, "platform", "win32")
    kernel = MapleKernel(cmaple="/m/bin.W/cmaple.exe", root="/m", bindir="/m/bin.W")

    env = kernel.env(base={"PATH": "/existing/bin"})

    assert env["MAPLE"] == "/m"
    # bindir is prepended so the kernel's DLLs win over any same-named ones.
    assert env["PATH"] == f"/m/bin.W{os.pathsep}/existing/bin"
    assert "LD_LIBRARY_PATH" not in env


def test_env_uses_dyld_on_macos(monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    kernel = MapleKernel(cmaple="/m/bin.M/cmaple", root="/m", bindir="/m/bin.M")

    env = kernel.env(base={})

    assert env["MAPLE"] == "/m"
    assert env["DYLD_LIBRARY_PATH"] == "/m/bin.M"
    assert "LD_LIBRARY_PATH" not in env


# --- macOS install-root probe ---


def test_macos_framework_root_resolves_with_no_env_or_path(monkeypatch, tmp_path: Path) -> None:
    """The reported bug: a stock macOS install sets neither $MAPLE nor PATH, so
    only the install-root probe can find it."""
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    kernels = _make_macos_install(tmp_path, "2024", ["bin.APPLE_UNIVERSAL_OSX"])
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()

    resolved = resolve_maple_kernel(env={"HOME": str(tmp_path), "PATH": str(empty_bin)})

    assert resolved is not None
    assert resolved.cmaple == str(kernels["bin.APPLE_UNIVERSAL_OSX"])
    assert resolved.root == str(tmp_path / "Library/Frameworks/Maple.framework/Versions/2024")


def test_macos_newest_version_wins(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    _make_macos_install(tmp_path, "2024", ["bin.APPLE_UNIVERSAL_OSX"])
    newest = _make_macos_install(tmp_path, "2026", ["bin.APPLE_UNIVERSAL_OSX"])
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()

    resolved = resolve_maple_kernel(env={"HOME": str(tmp_path), "PATH": str(empty_bin)})

    assert resolved is not None
    assert resolved.cmaple == str(newest["bin.APPLE_UNIVERSAL_OSX"])


def test_macos_prefers_host_arch_bindir_over_universal(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    kernels = _make_macos_install(
        tmp_path, "2024", ["bin.APPLE_ARM64_MACOS", "bin.APPLE_UNIVERSAL_OSX"]
    )
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()

    resolved = resolve_maple_kernel(env={"HOME": str(tmp_path), "PATH": str(empty_bin)})

    assert resolved is not None
    assert resolved.cmaple == str(kernels["bin.APPLE_ARM64_MACOS"])


def test_macos_falls_back_to_universal_bindir_when_arch_has_no_match(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    # No installed bindir names this arch (only ARM64 and UNIVERSAL exist), so
    # selection must fall through to the universal build rather than the
    # alphabetically-first entry.
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    kernels = _make_macos_install(
        tmp_path, "2024", ["bin.APPLE_ARM64_MACOS", "bin.APPLE_UNIVERSAL_OSX"]
    )
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()

    resolved = resolve_maple_kernel(env={"HOME": str(tmp_path), "PATH": str(empty_bin)})

    assert resolved is not None
    assert resolved.cmaple == str(kernels["bin.APPLE_UNIVERSAL_OSX"])


def test_arch_selection_applies_regardless_of_how_root_was_found(
    monkeypatch, tmp_path: Path
) -> None:
    """Candidate 3 is independent of discovery: an explicit ``config_path`` (or
    $MAPLE, or PATH) resolving to a root with several platform bindirs must
    also pick the host-arch one, not the alphabetically-first one."""
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    root = tmp_path / "maple"
    arm_kernel = _make_install(root, "bin.APPLE_ARM64_MACOS", "cmaple")
    _make_install(root, "bin.APPLE_UNIVERSAL_OSX", "cmaple")

    resolved = resolve_maple_kernel(config_path=root, env={})

    assert resolved is not None
    assert resolved.cmaple == str(arm_kernel)


def test_macos_roots_not_probed_on_linux(monkeypatch, tmp_path: Path) -> None:
    """The install-root probe is macOS-only per §2: Linux keeps the plain
    $MAPLE -> PATH chain even when a framework-shaped tree exists under the
    fake home."""
    monkeypatch.setattr(sys, "platform", "linux")
    _make_macos_install(tmp_path, "2024", ["bin.APPLE_UNIVERSAL_OSX"])
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()

    resolved = resolve_maple_kernel(env={"HOME": str(tmp_path), "PATH": str(empty_bin)})

    assert resolved is None


def test_macos_roots_not_probed_on_windows(monkeypatch, tmp_path: Path) -> None:
    """Same guarantee on Windows (no roots probed there either — §2 leaves
    Windows roots unspecified). ``find_executable`` is stubbed rather than
    left to hit the real PATH lookup: ``shutil.which`` branches on
    ``sys.platform == "win32"`` internally and touches the real (absent on
    this host) ``_winapi`` module, which spoofing ``sys.platform`` alone
    cannot paper over — an unrelated stdlib quirk, not part of what this test
    is checking."""
    import openphysics.capabilities.maple_paths as maple_paths_module

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(maple_paths_module, "find_executable", lambda *a, **k: None)
    _make_macos_install(tmp_path, "2024", ["bin.APPLE_UNIVERSAL_OSX"])

    resolved = resolve_maple_kernel(env={"HOME": str(tmp_path)})

    assert resolved is None


def test_linux_layout_unaffected_by_macos_probe(monkeypatch, tmp_path: Path) -> None:
    """The existing Linux $MAPLE resolution is unchanged by the new probe step."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    root = tmp_path / "maple"
    kernel = _make_install(root, "bin.X86_64_LINUX", "cmaple")
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()

    resolved = resolve_maple_kernel(
        env={"MAPLE": str(root), "PATH": str(empty_bin), "HOME": str(tmp_path)}
    )

    assert resolved is not None
    assert resolved.cmaple == str(kernel)

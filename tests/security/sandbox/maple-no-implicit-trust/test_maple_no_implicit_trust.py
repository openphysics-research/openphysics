"""Maple: trusted library roots come from project config only.

The Maple capability's ``effective_library_dirs`` MUST NOT include any path the
project config did not explicitly list — no auto-detected, OS-detected, or
home-directory implicit roots. Every trusted root is named in
``capabilities.maple.trusted_library_dirs``.

Additionally, the kernel secure-mode argv (``-z -s`` + ``--secure-read``) must
carry a ``--secure-read`` allowlist entry only for paths explicitly handed to it
(a config-listed library root, or the script under run_script) — never an
implicit one. ``_secure_flags`` is the single chokepoint, so we pin it directly.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.capabilities.maple import MapleConfig, MapleKernelBackend
from openphysics.project import ProjectPaths


def _backend(tmp_path: Path, **config_kwargs) -> MapleKernelBackend:
    return MapleKernelBackend(ProjectPaths(root=tmp_path), MapleConfig(**config_kwargs))


def test_default_config_yields_no_implicit_roots() -> None:
    config = MapleConfig()
    config.trusted_library_dirs = []
    assert config.effective_library_dirs() == [], (
        "T-DNT-2 forbids implicit trusted roots; "
        "an empty config must yield an empty root list."
    )


def test_config_supplied_dirs_are_honored(tmp_path: Path) -> None:
    explicit = tmp_path / "explicit-lib"
    explicit.mkdir()
    config = MapleConfig()
    config.trusted_library_dirs = [str(explicit)]
    assert config.effective_library_dirs() == [explicit.resolve()], (
        "Config-listed roots must be returned exactly; "
        "no implicit roots may be added alongside them."
    )


def test_nonexistent_config_path_silently_dropped() -> None:
    config = MapleConfig()
    config.trusted_library_dirs = ["/this/path/does/not/exist/anywhere"]
    assert config.effective_library_dirs() == []


def test_secure_flags_disabled_when_sandbox_off(tmp_path: Path) -> None:
    backend = _backend(tmp_path, sandbox_enabled=False)
    assert backend._secure_flags(sandboxed=False, secure_read_paths=["/anything"]) == []


def test_secure_flags_have_no_implicit_secure_read(tmp_path: Path) -> None:
    backend = _backend(tmp_path, sandbox_enabled=True)
    # No paths handed in -> secure mode, but not a single --secure-read entry.
    flags = backend._secure_flags(sandboxed=True, secure_read_paths=[])
    assert flags == ["-z", "-s"]
    assert not any(flag.startswith("--secure-read") for flag in flags)


def test_secure_read_entries_only_from_supplied_paths(tmp_path: Path) -> None:
    backend = _backend(tmp_path, sandbox_enabled=True)
    flags = backend._secure_flags(
        sandboxed=True, secure_read_paths=["/opt/libs/a", "/opt/libs/a", "/opt/libs/b"]
    )
    assert flags[:2] == ["-z", "-s"]
    secure_reads = [flag for flag in flags if flag.startswith("--secure-read=")]
    # Exactly the supplied paths, de-duplicated, nothing implicit.
    assert secure_reads == ["--secure-read=/opt/libs/a", "--secure-read=/opt/libs/b"]

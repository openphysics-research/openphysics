"""The backend version a process reports is the one it is running.

An update replaces the installed distribution under a running daemon or MCP
server. ``backend_version()`` is read once, when ``openphysics.version`` is
imported, so the lifecycle rows keep naming the code that runs;
``installed_backend_version()`` reads the metadata at each call, and the
lifecycle context carries it too where the two have come apart. A read at
import that fails in any way gives ``unknown``, as missing metadata does.
"""

from __future__ import annotations

import importlib.util
import os
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace

import pytest

from openphysics import daemon as daemon_module
from openphysics import version as version_module
from openphysics.mcp import server


def _install(monkeypatch: pytest.MonkeyPatch, installed: str) -> None:
    """Stand in for an update that replaced the distribution after import."""
    real = metadata.version

    def version(name: str) -> str:
        return installed if name == "openphysics" else real(name)

    monkeypatch.setattr(version_module.metadata, "version", version)


class _Logger:
    def __init__(self) -> None:
        self.records: list[dict] = []

    def info(self, component: str, event: str, message: str, *, context: dict) -> None:
        self.records.append(context)


class _Backend:
    def __init__(self, root: Path) -> None:
        self.paths = SimpleNamespace(root=root)
        self.logger = _Logger()

    def initialized(self) -> bool:
        return True


def _running() -> str:
    return version_module.backend_version()


def test_an_update_after_import_leaves_the_running_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    running = _running()
    _install(monkeypatch, f"{running}.after-update")

    assert version_module.backend_version() == running
    assert version_module.installed_backend_version() == f"{running}.after-update"


def test_a_read_that_fails_at_import_gives_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fresh copy of the module, imported while the metadata read raises
    something other than a missing distribution."""

    def broken(name: str) -> str:
        raise ValueError("unreadable distribution metadata")

    spec = importlib.util.spec_from_file_location(
        "openphysics_version_imported_under_a_broken_read", version_module.__file__
    )
    assert spec is not None and spec.loader is not None
    imported = importlib.util.module_from_spec(spec)
    monkeypatch.setattr(metadata, "version", broken)

    spec.loader.exec_module(imported)

    assert imported.backend_version() == "unknown"


def test_the_daemons_lifecycle_context_carries_both_versions_after_an_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    running = _running()
    _install(monkeypatch, f"{running}.after-update")

    context = daemon_module._daemon_log_context(_Backend(tmp_path), None)

    assert context["backend_version"] == running
    assert context["installed_backend_version"] == f"{running}.after-update"


def test_the_servers_stop_line_carries_both_versions_after_an_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    running = _running()
    _install(monkeypatch, f"{running}.after-update")
    backend = _Backend(tmp_path)

    server._log_self_exit(backend, "stdin_eof")

    [context] = backend.logger.records
    assert context["pid"] == os.getpid()
    assert context["backend_version"] == running
    assert context["installed_backend_version"] == f"{running}.after-update"


def test_with_the_two_equal_the_context_holds_no_installed_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    running = _running()
    _install(monkeypatch, running)
    backend = _Backend(tmp_path)

    context = daemon_module._daemon_log_context(backend, None)
    server._log_self_exit(backend, "stdin_eof")

    assert context["backend_version"] == running
    assert "installed_backend_version" not in context
    [line] = backend.logger.records
    assert line["backend_version"] == running
    assert "installed_backend_version" not in line

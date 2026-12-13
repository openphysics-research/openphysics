"""`pyproject.toml` pins pytest-asyncio (not anyio), pytest-xdist, the capped
work-stealing default runner, and pytest's temp-directory retention; the root
conftest releases freed memory as a run goes."""

from __future__ import annotations

import shlex
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]


def _dev_dependencies() -> list[str]:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    project = pyproject.get("project", {})
    deps: list[str] = list(project.get("dependencies", []))
    for extra in project.get("optional-dependencies", {}).values():
        deps.extend(extra)
    for group in pyproject.get("dependency-groups", {}).values():
        deps.extend(d for d in group if isinstance(d, str))
    return deps


def _ini_options() -> dict:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    return pyproject.get("tool", {}).get("pytest", {}).get("ini_options", {})


def _pytest_options() -> list[str]:
    return shlex.split(_ini_options().get("addopts", ""))


def test_pytest_asyncio_is_pinned() -> None:
    deps = _dev_dependencies()
    assert any(d.startswith("pytest-asyncio") for d in deps), (
        f"pyproject must pin pytest-asyncio (S26); dependencies: {deps}"
    )


def test_pytest_xdist_is_pinned() -> None:
    deps = _dev_dependencies()
    assert any(d.startswith("pytest-xdist>=3.8.0") for d in deps), (
        f"pyproject must pin pytest-xdist>=3.8.0; dependencies: {deps}"
    )


def test_default_runner_is_capped_worksteal() -> None:
    options = _pytest_options()
    assert "-n" in options and options[options.index("-n") + 1] == "auto", options
    assert "--maxprocesses=4" in options, options
    assert "--dist=worksteal" in options, options


def test_temp_directory_retention_is_pinned(pytestconfig: pytest.Config) -> None:
    """pytest keeps the temp directories of failed tests only, and of one run.

    Each key is read twice: from `pyproject.toml`, which shows it is set to
    its value there, and through `getini`, which shows pytest reads it. pytest
    only warns about an ini key it does not know, where `getini` raises."""
    options = _ini_options()
    assert options.get("tmp_path_retention_policy") == "failed", options
    count = options.get("tmp_path_retention_count")
    assert isinstance(count, int) and count == 1, options
    for key in ("tmp_path_retention_policy", "tmp_path_retention_count"):
        assert str(pytestconfig.getini(key)) == str(options[key]), key


def _root_conftest(pytestconfig: pytest.Config):
    path = str(REPO_ROOT / "tests" / "conftest.py")
    for plugin in pytestconfig.pluginmanager.get_plugins():
        if getattr(plugin, "__file__", None) == path:
            return plugin
    raise AssertionError(f"the root conftest is not loaded: {path}")


def test_freed_memory_is_released_every_so_many_tests(
    pytestconfig: pytest.Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run's processes hand freed memory back as tests finish, so a worker
    does not grow with everything its tests allocated and freed."""
    conftest = _root_conftest(pytestconfig)
    every = conftest._RELEASE_EVERY
    assert isinstance(every, int) and 0 < every <= 1000, every
    calls: list[int] = []
    monkeypatch.setattr(conftest, "_finished_tests", 0)
    monkeypatch.setattr(
        conftest, "_release_freed_memory", lambda: calls.append(conftest._finished_tests)
    )
    for _ in range(2 * every + 1):
        conftest.pytest_runtest_logfinish()
    assert calls == [every, 2 * every], calls


def test_releasing_freed_memory_stands_on_any_host(pytestconfig: pytest.Config) -> None:
    """The release is glibc's; a host without it passes the call over."""
    conftest = _root_conftest(pytestconfig)
    conftest._release_freed_memory()
    assert conftest._MALLOC_TRIM is None or callable(conftest._MALLOC_TRIM)


def test_anyio_is_not_the_test_backend() -> None:
    deps = _dev_dependencies()
    offenders = [d for d in deps if d.split(">=")[0].split("==")[0].strip() == "anyio"]
    assert not offenders, (
        "anyio must not be a declared test backend (S26; pytest-asyncio is the pin): "
        f"{offenders}"
    )

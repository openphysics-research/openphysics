"""Shared helpers for the install-path suites."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Protocol

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
CLI = REPO_ROOT / ".venv" / "bin" / "openphysics"


class CliRunner(Protocol):
    def __call__(
        self,
        *args: str,
        cli: Path | None = None,
        cwd: Path | None = None,
        timeout: float = 120.0,
    ) -> subprocess.CompletedProcess[str]: ...


def _run_openphysics(
    *args: str, cli: Path | None = None, cwd: Path | None = None, timeout: float = 120.0
) -> subprocess.CompletedProcess[str]:
    """Run an ``openphysics`` CLI (default: this checkout's venv) as a user would."""
    binary = cli or CLI
    if not binary.exists():
        pytest.skip(f"openphysics CLI not available at {binary}")
    return subprocess.run(
        [str(binary), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


@pytest.fixture(autouse=True)
def _hermetic_identity_for_cli(hermetic_identity_env: None) -> None:
    """Every install test drives a real ``openphysics`` process, so every one of
    them needs the identity probe stubbed across that boundary.

    A test that wants a different identity (a failing probe, a distinctive
    version) sets ``OPENPHYSICS_TEST_MATHEMATICA_IDENTITY`` in its own body.
    """


@pytest.fixture
def run_openphysics() -> CliRunner:
    return _run_openphysics


@pytest.fixture
def repo_root() -> Path:
    return REPO_ROOT

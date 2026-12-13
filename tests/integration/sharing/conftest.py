"""Fixtures for the sharing scenarios: the workspaces of one scenario, with their daemons."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from share_e2e import Scenario


@pytest.fixture
def scenario(tmp_path: Path, hermetic_identity_env: None) -> Iterator[Scenario]:
    """Workspaces and origin folders under one scenario root; every daemon is
    stopped at the end. The daemons are real processes, so the probe stubs reach
    them through the environment (`hermetic_identity_env`)."""
    made = Scenario(tmp_path)
    try:
        yield made
    finally:
        made.close()

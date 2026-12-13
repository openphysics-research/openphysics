"""Directory-wide fixtures for the transcript unit tests."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _reset_opencode_change_gate():
    """Drop the reader's in-process stat gate between tests.

    It caches one discovery per (database, project root); two tests staging
    different databases never collide, but a test that rewrites its own database
    within one mtime tick would otherwise read the previous answer.
    """

    from openphysics.providers.opencode.transcripts import reset_change_gate

    reset_change_gate()
    yield
    reset_change_gate()

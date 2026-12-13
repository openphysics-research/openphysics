"""Integration consent: the transcript-reading flag gates transcript polling.

When the user declines transcript reading, ``sync_transcripts`` observes nothing
(no attribution is derived from transcripts); the default preserves prior
behaviour.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from openphysics.daemon import create_app
from openphysics.service import BackendService


STEP1 = {"provider": "claude_code", "assistant_orchestrator": "split"}


def _set_transcript_reading(backend: BackendService, enabled: bool) -> None:
    backend.paths.update_config(
        lambda c: {
            **c,
            "integration": {
                **(c.get("integration") or {}),
                "transcript_reading": enabled,
            },
        }
    )


def test_transcript_reading_flag_gates_poll(project_root) -> None:
    backend = BackendService(project_root, process="daemon")
    client = TestClient(create_app(service=backend))
    assert client.post("/project/initialize", json=STEP1).status_code == 200

    class _Boom:
        def poll(self):
            raise RuntimeError("poll must not run when transcript reading is off")

    backend._transcripts = _Boom()

    # Disabled → poll skipped, idle result, no raise.
    _set_transcript_reading(backend, False)
    assert backend.sync_transcripts()["sessions"] == 0

    # Enabled (default behaviour) → poll is reached (the stub proves it by raising).
    _set_transcript_reading(backend, True)
    with pytest.raises(RuntimeError):
        backend.sync_transcripts()

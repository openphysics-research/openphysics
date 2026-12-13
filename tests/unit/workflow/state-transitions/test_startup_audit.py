"""Daemon-startup target-state audit.

Roadmap failure-mode mitigation: "State machine deadlock (target stuck
in `awaiting` with no path forward) → transition graph audited at
startup; daemon refuses unreachable states".
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.service import BackendService
from openphysics.workflow import InvalidTransition, audit_startup


def test_audit_startup_passes_on_clean_db(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    # Fresh project: no targets at all.
    with service.store._connect() as conn:
        audit_startup(conn)
    # A few legal-state targets: still passes.
    service.store.target_create(label="A", state="draft")
    service.store.target_create(label="B", state="ready")
    with service.store._connect() as conn:
        audit_startup(conn)


def test_audit_startup_rejects_bogus_state() -> None:
    """audit_startup catches any row whose state is outside TARGET_STATES.

    The live DB's CHECK constraint already blocks bogus writes, so we
    feed a fake cursor to exercise audit_startup's logic directly — the
    audit is defense-in-depth against schema drift / migration bugs that
    might bypass the CHECK in a future version.
    """

    class _FakeConn:
        def execute(self, _sql: str):
            return _FakeCursor()

    class _FakeCursor:
        def fetchall(self):
            return [{"id": "t-1", "state": "awaiting"}]

    with pytest.raises(InvalidTransition, match="awaiting"):
        audit_startup(_FakeConn())  # type: ignore[arg-type]

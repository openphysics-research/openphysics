"""Pre-init readiness must not touch the host.

The wizard's page-1 capability section calls `capabilities_report` before
`.openphysics/` exists, and literature ships enabled. Every probe this
capability contributes below that guard — the `literature/` write probe, the
two reachability probes, the plain-TeX engine check — is an activation concern
rather than screening, so none of them may run yet.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from openphysics.capabilities.literature.capability import (
    LiteratureCapability,
    LiteratureConfig,
)
from openphysics.project import ProjectPaths


def test_no_host_probe_runs_before_the_project_exists(
    tmp_path: Path, advisory_probe_stubs
) -> None:
    root = tmp_path / "not-a-project"
    cap = LiteratureCapability(
        ProjectPaths(root), store=MagicMock(), config=LiteratureConfig(enabled=True)
    )
    cap.registry = {"latex": SimpleNamespace(enabled=lambda: True)}

    ids = {check.id for check in cap.readiness_checks()}

    # Every row but the first is produced by a probe, so the exact set is what
    # proves none of them ran: the same capability over an initialized project
    # answers with the two reachability rows as well.
    assert ids == {"capability_literature_enabled"}
    # The two activation concerns the guard exists for, asserted directly: no
    # outbound request, and no `literature/` tree in a folder the user has not
    # committed to yet.
    assert advisory_probe_stubs.http_head.call_count == 0
    assert not root.exists()

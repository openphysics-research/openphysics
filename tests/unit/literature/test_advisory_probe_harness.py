"""Contract for the default hermetic advisory-readiness test fixture."""

from __future__ import annotations

import sys
from types import SimpleNamespace

from openphysics.capabilities.literature.capability import (
    LiteratureCapability,
    LiteratureConfig,
)
from openphysics.capabilities.mathematica import MathematicaConfig, get_version
from openphysics.project import ProjectPaths
from openphysics.store import ensure_project


def test_default_advisory_probes_are_healthy_and_inspectable(
    tmp_path,
    advisory_probe_stubs,
) -> None:
    ensure_project(tmp_path)
    capability = LiteratureCapability(
        ProjectPaths(tmp_path),
        store=None,
        config=LiteratureConfig(enabled=True),
    )
    capability.registry = {"latex": SimpleNamespace(enabled=lambda: True)}

    checks = {check.id: check for check in capability.readiness_checks()}

    assert checks["capability_literature_inspire_reachable"].status == "ready"
    assert checks["capability_literature_arxiv_reachable"].status == "ready"
    assert advisory_probe_stubs.http_head.call_count == 2

    identity = get_version(
        config=MathematicaConfig(
            enabled=True,
            operating_mode="script",
            wolframscript_command=[sys.executable],
        )
    )
    assert identity is not None
    assert identity["version"] == "14.0.0"
    assert len(advisory_probe_stubs.mathematica_identity_calls) == 1

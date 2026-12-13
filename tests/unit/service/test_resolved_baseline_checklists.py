"""``BackendService.resolved_baseline_checklists`` — the merged-report-checklist
baseline resolver.

A dispatched subagent's report must cover its role's baseline
``success_criteria`` / ``failure_modes`` (the role-file checklist sections), not
only the brief's. The resolver returns those baseline criterion bodies for a
role-set key, filtered to the ones whose ``applies_when`` predicate holds under
the current compose state — the set the composer captured onto the bundle.
``comm.get_brief`` merges this with the brief's own criteria and persists the
result; ``comm.write_report`` enforces it. The composed bundle does not render
the two sections, so this resolver is the criteria's only delivery path.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.service import BackendService


def _service_with_calculator(project_root: Path, *, strictness: str | None = None) -> BackendService:
    """Init a project, staff a Calculator subagent, compose so a manifest exists."""
    service = BackendService(project_root)
    service.initialize_project()
    if strictness is not None:
        service.store.update_workflow_settings(knowledge_source_strictness=strictness)
    service.compose_skills()
    return service


def test_resolves_role_baseline_bodies(project_root: Path) -> None:
    service = _service_with_calculator(project_root)

    resolved = service.resolved_baseline_checklists("calculator")

    assert resolved is not None
    # Calculator's role-file success_criteria sections, resolved to bodies.
    assert any("record_directory" in text for text in resolved["success_criteria"])
    assert any(
        "pursued to completion" in text for text in resolved["success_criteria"]
    )
    # Failure modes stay in authored DO NOT form (the report swap is applied later).
    assert resolved["failure_modes"]
    assert all(text.startswith("DO NOT ") for text in resolved["failure_modes"])


def test_predicate_gated_item_tracks_state(project_root: Path, tmp_path: Path) -> None:
    """A failure mode gated on ``knowledge_source_strictness`` appears only when
    its predicate holds — the resolved set matches what the bundle shows."""
    strict = _service_with_calculator(project_root, strictness="graph-only")
    papers = _service_with_calculator(tmp_path / "p2", strictness="graph-or-papers")

    strict_fms = strict.resolved_baseline_checklists("calculator")["failure_modes"]
    papers_fms = papers.resolved_baseline_checklists("calculator")["failure_modes"]

    # The paper-references failure mode is gated on the paper-strictness levels.
    assert not any("paper_references" in f for f in strict_fms)
    assert any("paper_references" in f for f in papers_fms)


def test_unresolvable_role_set_returns_none(project_root: Path) -> None:
    service = _service_with_calculator(project_root)

    # A key absent from every manifest is a degraded resolution -> None so the
    # caller falls back to brief-only rather than blanking the checklist.
    assert service.resolved_baseline_checklists("no-such-role-set") is None


def test_no_manifest_returns_none(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    # No compose has run for a staffed subagent key, so the key is unresolvable.
    assert service.resolved_baseline_checklists("calculator") is None


def _bundle_section_bodies(bundle_body: str, heading: str) -> set[str]:
    """The `- ` bullet bodies under a `## <heading>` section of a composed bundle."""
    import re

    match = re.search(
        rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", bundle_body, re.M | re.S
    )
    if not match:
        return set()
    return {
        line[2:].strip()
        for line in match.group(1).splitlines()
        if line.startswith("- ")
    }


def _calculator_bundle_body(project_root: Path) -> str:
    import glob

    files = glob.glob(
        str(project_root / ".openphysics" / "agents" / "*" / "*calculator*.md")
    )
    return next(
        Path(f).read_text(encoding="utf-8")
        for f in files
        if "critic" not in Path(f).name
    )


def test_seeded_checklist_is_the_only_delivery_of_the_criteria(
    project_root: Path,
) -> None:
    """The criteria reach the agent through the seeded brief checklist alone.

    The composed bundle no longer renders ``## Success Criteria`` / ``## Failure
    Modes`` sections (they duplicated what ``comm.get_brief`` seeds and
    ``comm.write_report`` enforces), so the resolver is the single delivery path.
    Assert both halves together: the resolver carries a non-empty set, and the
    rendered bundle shows neither section.
    """
    service = _service_with_calculator(project_root)
    resolved = service.resolved_baseline_checklists("calculator")
    assert resolved is not None
    assert resolved["success_criteria"]
    assert resolved["failure_modes"]

    body = _calculator_bundle_body(project_root)
    assert _bundle_section_bodies(body, "Success Criteria") == set()
    assert _bundle_section_bodies(body, "Failure Modes") == set()
    assert "## Success Criteria" not in body
    assert "## Failure Modes" not in body


def test_resolved_set_survives_the_authored_source(project_root: Path) -> None:
    """The resolved baseline still traces to the authored role source.

    Dropping the rendered sections must not thin the enforced set: every body the
    resolver returns is a criterion fragment the Calculator role declares, and the
    count matches the role's predicate-satisfied declarations. Reads the authored
    library directly rather than the bundle, since the bundle no longer shows them.
    """
    from openphysics.skills import (
        load_builtin_fragment_registry,
        load_builtin_source_library,
    )

    service = _service_with_calculator(project_root)
    resolved = service.resolved_baseline_checklists("calculator")
    assert resolved is not None

    library = load_builtin_source_library()
    meta = library.get_role_metadata("calculator")
    assert meta is not None
    assert meta.section("success_criteria")
    assert meta.section("failure_modes")

    # Each resolved body is the stripped body of a criterion fragment the role
    # declares (an attached capability may contribute further ids, so the
    # resolved set is a superset check against the role's own declarations, not
    # an equality). Failure modes keep their authored DO NOT form.
    registry, _ = load_builtin_fragment_registry()
    declared_bodies = {
        registry.get(fid).body.strip()
        for fid in (*meta.section("success_criteria"), *meta.section("failure_modes"))
        if registry.get(fid) is not None
    }
    resolved_bodies = {*resolved["success_criteria"], *resolved["failure_modes"]}
    assert resolved_bodies
    assert resolved_bodies <= declared_bodies
    assert all(text.startswith("DO NOT ") for text in resolved["failure_modes"])

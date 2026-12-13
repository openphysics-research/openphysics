"""Capability ``provides_tools`` inject into attaching roles' composed tool lists.

``provides_tools`` is the single channel by which a capability's own tools
reach attaching roles: the compositor resolves the aliases through the MCP
registry and appends the canonical ids to ``composed_tool_ids`` (the subagent
allowlist on restrictive harnesses), active-gated. The retired pattern —
routing capability-owned tools through a ``tools``-section tool_group
contribution — must not be needed for any capability tool to reach its
attachers.
"""

from __future__ import annotations

from openphysics.skills import (
    ComposeState,
    compose_instruction_bundles,
    load_builtin_source_library,
)


def _entry(uid: str, slot: str, roles: list[str]) -> dict:
    return {
        "uid": uid,
        "slot": slot,
        "enabled": True,
        "roles": roles,
        "model": None,
        "effort": None,
    }


def _bundle_for_role(result, role_id: str):
    for bundle in result.bundles:
        if bundle.bundle_kind == "staff" and bundle.role_id == role_id:
            return bundle
    raise AssertionError(f"No staff bundle for {role_id}")


_MATHEMATICA_TOOL_IDS = (
    "cap.mathematica.evaluate",
    "cap.mathematica.run_script",
    "cap.mathematica.list_libraries",
)


def test_mathematica_provides_tools_reach_calculator() -> None:
    library = load_builtin_source_library()
    staff = [
        _entry("main", "main", ["orchestrator"]),
        _entry("sub-calc", "subagent", ["calculator"]),
    ]
    result = compose_instruction_bundles(
        library, staff, {"mathematica": {"enabled": True}}
    )
    bundle = _bundle_for_role(result, "calculator")
    for tool_id in _MATHEMATICA_TOOL_IDS:
        assert tool_id in bundle.composed_tool_ids
    # The capability's own section, under the heading the compositor emits since
    # `95dbf5a0` dropped the per-tool listings.
    assert "## Capability: Mathematica" in bundle.body


def test_inactive_capability_injects_nothing() -> None:
    library = load_builtin_source_library()
    staff = [
        _entry("main", "main", ["orchestrator"]),
        _entry("sub-calc", "subagent", ["calculator"]),
    ]
    result = compose_instruction_bundles(
        library,
        staff,
        {"mathematica": {"enabled": True}},
        compose_state=ComposeState(state={"state.mathematica_active": False}),
    )
    bundle = _bundle_for_role(result, "calculator")
    for tool_id in _MATHEMATICA_TOOL_IDS:
        assert tool_id not in bundle.composed_tool_ids
    assert "From Mathematica:" not in bundle.body


def test_latex_tools_reach_writing_roles() -> None:
    """The compile-loop pair reaches writer/editor/writer-critic via attachment."""
    library = load_builtin_source_library()
    staff = [
        _entry("main", "main", ["orchestrator"]),
        _entry("sub-writer", "subagent", ["writer"]),
        _entry("sub-editor", "subagent", ["editor"]),
    ]
    result = compose_instruction_bundles(library, staff, {"latex": {"enabled": True}})
    for role_id in ("writer", "editor", "writer-critic"):
        bundle = _bundle_for_role(result, role_id)
        # These resolve from the latex capability's `provides_tools` frontmatter
        # (skill-source/capabilities/latex.md); it must list `compile_latex` and
        # `new_latex_document` for the aliases to reach the registry.
        assert "cap.latex.compile" in bundle.composed_tool_ids
        assert "cap.latex.new_document" in bundle.composed_tool_ids


def test_literature_tools_reach_attaching_roles() -> None:
    library = load_builtin_source_library()
    staff = [
        _entry("main", "main", ["orchestrator"]),
        _entry("sub-analyst", "subagent", ["analyst"]),
        _entry("sub-digester", "subagent", ["digester"]),
    ]
    result = compose_instruction_bundles(
        library, staff, {"literature": {"enabled": True}}
    )
    for role_id in ("analyst", "digester"):
        bundle = _bundle_for_role(result, role_id)
        for tool_id in (
            "lit.list_papers",
            "lit.get_paper_metadata",
            "lit.extract_pdf_text",
            "lit.resolve_equation",
            "lit.fetch_paper",
            "lit.get_references",
            "lit.get_citations",
        ):
            assert tool_id in bundle.composed_tool_ids


def test_cluster_author_group_reaches_cartographer() -> None:
    """Author tools ride the role-referenced ``tool_group.cluster_author``
    (cartography's config lives outside ``capabilities.*``, so the capability
    never attaches — the absent⇒False guard — and ``provides_tools`` injection cannot
    deliver them)."""
    library = load_builtin_source_library()
    staff = [
        _entry("main", "main", ["orchestrator"]),
        _entry("sub-cart", "subagent", ["cartographer"]),
    ]
    on = compose_instruction_bundles(
        library,
        staff,
        {},
        compose_state=ComposeState(state={"state.cartography_enabled": True}),
    )
    bundle = _bundle_for_role(on, "cartographer")
    assert "cluster.store_cluster" in bundle.composed_tool_ids
    assert "cluster.delete_cluster" in bundle.composed_tool_ids

    off = compose_instruction_bundles(
        library,
        staff,
        {},
        compose_state=ComposeState(state={"state.cartography_enabled": False}),
    )
    bundle = _bundle_for_role(off, "cartographer")
    assert "cluster.store_cluster" not in bundle.composed_tool_ids
    assert "cluster.delete_cluster" not in bundle.composed_tool_ids


def test_unknown_provides_tools_alias_warns_and_skips(monkeypatch) -> None:
    from openphysics.skills import compositor as compositor_module
    from openphysics.skills.library import CapabilityMetadata

    monkeypatch.setattr(
        compositor_module,
        "_registry_tool_alias_map",
        lambda: {"known_alias": "cap.fake.known"},
    )
    cap = CapabilityMetadata(
        block_id="capability.fake",
        capability_id="fake",
        display_name="Fake",
        provides_tools=("known_alias", "ghost_alias"),
    )
    resolved, diagnostics = compositor_module._resolve_capability_tools([cap], "calculator")
    assert resolved == [(cap, ("cap.fake.known",))]
    assert any(
        d.code == "unresolved_capability_tool" and "ghost_alias" in d.message
        for d in diagnostics
    )
    assert all(d.severity == "warning" for d in diagnostics)


def test_provides_tools_group_ref_reaches_attachers_not_skill_file(tmp_path) -> None:
    """A ``tool_group.*`` entry in ``provides_tools`` is a shared subset handed
    to attachers: its tool ids join the attaching role's composed tool list and
    the group renders in the Tools section — but the capability's standalone
    skill file `allowed-tools` carries only the flat (capability-owned)
    aliases."""
    import shutil

    from openphysics.skills import load_source_library
    from openphysics.skills.fragments import load_fragments
    from openphysics.skills.roots import skill_source_root

    dst = tmp_path / "skill-source"
    shutil.copytree(skill_source_root(), dst)
    (dst / "fragments" / "tool_group" / "demo_group.md").write_text(
        "---\n"
        "fragment_id: tool_group.demo_group\n"
        'display_name: "Demo group"\n'
        "tool_ids:\n"
        "  - comm.search\n"
        "---\n"
        "Demo shared tools.\n",
        encoding="utf-8",
    )
    mathematica_md = dst / "capabilities" / "mathematica.md"
    text = mathematica_md.read_text(encoding="utf-8")
    assert "  - list_wolfram_libraries\n" in text
    text = text.replace(
        "  - list_wolfram_libraries\n",
        "  - list_wolfram_libraries\n  - tool_group.demo_group\n",
        1,
    )
    mathematica_md.write_text(text, encoding="utf-8")

    library = load_source_library(dst)
    fragment_registry, _ = load_fragments(dst / "fragments")
    staff = [
        _entry("main", "main", ["orchestrator"]),
        _entry("sub-calc", "subagent", ["calculator"]),
    ]
    result = compose_instruction_bundles(
        library,
        staff,
        {"mathematica": {"enabled": True}},
        fragment_registry=fragment_registry,
    )
    assert result.ok, [d for d in result.diagnostics if d.severity == "error"]

    calc = _bundle_for_role(result, "calculator")
    # The group's tool ids land in the allowlist; the capability's own
    # aliases still inject.
    assert "comm.search" in calc.composed_tool_ids
    assert "cap.mathematica.evaluate" in calc.composed_tool_ids
    # The group renders like any role-referenced group.
    assert "Demo group" in calc.body

    standalone = next(
        b for b in result.bundles if b.bundle_id == "capability.mathematica"
    )
    assert "tool_group.demo_group" not in standalone.provides_tools
    assert "evaluate_wolfram" in standalone.provides_tools

"""v2 source library loading + validation tests."""

from __future__ import annotations

from pathlib import Path

from openphysics.skills import (
    load_builtin_fragment_registry,
    load_builtin_source_library,
    load_source_library,
    validate_source_library,
)


def _role_block(
    *,
    block_id: str = "role.test",
    role_id: str = "test",
    capability_skills: list[str] | None = None,
    max_words: int = 500,
    body: str = "Placeholder role body.",
    extra: str = "",
) -> str:
    cap_lines = "\n".join(f"  - {c}" for c in (capability_skills or []))
    return (
        "---\n"
        f"block_id: {block_id}\n"
        f"kind: role\n"
        f"role_id: {role_id}\n"
        "display_name: Test Role\n"
        'role_summary: "A test role."\n'
        'delegation_summary: "Delegate bounded test work."\n'
        "capability_skills:\n"
        f"{cap_lines}\n"
        "startup_contract:\n"
        "  - startup_step.call_comm_get_brief\n"
        "startup_state_subscription:\n"
        "  - state_subscription.target_state\n"
        "primary_tools:\n"
        "  - get_context\n"
        "caller_passes:\n"
        "  - handoff_slot.unresolved_blockers\n"
        "role_returns:\n"
        "  - handoff_slot.completed_report\n"
        f"max_words: {max_words}\n"
        f"{extra}"
        "---\n"
        f"{body}\n"
    )


def _write_role(root: Path, name: str, text: str) -> None:
    roles_dir = root / "roles"
    roles_dir.mkdir(exist_ok=True)
    (roles_dir / name).write_text(text, encoding="utf-8")


def _write_capability(root: Path, name: str, text: str) -> None:
    cap_dir = root / "capabilities"
    cap_dir.mkdir(exist_ok=True)
    (cap_dir / name).write_text(text, encoding="utf-8")


def _diagnostic_codes(library_path: Path, *, with_registry: bool = True) -> list[str]:
    library = load_source_library(library_path)
    registry = None
    if with_registry:
        registry, _ = load_builtin_fragment_registry()
    return [
        d.code
        for d in validate_source_library(library, fragment_registry=registry)
    ]


def test_builtin_source_library_loads_deterministically_and_validates() -> None:
    first = load_builtin_source_library()
    second = load_builtin_source_library()

    assert [b.relative_path for b in first.blocks] == sorted(b.relative_path for b in first.blocks)
    assert [b.relative_path for b in first.blocks] == [b.relative_path for b in second.blocks]
    assert [b.raw_hash for b in first.blocks] == [b.raw_hash for b in second.blocks]

    registry, _ = load_builtin_fragment_registry()
    diagnostics = validate_source_library(first, fragment_registry=registry)
    # The built-in library validates clean: no errors, no warnings.
    assert diagnostics == []

    roles = {role.role_id: role for role in first.list_role_metadata()}
    # Post-migration roster: 14 subagent roles + assistant + orchestrator.
    expected_roles = {
        "orchestrator",
        "assistant",
        "calculator",
        "calculator-critic",
        "coder",
        "coder-critic",
        "digester",
        "digester-critic",
        "writer",
        "writer-critic",
        "editor",
        "reviewer",
        "curator",
        "scout",
        "cartographer",
        "analyst",
    }
    assert set(roles) == expected_roles
    # v2 startup_state_subscription stores kind-prefixed fragment ids.
    assert roles["curator"].startup_state_subscription == (
        "state_subscription.project_guidance",
        "state_subscription.conventions",
        "state_subscription.target_state",
        "state_subscription.prenode_queue",
    )
    assert first.get_role_metadata("reviewer") == roles["reviewer"]


def test_builtin_role_frontmatter_carries_orchestration_flags() -> None:
    library = load_builtin_source_library()
    roles = {role.role_id: role for role in library.list_role_metadata()}

    # Main-agent roles: orchestrator=1, assistant=2 (joint-AO is one main member
    # wearing both roles — a composed bundle, not a dedicated role file).
    for role_id, expected_order in (
        ("orchestrator", 1),
        ("assistant", 2),
    ):
        role = roles[role_id]
        assert role.display_order == expected_order
        assert role.must_be_main is True

    assert roles["orchestrator"].can_orchestrate is True
    # Assistant dispatches the Analyst for user strategic questions (§2.7
    # Analyst-only exception); it does not dispatch workflow subagents.
    assert roles["assistant"].can_orchestrate is True

    # Subagent roles sit in the 10-99 range.
    for role_id, expected_order in (
        ("calculator", 10),
        ("reviewer", 19),
        ("curator", 20),
    ):
        role = roles[role_id]
        assert role.display_order == expected_order
        assert role.must_be_main is False
        assert role.can_orchestrate is False


def test_builtin_library_ships_exactly_one_canon_root_block() -> None:
    library = load_builtin_source_library()
    canon = library.list_canon_metadata()
    assert [a.block_id for a in canon] == ["canon.root"]
    # The root file is flat authored guidance (1e4c7dc retired the
    # skill-source/canon/ blocks and their {{canon}} injection slot); it is
    # not composed into per-member bundles.
    assert "{{canon}}" not in canon[0].body
    assert "# OpenPhysics Project" in canon[0].body
    assert library.canon_body() == canon[0].body


def test_role_frontmatter_defaults_when_fields_absent(tmp_path: Path) -> None:
    _write_role(tmp_path, "test.md", _role_block(role_id="solo"))
    library = load_source_library(tmp_path)
    role = library.get_role_metadata("solo")
    assert role is not None
    assert role.display_order == 100  # DEFAULT_ROLE_DISPLAY_ORDER
    assert role.must_be_main is False
    assert role.can_orchestrate is False


def test_role_frontmatter_parses_explicit_flags(tmp_path: Path) -> None:
    extra = "display_order: 7\nmust_be_main: true\ncan_orchestrate: true\n"
    _write_role(
        tmp_path, "test.md", _role_block(role_id="customrole", extra=extra)
    )
    library = load_source_library(tmp_path)
    role = library.get_role_metadata("customrole")
    assert role is not None
    assert role.display_order == 7
    assert role.must_be_main is True
    assert role.can_orchestrate is True


def test_capability_skills_preload_sigil_parsed(tmp_path: Path) -> None:
    """A `^` prefix on a `capability_skills:` entry marks the attachment
    as preload; the bare id appears under `attachment.id`."""
    cap = (
        "---\n"
        "block_id: capability.demo\n"
        "kind: capability\n"
        "capability_id: demo\n"
        "display_name: Demo\n"
        "---\n"
        "Body.\n"
    )
    _write_capability(tmp_path, "demo.md", cap)
    _write_role(
        tmp_path,
        "test.md",
        _role_block(role_id="preload_role", capability_skills=["^demo"]),
    )
    library = load_source_library(tmp_path)
    role = library.get_role_metadata("preload_role")
    assert role is not None
    assert len(role.capability_skills) == 1
    attachment = role.capability_skills[0]
    assert attachment.id == "demo"
    assert attachment.preload is True


def test_capability_skills_bare_id_is_not_preload(tmp_path: Path) -> None:
    """A bare capability id (no `^`) is the lazy default."""
    cap = (
        "---\n"
        "block_id: capability.demo\n"
        "kind: capability\n"
        "capability_id: demo\n"
        "display_name: Demo\n"
        "---\n"
        "Body.\n"
    )
    _write_capability(tmp_path, "demo.md", cap)
    _write_role(
        tmp_path,
        "test.md",
        _role_block(role_id="lazy_role", capability_skills=["demo"]),
    )
    library = load_source_library(tmp_path)
    role = library.get_role_metadata("lazy_role")
    assert role is not None
    attachment = role.capability_skills[0]
    assert attachment.id == "demo"
    assert attachment.preload is False


def test_missing_front_matter_reports_diagnostic(tmp_path: Path) -> None:
    _write_role(tmp_path, "missing.md", "# No front matter\n")
    assert "missing_front_matter" in _diagnostic_codes(tmp_path, with_registry=False)


def test_malformed_yaml_reports_diagnostic(tmp_path: Path) -> None:
    _write_role(
        tmp_path, "bad.md", "---\nblock_id: [unterminated\n---\nBody\n"
    )
    assert "malformed_yaml" in _diagnostic_codes(tmp_path, with_registry=False)


def test_duplicate_block_ids_report_diagnostic(tmp_path: Path) -> None:
    _write_role(tmp_path, "one.md", _role_block(block_id="role.same", role_id="one"))
    _write_role(tmp_path, "two.md", _role_block(block_id="role.same", role_id="two"))
    assert "duplicate_block_id" in _diagnostic_codes(tmp_path)


def test_duplicate_role_ids_report_diagnostic(tmp_path: Path) -> None:
    _write_role(tmp_path, "one.md", _role_block(block_id="role.one", role_id="same"))
    _write_role(tmp_path, "two.md", _role_block(block_id="role.two", role_id="same"))
    assert "duplicate_role_id" in _diagnostic_codes(tmp_path)


def test_missing_required_role_metadata_reports_diagnostic(tmp_path: Path) -> None:
    text = _role_block().replace('role_summary: "A test role."\n', "")
    _write_role(tmp_path, "missing.md", text)
    assert "missing_role_metadata" in _diagnostic_codes(tmp_path)


def test_main_agent_role_may_have_empty_role_returns(tmp_path: Path) -> None:
    # Main-agent roles are not dispatched-and-reported, so role_returns is
    # exempt from the non-empty requirement for them.
    text = _role_block(extra="must_be_main: true\n").replace(
        "role_returns:\n  - handoff_slot.completed_report\n",
        "role_returns: []\n",
    )
    _write_role(tmp_path, "main.md", text)
    assert "missing_role_metadata" not in _diagnostic_codes(tmp_path)


def test_main_role_without_skill_summary_reports_diagnostic(tmp_path: Path) -> None:
    # A main-slot bundle renders as the persona skill the main thread invokes,
    # and `skill_summary` is that skill's description, so a must_be_main role
    # without one has no summary to render.
    text = _role_block(extra="must_be_main: true\n")
    _write_role(tmp_path, "main.md", text)
    assert "main_role_missing_skill_summary" in _diagnostic_codes(tmp_path)


def test_a_subagent_role_needs_no_skill_summary(tmp_path: Path) -> None:
    # The requirement is scoped to must_be_main: a subagent role renders no
    # persona skill.
    _write_role(tmp_path, "sub.md", _role_block())
    assert "main_role_missing_skill_summary" not in _diagnostic_codes(tmp_path)


def test_main_role_with_a_skill_summary_is_accepted(tmp_path: Path) -> None:
    text = _role_block(
        extra='must_be_main: true\nskill_summary: "Take the test role."\n'
    )
    _write_role(tmp_path, "main.md", text)
    assert "main_role_missing_skill_summary" not in _diagnostic_codes(tmp_path)


def test_non_main_role_with_empty_role_returns_still_reports_diagnostic(
    tmp_path: Path,
) -> None:
    # The exemption is scoped to must_be_main; a subagent role with an empty
    # role_returns still fails.
    text = _role_block().replace(
        "role_returns:\n  - handoff_slot.completed_report\n",
        "role_returns: []\n",
    )
    _write_role(tmp_path, "sub.md", text)
    assert "missing_role_metadata" in _diagnostic_codes(tmp_path)


def test_unresolved_state_subscription_reports_diagnostic(tmp_path: Path) -> None:
    text = _role_block().replace(
        "  - state_subscription.target_state\n",
        "  - state_subscription.no_such_subscription\n",
    )
    _write_role(tmp_path, "bad.md", text)
    codes = _diagnostic_codes(tmp_path)
    assert "unresolved_state_subscription" in codes


def test_unresolved_fragment_id_reports_diagnostic(tmp_path: Path) -> None:
    text = _role_block().replace(
        "  - startup_step.call_comm_get_brief\n",
        "  - startup_step.no_such_fragment\n",
    )
    _write_role(tmp_path, "bad.md", text)
    codes = _diagnostic_codes(tmp_path)
    assert "unresolved_fragment_id" in codes


def test_fragment_ref_kind_mismatch_reports_diagnostic(tmp_path: Path) -> None:
    text = _role_block().replace(
        "  - state_subscription.target_state\n",
        "  - behavior_rule.escalate_on_unbounded_work\n",
    )
    _write_role(tmp_path, "bad.md", text)
    assert "fragment_ref_kind_mismatch" in _diagnostic_codes(tmp_path)


def test_capability_contribution_kind_mismatch_reports_diagnostic(tmp_path: Path) -> None:
    """Capability section-contribution fields (bare section ids) are
    kind-validated: a startup_step in `behavior_rules` is a mismatch."""
    cap = (
        "---\n"
        "block_id: capability.demo\n"
        "kind: capability\n"
        "capability_id: demo\n"
        "display_name: Demo\n"
        "behavior_rules:\n"
        "  - startup_step.call_comm_get_brief\n"
        "---\n"
        "Body.\n"
    )
    _write_capability(tmp_path, "demo.md", cap)
    _write_role(tmp_path, "test.md", _role_block(capability_skills=["demo"]))
    assert "fragment_ref_kind_mismatch" in _diagnostic_codes(tmp_path)


def test_capability_contribution_bare_section_field_is_loaded(tmp_path: Path) -> None:
    """A capability's bare `behavior_rules:` list lands in `contributions`."""
    cap = (
        "---\n"
        "block_id: capability.demo\n"
        "kind: capability\n"
        "capability_id: demo\n"
        "display_name: Demo\n"
        "behavior_rules:\n"
        "  - behavior_rule.escalate_on_unbounded_work\n"
        "---\n"
        "Body.\n"
    )
    _write_capability(tmp_path, "demo.md", cap)
    library = load_source_library(tmp_path)
    meta = next(
        c for c in library.list_capability_metadata() if c.capability_id == "demo"
    )
    assert meta.contribution("behavior_rules") == (
        "behavior_rule.escalate_on_unbounded_work",
    )


def test_unresolved_capability_ref_reports_diagnostic(tmp_path: Path) -> None:
    _write_role(
        tmp_path, "bad.md", _role_block(capability_skills=["nonexistent"])
    )
    assert "unresolved_capability_ref" in _diagnostic_codes(tmp_path)


def test_word_budget_reports_warning(tmp_path: Path) -> None:
    body = " ".join(["word"] * 50)
    _write_role(
        tmp_path, "long.md", _role_block(max_words=1, body=body)
    )
    diagnostics = _diagnostic_codes(tmp_path)
    assert "max_words_exceeded" in diagnostics


def test_guide_word_budget_reports_warning(tmp_path: Path) -> None:
    """A guide over its declared ``max_words`` raises ``max_words_exceeded``.

    Guides are validated on the same footing as roles, capabilities, and canon,
    so a guide body outgrowing its budget cannot pass silently and leave the
    frontmatter number decorative. Paired with the zero-diagnostics assertion on
    the built-in library (``test_builtin_source_library_loads_…``), this is the
    regression gate: a shipped guide that grows past its budget fails the suite.
    """
    guides_dir = tmp_path / "guides"
    guides_dir.mkdir(exist_ok=True)
    (guides_dir / "long.md").write_text(
        (
            "---\n"
            "block_id: guide.long\n"
            "kind: guide\n"
            "guide_id: long\n"
            "display_name: Long\n"
            'skill_summary: "A guide that outgrew its budget."\n'
            "max_words: 3\n"
            "---\n\n"
            + " ".join(["word"] * 50)
            + "\n"
        ),
        encoding="utf-8",
    )
    assert "max_words_exceeded" in _diagnostic_codes(tmp_path)


def test_guide_without_readers_errors(tmp_path: Path) -> None:
    """`readers` is required guide frontmatter: it is the single source for
    the per-role skills block, harness catalog subtraction, and the guide's
    assumable-grammar contract, so a guide without one cannot load clean."""
    guides_dir = tmp_path / "guides"
    guides_dir.mkdir(exist_ok=True)
    (guides_dir / "unread.md").write_text(
        (
            "---\n"
            "block_id: guide.unread\n"
            "kind: guide\n"
            "guide_id: unread\n"
            "display_name: Unread\n"
            'skill_summary: "A guide with no declared readers."\n'
            "---\n\nBody.\n"
        ),
        encoding="utf-8",
    )
    assert "missing_guide_metadata" in _diagnostic_codes(tmp_path)


def test_guide_with_unknown_reader_errors(tmp_path: Path) -> None:
    """A `readers` entry must name a role id present in the library."""
    guides_dir = tmp_path / "guides"
    guides_dir.mkdir(exist_ok=True)
    (guides_dir / "misread.md").write_text(
        (
            "---\n"
            "block_id: guide.misread\n"
            "kind: guide\n"
            "guide_id: misread\n"
            "display_name: Misread\n"
            'skill_summary: "A guide read by a role that does not exist."\n'
            "readers: [archivist]\n"
            "---\n\nBody.\n"
        ),
        encoding="utf-8",
    )
    codes = _diagnostic_codes(tmp_path)
    assert "unknown_guide_reader" in codes


def test_every_shipped_guide_is_within_its_declared_budget() -> None:
    """No shipped guide is over budget, so the gate above is green at rest.

    Stated as its own assertion (rather than resting on the library-wide
    zero-diagnostics check) so a failure names the offending guide, its word
    count, and its budget — the numbers the fix needs.
    """
    library = load_builtin_source_library()
    guides = library.guide_blocks()
    assert guides, "No guides loaded — the check would pass vacuously."
    over = [
        (block.block_id, block.word_count(), int(block.metadata["max_words"]))
        for block in guides
        if "max_words" in block.metadata
        and block.word_count() > int(block.metadata["max_words"])
    ]
    assert not over, "Guides over their declared max_words: " + ", ".join(
        f"{block_id} ({count} words, budget {budget})"
        for block_id, count, budget in over
    )


def test_inline_applies_when_override_parses_into_role_metadata(tmp_path: Path) -> None:
    """Reference-site overrides land in RoleMetadata.section_overrides."""
    text = _role_block().replace(
        "behavior_rules:\n",
        "behavior_rules:\n"
        "  - id: behavior_rule.escalate_on_unbounded_work\n"
        "    applies_when:\n"
        "      state.labels_locked: true\n",
    ).replace(
        "behavior_rules:\n  - id:",
        "behavior_rules:\n  - id:",  # noop, keeps structure
    )
    # Insert a behavior_rules: top-level key (the helper doesn't include one).
    text = text.replace(
        "max_words: 500\n",
        "behavior_rules:\n"
        "  - id: behavior_rule.escalate_on_unbounded_work\n"
        "    applies_when:\n"
        "      state.labels_locked: true\n"
        "max_words: 500\n",
        1,
    )
    _write_role(tmp_path, "with_override.md", text)
    library = load_source_library(tmp_path)
    role = library.get_role_metadata("test")
    assert role is not None
    overrides = role.section_overrides.get("behavior_rules", {})
    assert overrides.get("behavior_rule.escalate_on_unbounded_work") == {
        "state.labels_locked": True,
    }


def test_inline_applies_when_invalid_shape_emits_diagnostic(tmp_path: Path) -> None:
    text = _role_block().replace(
        "max_words: 500\n",
        "behavior_rules:\n"
        "  - id: behavior_rule.escalate_on_unbounded_work\n"
        "    applies_when: not_a_mapping\n"
        "max_words: 500\n",
        1,
    )
    _write_role(tmp_path, "bad_override.md", text)
    codes = _diagnostic_codes(tmp_path)
    assert "applies_when_not_mapping" in codes


def test_capability_with_separate_file_requires_pointer_and_summary(tmp_path: Path) -> None:
    cap = (
        "---\n"
        "block_id: capability.no_pointer\n"
        "kind: capability\n"
        "capability_id: no_pointer\n"
        "display_name: No Pointer\n"
        "render_as_separate_skill_file: true\n"
        "---\n"
        "Body without pointer or skill_summary.\n"
    )
    _write_capability(tmp_path, "no_pointer.md", cap)
    library = load_source_library(tmp_path)
    diagnostics = [d.code for d in validate_source_library(library)]
    assert "missing_pointer" in diagnostics
    assert "missing_skill_summary" in diagnostics


def _override_cap(overrides_yaml: str) -> str:
    return (
        "---\n"
        "block_id: capability.audienced\n"
        "kind: capability\n"
        "capability_id: audienced\n"
        "display_name: Audienced\n"
        "render_as_separate_skill_file: true\n"
        "skill_summary: s\n"
        "pointer: base pointer prose\n"
        f"{overrides_yaml}"
        "---\n"
        "Body.\n"
    )


def test_pointer_overrides_parse_and_validate_clean(tmp_path: Path) -> None:
    _write_capability(
        tmp_path,
        "audienced.md",
        _override_cap(
            "pointer_overrides:\n"
            "  - pointer: assistant-facing prose\n"
            "    applies_when:\n"
            "      state.bundle_has_assistant: true\n"
        ),
    )
    library = load_source_library(tmp_path)
    cap = next(
        (
            c
            for c in library.list_capability_metadata()
            if c.capability_id == "audienced"
        ),
        None,
    )
    assert cap is not None
    assert len(cap.pointer_overrides) == 1
    assert cap.pointer_overrides[0].pointer == "assistant-facing prose"
    assert cap.pointer_overrides[0].applies_when == {
        "state.bundle_has_assistant": True
    }
    codes = [d.code for d in validate_source_library(library)]
    assert "invalid_pointer_overrides" not in codes
    assert "applies_when_unknown_key" not in codes


def test_pointer_overrides_malformed_entries_error(tmp_path: Path) -> None:
    _write_capability(
        tmp_path,
        "audienced.md",
        _override_cap(
            "pointer_overrides:\n"
            "  - applies_when:\n"
            "      state.bundle_has_assistant: true\n"
            "  - pointer: unconditional variant\n"
        ),
    )
    library = load_source_library(tmp_path)
    codes = [d.code for d in validate_source_library(library)]
    # One entry with no pointer text, one with no applies_when: both error.
    assert codes.count("invalid_pointer_overrides") == 2


def test_pointer_overrides_wrong_delivery_time_key_errors(tmp_path: Path) -> None:
    _write_capability(
        tmp_path,
        "audienced.md",
        _override_cap(
            "pointer_overrides:\n"
            "  - pointer: never fires\n"
            "    applies_when:\n"
            "      state.curator_poke_active: true\n"
        ),
    )
    library = load_source_library(tmp_path)
    codes = [d.code for d in validate_source_library(library)]
    assert "applies_when_wrong_delivery_time" in codes


def test_pointer_overrides_unknown_key_warns(tmp_path: Path) -> None:
    _write_capability(
        tmp_path,
        "audienced.md",
        _override_cap(
            "pointer_overrides:\n"
            "  - pointer: never fires\n"
            "    applies_when:\n"
            "      state.no_such_key: true\n"
        ),
    )
    library = load_source_library(tmp_path)
    diagnostics = validate_source_library(library)
    unknown = [d for d in diagnostics if d.code == "applies_when_unknown_key"]
    assert unknown and unknown[0].severity == "warning"


# --- composes_capabilities loader validation (ad-hoc rules, missing_pointer regime) ---


def _cap_md(cid: str, display: str, extra: str = "") -> str:
    return (
        "---\n"
        f"block_id: capability.{cid}\n"
        "kind: capability\n"
        f"capability_id: {cid}\n"
        f"display_name: {display}\n"
        f"{extra}"
        "---\n"
        f"{display} body.\n"
    )


def test_composes_capabilities_valid_parent_child_has_no_error(tmp_path: Path) -> None:
    _write_capability(tmp_path, "par.md", _cap_md("par", "Par", "composes_capabilities: [kid]\n"))
    _write_capability(tmp_path, "kid.md", _cap_md("kid", "Kid"))
    library = load_source_library(tmp_path)
    codes = [d.code for d in validate_source_library(library) if d.severity == "error"]
    assert not [c for c in codes if c.startswith("composes_capabilities") or c == "capability_child_renders_standalone"]


def test_composes_capabilities_unresolved_child_errors(tmp_path: Path) -> None:
    _write_capability(tmp_path, "par.md", _cap_md("par", "Par", "composes_capabilities: [ghost]\n"))
    library = load_source_library(tmp_path)
    codes = [d.code for d in validate_source_library(library)]
    assert "composes_capabilities_unresolved" in codes


def test_composes_capabilities_self_reference_errors(tmp_path: Path) -> None:
    _write_capability(tmp_path, "par.md", _cap_md("par", "Par", "composes_capabilities: [par]\n"))
    library = load_source_library(tmp_path)
    codes = [d.code for d in validate_source_library(library)]
    assert "composes_capabilities_self" in codes


def test_child_rendering_standalone_is_hard_error(tmp_path: Path) -> None:
    """A composed child that also sets render_as_separate_skill_file is a structural
    contradiction — the ad-hoc capability_child_renders_standalone loader rule."""
    _write_capability(tmp_path, "par.md", _cap_md("par", "Par", "composes_capabilities: [kid]\n"))
    _write_capability(
        tmp_path, "kid.md",
        _cap_md("kid", "Kid",
                "render_as_separate_skill_file: true\nskill_summary: \"s\"\npointer: \"p\"\n"),
    )
    library = load_source_library(tmp_path)
    errors = [d for d in validate_source_library(library)
              if d.code == "capability_child_renders_standalone"]
    assert errors and errors[0].severity == "error"


def test_composes_capabilities_nested_grandchild_is_hard_error(tmp_path: Path) -> None:
    """One level only: a composed child that itself composes is a hard error —
    grandchildren are never injected, and a nested declaration can close a cycle
    (which would clobber parent availability records at runtime)."""
    _write_capability(tmp_path, "par.md", _cap_md("par", "Par", "composes_capabilities: [kid]\n"))
    _write_capability(tmp_path, "kid.md", _cap_md("kid", "Kid", "composes_capabilities: [gc]\n"))
    _write_capability(tmp_path, "gc.md", _cap_md("gc", "GC"))
    library = load_source_library(tmp_path)
    diags = validate_source_library(library)
    nested = [d for d in diags if d.code == "composes_capabilities_nested"]
    assert nested and nested[0].severity == "error"


def test_composes_capabilities_cycle_is_hard_error(tmp_path: Path) -> None:
    """An A→B→A cycle must not load clean: each direction trips the nested rule."""
    _write_capability(tmp_path, "a.md", _cap_md("a", "A", "composes_capabilities: [b]\n"))
    _write_capability(tmp_path, "b.md", _cap_md("b", "B", "composes_capabilities: [a]\n"))
    library = load_source_library(tmp_path)
    errors = [d for d in validate_source_library(library)
              if d.code == "composes_capabilities_nested" and d.severity == "error"]
    assert len(errors) == 2


def test_composes_capabilities_two_parents_is_hard_error(tmp_path: Path) -> None:
    """One parent per child: availability is probed under a single parent
    environment and state.<child>_active is one bool, so multi-parent composition
    has no defined semantics — a hard error (per-edge support is a deferred
    design, plan §C)."""
    _write_capability(tmp_path, "par1.md", _cap_md("par1", "ParOne", "composes_capabilities: [kid]\n"))
    _write_capability(tmp_path, "par2.md", _cap_md("par2", "ParTwo", "composes_capabilities: [kid]\n"))
    _write_capability(tmp_path, "kid.md", _cap_md("kid", "Kid"))
    library = load_source_library(tmp_path)
    dupes = [d for d in validate_source_library(library)
             if d.code == "composes_capabilities_duplicate"]
    assert dupes and dupes[0].severity == "error"
    assert "kid" in dupes[0].message


def test_child_attached_directly_to_role_warns(tmp_path: Path) -> None:
    """Child-through-parent is intent, not a hard gate — a role that
    attaches a composed child directly gets a warning (the child's body would
    inline into the role bundle, duplicating the parent-composed content)."""
    _write_capability(tmp_path, "par.md", _cap_md("par", "Par", "composes_capabilities: [kid]\n"))
    _write_capability(tmp_path, "kid.md", _cap_md("kid", "Kid"))
    _write_role(
        tmp_path,
        "roley.md",
        _role_block(block_id="role.roley", role_id="roley", capability_skills=["kid"]),
    )
    library = load_source_library(tmp_path)
    direct = [d for d in validate_source_library(library)
              if d.code == "capability_child_attached_directly"]
    assert direct and direct[0].severity == "warning"
    assert "kid" in direct[0].message

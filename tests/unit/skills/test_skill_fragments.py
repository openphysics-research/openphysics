"""Tests for the v2 fragment registry."""

from __future__ import annotations

from pathlib import Path


from openphysics.skills.fragments import (
    Fragment,
    FragmentKind,
    FragmentRegistry,
    load_builtin_fragment_registry,
    load_fragments,
    validate_fragments,
)
from openphysics.skills.state_subscriptions import (
    iter_state_subscriptions,
    known_state_subscription_ids,
    load_state_subscription_registry,
)


def _write_fragment(root: Path, kind: str, name: str, frontmatter: str, body: str = "Body.") -> Path:
    target = root / kind / f"{name}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"---\n{frontmatter}\n---\n\n{body}\n", encoding="utf-8")
    return target


def test_load_fragments_derives_kind_from_directory(tmp_path: Path) -> None:
    _write_fragment(
        tmp_path,
        "startup_step",
        "read_brief",
        'fragment_id: startup_step.read_brief\ndisplay_name: "Read brief"',
    )
    _write_fragment(
        tmp_path,
        "behavior_rule",
        "be_terse",
        'fragment_id: behavior_rule.be_terse\ndisplay_name: "Be terse"',
    )

    registry, diagnostics = load_fragments(tmp_path)

    assert [d for d in diagnostics if d.severity == "error"] == []
    ids = registry.all_ids()
    assert "startup_step.read_brief" in ids
    assert "behavior_rule.be_terse" in ids
    fragment = registry.get("startup_step.read_brief")
    assert fragment is not None
    assert fragment.kind == FragmentKind.STARTUP_STEP


def test_state_subscription_registry_loads_from_launch_catalog() -> None:
    """State subscriptions have their own registry, separate from fragments."""
    registry = load_state_subscription_registry()
    assert registry.entries
    for entry in registry:
        assert entry.fragment_id.startswith("state_subscription.")
    assert set(registry.ids()) == set(known_state_subscription_ids())


def test_author_created_kind_directory_loads(tmp_path: Path) -> None:
    """Creating ``fragments/<new_kind>/`` declares a kind — skill-authoring §2.1, §7.3."""
    _write_fragment(
        tmp_path,
        "review_note",
        "x",
        'fragment_id: review_note.x\ndisplay_name: "X"',
    )

    registry, diagnostics = load_fragments(tmp_path)

    assert [d.code for d in diagnostics] == []
    assert registry.all_ids() == ("review_note.x",)
    assert registry.kinds() == (FragmentKind("review_note"),)


def test_kind_directory_with_an_unusable_name_is_rejected(tmp_path: Path) -> None:
    """A folder name that cannot prefix a fragment id is not a kind."""
    bogus = tmp_path / "Not-A-Kind" / "x.md"
    bogus.parent.mkdir(parents=True)
    bogus.write_text(
        '---\nfragment_id: not_a_kind.x\ndisplay_name: "X"\n---\n\nbody\n',
        encoding="utf-8",
    )

    _registry, diagnostics = load_fragments(tmp_path)

    codes = {d.code for d in diagnostics}
    assert "unknown_fragment_kind_directory" in codes


def test_state_subscription_directory_treated_as_unknown_kind(tmp_path: Path) -> None:
    """``fragments/state_subscription/`` is not a fragment kind — flag as unknown."""
    bogus = tmp_path / "state_subscription" / "x.md"
    bogus.parent.mkdir(parents=True)
    bogus.write_text(
        '---\nfragment_id: state_subscription.x\ndisplay_name: "X"\n---\n\nbody\n',
        encoding="utf-8",
    )

    _registry, diagnostics = load_fragments(tmp_path)

    codes = {d.code for d in diagnostics}
    assert "unknown_fragment_kind_directory" in codes


def test_validate_fragments_detects_duplicate_id(tmp_path: Path) -> None:
    _write_fragment(
        tmp_path,
        "startup_step",
        "a",
        'fragment_id: startup_step.dup\ndisplay_name: "A"',
    )
    _write_fragment(
        tmp_path,
        "startup_step",
        "b",
        'fragment_id: startup_step.dup\ndisplay_name: "B"',
    )

    registry, _ = load_fragments(tmp_path)
    diagnostics = validate_fragments(registry)

    assert any(d.code == "duplicate_fragment_id" for d in diagnostics)


def test_validate_fragments_detects_kind_prefix_mismatch(tmp_path: Path) -> None:
    _write_fragment(
        tmp_path,
        "startup_step",
        "wrong_prefix",
        'fragment_id: behavior_rule.wrong\ndisplay_name: "Wrong"',
    )

    registry, _ = load_fragments(tmp_path)
    diagnostics = validate_fragments(registry)

    assert any(d.code == "fragment_id_kind_mismatch" for d in diagnostics)


def test_validate_fragments_invalid_bare_name(tmp_path: Path) -> None:
    _write_fragment(
        tmp_path,
        "startup_step",
        "bad",
        'fragment_id: startup_step.NotLowercase\ndisplay_name: "Bad"',
    )

    registry, _ = load_fragments(tmp_path)
    diagnostics = validate_fragments(registry)

    assert any(d.code == "fragment_id_invalid" for d in diagnostics)


def test_tool_group_requires_tool_ids(tmp_path: Path) -> None:
    _write_fragment(
        tmp_path,
        "tool_group",
        "no_tools",
        'fragment_id: tool_group.no_tools\ndisplay_name: "No tools"',
    )

    registry, _ = load_fragments(tmp_path)
    diagnostics = validate_fragments(registry)

    assert any(d.code == "tool_group_missing_tool_ids" for d in diagnostics)


def test_tool_group_unknown_tool_id_with_known_set(tmp_path: Path) -> None:
    _write_fragment(
        tmp_path,
        "tool_group",
        "compute",
        (
            'fragment_id: tool_group.compute\n'
            'display_name: "Compute"\n'
            "tool_ids:\n"
            "  - evaluate_wolfram\n"
            "  - mystery_tool"
        ),
    )

    registry, _ = load_fragments(tmp_path)
    diagnostics = validate_fragments(
        registry,
        known_tool_ids={"evaluate_wolfram", "run_wolfram_script"},
    )

    assert any(
        d.code == "tool_group_unknown_tool" and "mystery_tool" in d.message for d in diagnostics
    )


def test_startup_step_applies_when_must_be_mapping(tmp_path: Path) -> None:
    _write_fragment(
        tmp_path,
        "startup_step",
        "broken",
        (
            'fragment_id: startup_step.broken\n'
            'display_name: "Broken"\n'
            'applies_when: "not a mapping"'
        ),
    )

    registry, _ = load_fragments(tmp_path)
    diagnostics = validate_fragments(registry)

    assert any(d.code == "applies_when_not_mapping" for d in diagnostics)


def test_success_criterion_fragment_loads_and_supports_applies_when(tmp_path: Path) -> None:
    """`success_criterion` is a v0.1 fragment kind (role-and-skill-system.md §3)."""
    _write_fragment(
        tmp_path,
        "success_criterion",
        "report_complete",
        (
            'fragment_id: success_criterion.report_complete\n'
            'display_name: "Report carries the four completion checks"\n'
            'applies_when:\n'
            '  staffing.calculator.assignment: subagent'
        ),
        body="Report must include success_criteria, failure_modes, summary, open_questions.",
    )

    registry, _ = load_fragments(tmp_path)
    diagnostics = validate_fragments(registry)

    fragment = registry.get("success_criterion.report_complete")
    assert fragment is not None
    assert fragment.kind == FragmentKind.SUCCESS_CRITERION
    assert fragment in registry.iter_kind(FragmentKind.SUCCESS_CRITERION)
    # No errors for a well-formed success-criterion fragment with applies_when.
    assert [d for d in diagnostics if d.severity == "error"] == []


def test_success_criterion_applies_when_must_be_mapping(tmp_path: Path) -> None:
    _write_fragment(
        tmp_path,
        "success_criterion",
        "broken",
        (
            'fragment_id: success_criterion.broken\n'
            'display_name: "Broken"\n'
            'applies_when: "not a mapping"'
        ),
    )
    registry, _ = load_fragments(tmp_path)
    diagnostics = validate_fragments(registry)
    assert any(d.code == "applies_when_not_mapping" for d in diagnostics)


def test_load_fragments_missing_root_returns_error(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist"
    registry, diagnostics = load_fragments(missing)

    assert isinstance(registry, FragmentRegistry)
    assert registry.fragments == ()
    assert any(d.code == "fragments_root_missing" for d in diagnostics)


def test_state_subscription_doc_round_trip() -> None:
    docs = list(iter_state_subscriptions())
    assert docs, "expected at least one state subscription"
    for doc in docs:
        assert doc.fragment_id == f"state_subscription.{doc.bare_name}"
        assert doc.purpose
        assert doc.producer


def test_builtin_fragment_registry_excludes_state_subscriptions() -> None:
    """The builtin fragment registry does not include state subscriptions."""
    registry, _ = load_builtin_fragment_registry()
    for fragment in registry.fragments:
        assert not fragment.fragment_id.startswith("state_subscription.")


def test_fragment_word_count_counts_body() -> None:
    fragment = Fragment(
        fragment_id="behavior_rule.example",
        kind=FragmentKind.BEHAVIOR_RULE,
        display_name="Example",
        body="One two three four five.",
        path="<test>",
        relative_path="behavior_rule/example.md",
        raw_hash="0",
    )
    assert fragment.word_count() == 5

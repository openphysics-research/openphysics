"""Predicate semantics and the authoring-path checks around them.

Covers the reference-site override conjunction (skill-authoring §3.2 / §4.1 /
§7.6), the ``applies_when_unknown_key`` check on the ``validate`` surface
(§7.5 step 3, §8), fragment-load diagnostics reaching the compose error gate
(§4.5), and ``ComposeState.state`` honoring its ``Mapping`` annotation.
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path
from types import MappingProxyType

import pytest

from openphysics.skills.composer import ComposeState
from openphysics.skills.compositor import (
    _active_capabilities,
    _compose_state_mapping,
    _fragment_passes_predicate,
    _merged_main,
)
from openphysics.skills.fragments import (
    Fragment,
    FragmentKind,
    load_fragments,
    validate_fragments,
)
from openphysics.skills.library import load_source_library, validate_source_library
from openphysics.skills.roots import skill_source_root


def _fragment(applies_when=None) -> Fragment:
    return Fragment(
        fragment_id="behavior_rule.sample",
        kind=FragmentKind.BEHAVIOR_RULE,
        display_name="Sample",
        body="Body.",
        path="fragments/behavior_rule/sample.md",
        relative_path="behavior_rule/sample.md",
        raw_hash="hash",
        metadata={} if applies_when is None else {"applies_when": applies_when},
    )


# --- reference-site override ANDs with the fragment's own predicate ---------


def test_colliding_override_key_ands_rather_than_replaces() -> None:
    """A reference site cannot invert a condition the fragment declared."""
    state = ComposeState(state={"state.labels_locked": True})
    diagnostics: list = []
    included = _fragment_passes_predicate(
        _fragment({"state.labels_locked": False}),
        state,
        diagnostics,
        {"state.labels_locked": True},
    )
    assert included is False


def test_colliding_override_key_agreeing_value_still_passes() -> None:
    state = ComposeState(state={"state.labels_locked": True})
    diagnostics: list = []
    assert (
        _fragment_passes_predicate(
            _fragment({"state.labels_locked": True}),
            state,
            diagnostics,
            {"state.labels_locked": True},
        )
        is True
    )


def test_non_colliding_override_key_ands() -> None:
    state = ComposeState(
        state={"state.labels_locked": True, "state.merged_main": True}
    )
    diagnostics: list = []
    assert (
        _fragment_passes_predicate(
            _fragment({"state.labels_locked": True}),
            state,
            diagnostics,
            {"state.merged_main": False},
        )
        is False
    )
    diagnostics = []
    assert (
        _fragment_passes_predicate(
            _fragment({"state.labels_locked": True}),
            state,
            diagnostics,
            {"state.merged_main": True},
        )
        is True
    )


def test_override_alone_gates_a_fragment_with_no_own_predicate() -> None:
    state = ComposeState(state={"state.merged_main": True})
    diagnostics: list = []
    assert (
        _fragment_passes_predicate(_fragment(), state, diagnostics, {"state.merged_main": False})
        is False
    )
    diagnostics = []
    assert _fragment_passes_predicate(_fragment(), state, diagnostics, None) is True


def test_malformed_own_predicate_still_surfaces_its_diagnostic() -> None:
    state = ComposeState(state={})
    diagnostics: list = []
    included = _fragment_passes_predicate(
        _fragment(["not", "a", "mapping"]), state, diagnostics
    )
    assert included is False
    assert [d.code for d in diagnostics] == ["applies_when_not_mapping"]


# --- applies_when_unknown_key on the authoring validation surface ----------


def _copy_library(tmp_path: Path) -> Path:
    root = tmp_path / "skill-source"
    shutil.copytree(skill_source_root(), root)
    return root


def _validate(root: Path) -> list:
    registry, load_diagnostics = load_fragments(root / "fragments")
    library = load_source_library(str(root))
    diagnostics = list(load_diagnostics)
    diagnostics.extend(validate_source_library(library, fragment_registry=registry))
    diagnostics.extend(validate_fragments(registry))
    return diagnostics


def test_validate_flags_a_fragment_frontmatter_predicate_typo(tmp_path: Path) -> None:
    root = _copy_library(tmp_path)
    target = root / "fragments" / "behavior_rule" / "write_math_in_latex_in_text_fields.md"
    text = target.read_text(encoding="utf-8")
    head, _, rest = text.partition("---\n")
    frontmatter, _, body = rest.partition("---\n")
    target.write_text(
        "---\n" + frontmatter + "applies_when:\n  state.not_a_real_key: true\n---\n" + body,
        encoding="utf-8",
    )
    codes = [d.code for d in _validate(root)]
    assert "applies_when_unknown_key" in codes


def test_validate_flags_a_reference_site_override_typo(tmp_path: Path) -> None:
    root = _copy_library(tmp_path)
    role = root / "roles" / "orchestrator.md"
    text = role.read_text(encoding="utf-8")
    replaced = text.replace(
        "  - behavior_rule.write_math_in_latex_in_text_fields",
        "  - { id: behavior_rule.write_math_in_latex_in_text_fields, "
        "applies_when: { state.not_a_real_key: true } }",
        1,
    )
    assert replaced != text, "fixture role no longer references the expected fragment"
    role.write_text(replaced, encoding="utf-8")
    diagnostics = [d for d in _validate(root) if d.code == "applies_when_unknown_key"]
    assert diagnostics, "reference-site override typo produced no diagnostic"
    assert diagnostics[0].severity == "warning"


def test_validate_accepts_a_known_predicate_key(tmp_path: Path) -> None:
    root = _copy_library(tmp_path)
    role = root / "roles" / "orchestrator.md"
    text = role.read_text(encoding="utf-8")
    role.write_text(
        text.replace(
            "  - behavior_rule.write_math_in_latex_in_text_fields",
            "  - { id: behavior_rule.write_math_in_latex_in_text_fields, "
            "applies_when: { state.merged_main: true } }",
            1,
        ),
        encoding="utf-8",
    )
    codes = [d.code for d in _validate(root)]
    assert "applies_when_unknown_key" not in codes


def test_shipped_library_validates_without_predicate_warnings() -> None:
    codes = [d.code for d in _validate(skill_source_root())]
    assert "applies_when_unknown_key" not in codes


def test_cli_validate_reports_the_predicate_typo(tmp_path: Path, capsys) -> None:
    from openphysics.cli import _run_validate

    root = _copy_library(tmp_path)
    target = root / "fragments" / "behavior_rule" / "write_math_in_latex_in_text_fields.md"
    text = target.read_text(encoding="utf-8")
    _, _, rest = text.partition("---\n")
    frontmatter, _, body = rest.partition("---\n")
    target.write_text(
        "---\n" + frontmatter + "applies_when:\n  state.not_a_real_key: true\n---\n" + body,
        encoding="utf-8",
    )
    rc = _run_validate(argparse.Namespace(path=str(root), json_output=False))
    out = capsys.readouterr().out
    assert "applies_when_unknown_key" in out
    assert rc == 0  # a warning, not an error


# --- fragment-load diagnostics reach compose -------------------------------


def test_registry_carries_its_load_diagnostics(tmp_path: Path) -> None:
    root = tmp_path / "fragments"
    (root / "state_subscription").mkdir(parents=True)
    (root / "state_subscription" / "x.md").write_text(
        "---\nfragment_id: state_subscription.x\ndisplay_name: X\n---\nBody.\n",
        encoding="utf-8",
    )
    registry, diagnostics = load_fragments(root)
    assert [d.code for d in registry.load_diagnostics] == [d.code for d in diagnostics]
    assert registry.load_diagnostics, "load diagnostics did not ride on the registry"


def test_compose_surfaces_fragment_load_errors(tmp_path: Path) -> None:
    """A load-time error blocks composition instead of hiding behind
    the downstream ``unresolved_fragment_id``."""
    from openphysics.skills import compose_instruction_bundles, load_builtin_source_library

    fragments_root = tmp_path / "fragments"
    (fragments_root / "startup_step").mkdir(parents=True)
    broken = fragments_root / "startup_step" / "broken.md"
    broken.write_text("no front matter at all\n", encoding="utf-8")
    registry, load_diagnostics = load_fragments(fragments_root)
    assert [d.code for d in load_diagnostics] == ["missing_front_matter"]

    result = compose_instruction_bundles(
        load_builtin_source_library(),
        [
            {
                "uid": "main",
                "slot": "main",
                "enabled": True,
                "roles": ["orchestrator"],
                "model": None,
                "effort": None,
            }
        ],
        {},
        fragment_registry=registry,
    )
    assert "missing_front_matter" in [d.code for d in result.diagnostics]


# --- ComposeState.state honors its Mapping annotation ----------------------


class _Cap:
    composes_capabilities = ()


def test_non_dict_mapping_state_is_read_not_discarded() -> None:
    state = ComposeState(
        state=MappingProxyType(
            {"state.mathematica_active": False, "state.merged_main": True}
        )
    )
    assert _active_capabilities({"mathematica": _Cap()}, state) == {}
    assert _merged_main(state) is True


def test_non_mapping_state_raises_rather_than_passing_everything() -> None:
    class Bogus:
        state = ["not", "a", "mapping"]

    with pytest.raises(TypeError):
        _compose_state_mapping(Bogus())


def test_absent_state_is_an_empty_mapping() -> None:
    class NoState:
        state = None

    assert _compose_state_mapping(NoState()) == {}


# --- validate-time guards on kinds and on --path ---------------------------


def test_shipped_library_has_no_unrenderable_fragment_kind() -> None:
    """Every kind on disk is named by some section's `accepts_kinds`."""
    codes = [d.code for d in _validate(skill_source_root())]
    assert "unaccepted_fragment_kind" not in codes


def test_a_kind_no_section_accepts_is_flagged(tmp_path: Path) -> None:
    """A fragment folder whose name no section accepts loads clean and validates
    clean, yet can never render — nothing placed it in a bundle.

    Reproduces the typo'd-folder case: the ids are self-consistent with the typo,
    so no id-shape rule fires.
    """
    root = _copy_library(tmp_path)
    typo = root / "fragments" / "behaviour_rule"  # British spelling; no section accepts it
    typo.mkdir()
    (typo / "some_rule.md").write_text(
        "---\nfragment_id: behaviour_rule.some_rule\ndisplay_name: Some rule\n---\nBody.\n",
        encoding="utf-8",
    )
    diagnostics = _validate(root)
    flagged = [d for d in diagnostics if d.code == "unaccepted_fragment_kind"]
    assert len(flagged) == 1, [d.code for d in diagnostics]
    assert "behaviour_rule" in flagged[0].message
    # A warning, not an error: a kind may land before its section entry.
    assert flagged[0].severity == "warning"
    # And the typo'd fragment tripped no id-shape rule, which is why this guard
    # is the one that catches it.
    assert not [d for d in diagnostics if d.code == "fragment_id_kind_mismatch"]


def test_a_kind_is_accepted_once_a_section_names_it(tmp_path: Path) -> None:
    """The complement: adding the kind to a section's accepts_kinds clears it."""
    root = _copy_library(tmp_path)
    new_kind = root / "fragments" / "briefing_note"
    new_kind.mkdir()
    (new_kind / "a_note.md").write_text(
        "---\nfragment_id: briefing_note.a_note\ndisplay_name: A note\n---\nBody.\n",
        encoding="utf-8",
    )
    assert [d for d in _validate(root) if d.code == "unaccepted_fragment_kind"]

    sections = root / "sections.yaml"
    text = sections.read_text(encoding="utf-8")
    text = text.replace(
        "accepts_kinds: [startup_step]",
        "accepts_kinds: [startup_step, briefing_note]",
        1,
    )
    sections.write_text(text, encoding="utf-8")

    registry, _ = load_fragments(root / "fragments")
    from openphysics.skills.sections import load_section_registry

    cleared = validate_fragments(
        registry, section_registry=load_section_registry(sections)
    )
    assert not [d for d in cleared if d.code == "unaccepted_fragment_kind"]


def test_validate_path_on_a_tree_without_fragments_reports_the_root_missing(
    tmp_path: Path, capsys
) -> None:
    """`--path` names a whole skill-source tree, so a partial one is reported
    against that tree — not silently backfilled from the install's own fragments.
    """
    import argparse

    from openphysics.cli import _run_validate

    root = tmp_path / "partial-source"
    (root / "roles").mkdir(parents=True)

    rc = _run_validate(argparse.Namespace(path=str(root), json_output=False))
    out = capsys.readouterr().out
    assert "fragments_root_missing" in out
    assert str(root / "fragments") in out
    assert rc == 1  # an error, so validate fails


def test_validate_path_missing_root_reports_source_root_missing(
    tmp_path: Path, capsys
) -> None:
    """A `--path` naming nothing at all names both missing roots."""
    import argparse

    from openphysics.cli import _run_validate

    root = tmp_path / "nope"
    rc = _run_validate(argparse.Namespace(path=str(root), json_output=False))
    out = capsys.readouterr().out
    assert "source_root_missing" in out
    assert "fragments_root_missing" in out
    assert rc == 1


def test_cli_validate_path_honors_the_trees_own_sections_yaml(
    tmp_path: Path, capsys
) -> None:
    """`--path` scopes sections to the tree under test, not the install's own.

    A tree that legitimately defines a new fragment kind *and* accepts it in its
    own `sections.yaml` must validate clean. Reading the builtin section registry
    instead would emit a false-positive `unaccepted_fragment_kind` against a tree
    that is internally consistent — the CLI-level counterpart of the fragments
    scoping beside it. The behaviour is covered at the `validate_fragments` API
    level (which takes `section_registry=` directly); only the `--path` wiring
    that supplies it was unpinned.
    """
    import argparse

    from openphysics.cli import _run_validate

    root = _copy_library(tmp_path)
    new_kind = root / "fragments" / "briefing_note"
    new_kind.mkdir()
    (new_kind / "a_note.md").write_text(
        "---\nfragment_id: briefing_note.a_note\ndisplay_name: A note\n---\nBody.\n",
        encoding="utf-8",
    )

    # Unaccepted so far: the tree defines the kind but no section renders it.
    rc = _run_validate(argparse.Namespace(path=str(root), json_output=False))
    assert "unaccepted_fragment_kind" in capsys.readouterr().out
    assert rc == 0  # a warning, not an error

    # The tree now accepts its own kind, so the CLI must read THIS sections.yaml.
    sections = root / "sections.yaml"
    sections.write_text(
        sections.read_text(encoding="utf-8").replace(
            "accepts_kinds: [startup_step]",
            "accepts_kinds: [startup_step, briefing_note]",
            1,
        ),
        encoding="utf-8",
    )

    rc = _run_validate(argparse.Namespace(path=str(root), json_output=False))
    assert "unaccepted_fragment_kind" not in capsys.readouterr().out
    assert rc == 0

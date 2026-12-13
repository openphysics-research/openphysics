"""The add-a-kind workflow and the guide classification branch.

skill-authoring §2 layout / §2.1 / §6.3 / §7.3: an author declares a fragment
kind by creating ``skill-source/fragments/<new_kind>/``, and
``regenerate-schemas`` discovers it. §2.1 / §3.7: a guide is a file-backed
block kind whose required fields are hard-error-validated.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from openphysics.skills import diagnostics as skill_diagnostics
from openphysics.skills.diagnostics import _classify, compute_canonical_diagnostics
from openphysics.skills.fragments import (
    FragmentKind,
    load_fragments,
    validate_fragments,
)
from openphysics.skills.library import load_source_library, validate_source_library
from openphysics.skills.regenerate_schemas import build_schema_updates
from openphysics.skills.roots import schemas_root, skill_source_root
from openphysics.skills.sections import load_section_registry


NEW_KIND = "review_note"


def _library_with_new_kind(tmp_path: Path) -> tuple[Path, Path]:
    """A copy of the shipped library carrying an author-created kind."""
    root = tmp_path / "skill-source"
    shutil.copytree(skill_source_root(), root)
    schemas = tmp_path / "schemas"
    shutil.copytree(schemas_root(), schemas)

    kind_dir = root / "fragments" / NEW_KIND
    kind_dir.mkdir()
    (kind_dir / "cite_source.md").write_text(
        f"---\nfragment_id: {NEW_KIND}.cite_source\ndisplay_name: Cite source\n---\n"
        "Cite the source for every claim.\n",
        encoding="utf-8",
    )
    sections = root / "sections.yaml"
    sections.write_text(
        sections.read_text(encoding="utf-8")
        + f'\n- id: review_notes\n  display: "Review Notes"\n  z_order: 90\n'
        f"  accepts_kinds: [{NEW_KIND}]\n  render: bullet_list\n",
        encoding="utf-8",
    )
    return root, schemas


def test_fragment_kind_is_an_open_set() -> None:
    assert FragmentKind.from_directory(NEW_KIND) == NEW_KIND
    assert FragmentKind.TOOL_GROUP == "tool_group"
    assert FragmentKind.TOOL_GROUP.value == "tool_group"


def test_reserved_kind_directory_is_still_rejected() -> None:
    """``state_subscription`` names a code-side catalog, not a fragment kind."""
    assert FragmentKind.from_directory("state_subscription") is None


def test_kind_directory_shape_is_enforced() -> None:
    for name in ("Not-A-Kind", "9lives", "with space", "", "trailing-dash-"):
        assert FragmentKind.from_directory(name) is None, name


def test_new_kind_folder_loads_and_validates(tmp_path: Path) -> None:
    root, _ = _library_with_new_kind(tmp_path)
    registry, load_diagnostics = load_fragments(root / "fragments")

    assert [d.code for d in load_diagnostics] == []
    assert f"{NEW_KIND}.cite_source" in registry.all_ids()
    assert FragmentKind(NEW_KIND) in registry.kinds()
    # Validate against this library's own sections.yaml, which is where the
    # fixture registered the new kind. Against the install's sections the kind
    # is unrenderable and `unaccepted_fragment_kind` fires — correctly.
    sections = load_section_registry(root / "sections.yaml")
    assert [
        d.code for d in validate_fragments(registry, section_registry=sections)
    ] == []


def test_new_kind_without_a_section_entry_is_flagged(tmp_path: Path) -> None:
    """The forgot-the-section case: the folder and ids are self-consistent, so
    only the renderability guard can catch it."""
    root, _ = _library_with_new_kind(tmp_path)
    registry, _ = load_fragments(root / "fragments")

    # The install's sections know nothing of the author-created kind.
    codes = [d.code for d in validate_fragments(registry)]
    assert codes == ["unaccepted_fragment_kind"]


def test_regenerate_schemas_discovers_the_new_kind(tmp_path: Path) -> None:
    root, schemas = _library_with_new_kind(tmp_path)
    registry, _ = load_fragments(root / "fragments")
    sections = load_section_registry(root / "sections.yaml")

    updates = build_schema_updates(
        fragment_registry=registry,
        library=load_source_library(str(root)),
        schemas_dir=schemas,
        section_registry=sections,
    )
    role_update = next(
        u for u in updates if u.path.name == "skill-block-role.schema.json"
    )
    field = json.loads(role_update.new_text)["properties"]["review_notes"]
    assert field["items"]["oneOf"][0]["enum"] == [f"{NEW_KIND}.cite_source"]
    assert field["items"]["oneOf"][0]["pattern"] == f"^{NEW_KIND}\\.[a-z][a-z0-9_]*$"


def test_role_can_reference_the_new_kind(tmp_path: Path) -> None:
    root, _ = _library_with_new_kind(tmp_path)
    role = root / "roles" / "orchestrator.md"
    text = role.read_text(encoding="utf-8")
    role.write_text(
        text.replace(
            "\n---\n", f"\nreview_notes:\n  - {NEW_KIND}.cite_source\n---\n", 1
        ),
        encoding="utf-8",
    )
    registry, _ = load_fragments(root / "fragments")
    sections = load_section_registry(root / "sections.yaml")
    diagnostics = validate_source_library(
        load_source_library(str(root)),
        fragment_registry=registry,
        section_registry=sections,
    )
    assert [d.code for d in diagnostics] == []


def test_new_kind_falls_back_to_the_universal_fragment_schema(
    tmp_path: Path, monkeypatch
) -> None:
    """§7.3 step 2: with no per-kind schema, the universal schema applies."""
    _, schemas = _library_with_new_kind(tmp_path)
    monkeypatch.setattr(skill_diagnostics, "_schema_root", lambda: schemas)

    valid = (
        f"---\nfragment_id: {NEW_KIND}.cite_source\ndisplay_name: Cite\n---\nBody.\n"
    )
    assert (
        compute_canonical_diagnostics(
            valid, f"skill-source/fragments/{NEW_KIND}/cite_source.md"
        )
        == []
    )

    missing_id = "---\ndisplay_name: Cite\n---\nBody.\n"
    diagnostics = compute_canonical_diagnostics(
        missing_id, f"skill-source/fragments/{NEW_KIND}/bad.md"
    )
    assert [(d.class_name, d.value) for d in diagnostics] == [
        ("required_field_missing", "fragment_id")
    ]


def test_per_kind_schema_wins_over_the_universal_one() -> None:
    assert (
        compute_canonical_diagnostics(
            "---\nfragment_id: behavior_rule.x\ndisplay_name: X\n---\nBody.\n",
            "skill-source/fragments/behavior_rule/x.md",
        )
        == []
    )
    # The per-kind pattern is kind-specific, so a mismatched prefix fails there
    # where the universal schema would accept it.
    diagnostics = compute_canonical_diagnostics(
        "---\nfragment_id: startup_step.x\ndisplay_name: X\n---\nBody.\n",
        "skill-source/fragments/behavior_rule/x.md",
    )
    assert [d.class_name for d in diagnostics] == ["schema_violation"]


# --- guides get editor-side diagnostics ------------------------------------


def test_guides_classify_as_their_own_block_kind() -> None:
    assert _classify("skill-source/guides/openphysics.md") == ("guide", None)


def test_guide_missing_required_fields_is_flagged() -> None:
    diagnostics = compute_canonical_diagnostics(
        "---\nkind: guide\n---\nBody.\n", "skill-source/guides/x.md"
    )
    missing = {d.value for d in diagnostics if d.class_name == "required_field_missing"}
    assert {"block_id", "guide_id", "display_name", "skill_summary"} <= missing


def test_shipped_guides_validate_clean() -> None:
    for source in sorted((skill_source_root() / "guides").glob("*.md")):
        raw = source.read_text(encoding="utf-8")
        relative = f"skill-source/guides/{source.name}"
        assert compute_canonical_diagnostics(raw, relative) == [], source.name

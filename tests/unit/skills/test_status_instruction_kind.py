"""Authoring validation for the ``status_instruction`` fragment kind.

The kind is serve-delivered (never section-rendered), so it is exempt from
the no-section-accepts-it warning, and its ``applies_when`` validates against
the serve-time key registry — the per-delivery-time half of the single
``state.*`` namespace (owner decision 4): a predicate keyed for the wrong
delivery time is a certain silent-dead gate, so it is an error, not a
warning.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.skills.fragments import load_fragments, validate_fragments


def _write_fragment(root: Path, kind: str, name: str, frontmatter: str, body: str) -> None:
    folder = root / kind
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.md").write_text(
        f"---\nfragment_id: {kind}.{name}\ndisplay_name: \"{name}\"\n{frontmatter}---\n\n{body}\n",
        encoding="utf-8",
    )


_VALID_INSTRUCTION = (
    "render: on_entry\n"
    "attaches_to: [pokes]\n"
    "applies_when:\n"
    "  state.curator_poke_active: true\n"
)


def _diagnostics(root: Path) -> list:
    registry, load_diagnostics = load_fragments(root)
    return load_diagnostics + validate_fragments(registry)


def test_valid_status_instruction_passes_without_section_warning(tmp_path: Path) -> None:
    _write_fragment(
        tmp_path, "status_instruction", "poke_me", _VALID_INSTRUCTION, "Do the thing."
    )
    diagnostics = _diagnostics(tmp_path)
    assert not [d for d in diagnostics if d.severity == "error"]
    assert not [d for d in diagnostics if d.code == "unaccepted_fragment_kind"]


def test_serve_fragment_rejects_compose_only_keys(tmp_path: Path) -> None:
    _write_fragment(
        tmp_path,
        "status_instruction",
        "wrong_time",
        "render: on_entry\nattaches_to: [pokes]\napplies_when:\n  state.merged_main: false\n",
        "Body.",
    )
    codes = [d.code for d in _diagnostics(tmp_path) if d.severity == "error"]
    assert "applies_when_wrong_delivery_time" in codes


def test_compose_fragment_rejects_serve_only_keys(tmp_path: Path) -> None:
    # The propose_active_flag_flip failure class: a bundle-rendered kind
    # gating on a key that exists only at serve time can never fire.
    _write_fragment(
        tmp_path,
        "behavior_rule",
        "dead_gate",
        "applies_when:\n  state.curator_poke_active: true\n",
        "- Never fires.",
    )
    codes = [d.code for d in _diagnostics(tmp_path) if d.severity == "error"]
    assert "applies_when_wrong_delivery_time" in codes


def test_first_serve_is_a_serve_time_key(tmp_path: Path) -> None:
    """``state.first_serve`` is registered, so a ``status_instruction`` gating on
    the session's genuine first serve validates clean — and a compose-time
    fragment reaching for it is the wrong-delivery-time error."""
    from openphysics.skills.composer.state_namespaces import validate_predicate_key

    assert validate_predicate_key("state.first_serve")

    _write_fragment(
        tmp_path,
        "status_instruction",
        "on_first_serve",
        "render: on_entry\nattaches_to: [dispatch_state]\napplies_when:\n"
        "  state.first_serve: true\n",
        "Body.",
    )
    assert not [d for d in _diagnostics(tmp_path) if d.severity == "error"]

    _write_fragment(
        tmp_path,
        "behavior_rule",
        "dead_first_serve_gate",
        "applies_when:\n  state.first_serve: true\n",
        "- Never fires.",
    )
    codes = [d.code for d in _diagnostics(tmp_path) if d.severity == "error"]
    assert "applies_when_wrong_delivery_time" in codes


def test_missing_required_fields_error(tmp_path: Path) -> None:
    _write_fragment(tmp_path, "status_instruction", "bare", "", "Body.")
    codes = {d.code for d in _diagnostics(tmp_path) if d.severity == "error"}
    assert "status_instruction_missing_predicate" in codes
    assert "status_instruction_invalid_render" in codes
    assert "status_instruction_missing_attachment" in codes


def test_unknown_attachment_errors(tmp_path: Path) -> None:
    _write_fragment(
        tmp_path,
        "status_instruction",
        "bad_attach",
        "render: while_active\nattaches_to: [no_such_block]\napplies_when:\n  state.dependency_cycle_active: true\n",
        "Body.",
    )
    codes = [d.code for d in _diagnostics(tmp_path) if d.severity == "error"]
    assert "status_instruction_unknown_attachment" in codes


def test_shipped_instruction_fragments_validate_clean() -> None:
    from openphysics.skills.fragments import (
        FragmentKind,
        load_builtin_fragment_registry,
    )

    registry, load_diagnostics = load_builtin_fragment_registry()
    shipped = registry.ids_for_kind(FragmentKind.STATUS_INSTRUCTION)
    assert set(shipped) == {
        "status_instruction.blocked_or_incomplete_target",
        "status_instruction.cartography_pass",
        "status_instruction.curator_pending_promotion",
        "status_instruction.dependency_cycle",
        "status_instruction.dependency_cycle_split_assistant",
        "status_instruction.first_serve",
        "status_instruction.reopened_target",
        "status_instruction.staffing_choice",
        "status_instruction.system_refresher",
        "status_instruction.system_refresher_orchestrator",
        "status_instruction.stage_narrative_drift",
        "status_instruction.stale_composition_persona",
        "status_instruction.stale_composition_thread_pinned",
        "status_instruction.stale_user_context",
    }
    diagnostics = load_diagnostics + validate_fragments(registry)
    assert not [d for d in diagnostics if d.severity == "error"]


def test_shipped_instruction_bodies_name_skills_the_serve_can_resolve() -> None:
    """A serve-delivered body may name a skill only as ``{{skill:<id>}}``, and
    the serve resolves that against the built-in library on every harness;
    any other token would ship raw."""
    import re

    from openphysics.skills import load_builtin_source_library
    from openphysics.skills.compositor import serve_skill_reference_tokens
    from openphysics.skills.fragments import FragmentKind, load_builtin_fragment_registry

    registry, _ = load_builtin_fragment_registry()
    library = load_builtin_source_library()
    token_re = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_:]*)\s*\}\}")
    for harness in ("claude_code", "codex", "opencode"):
        tokens = serve_skill_reference_tokens(library, harness)
        for fragment_id in registry.ids_for_kind(FragmentKind.STATUS_INSTRUCTION):
            body = registry.get(fragment_id).body
            for name in token_re.findall(body):
                assert name.startswith("skill:") and name in tokens, (
                    f"{fragment_id} names {{{{{name}}}}}, which the serve cannot resolve on {harness}"
                )

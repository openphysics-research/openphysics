"""Codex-native root guidance (AGENTS.md managed block).

Codex ingests AGENTS.md raw at session start (no @-include — source map §1), so
the composed guidance is inlined into <root>/AGENTS.md inside a managed block.
The block refreshes on every compose (content-bearing, strip-and-rewrite),
preserves user prose outside the markers, and stays byte-stable across passes.
"""

from __future__ import annotations

import copy
from pathlib import Path

from openphysics.adapters import check_idempotent, regenerate
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers.codex import CodexAdapter, _render_codex_agents_md
from openphysics.providers.root_guidance import (
    MANAGED_GUIDANCE_HEADER,
    extract_managed_guidance,
    render_managed_guidance,
)


def _staff_with_subagents() -> tuple[list[dict], dict]:
    config = copy.deepcopy(DEFAULT_CONFIG)
    main = [m for m in config["staff"] if m.get("slot") == "main"]
    staff = main + [
        {
            "uid": "sub-calculator",
            "slot": "subagent",
            "enabled": True,
            "roles": ["calculator"],
            "model": None,
            "effort": None,
        }
    ]
    return staff, config["capabilities"]


# --- managed-block writer -------------------------------------------------


def test_managed_block_from_empty_is_idempotent() -> None:
    first = render_managed_guidance("", "# Guidance\n\nbody")
    second = render_managed_guidance(first, "# Guidance\n\nbody")
    assert first == second
    assert MANAGED_GUIDANCE_HEADER in first
    assert extract_managed_guidance(first) == "# Guidance\n\nbody"


def test_managed_block_preserves_user_prose_before_and_after() -> None:
    installed = render_managed_guidance("", "# Body v1")
    existing = "# Notes\n\nkeep above\n\n" + installed.strip() + "\n\n## Tail\nkeep below\n"
    updated = render_managed_guidance(existing, "# Body v2")
    assert "keep above" in updated
    assert "keep below" in updated
    assert "# Body v2" in updated
    assert "# Body v1" not in updated
    # Stable on a second pass with the surrounding prose in place.
    assert updated == render_managed_guidance(updated, "# Body v2")


def test_extract_returns_none_without_block() -> None:
    assert extract_managed_guidance("# Just user content\n") is None


# --- content synthesis ----------------------------------------------------


def test_render_agents_md_carries_the_flat_canon_body() -> None:
    canon = "# OpenPhysics Project\n\nManaged framing.\n"
    body = _render_codex_agents_md(canon)
    assert "# OpenPhysics Project" in body
    assert "Managed framing." in body
    # The globally-inherited root file carries neither a subagent nor a
    # capability directory, and no main-persona pointer.
    assert "Available subagents" not in body
    assert "Capabilities" not in body
    assert "main_agent" not in body


def test_render_agents_md_empty_canon_yields_empty_body() -> None:
    # No canon body (e.g. a fixture library) → thin/empty root file.
    assert _render_codex_agents_md("") == ""


# --- readiness ------------------------------------------------------------


def test_root_guidance_ready_when_installed(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text(
        render_managed_guidance("", "# OpenPhysics Project"), encoding="utf-8"
    )
    adapter = CodexAdapter(codex_home=tmp_path / "home")
    row = adapter._root_guidance_check(tmp_path)
    assert row.status == "ready"


def test_root_guidance_warns_when_missing(tmp_path: Path) -> None:
    adapter = CodexAdapter(codex_home=tmp_path / "home")
    row = adapter._root_guidance_check(tmp_path)
    assert row.status == "warning"
    assert "not installed" in row.message


def test_root_guidance_warns_when_override_shadows(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text(
        render_managed_guidance("", "# OpenPhysics Project"), encoding="utf-8"
    )
    (tmp_path / "AGENTS.override.md").write_text("# override\n", encoding="utf-8")
    adapter = CodexAdapter(codex_home=tmp_path / "home")
    row = adapter._root_guidance_check(tmp_path)
    assert row.status == "warning"
    assert "AGENTS.override.md" in row.message


def test_root_guidance_ready_when_block_matches_staging(tmp_path: Path) -> None:
    """An installed block aligned with the generated staging bundle is ready; the
    staleness probe stays silent when the two match (no false positive)."""
    body = "# OpenPhysics Project\n\nCanon: conserve energy."
    (tmp_path / "AGENTS.md").write_text(
        render_managed_guidance("", body), encoding="utf-8"
    )
    staging = tmp_path / ".openphysics" / "generated" / "codex" / "AGENTS.md"
    staging.parent.mkdir(parents=True, exist_ok=True)
    # The render writes the body (rstrip + trailing newline) to the staging copy.
    staging.write_text(body + "\n", encoding="utf-8")
    adapter = CodexAdapter(codex_home=tmp_path / "home")
    row = adapter._root_guidance_check(tmp_path)
    assert row.status == "ready"


def test_root_guidance_warns_when_block_drifts_from_staging(tmp_path: Path) -> None:
    """An installed block that no longer matches the generated staging bundle — a
    hand edit, or a root write that fell behind a recompose — warns to recompose."""
    (tmp_path / "AGENTS.md").write_text(
        render_managed_guidance("", "# OpenPhysics Project\n\nStale canon."),
        encoding="utf-8",
    )
    staging = tmp_path / ".openphysics" / "generated" / "codex" / "AGENTS.md"
    staging.parent.mkdir(parents=True, exist_ok=True)
    staging.write_text("# OpenPhysics Project\n\nFresh canon.\n", encoding="utf-8")
    adapter = CodexAdapter(codex_home=tmp_path / "home")
    row = adapter._root_guidance_check(tmp_path)
    assert row.status == "warning"
    assert "differs from the generated bundle" in row.message


# --- regen integration: canon reaches the root, idempotently --------------


def test_regenerate_writes_agents_md_with_canon_and_is_idempotent(tmp_path: Path) -> None:
    staff, capabilities = _staff_with_subagents()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))

    root_agents = tmp_path / "AGENTS.md"
    assert root_agents.exists()
    text = root_agents.read_text(encoding="utf-8")
    assert MANAGED_GUIDANCE_HEADER in text
    # The root guidance is the flat authored canon body (1e4c7dc retired the
    # canon blocks and their injection slot).
    assert "# OpenPhysics Project" in text

    staging = tmp_path / ".openphysics" / "generated" / "codex" / "AGENTS.md"
    assert staging.exists()

    # Double-render leaves the root AGENTS.md byte-identical.
    check_idempotent(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))
    assert root_agents.read_text(encoding="utf-8") == text


# --- a root guidance file that is not UTF-8 -------------------------------


_LATIN_1 = "# Règles\n\nUnités SI.\n".encode("latin-1")


def test_a_latin_1_agents_md_is_left_as_it_is_and_the_render_completes(
    tmp_path: Path,
) -> None:
    root_agents = tmp_path / "AGENTS.md"
    root_agents.write_bytes(_LATIN_1)
    staff, capabilities = _staff_with_subagents()

    result = regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))

    assert result.ok
    targets = {target.target_id: target for target in result.per_harness["codex"].targets}
    target = targets["codex.root_guidance"]
    assert target.write_policy == "manual"
    assert target.visibility_status == "unsupported"
    assert target.compatibility_notes[0].startswith(f"{root_agents} could not be written (")
    assert target.compatibility_notes[0].endswith(
        "), so the managed guidance block is not installed."
    )
    assert root_agents.read_bytes() == _LATIN_1
    assert "codex.project_mcp_routing" in targets


def test_a_latin_1_agents_md_is_a_root_guidance_row_of_unknown_status(
    tmp_path: Path,
) -> None:
    (tmp_path / "AGENTS.md").write_bytes(_LATIN_1)
    adapter = CodexAdapter(codex_home=tmp_path / "home")

    rows = {row.id: row for row in adapter.readiness_checks(tmp_path)}

    row = rows["root_guidance"]
    assert row.status == "unknown"
    assert row.message == (
        "AGENTS.md cannot be read as UTF-8, so whether it holds the OpenPhysics "
        "guidance block cannot be told; the next compose leaves it untouched."
    )


def test_a_staging_copy_that_is_not_utf8_is_read_as_absent(tmp_path: Path) -> None:
    body = "# OpenPhysics Project\n\nCanon: conserve energy."
    (tmp_path / "AGENTS.md").write_text(render_managed_guidance("", body), encoding="utf-8")
    staging = tmp_path / ".openphysics" / "generated" / "codex" / "AGENTS.md"
    staging.parent.mkdir(parents=True, exist_ok=True)
    staging.write_bytes(_LATIN_1)
    adapter = CodexAdapter(codex_home=tmp_path / "home")

    row = adapter._root_guidance_check(tmp_path)

    assert row.status == "ready"


def test_a_compose_over_a_staging_copy_that_is_not_utf8_completes(tmp_path: Path) -> None:
    """The staging copy is read as absent: the render writes the block and a
    fresh staging copy rather than failing."""
    staff, capabilities = _staff_with_subagents()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))
    staging = tmp_path / ".openphysics" / "generated" / "codex" / "AGENTS.md"
    staging.write_bytes(_LATIN_1)

    result = regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("codex",))

    assert result.ok
    targets = {target.target_id: target for target in result.per_harness["codex"].targets}
    assert targets["codex.root_guidance"].write_policy != "manual"
    agents = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert extract_managed_guidance(agents).strip() == staging.read_text(encoding="utf-8").strip()

"""OpenCode root guidance: a managed block in the file OpenCode reads.

OpenCode ingests root guidance raw, taking the first of ``AGENTS.md``,
``CLAUDE.md`` it finds and stopping there (``session/instruction.ts:64-68``,
``:122-134`` at the pin). The adapter therefore inlines the composed canon into
a managed block in that file, the Codex pattern verbatim: user prose outside the
markers is preserved, the block is replaced on every recompose, and the same
bytes are staged under ``.openphysics/generated/opencode/`` for inspection.

The placement rule is the part specific to OpenCode: `AGENTS.md` when it exists,
else `CLAUDE.md` when it exists, else a created `AGENTS.md` — so a Claude Code
user's prose keeps being read rather than being shadowed by a file OpenPhysics
created.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

from openphysics.adapters import check_idempotent, regenerate
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers import _retire
from openphysics.providers.opencode.render import (
    ROOT_GUIDANCE_CANDIDATES,
    render_root_guidance,
    root_guidance_target,
)
from openphysics.providers.root_guidance import (
    MANAGED_GUIDANCE_FOOTER,
    MANAGED_GUIDANCE_HEADER,
    extract_managed_guidance,
    render_managed_guidance,
)


def _staff() -> tuple[list[dict], dict]:
    config = copy.deepcopy(DEFAULT_CONFIG)
    staff = [m for m in config["staff"] if m.get("slot") == "main"]
    return staff, config["capabilities"]


def _staging_path(project: Path) -> Path:
    return project / ".openphysics" / "generated" / "opencode" / "root_guidance.md"


def _compose(project: Path):
    staff, capabilities = _staff()
    return regenerate(
        project, staff=staff, capabilities=capabilities, harnesses=("opencode",)
    )


# --- the placement rule ----------------------------------------------------


def test_the_candidates_are_the_files_opencode_reads_in_its_own_order() -> None:
    """OpenCode's ``instructionFiles`` is ``AGENTS.md``, ``CLAUDE.md``, then the
    deprecated ``CONTEXT.md``, and it takes the first name with a match. The
    adapter writes into one of the first two, in that order."""
    assert ROOT_GUIDANCE_CANDIDATES == ("AGENTS.md", "CLAUDE.md")


def test_an_existing_agents_md_is_the_target(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text("# theirs\n", encoding="utf-8")
    assert root_guidance_target(tmp_path) == tmp_path / "AGENTS.md"


def test_an_existing_claude_md_is_the_target_when_no_agents_md_exists(
    tmp_path: Path,
) -> None:
    (tmp_path / "CLAUDE.md").write_text("# theirs\n", encoding="utf-8")
    assert root_guidance_target(tmp_path) == tmp_path / "CLAUDE.md"


def test_agents_md_wins_when_both_exist(tmp_path: Path) -> None:
    """OpenCode stops at AGENTS.md, so CLAUDE.md is not a place the block would
    be read from."""
    (tmp_path / "AGENTS.md").write_text("# theirs\n", encoding="utf-8")
    (tmp_path / "CLAUDE.md").write_text("# also theirs\n", encoding="utf-8")
    assert root_guidance_target(tmp_path) == tmp_path / "AGENTS.md"


def test_agents_md_is_the_target_when_neither_exists(tmp_path: Path) -> None:
    assert root_guidance_target(tmp_path) == tmp_path / "AGENTS.md"


# --- what the compose writes ----------------------------------------------


def test_the_block_lands_in_an_existing_agents_md_beside_user_prose(
    tmp_path: Path,
) -> None:
    (tmp_path / "AGENTS.md").write_text("# mine\n\nuser prose\n", encoding="utf-8")
    (tmp_path / "CLAUDE.md").write_text("# also mine\n", encoding="utf-8")
    result = _compose(tmp_path)

    text = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert MANAGED_GUIDANCE_HEADER in text and MANAGED_GUIDANCE_FOOTER in text
    assert "user prose" in text
    # CLAUDE.md is not read once AGENTS.md exists, so nothing is written there.
    assert (tmp_path / "CLAUDE.md").read_text(encoding="utf-8") == "# also mine\n"

    target = next(
        t
        for t in result.per_harness["opencode"].targets
        if t.artifact_kind == "root_project_instructions"
    )
    assert target.destination == str(tmp_path / "AGENTS.md")
    assert target.visibility_status == "exact"
    assert target.write_policy == "merge"


def test_the_block_lands_in_claude_md_when_only_that_exists(tmp_path: Path) -> None:
    """A Claude Code workspace: OpenPhysics does not create an AGENTS.md that
    would stop OpenCode reading the user's own CLAUDE.md."""
    (tmp_path / "CLAUDE.md").write_text("# mine\n\nAlways cite.\n", encoding="utf-8")
    _compose(tmp_path)

    assert not (tmp_path / "AGENTS.md").exists()
    text = (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")
    assert MANAGED_GUIDANCE_HEADER in text
    assert "Always cite." in text


def test_agents_md_is_created_when_neither_root_file_exists(tmp_path: Path) -> None:
    _compose(tmp_path)

    assert not (tmp_path / "CLAUDE.md").exists()
    text = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert MANAGED_GUIDANCE_HEADER in text
    # A fresh file is seeded with the durable user-owned region, outside the block.
    assert "<!-- USER RULES -->" in text


def test_the_block_is_replaced_and_prose_kept_on_recompose(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text(
        render_managed_guidance("# mine\n\nuser prose\n", "# Stale guidance"),
        encoding="utf-8",
    )
    _compose(tmp_path)

    text = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert "# Stale guidance" not in text
    assert "user prose" in text
    assert text.count(MANAGED_GUIDANCE_HEADER) == 1


def test_the_staging_copy_holds_the_block_body(tmp_path: Path) -> None:
    result = _compose(tmp_path)

    staged = _staging_path(tmp_path).read_text(encoding="utf-8")
    installed = extract_managed_guidance(
        (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    )
    assert installed is not None
    assert installed.strip() == staged.strip()

    staging_target = next(
        t
        for t in result.per_harness["opencode"].targets
        if t.artifact_kind == "root_guidance_staging"
    )
    assert staging_target.destination == str(_staging_path(tmp_path))
    # The staging copy is not a load path, so it claims nothing about delivery.
    assert staging_target.visibility_status == "advisory_only"


def test_the_config_carries_no_instructions_entry(tmp_path: Path) -> None:
    """Delivery is the block; the adapter owns two config keys."""
    _compose(tmp_path)

    config = json.loads(
        (tmp_path / ".opencode" / "opencode.json").read_text(encoding="utf-8")
    )
    assert sorted(config) == ["mcp", "plugin"]


def test_a_stale_generated_file_is_swept(tmp_path: Path) -> None:
    _compose(tmp_path)

    generated = _staging_path(tmp_path).parent
    stale = generated / "from-an-older-compose.md"
    stale.write_text("stale guidance\n", encoding="utf-8")

    _compose(tmp_path)

    assert not stale.exists()
    assert _staging_path(tmp_path).is_file()


def test_render_root_guidance_normalizes_and_stays_empty_when_empty() -> None:
    assert render_root_guidance("  body  ") == "body\n"
    assert render_root_guidance("   \n ") == ""


def test_root_guidance_render_is_idempotent(tmp_path: Path) -> None:
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))
    before = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    check_idempotent(
        tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",)
    )
    assert (tmp_path / "AGENTS.md").read_text(encoding="utf-8") == before


# --- switching in from Codex ----------------------------------------------


def test_a_codex_block_is_retired_then_replaced_by_this_harnesss_own(
    tmp_path: Path,
) -> None:
    """The switch case end to end. Both adapters write between the same markers.
    With no staging copy yet — this project has never composed for OpenCode —
    the retire pass cannot tell the Codex-era block from one of ours, so it
    leaves every guidance block in the file OpenCode reads for the compose
    behind it, which replaces the block in place with ours. The user's prose is
    in neither block and survives both steps."""
    from openphysics.providers.opencode import readiness

    (tmp_path / ".openphysics").mkdir()
    before = render_managed_guidance("# my rules\n\nAlways cite.\n", "codex-era guidance")
    (tmp_path / "AGENTS.md").write_text(before, encoding="utf-8")

    _retire.retire_previous_harness(tmp_path, incoming=_retire.OPENCODE_1)
    assert (tmp_path / "AGENTS.md").read_text(encoding="utf-8") == before

    _compose(tmp_path)
    text = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert MANAGED_GUIDANCE_HEADER in text
    assert "codex-era guidance" not in text
    assert "Always cite." in text

    rows = readiness.readiness_checks(
        tmp_path, provider_name="opencode", env={"HOME": str(tmp_path), "PATH": ""}
    )
    row = next(r for r in rows if r.id == "opencode_root_guidance")
    assert row.status == "ready", row.message
    assert not [r for r in rows if r.id.startswith("opencode_coexistence")]


# --- switching in from Claude Code ----------------------------------------


def _claude_code_compose(project: Path) -> None:
    staff, capabilities = _staff()
    regenerate(
        project, staff=staff, capabilities=capabilities, harnesses=("claude_code",)
    )


def test_a_claude_code_workspace_keeps_its_claude_md_and_gets_our_block_in_it(
    tmp_path: Path,
) -> None:
    """Scenario (d): Claude Code wrote its managed import block into CLAUDE.md
    and no AGENTS.md exists. The switch retires that block and OpenCode's own
    block lands in the same file, so the user's prose keeps being read."""
    from openphysics.providers.claude_code.setup_actions import (
        _OPENPHYSICS_IMPORT_BLOCK_HEADER,
    )
    from openphysics.providers.opencode import readiness

    _claude_code_compose(tmp_path)
    claude_md = tmp_path / "CLAUDE.md"
    assert _OPENPHYSICS_IMPORT_BLOCK_HEADER in claude_md.read_text(encoding="utf-8")
    claude_md.write_text(
        claude_md.read_text(encoding="utf-8") + "\n## My rules\n\nAlways cite.\n",
        encoding="utf-8",
    )

    _retire.retire_previous_harness(tmp_path, incoming=_retire.OPENCODE_1)
    after_retire = claude_md.read_text(encoding="utf-8")
    assert _OPENPHYSICS_IMPORT_BLOCK_HEADER not in after_retire
    assert "Always cite." in after_retire

    _compose(tmp_path)
    text = claude_md.read_text(encoding="utf-8")
    assert not (tmp_path / "AGENTS.md").exists(), "an AGENTS.md would shadow this file"
    assert MANAGED_GUIDANCE_HEADER in text
    assert "Always cite." in text


def test_with_both_root_files_the_block_lands_in_agents_md_and_claude_md_is_retired(
    tmp_path: Path,
) -> None:
    """Scenario (e): both root files exist. OpenCode reads AGENTS.md, so the
    block goes there; the Claude Code block in the now-unread CLAUDE.md is
    retired, and the prose in both files survives."""
    from openphysics.providers.claude_code.setup_actions import (
        _OPENPHYSICS_IMPORT_BLOCK_HEADER,
    )
    from openphysics.providers.opencode import readiness

    _claude_code_compose(tmp_path)
    claude_md = tmp_path / "CLAUDE.md"
    claude_md.write_text(
        claude_md.read_text(encoding="utf-8") + "\n## My rules\n\nAlways cite.\n",
        encoding="utf-8",
    )
    agents_md = tmp_path / "AGENTS.md"
    agents_md.write_text("# hand-authored\n\nPrefer SI units.\n", encoding="utf-8")

    _retire.retire_previous_harness(tmp_path, incoming=_retire.OPENCODE_1)
    _compose(tmp_path)

    agents_text = agents_md.read_text(encoding="utf-8")
    assert MANAGED_GUIDANCE_HEADER in agents_text
    assert "Prefer SI units." in agents_text

    claude_text = claude_md.read_text(encoding="utf-8")
    assert _OPENPHYSICS_IMPORT_BLOCK_HEADER not in claude_text
    assert MANAGED_GUIDANCE_HEADER not in claude_text
    assert "Always cite." in claude_text


# --- authoring mode --------------------------------------------------------


def test_authoring_mode_stages_the_body_and_writes_no_root_file(
    tmp_path: Path,
) -> None:
    """The install checkout is not an OpenCode research workspace: its own
    AGENTS.md and CLAUDE.md belong to whoever works on OpenPhysics. Only the
    staging copy lands, exactly as the Codex adapter behaves."""
    import json

    from openphysics.authoring_mode import MARKER_KIND, MARKER_VERSION, marker_path

    marker = marker_path(tmp_path)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(
        json.dumps({"kind": MARKER_KIND, "version": MARKER_VERSION}), encoding="utf-8"
    )
    (tmp_path / "AGENTS.md").write_text("# the install checkout's own\n", encoding="utf-8")

    result = _compose(tmp_path)

    assert (tmp_path / "AGENTS.md").read_text(encoding="utf-8") == (
        "# the install checkout's own\n"
    )
    target_ids = {t.target_id for t in result.per_harness["opencode"].targets}
    assert "opencode.root_guidance.staging" in target_ids
    assert "opencode.root_guidance" not in target_ids

"""OpenCode-native agents under ``<project>/.opencode/agent/<name>.md``.

Subagents and the main persona are the same kind of file — an agent definition
whose body replaces OpenCode's model-default behavioral prompt and whose frontmatter
carries the role's tool and skill visibility. The name comes from the file path
(so no ``name`` key is written), ``mode`` decides whether the agent is
dispatchable through the ``task`` tool or selectable as the session's primary
agent, and ``permission`` is evaluated **last match wins** over OpenCode's
``"*": allow`` base — which is why the wildcard deny has to come first and the
per-tool allows after it.

The provider-independent ``.openphysics/agents/opencode/<name>.md`` stays the
canonical contract artifact alongside.
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from openphysics.adapters import check_idempotent, regenerate
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers.opencode.render import (
    agent_permission,
    opencode_tool_name,
    render_agent_markdown,
)


def _staff(*, model: str | None = None, effort: str | None = None) -> tuple[list[dict], dict]:
    config = copy.deepcopy(DEFAULT_CONFIG)
    main = [m for m in config["staff"] if m.get("slot") == "main"]
    staff = main + [
        {
            "uid": "sub-calculator",
            "slot": "subagent",
            "enabled": True,
            "roles": ["calculator"],
            "model": model,
            "effort": effort,
        }
    ]
    return staff, config["capabilities"]


def _split_main_staff() -> tuple[list[dict], dict]:
    """Split mains: one main member per must-be-main role."""
    config = copy.deepcopy(DEFAULT_CONFIG)
    staff = [
        {
            "uid": "main-orchestrator",
            "slot": "main",
            "enabled": True,
            "roles": ["orchestrator"],
            "model": None,
            "effort": None,
        },
        {
            "uid": "main-assistant",
            "slot": "main",
            "enabled": True,
            "roles": ["assistant"],
            "model": None,
            "effort": None,
        },
    ]
    return staff, config["capabilities"]


def _frontmatter(project: Path, name: str = "openphysics-calculator") -> dict:
    path = project / ".opencode" / "agent" / f"{name}.md"
    assert path.is_file(), f"expected an agent definition at {path}"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    front, _, _body = text[4:].partition("\n---\n")
    return yaml.safe_load(front)


def _body(project: Path, name: str = "openphysics-calculator") -> str:
    text = (project / ".opencode" / "agent" / f"{name}.md").read_text(encoding="utf-8")
    return text[4:].partition("\n---\n")[2]


# --- discovery location + frontmatter shape -------------------------------


def test_agent_at_discovery_location_with_mode_and_permission(tmp_path: Path) -> None:
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))

    front = _frontmatter(tmp_path)
    assert front["mode"] == "subagent"
    assert front["description"]
    # The agent name is the file stem; writing a `name` key would let the two
    # disagree, since a frontmatter name overrides the path-derived one.
    assert "name" not in front
    assert _body(tmp_path).strip()


def test_permission_denies_the_namespace_before_allowing_composed_tools(
    tmp_path: Path,
) -> None:
    """Last-match-wins: the wildcard deny must precede the allows, and the
    allows must be exactly this role's composed tool list, in order."""
    from openphysics.skills import SkillCompositor, load_builtin_source_library
    from openphysics.skills.composer import known_tool_ids

    staff, capabilities = _staff()
    library = load_builtin_source_library()
    composition = SkillCompositor(library, known_tool_ids=known_tool_ids()).compose(
        staff, capabilities
    )
    bundle = next(
        b
        for b in composition.bundles
        if getattr(b, "member_name", None) == "openphysics-calculator"
    )

    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))
    permission = _frontmatter(tmp_path)["permission"]

    keys = [key for key in permission if key != "skill"]
    assert keys[0] == "openphysics_*"
    assert permission["openphysics_*"] == "deny"
    assert keys[1:] == [opencode_tool_name(t) for t in bundle.composed_tool_ids]
    assert set(permission[key] for key in keys[1:]) == {"allow"}


def test_surfaced_tool_names_are_opencodes_form_not_the_claude_one(
    tmp_path: Path,
) -> None:
    """OpenCode names an MCP tool ``<server>_<tool>`` with the unsafe characters
    replaced, so ``comm.get_brief`` is ``openphysics_comm_get_brief`` — not the
    ``mcp__openphysics__…`` form the other two harnesses match on."""
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))
    permission = _frontmatter(tmp_path)["permission"]

    assert "openphysics_comm_get_brief" in permission
    assert not any(key.startswith("mcp__") for key in permission)
    # A dotted capability id flattens the same way.
    assert "openphysics_cap_mathematica_evaluate" in permission


def test_rewrite_wire_names_maps_only_this_servers_spelling() -> None:
    """The rewrite is mechanical over the two templates: total for openphysics
    tools (present or future), idempotent, and inert for other servers."""
    from openphysics.providers._attribution import rewrite_wire_names_for_opencode

    text = (
        "call mcp__openphysics__comm_get_brief then "
        "mcp__openphysics__workflow_get_status; mcp__other__tool stays."
    )
    once = rewrite_wire_names_for_opencode(text)
    assert once == (
        "call openphysics_comm_get_brief then "
        "openphysics_workflow_get_status; mcp__other__tool stays."
    )
    assert rewrite_wire_names_for_opencode(once) == once


def test_the_body_teaches_opencodes_wire_spelling_not_claude_codes(
    tmp_path: Path,
) -> None:
    """The startup fragments teach the flattened tool name; composed text
    carries the `mcp__openphysics__<tool>` spelling, which OpenCode does not
    expose — the render rewrites it to `openphysics_<tool>` everywhere."""
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))
    body = _body(tmp_path)

    assert "mcp__openphysics__" not in body
    assert "openphysics_comm_get_brief" in body


def test_body_matches_the_provider_independent_artifact(tmp_path: Path) -> None:
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))

    canonical = (
        tmp_path / ".openphysics" / "agents" / "opencode" / "openphysics-calculator.md"
    ).read_text(encoding="utf-8")
    assert _body(tmp_path).strip() == canonical.strip()


# --- model / effort --------------------------------------------------------


def test_model_is_written_verbatim(tmp_path: Path) -> None:
    """OpenCode accepts any provider/model string and reports an invalid one
    itself, so the staffing value is not translated on the way in."""
    staff, capabilities = _staff(model="openrouter/openai/gpt-5.6-luna")
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))
    assert _frontmatter(tmp_path)["model"] == "openrouter/openai/gpt-5.6-luna"


def test_model_omitted_when_unset_and_effort_never_rendered(tmp_path: Path) -> None:
    staff, capabilities = _staff(model=None, effort="high")
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))
    front = _frontmatter(tmp_path)
    assert "model" not in front
    # Effort would have to become a per-model `variant`; nothing is rendered, so
    # nothing may silently claim to carry it.
    assert "effort" not in front
    assert "variant" not in front


# --- the main persona as a primary agent ----------------------------------


def test_main_persona_is_a_primary_agent_beside_the_skill_copies(
    tmp_path: Path,
) -> None:
    """``mode: primary`` is what makes the persona selectable: ``opencode run
    --agent`` on a subagent-mode agent falls back to the default agent. The
    skill copies land beside it."""
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))

    front = _frontmatter(tmp_path, "openphysics-main")
    assert front["mode"] == "primary"
    assert front["permission"]["openphysics_*"] == "deny"
    # The retired harness-neutral persona artifact is gone.
    assert not list(
        (tmp_path / ".openphysics" / "generated").glob("main_agent*.md")
    )
    # The persona renders as skills under the stems the compositor assigned,
    # never under the primary agent's own name.
    skills = tmp_path / ".opencode" / "skill"
    assert (skills / "openphysics-orchestrator" / "SKILL.md").is_file()
    assert not (skills / "openphysics-main").exists()


def test_split_mains_get_one_primary_agent_each(tmp_path: Path) -> None:
    """Two composed main personas cannot share one file name."""
    staff, capabilities = _split_main_staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))

    agents = {p.name for p in (tmp_path / ".opencode" / "agent").glob("openphysics-main*.md")}
    assert agents == {"openphysics-main-orchestrator.md", "openphysics-main-assistant.md"}
    for name in ("openphysics-main-orchestrator", "openphysics-main-assistant"):
        assert _frontmatter(tmp_path, name)["mode"] == "primary"


# --- reader-set curation (the guide subtraction) --------------------------


def test_agents_deny_the_guides_outside_their_reader_sets(tmp_path: Path) -> None:
    """Reduce-only: every OpenPhysics guide whose declared readers exclude this
    role is denied, no guide is ever enabled, and no foreign name is touched."""
    config = copy.deepcopy(DEFAULT_CONFIG)
    staff = [m for m in config["staff"] if m.get("slot") == "main"] + [
        {
            "uid": "sub-coder",
            "slot": "subagent",
            "enabled": True,
            "roles": ["coder"],
            "model": None,
            "effort": None,
        }
    ]
    regenerate(
        tmp_path, staff=staff, capabilities=config["capabilities"], harnesses=("opencode",)
    )

    denied = _frontmatter(tmp_path, "openphysics-coder")["permission"]["skill"]
    # The coder reads the compute guides plus raise_flag; the rest of ours are
    # subtracted.
    assert "openphysics-performance" not in denied
    assert "openphysics-raise-flag" not in denied
    assert denied["openphysics-wizard"] == "deny"
    assert denied["openphysics-strategic-planning"] == "deny"
    # The main persona skills carry the main roles as their reader set, so a
    # subagent is denied them the same way — the merged joint-AO persona under
    # all three of its stems.
    assert denied["openphysics-assistant"] == "deny"
    assert denied["openphysics-orchestrator"] == "deny"
    assert denied["openphysics"] == "deny"
    # Reduce-only, and only our namespace is ever named.
    assert set(denied.values()) == {"deny"}
    assert all(stem == "openphysics" or stem.startswith("openphysics-") for stem in denied)


def test_the_subtraction_is_computed_on_the_main_role_set_too(tmp_path: Path) -> None:
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))

    denied = _frontmatter(tmp_path, "openphysics-main")["permission"]["skill"]
    # The joint Assistant/Orchestrator main reads its own persona skills, the
    # wizard, and the derivation-walkthrough guide; the compute guides, whose
    # readers are the calculator/coder family, are not its to read.
    assert "openphysics" not in denied
    assert "openphysics-assistant" not in denied
    assert "openphysics-orchestrator" not in denied
    assert "openphysics-derivation-walkthrough" not in denied
    assert "openphysics-raise-flag" not in denied
    assert denied["openphysics-performance"] == "deny"
    assert denied["openphysics-wl-package"] == "deny"


def test_a_guide_with_no_declared_readers_is_never_subtracted(tmp_path: Path) -> None:
    """Only guides that declare readers subtract, so an unrestricted guide stays
    visible to every agent."""
    from types import SimpleNamespace

    from openphysics.providers._pointers import non_reader_guide_stems

    bundles = [
        SimpleNamespace(bundle_kind="guide_standalone", guide_id="open", readers=()),
        SimpleNamespace(
            bundle_kind="guide_standalone", guide_id="scoped", readers=("writer",)
        ),
    ]
    assert non_reader_guide_stems(bundles, {"coder"}) == ["openphysics-scoped"]
    assert non_reader_guide_stems(bundles, {"writer"}) == []


def test_the_subtraction_carries_the_main_persona_stems(tmp_path: Path) -> None:
    """The consolidated helper keeps the main-slot inclusion: a persona skill
    carries the main roles as its reader set, so it subtracts for a subagent
    exactly as a guide does."""
    from types import SimpleNamespace

    from openphysics.providers._pointers import non_reader_guide_stems

    bundles = [
        SimpleNamespace(
            bundle_kind="staff",
            member_slot="main",
            readers=("orchestrator", "assistant"),
            main_skill_stems=(
                ("openphysics-orchestrator", "d"),
                ("openphysics-assistant", "d"),
                ("openphysics", "d"),
            ),
        ),
        SimpleNamespace(bundle_kind="guide_standalone", guide_id="open", readers=()),
    ]
    assert non_reader_guide_stems(bundles, {"coder"}) == [
        "openphysics",
        "openphysics-assistant",
        "openphysics-orchestrator",
    ]
    assert non_reader_guide_stems(bundles, {"assistant"}) == []


# --- unit: the renderers ---------------------------------------------------


def test_permission_map_is_ordered_and_quotes_the_glob_key() -> None:
    rendered = render_agent_markdown(
        description="d",
        mode="subagent",
        body="body",
        permission=agent_permission(("comm.get_brief",), ["openphysics-wizard"]),
    )
    front = yaml.safe_load(rendered[4:].partition("\n---\n")[0])
    assert list(front["permission"]) == [
        "openphysics_*",
        "openphysics_comm_get_brief",
        "skill",
    ]
    # A bare `openphysics_*` would still parse, but quoting keeps the glob out
    # of YAML's indicator space for good.
    assert '"openphysics_*": deny' in rendered


# Values a role's `delegation_summary` or a staffing `model` can plausibly hold,
# each of which a naive emitter renders as something other than the string that
# went in. The leading-indicator group is the dangerous one: OpenCode's loader
# fails to parse the block, retries, is served the failure from gray-matter's
# cache, and registers the agent with *no* frontmatter at all — no permission
# ruleset, no mode — rather than reporting anything.
_ADVERSARIAL_SCALARS = (
    "`calculator-critic` reviews the numeric work.",  # leading backtick
    "!tag",
    "%directive",
    "@reserved",
    "|block",
    ">fold",
    "? question",
    "- leading item",
    "*anchor",
    "&anchor",
    "[list]",
    "{map}",
    '"dquoted"',
    "'squoted'",
    "#hash",
    ",comma",
    ":colon",
    "yes",
    "no",
    "true",
    "null",
    "~",
    "123",
    "1.5",
    "0x1F",
    "1e3",
    "2026-09-02",
    "first line\nmode: subagent\n",  # a raw break would end the entry mid-string
    "trailing space ",
    " leading space",
    "a: b",
    "tab\there",
    # A one-line YAML block literal keeps exactly one trailing newline, which an
    # allowlist anchored on `$` rather than `\Z` admits: the newline is lost, and
    # a magic word comes back as a bool or a null.
    "Delegate when needed\n",
    "true\n",
    "null\n",
    "off\n",
    "123\n",
    "safe text\r\n",
    'Use for: "hard" cases — see #3, {a,b} \\ [c]',
)


@pytest.mark.parametrize("value", _ADVERSARIAL_SCALARS)
def test_an_adversarial_description_or_model_round_trips_as_a_string(value: str) -> None:
    """Every frontmatter scalar must read back as the exact string written.

    Asserting the *type* as well as the value is the point: a bare `yes` or
    `123` parses without error, as a bool or an int, and fails the harness's
    string schema — which drops the agent as silently as a parse failure does.
    """
    rendered = render_agent_markdown(
        description=value, mode="primary", body="BODY", model=value
    )
    front = yaml.safe_load(rendered[4:].partition("\n---\n")[0])
    assert isinstance(front["description"], str) and front["description"] == value
    assert isinstance(front["model"], str) and front["model"] == value
    # The keys the value could otherwise have swallowed are still there.
    assert front["mode"] == "primary"
    assert rendered.rstrip().endswith("BODY")


@pytest.mark.parametrize("value", _ADVERSARIAL_SCALARS)
def test_an_adversarial_scalar_never_costs_the_permission_ruleset(value: str) -> None:
    """The failure this guards is not a mangled description — it is the whole
    block being discarded, which takes D13's denies and D4's skill denies with
    it and leaves the harness's own permissive base standing."""
    rendered = render_agent_markdown(
        description=value,
        mode="subagent",
        body="BODY",
        permission=agent_permission(("comm.get_brief",), ["openphysics-wizard"]),
        model=value,
    )
    front = yaml.safe_load(rendered[4:].partition("\n---\n")[0])
    assert front["permission"]["openphysics_*"] == "deny"
    assert front["permission"]["openphysics_comm_get_brief"] == "allow"
    assert front["permission"]["skill"]["openphysics-wizard"] == "deny"


def test_ordinary_descriptions_stay_unquoted() -> None:
    """The quoter is an allowlist, not a blanket quote: a plain summary reads
    plainly on disk, which is what keeps the rendered files reviewable."""
    rendered = render_agent_markdown(
        description="Delegate when a bounded derivation is needed",
        mode="subagent",
        body="BODY",
        model="openrouter/openai/gpt-5.6-luna",
    )
    assert "description: Delegate when a bounded derivation is needed\n" in rendered
    assert "model: openrouter/openai/gpt-5.6-luna\n" in rendered


# --- the agent set, stale cleanup, idempotence ----------------------------


def test_only_staff_bundles_become_agent_definitions(tmp_path: Path) -> None:
    from openphysics.skills import SkillCompositor, load_builtin_source_library
    from openphysics.skills.composer import known_tool_ids

    staff, capabilities = _staff()
    composition = SkillCompositor(
        load_builtin_source_library(), known_tool_ids=known_tool_ids()
    ).compose(staff, capabilities)
    expected = {
        f"{b.member_name}.md"
        for b in composition.bundles
        if getattr(b, "member_slot", None) == "subagent"
    } | {"openphysics-main.md"}
    assert "openphysics-calculator.md" in expected  # sanity on the fixture

    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))
    assert {p.name for p in (tmp_path / ".opencode" / "agent").glob("*.md")} == expected


def test_stale_agents_are_swept_and_user_agents_are_preserved(tmp_path: Path) -> None:
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))

    agents_dir = tmp_path / ".opencode" / "agent"
    (agents_dir / "openphysics-ghost.md").write_text("stale\n", encoding="utf-8")
    (agents_dir / "my-own-agent.md").write_text("mine\n", encoding="utf-8")

    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))

    assert not (agents_dir / "openphysics-ghost.md").exists()
    assert (agents_dir / "my-own-agent.md").exists()
    assert (agents_dir / "openphysics-calculator.md").is_file()


def test_agent_render_is_idempotent(tmp_path: Path) -> None:
    staff, capabilities = _staff(model="openrouter/openai/gpt-5.6-luna")
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))
    path = tmp_path / ".opencode" / "agent" / "openphysics-calculator.md"
    before = path.read_text(encoding="utf-8")
    check_idempotent(
        tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",)
    )
    assert path.read_text(encoding="utf-8") == before

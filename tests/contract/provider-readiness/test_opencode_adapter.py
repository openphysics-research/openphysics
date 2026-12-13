"""Contract tests for the OpenCode provider adapter.

Three things this pins:

- the class **instantiates** — every abstract method of ``ProviderAdapter`` has
  a body, including the six whose implementations live in sibling modules, so
  the adapter can be registered and constructed while those modules are still
  being filled in;
- the declared capability surface, which drives the composition diagnostic and
  the staffing UI;
- the per-bundle instruction-visibility ratings and the five role-scoped
  visibility dimensions, which have no ``ProviderCapabilities`` fields and are
  reported here (`portability.md` §"Role-Scoped Visibility Dimensions").
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from openphysics.adapters import regenerate
from openphysics.project import DEFAULT_CONFIG
from openphysics.providers.base import ProviderAdapter
from openphysics.providers.opencode import OpenCodeAdapter
from openphysics.providers.opencode_paths import OpenCodePaths
from openphysics.providers.registry import provider_adapter_classes, provider_names


def _staff() -> tuple[list[dict], dict]:
    config = copy.deepcopy(DEFAULT_CONFIG)
    staff = [m for m in config["staff"] if m.get("slot") == "main"] + [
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


class _Vis:
    def __init__(self, bundle_id: str, member_slot: str | None) -> None:
        self.bundle_id = bundle_id
        self.member_slot = member_slot


# --- registration and instantiation ---------------------------------------


def test_adapter_is_registered_under_its_provider_name() -> None:
    assert "opencode" in provider_names()
    assert provider_adapter_classes()["opencode"] is OpenCodeAdapter


def test_adapter_instantiates_with_every_abstract_method_implemented() -> None:
    """The class must be constructible even while sibling modules are stubs.

    ``ProviderAdapter`` declares seven abstract methods; a class missing any one
    of them raises ``TypeError`` at construction, which would take the daemon's
    adapter factory down for every OpenCode project.
    """
    adapter = OpenCodeAdapter()
    assert isinstance(adapter, ProviderAdapter)
    for name in sorted(ProviderAdapter.__abstractmethods__):
        assert getattr(type(adapter), name) is not getattr(ProviderAdapter, name), (
            f"{name} is not overridden; the class would be abstract."
        )


def test_adapter_accepts_the_logger_keyword_the_daemon_factory_passes() -> None:
    assert OpenCodeAdapter(logger=None).logger is None


# --- capabilities ----------------------------------------------------------


def test_capabilities_declare_the_harness_surface() -> None:
    caps = OpenCodeAdapter().capabilities()
    assert caps.skills == "exact"
    assert caps.native_delegation == "exact"
    # `task` calls issued in one assistant step run concurrently, with the
    # experimental flag unset; the flag gates only the detached `background`
    # parameter. The firing diagnostic reads this field.
    assert caps.parallel_dispatch is True
    assert caps.context_policies == {
        "fresh": "exact",
        "inherit_minimal": "approximate",
        "inherit_full": "unsupported",
        "resume_existing": "advisory_only",
    }
    # OpenCode accepts any provider/model string and validates it itself, so
    # there is no catalog to offer and effort is not rendered at all.
    assert caps.model_candidates == []
    assert caps.effort_candidates == []


def test_transcript_observation_status_tracks_the_reader_module() -> None:
    """The declared status is the one the reader module publishes.

    Keeping it beside the implementation is what stops ``capabilities()``
    claiming observation the reader does not yet do.
    """
    from openphysics.providers.opencode import transcripts

    capabilities = OpenCodeAdapter().capabilities()
    assert capabilities.transcript_observation == transcripts.OBSERVATION_STATUS
    # The prose beside the grade comes from the same module, so a note cannot
    # go on describing a reader that has since changed.
    assert transcripts.OBSERVATION_NOTE in capabilities.notes


def test_inherit_full_degrades_rather_than_failing() -> None:
    """No fork primitive, so the richest inherit policy degrades down the ladder."""
    resolved = OpenCodeAdapter().resolve_context_policy("inherit_full")
    assert resolved["status"] == "unsupported"
    assert resolved["effective"] == "inherit_minimal"
    assert resolved["notes"]


def test_skill_command_prefix_is_the_slash_opencode_registers() -> None:
    """OpenCode registers every discovered skill as a same-named slash command.

    The rendered skill's frontmatter ``name`` is its directory stem, and the
    command takes that name, so ``/openphysics-<stem>`` is what a human types —
    for skills OpenPhysics never writes a command file for.
    """
    assert OpenCodeAdapter.skill_command_prefix == "/"


def test_no_command_files_are_rendered(tmp_path: Path) -> None:
    """OpenCode's own registration is the slash command, so the adapter writes
    none: a command file carrying a skill's name would shadow it
    (``command/index.ts`` skips a skill whose name a command already holds)."""
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))
    assert not (tmp_path / ".opencode" / "command").exists()
    assert not (tmp_path / ".opencode" / "commands").exists()


# --- instruction visibility ------------------------------------------------


@pytest.mark.parametrize(
    "bundle_id,slot",
    [
        ("staff.calculator", "subagent"),
        ("staff.orchestrator", "main"),
        ("capability.mathematica", None),
        ("guide.openphysics", None),
    ],
)
def test_every_bundle_kind_is_delivered_exactly(bundle_id: str, slot: str | None) -> None:
    """Each bundle reaches OpenCode through a surface it scopes per agent."""
    result = OpenCodeAdapter().resolve_instruction_visibility(_Vis(bundle_id, slot))
    assert result["status"] == "exact"
    assert result["bundle_id"] == bundle_id
    assert result["notes"]


def test_unknown_bundle_namespace_is_approximate() -> None:
    result = OpenCodeAdapter().resolve_instruction_visibility(_Vis("mystery.thing", None))
    assert result["status"] == "approximate"


def test_visibility_resolution_reports_the_five_dimensions() -> None:
    """The five role-scoped dimensions have no capability fields; this is where
    an adapter reports them."""
    expected = {
        "role_scoped_instruction_visibility",
        "role_scoped_skill_preload",
        "role_scoped_tool_visibility",
        "role_scoped_agent_definition",
        "main_thread_role_scoping",
    }
    adapter = OpenCodeAdapter()
    for bundle_id, slot in (
        ("staff.calculator", "subagent"),
        ("staff.orchestrator", "main"),
        ("capability.mathematica", None),
    ):
        resolved = adapter.resolve_instruction_visibility(_Vis(bundle_id, slot))
        dimensions = resolved["dimensions"]
        assert set(dimensions) == expected
        # One agent definition carries the prompt, the tool permissions, the
        # skill denies, and (in `mode: primary`) the main thread's own scoping,
        # so the five do not separate on this harness.
        assert set(dimensions.values()) == {resolved["status"]} == {"exact"}

    unknown = adapter.resolve_instruction_visibility(_Vis("mystery.thing", None))
    assert set(unknown["dimensions"].values()) == {"approximate"}


# --- model / effort --------------------------------------------------------


def test_model_is_exact_for_every_slot_and_effort_is_unsupported() -> None:
    resolution = OpenCodeAdapter().resolve_model_effort(
        [
            {"uid": "main-1", "slot": "main", "roles": ["orchestrator"], "model": None, "effort": None},
            {
                "uid": "sub-1",
                "slot": "subagent",
                "roles": ["calculator"],
                "model": "openrouter/openai/gpt-5.6-luna",
                "effort": "high",
            },
        ]
    )
    assert resolution["main-1"]["model"]["status"] == "exact"
    assert resolution["sub-1"]["model"]["status"] == "exact"
    assert resolution["sub-1"]["model"]["requested"] == "openrouter/openai/gpt-5.6-luna"
    # Effort would need OpenCode's per-model `variant`, which is not rendered.
    assert resolution["sub-1"]["effort"]["status"] == "unsupported"


# --- render targets --------------------------------------------------------


def test_render_targets_cover_every_intent(tmp_path: Path) -> None:
    staff, capabilities = _staff()
    result = regenerate(
        tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",)
    )
    assert result.ok
    targets = result.per_harness["opencode"].targets
    kinds = {t.artifact_kind for t in targets}
    assert {
        "main_agent_persona",
        "custom_agent_definition",
        "skill_file",
        "root_project_instructions",
        "harness_mcp_routing",
        "per_harness_adapter_dir",
    } <= kinds

    by_id = {t.target_id: t for t in targets}
    config_target = by_id["opencode.project_config"]
    assert config_target.write_policy == "merge"
    assert config_target.destination.endswith(".opencode/opencode.json")

    guidance = by_id["opencode.root_guidance"]
    assert guidance.visibility_status == "exact"
    assert guidance.write_policy == "merge"
    assert guidance.destination.endswith("/AGENTS.md")

    staging = by_id["opencode.root_guidance.staging"]
    # Inspectable, not a load path, so it claims nothing about delivery.
    assert staging.visibility_status == "advisory_only"
    assert ".openphysics/generated/opencode/" in staging.destination


def test_render_touches_only_the_root_file_opencode_reads(tmp_path: Path) -> None:
    """The block goes in the first of AGENTS.md, CLAUDE.md that exists — the one
    OpenCode reads — and the other root file is left alone."""
    from openphysics.providers.root_guidance import MANAGED_GUIDANCE_HEADER

    (tmp_path / "CLAUDE.md").write_text("# theirs\n", encoding="utf-8")
    staff, capabilities = _staff()
    regenerate(tmp_path, staff=staff, capabilities=capabilities, harnesses=("opencode",))

    assert not (tmp_path / "AGENTS.md").exists()
    text = (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")
    assert MANAGED_GUIDANCE_HEADER in text
    assert "# theirs" in text


# --- hooks, readiness, setup, transcripts ---------------------------------


def test_hook_firing_surface_is_trusted(tmp_path: Path) -> None:
    """OpenCode applies no approval gate to a plugin, so there is no second
    state to be in once the entry is registered."""
    surface = OpenCodeAdapter().hook_firing_surface(tmp_path)
    assert surface is not None
    assert surface.trust == "trusted"
    assert surface.not_firing_message and surface.not_firing_remedy


def test_readiness_rows_are_well_formed(tmp_path: Path) -> None:
    rows = OpenCodeAdapter().readiness_checks(tmp_path)
    assert rows
    for row in rows:
        assert row.id and row.label and row.message
        assert row.status in {"ready", "warning", "blocking", "unknown"}
        assert row.severity in {"info", "warning", "error"}


def test_setup_actions_are_provider_qualified_and_confirmation_gated(tmp_path: Path) -> None:
    """Every offered action is addressable as ``opencode.<key>`` and asks for
    confirmation before it runs. Retiring the previous harness's artifacts is
    not offered on its own: configure runs it first."""
    actions = OpenCodeAdapter().setup_actions()
    assert {action.id for action in actions} == {
        "opencode.configure",
        "opencode.dismiss_coexistence_findings",
    }
    for action in actions:
        assert action.provider == "opencode"
        assert action.label
        assert action.requires_confirmation is True


def test_configure_alone_runs_at_project_initialization() -> None:
    """Configure is the one init runs — and a provider switch runs the same:
    it retires the previous harness's OpenPhysics artifacts, then wires the
    incoming harness over a workspace no longer carrying them. Dismissing the
    coexistence findings hides rows nobody has read — an answer about a
    workspace init has not looked at."""
    assert OpenCodeAdapter().initial_setup_action_ids() == ("opencode.configure",)


def test_a_setup_action_runs_against_the_paths_the_adapter_observes(
    tmp_path: Path, monkeypatch
) -> None:
    """A setup action reads OpenCode's roots through the adapter's own resolved
    paths, as its readiness rows do. Injected paths whose home carries a Claude
    Code skill tree must be the home the sweep classifies, not a second
    resolution off the live environment."""
    from openphysics.providers.opencode_paths import resolve_opencode_paths

    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    observed_home = tmp_path / "observed-home"
    skill = observed_home / ".claude" / "skills" / "someone-elses"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: someone-elses\ndescription: theirs.\n---\n\nbody\n",
        encoding="utf-8",
    )
    # The environment a second resolution would read: a different, empty home.
    monkeypatch.setenv("HOME", str(tmp_path / "ambient-home"))
    (tmp_path / "ambient-home").mkdir()

    adapter = OpenCodeAdapter(
        resolve_opencode_paths(
            env={"HOME": str(observed_home), "PATH": ""}, database=":memory:"
        )
    )
    adapter.run_setup_action("dismiss_coexistence_findings", root)

    record = json.loads(
        (root / ".openphysics" / "coexistence_dismissals.json").read_text(
            encoding="utf-8"
        )
    )
    assert "opencode_coexistence_claude_user_skills" in record["opencode"]


def test_only_the_action_that_reads_the_paths_pays_for_the_database_probe(
    tmp_path: Path, monkeypatch
) -> None:
    """Resolving the paths asks the binary ``db path``, which opens — and on an
    install that has never run OpenCode, creates — its database. Only the
    dismiss action reads them, and configure is what project initialization
    runs unattended, so a bare configure must not reach the binary at all."""
    from openphysics.providers.opencode import probe as probe_module

    root = tmp_path / "project"
    (root / ".openphysics").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.setattr(
        probe_module, "find_opencode_executable", lambda env=None: "/nowhere/opencode"
    )
    calls: list[tuple[str, ...]] = []

    def counting_runner(args, *, executable, timeout=0.0):
        calls.append(tuple(args))
        return probe_module.ProbeResult(
            args=tuple(args),
            returncode=0,
            stdout=str(tmp_path / "opencode.db"),
            stderr="",
            timed_out=False,
        )

    OpenCodeAdapter(probe_runner=counting_runner).run_setup_action("configure", root)
    assert calls == [], "configure resolved paths it never reads"

    OpenCodeAdapter(probe_runner=counting_runner).run_setup_action(
        "dismiss_coexistence_findings", root
    )
    assert calls == [probe_module.DATABASE_PATH_ARGS], (
        "the dismiss action must classify against the paths this adapter observes"
    )


def test_an_unknown_setup_action_id_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        OpenCodeAdapter().run_setup_action("not_an_action", tmp_path)


def test_transcript_discovery_without_a_database_is_empty_and_incomplete(
    tmp_path: Path,
) -> None:
    """An empty pass must not be authoritative: ``complete=False`` keeps the
    watcher from retiring sources it never looked at, and the one classification
    names the path that was checked so a database resolved on the wrong
    installation channel is visible rather than silent."""
    adapter = OpenCodeAdapter(
        opencode_paths=OpenCodePaths(
            home=tmp_path,
            data=tmp_path / "data",
            config=tmp_path / "config",
            database=tmp_path / "data" / "opencode.db",
        )
    )
    discovery = adapter.discover_transcripts(tmp_path)
    assert discovery.sources == []
    assert discovery.complete is False
    assert [
        (row.source_id, row.membership_reason, row.path)
        for row in discovery.classifications
    ] == [("opencode:database", "database_missing", tmp_path / "data" / "opencode.db")]


def test_change_attribution_claims_nothing() -> None:
    rows = [{"change_id": "c1"}, {"id": "c2"}]
    results = OpenCodeAdapter().match_change_attribution(rows, [])
    assert [r.change_id for r in results] == ["c1", "c2"]
    assert {r.status for r in results} == {"unattributed"}

"""What the agents and the person are told of Critic review off, where they read it.

The Curator's and the Editor's bundles are composed here: no golden holds
either. The guides and the Orchestrator's situation are held by the goldens as
well; the tool descriptions and the status strings are read off their
producers.
"""

from __future__ import annotations

from pathlib import Path

from openphysics.mcp import graph_tools, setting_tools
from openphysics.mcp.registry import collect_registry
from openphysics.service import BackendService
from openphysics.skills import (
    ComposeState,
    compose_instruction_bundles,
    load_builtin_source_library,
)


def _entry(uid: str, slot: str, roles: list[str]) -> dict:
    return {"uid": uid, "slot": slot, "enabled": True, "roles": roles,
            "model": None, "effort": None}


def _bundles() -> dict[tuple[str, ...], object]:
    library = load_builtin_source_library()
    staff = [
        _entry("main-o", "main", ["orchestrator"]),
        _entry("main-a", "main", ["assistant"]),
        _entry("sub-curator", "subagent", ["curator"]),
        _entry("sub-editor", "subagent", ["editor"]),
        _entry("sub-calculator", "subagent", ["calculator"]),
    ]
    capabilities = {
        c.capability_id: {"enabled": True} for c in library.list_capability_metadata()
    }
    result = compose_instruction_bundles(
        library,
        staff,
        capabilities,
        compose_state=ComposeState(
            state={"state.merged_main": False, "state.harness": "claude_code"}
        ),
    )
    assert not [d for d in result.diagnostics if d.severity == "error"]
    return {
        tuple(bundle.roles): bundle
        for bundle in result.bundles
        if bundle.bundle_kind == "staff"
    }


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_the_curator_curates_what_the_queue_tags() -> None:
    curator = _bundles()[("curator",)]
    assert (
        "Curate only prenodes whose target is `completed` and which the queue tags "
        "`[APPROVED]` (Critic-APPROVED) or `[REVIEW OFF]` (Critic review is off and "
        "no Critic has judged its current content)."
    ) in _flat(curator.body)
    assert any(
        "leave a Critic-APPROVED or `[REVIEW OFF]` prenode on a `completed` target"
        in mode
        for mode in curator.report_checklist["failure_modes"]
    )


def test_the_orchestrator_dispatches_the_curator_for_prenodes_to_curate() -> None:
    orchestrator = _bundles()[("orchestrator",)]
    assert (
        "A target completed with prenodes to curate; dispatch the Curator."
        in _flat(orchestrator.body)
    )


def test_the_editor_assembles_the_sections_its_brief_names() -> None:
    editor = _bundles()[("editor",)]
    assert (
        "Read the sections named in your brief (the Critic-approved ones; with "
        "Critic review off, as the Writer left them)"
    ) in _flat(editor.body)
    assert any(
        "from sections other than the ones your brief names (the Critic-approved "
        "ones; with Critic review off, the sections as the Writer left them), or "
        "leave" in mode
        for mode in editor.report_checklist["failure_modes"]
    )


def test_the_curators_summaries_name_curatable_prenodes() -> None:
    curator = load_builtin_source_library().get_role_metadata("curator")
    assert curator.role_summary == (
        "Promotes the queue's curatable prenodes into provisional graph nodes."
    )
    assert curator.delegation_summary == (
        "Delegate when curatable prenodes are waiting in the queue to be written "
        "into the graph as provisional nodes."
    )


def test_the_tool_descriptions() -> None:
    queue, _ = collect_registry([graph_tools])["graph.get_prenode_queue"]
    assert (
        "A verdict cast before a change reads as lapsed and awaits a fresh one. "
        "While Critic review is off (workflow.max_rounds is 0) an entry of its "
        "target's current revision with no verdict standing at its current "
        "content is tagged [REVIEW OFF]: no verdict is needed to curate it. "
        "include_resolved=true appends resolved entries."
    ) in queue.description
    set_config, _ = collect_registry([setting_tools])["setting.set_config"]
    assert (
        "workflow.flag_repair_mode, workflow.max_rounds, workflow.verdict_threshold "
        "and every integration.* setting always stage."
    ) in set_config.description


def test_the_poke_reason_and_the_block_summary_count_what_awaits_curation(
    project_root: Path,
) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    config = service.store.load_config()
    config["curator"] = {"poke_when_approved_prenodes_exceeds": 1}
    pokes = service._smart_stat_pokes(
        config=config, prenode_state={"approved_pending_curation": 3}
    )
    assert pokes["curator"]["reason"] == (
        "3 prenode(s) await curation (poke threshold 1)."
    )
    summary = service._subscription_prenode_state(config=config)["summary"]
    assert summary == "0 prenode(s); 0 pending curation."

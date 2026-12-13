"""Every MCP write tool translates its domain errors, or is a named carve-out.

`daemon-api-contract.md` §Response shapes: an agent MCP write tool never
surfaces a raw exception for a domain failure. The translation is one shared
decorator, so the invariant is checkable by walking the registry — a write tool
added without it fails here rather than reaching an agent as a traceback.

Every registered tool is accounted for below. A new tool fails the roster check
until it is classified, which is the point: the decision is made when the tool
lands, not discovered later from a refusal that escaped.
"""

from __future__ import annotations

import openphysics.formatting as formatting
from openphysics.mcp._error_envelope import ENVELOPE_ATTRIBUTE
from openphysics.mcp.server import build_registry


# Tools that mutate durable state and therefore must wear the translator.
WRITE_TOOLS = frozenset(
    {
        "cap.latex.compile",
        "cap.latex.new_document",
        "cluster.delete_cluster",
        "cluster.store_cluster",
        "comm.dismiss_report",
        "comm.judge_prenode",
        "comm.judge_file",
        "comm.judge_target_completion",
        "comm.write_brief",
        "comm.write_relay",
        "comm.write_report",
        "graph.delete_node",
        "graph.delete_prenode",
        "graph.flag_node",
        "graph.judge_node",
        "graph.mark_draft_resolved",
        "graph.propose_node_edit",
        "graph.store_node",
        "graph.store_nodes_batch",
        "graph.store_prenode",
        "graph.store_prenodes_batch",
        "graph.unflag_node",
        "guidance.propose",
        "lit.extract_pdf_text",
        "lit.fetch_paper",
        "lit.register_papers",
        "lit.resolve_equation",
        "lit.update_paper",
        "setting.set_config",
        "target.accept_blocked",
        "target.accept_incomplete",
        "target.complete",
        "target.propose",
        "target.resume",
        "target.transition",
        "target.update_target",
        "workflow.record_papercut",
    }
)

# The carve-out, each with its reason. The compute tools evaluate and return —
# they never write graph state, their failures ride the result dict their
# formatter already renders, and no `OpenPhysicsError` leaf is raised anywhere
# in their call path (`test_compute_tools_raise_no_domain_error`).
CARVE_OUTS = {
    "cap.maple.evaluate": "compute tool: failures ride the result dict",
    "cap.maple.list_libraries": "compute tool: failures ride the result dict",
    "cap.maple.run_script": "compute tool: failures ride the result dict",
    "cap.mathematica.evaluate": "compute tool: failures ride the result dict",
    "cap.mathematica.list_libraries": "compute tool: failures ride the result dict",
    "cap.mathematica.run_script": "compute tool: failures ride the result dict",
}

# Reads. A read raising a typed error names a missing label — the contract's
# own wording — and has no write to refuse.
READ_TOOLS = frozenset(
    {
        "cluster.get_cluster",
        "cluster.get_index",
        "comm.get_brief",
        "comm.get_judgments",
        "comm.get_latest_relay",
        "comm.get_report",
        "comm.search",
        "graph.get_chain",
        "graph.get_context",
        "graph.get_contexts",
        "graph.get_flag_tips",
        "graph.get_frontier",
        "graph.get_index",
        "graph.get_my_prenodes",
        "graph.get_neighborhood",
        "graph.get_node",
        "graph.get_nodes",
        "graph.get_nodes_by_status",
        "graph.get_prenode",
        "graph.get_prenode_queue",
        "graph.get_recent",
        "graph.get_subgraph",
        "graph.get_topology",
        "graph.grep",
        "graph.search",
        "guidance.get_guidance",
        "lit.check_citations",
        "lit.check_literature_consistency",
        "lit.find_papers_cited_by_all",
        "lit.find_papers_citing_all",
        "lit.get_citations",
        "lit.get_paper_metadata",
        "lit.get_references",
        "lit.list_papers",
        "lit.search_arxiv",
        "lit.search_inspire",
        "lit.search_scholar",
        "setting.get_config",
        "setting.get_wizard_state",
        "share.diff",
        "share.get_checkpoint",
        "share.inspect",
        "share.list_checkpoints",
        "share.list_contents",
        "share.list_origins",
        "target.get_target",
        "target.list_targets",
        "workflow.get_changes",
        "workflow.get_readiness",
        "workflow.get_staff_roster",
        "workflow.get_status",
        "workflow.get_turn_diff",
        "workflow.get_turn_log",
        "workflow.get_turn_status",
    }
)


def test_every_registered_tool_is_classified() -> None:
    registered = set(build_registry())
    classified = WRITE_TOOLS | set(CARVE_OUTS) | READ_TOOLS
    assert registered - classified == set(), (
        "these tools are unclassified — decide whether each writes durable "
        "state (and so wears the shared translator), is a read, or is a "
        "carve-out with a stated reason: "
        + ", ".join(sorted(registered - classified))
    )
    assert classified - registered == set(), (
        "these classified tools are no longer registered: "
        + ", ".join(sorted(classified - registered))
    )


def test_every_write_tool_wears_the_shared_translator() -> None:
    registry = build_registry()
    unguarded = [
        tool_id
        for tool_id in sorted(WRITE_TOOLS)
        if not hasattr(registry[tool_id][1], ENVELOPE_ATTRIBUTE)
    ]
    assert not unguarded, (
        "these write tools would surface a raw exception for a domain failure: "
        + ", ".join(unguarded)
    )


def test_the_carve_outs_wear_no_translator() -> None:
    registry = build_registry()
    guarded = [
        tool_id
        for tool_id in sorted(CARVE_OUTS)
        if hasattr(registry[tool_id][1], ENVELOPE_ATTRIBUTE)
    ]
    assert not guarded, (
        "these tools are recorded as carve-outs but wear the translator; "
        "drop the carve-out entry: " + ", ".join(guarded)
    )


def test_each_envelope_formatter_exists_in_the_corpus() -> None:
    registry = build_registry()
    # The default carries an undecorated tool through as a named row rather
    # than an AttributeError raised while building the message that would have
    # named it. A tool reaching here undecorated fails the test above too; this
    # one still has to say which tool it was.
    missing = []
    for tool_id in sorted(WRITE_TOOLS):
        name = getattr(registry[tool_id][1], ENVELOPE_ATTRIBUTE, None)
        if not callable(getattr(formatting, name or "", None)):
            missing.append((tool_id, name or "(no formatter: undecorated)"))
    assert not missing, (
        "these write tools route their rejection to a formatter that is not in "
        "openphysics.formatting: "
        + ", ".join(f"{tool}->{name}" for tool, name in missing)
    )

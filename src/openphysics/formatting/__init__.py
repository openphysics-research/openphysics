"""Text formatting — one coherent corpus, two audiences.

Every formatter renders structured state to compact, label-emphasized text and
declares its audience in its docstring (``Audience: agent`` / ``human`` /
``both``). MCP-tool output is the ``agent`` and ``both`` formatters; the headless
CLI renders through the ``both`` formatters (same daemon/MCP shape)
and the ``human`` ones (a richer or human-only view, e.g. a target ``list`` with
no agent tool). Both audiences share the ``_style`` primitives and one module per
namespace, so rendering has one home and one coverage test rather than a parallel
CLI render tree.

Each ``format_*`` lives in the namespace module matching its surface (``graph``,
``lit``, ``comm``, ``target``, ``cluster``, ``workflow``, ``guidance``,
``setting``, ``share``, ``mathematica``, ``latex``). ``formatting/`` carries no JSON-dump code
beyond the ``mcp._serialize.json_text`` fallback a formatter uses for a
non-mapping result or an embedded structured slice (e.g. a baseline delta).

Authoring a tool's output prose is editing one function in one namespace
module. This ``__init__`` re-exports every formatter so callers reach them as
``backend.formatting.format_X`` and ``from openphysics.formatting import ...``.
"""

from __future__ import annotations

from .cluster import (
    format_cluster_delete_cluster,
    format_cluster_get_cluster,
    format_cluster_get_index,
    format_cluster_store_cluster,
)
from .comm import (
    format_comm_dismiss_report,
    format_comm_get_brief,
    format_comm_get_judgments,
    format_comm_get_latest_relay,
    format_comm_get_report,
    format_comm_judge_file,
    format_comm_judge_prenode,
    format_comm_judge_target_completion,
    format_comm_search,
    format_comm_write_brief,
    format_comm_write_relay,
    format_comm_write_report,
)
from .graph import (
    format_chain,
    format_context,
    format_delete_node,
    format_flag_node,
    format_unflag_node,
    format_flag_tips,
    format_frontier,
    format_graph_get_nodes_by_status,
    format_graph_get_recent,
    format_graph_get_topology,
    format_graph_human,
    format_graph_index,
    format_grep_matches,
    format_judge_node,
    format_delete_prenode,
    format_mark_draft_resolved,
    format_my_prenodes,
    format_store_prenodes_batch,
    format_annotation_write_human,
    format_delete_node_human,
    format_neighborhood,
    format_node,
    format_node_full_human,
    format_node_write_human,
    format_prenode,
    format_prenode_queue,
    format_propose_node_edit,
    format_search_results,
    format_store_node,
    format_store_nodes_batch,
    format_store_prenode,
    format_subgraph,
)
from .guidance import (
    format_guidance_get_guidance,
    format_guidance_propose,
    format_project_guidance,
)
from .latex import (
    format_cap_latex_compile,
    format_cap_latex_new_document,
)
from .lit import (
    format_lit_check_citations,
    format_lit_check_literature_consistency,
    format_lit_extract_pdf_text,
    format_lit_fetch_paper,
    format_lit_find_papers_cited_by_all,
    format_lit_find_papers_citing_all,
    format_lit_get_citations,
    format_lit_get_paper_metadata,
    format_lit_get_references,
    format_lit_list_papers,
    format_lit_register_papers,
    format_lit_resolve_equation,
    format_lit_search_arxiv,
    format_lit_search_inspire,
    format_lit_search_scholar,
    format_lit_update_paper,
)
from .maple import (
    format_evaluate_maple,
    format_list_maple_libraries,
    format_run_maple_script,
)
from .mathematica import (
    format_evaluate_wolfram,
    format_list_wolfram_libraries,
    format_run_wolfram_script,
)
from .target import (
    format_target_accept_blocked,
    format_target_accept_incomplete,
    format_target_active,
    format_target_complete,
    format_target_create,
    format_target_delete,
    format_target_get_target,
    format_target_list,
    format_target_list_targets,
    format_target_pending_edit,
    format_target_propose,
    format_target_resume,
    format_target_transition,
    format_target_update_target,
)
from .setting import (
    format_setting_get_config,
    format_setting_get_wizard_state,
    format_setting_set_config,
)
from .share import (
    format_share_apply,
    format_share_detach,
    format_share_diff,
    format_share_draft,
    format_share_get_checkpoint,
    format_share_inspect,
    format_share_list_checkpoints,
    format_share_list_contents,
    format_share_list_origins,
    format_share_note,
    format_share_origin,
    format_share_preview,
    format_share_progress,
    format_share_push,
    format_share_push_preview,
    format_share_restore,
    format_share_scope,
)
from .workflow import (
    format_workflow_get_changes,
    format_workflow_get_readiness,
    format_workflow_get_staff_roster,
    format_workflow_get_status,
    format_workflow_get_turn_diff,
    format_workflow_get_turn_log,
    format_workflow_get_turn_status,
    format_workflow_record_papercut,
)

__all__ = [
    # graph.* reads / search
    "format_graph_index",
    "format_node",
    "format_context",
    "format_subgraph",
    "format_frontier",
    "format_prenode",
    "format_prenode_queue",
    "format_neighborhood",
    "format_chain",
    "format_grep_matches",
    "format_flag_tips",
    "format_search_results",
    "format_graph_get_nodes_by_status",
    "format_graph_get_recent",
    "format_graph_get_topology",
    # graph.* human (CLI) reads + write confirmations
    "format_node_full_human",
    "format_graph_human",
    "format_node_write_human",
    "format_delete_node_human",
    "format_annotation_write_human",
    # graph.* writes
    "format_store_node",
    "format_store_prenode",
    "format_store_prenodes_batch",
    "format_store_nodes_batch",
    "format_judge_node",
    "format_propose_node_edit",
    "format_flag_node",
    "format_unflag_node",
    "format_delete_node",
    "format_delete_prenode",
    "format_mark_draft_resolved",
    "format_my_prenodes",
    # lit.*
    "format_lit_search_inspire",
    "format_lit_search_arxiv",
    "format_lit_search_scholar",
    "format_lit_register_papers",
    "format_lit_fetch_paper",
    "format_lit_extract_pdf_text",
    "format_lit_get_references",
    "format_lit_get_citations",
    "format_lit_find_papers_citing_all",
    "format_lit_find_papers_cited_by_all",
    "format_lit_list_papers",
    "format_lit_get_paper_metadata",
    "format_lit_update_paper",
    "format_lit_resolve_equation",
    "format_lit_check_citations",
    "format_lit_check_literature_consistency",
    # comm.*
    "format_comm_write_brief",
    "format_comm_write_relay",
    "format_comm_get_latest_relay",
    "format_comm_get_brief",
    "format_comm_get_judgments",
    "format_comm_write_report",
    "format_comm_get_report",
    "format_comm_dismiss_report",
    "format_comm_judge_file",
    "format_comm_judge_prenode",
    "format_comm_judge_target_completion",
    "format_comm_search",
    # target.*
    "format_target_accept_blocked",
    "format_target_accept_incomplete",
    "format_target_complete",
    "format_target_resume",
    "format_target_propose",
    "format_target_update_target",
    "format_target_pending_edit",
    "format_target_transition",
    "format_target_get_target",
    "format_target_list_targets",
    "format_target_create",
    "format_target_active",
    "format_target_delete",
    "format_target_list",
    # cluster.*
    "format_cluster_get_index",
    "format_cluster_get_cluster",
    "format_cluster_store_cluster",
    "format_cluster_delete_cluster",
    # workflow.*
    "format_workflow_get_status",
    "format_workflow_get_readiness",
    "format_workflow_get_staff_roster",
    "format_workflow_get_changes",
    "format_workflow_get_turn_diff",
    "format_workflow_get_turn_status",
    "format_workflow_get_turn_log",
    "format_workflow_record_papercut",
    # guidance.*
    "format_guidance_get_guidance",
    "format_guidance_propose",
    # setting.*
    "format_setting_get_config",
    "format_setting_get_wizard_state",
    "format_setting_set_config",
    "format_share_apply",
    "format_share_detach",
    "format_share_diff",
    "format_share_draft",
    "format_share_get_checkpoint",
    "format_share_inspect",
    "format_share_list_checkpoints",
    "format_share_list_contents",
    "format_share_list_origins",
    "format_share_note",
    "format_share_origin",
    "format_share_preview",
    "format_share_progress",
    "format_share_push",
    "format_share_push_preview",
    "format_share_restore",
    "format_share_scope",
    # cap.maple.*
    "format_evaluate_maple",
    "format_run_maple_script",
    "format_list_maple_libraries",
    # cap.mathematica.*
    "format_evaluate_wolfram",
    "format_run_wolfram_script",
    "format_list_wolfram_libraries",
    # cap.latex.*
    "format_cap_latex_compile",
    "format_cap_latex_new_document",
    # project guidance (subscription helper)
    "format_project_guidance",
]

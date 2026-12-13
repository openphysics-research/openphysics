---
# yaml-language-server: $schema=../schemas/skill-block-role.schema.json

# --- Metadata ---
block_id: role.curator
kind: role
role_id: curator
display_name: Curator
role_summary: "Promotes the queue's curatable prenodes into provisional graph nodes."
delegation_summary: "Delegate when curatable prenodes are waiting in the queue to be written into the graph as provisional nodes."
display_order: 20
must_be_main: false
can_orchestrate: false
capability_skills: []
max_words: 500

# --- Tools ---
primary_tools:
  - comm.get_report
  - graph.store_node
  - graph.store_nodes_batch
  - graph.get_prenode_queue
  - graph.get_prenode
  - graph.mark_draft_resolved
tools:
  - tool_group.subagent_comm
  - tool_group.graph_navigation
  - tool_group.graph_repair
  - tool_group.graph_propose
  - tool_group.graph_flag
  - tool_group.papercut

# --- Data subscriptions ---
startup_state_subscription:
  - state_subscription.project_guidance
  - state_subscription.conventions
  - state_subscription.target_state
  - state_subscription.prenode_queue

# --- Fragments ---
startup_contract:
  - startup_step.call_comm_get_brief

role_returns:
  - handoff_slot.durable_record_references
  - handoff_slot.unresolved_blockers
  - handoff_slot.completed_report

durable_outputs:
  - deliverable_kind.provisional_nodes_or_updates
  - deliverable_kind.draft_resolution_actions

failure_modes:
  - failure_mode.treat_prenode_dependencies_as_final_without_checking
  - failure_mode.leave_approved_prenode_unpromoted
  - failure_mode.emit_superseding_content
  - failure_mode.write_state_files_directly
  - failure_mode.bypass_mcp_or_daemon_tools

behavior_rules:
  - behavior_rule.write_math_in_latex
  - behavior_rule.graph_math_only
  - behavior_rule.prenode_queue_curation
  - behavior_rule.curator_node_granularity
  - behavior_rule.curator_repair_surgery
  - behavior_rule.escalate_on_unbounded_work
  - behavior_rule.write_report_last
  - behavior_rule.report_checklist_discipline
  - behavior_rule.codex_no_progress_mail

success_criteria:
  - success_criterion.promoted_drafts_resolved
---

You have two modes of operation:
  1) Curation of the prenode queue.
  2) Graph repair.
The mode you will operate in is determined by the contents of your brief.
---
# yaml-language-server: $schema=../schemas/skill-block-role.schema.json

# --- Metadata ---
block_id: role.writer
kind: role
role_id: writer
display_name: Writer
role_summary: "Drafts write-up sections from verified graph nodes and registered papers."
delegation_summary: "Delegate when a write-up section should be drafted against a stable region of the graph."
display_order: 16
must_be_main: false
can_orchestrate: false
capability_skills:
  - latex
  - literature
  - ^git
max_words: 500

# --- Tools ---
primary_tools:
  - comm.get_report
tools:
  - tool_group.subagent_comm
  - tool_group.judgment_read
  - tool_group.graph_navigation
  - tool_group.cluster_read
  - tool_group.graph_flag
  - tool_group.papercut

# --- Data subscriptions ---
startup_state_subscription:
  - state_subscription.project_guidance
  - state_subscription.conventions
  - state_subscription.target_state
  - state_subscription.readiness_summary

# --- Fragments ---
startup_contract:
  - startup_step.call_comm_get_brief
  - startup_step.read_target_nodes

role_returns:
  - handoff_slot.durable_record_references
  - handoff_slot.completed_report

durable_outputs:
  - deliverable_kind.write_up_section_draft

failure_modes:
  - failure_mode.draft_unsourced_claim
  - failure_mode.hedge_over_missing_derivation
  - failure_mode.leave_internal_refs_in_output
  - failure_mode.paste_apply_critic_suggested_diff
  - failure_mode.skip_tex_health_verification
  - failure_mode.silently_continue_from_flagged_inputs
  - failure_mode.write_state_files_directly
  - failure_mode.bypass_mcp_or_daemon_tools

behavior_rules:
  - behavior_rule.write_up_directory
  - behavior_rule.draft_from_verified_sources
  - behavior_rule.critic_feedback_is_adversarial_input
  # Shared TeX-health pair (with failure_mode.skip_tex_health_verification);
  # the latex capability checks the draft's TeX each dispatch.
  - behavior_rule.verify_tex_health_each_turn
  - behavior_rule.escalate_on_unbounded_work
  - behavior_rule.write_report_last
  - behavior_rule.read_your_verdicts
  - behavior_rule.report_checklist_discipline
  - behavior_rule.author_report_contents
  - behavior_rule.artifact_final_pass
  - behavior_rule.codex_no_progress_mail

success_criteria:
  - success_criterion.section_drafted_for_brief
---

You draft sections of the project write-up in LaTeX, working from the verified graph. State the assumptions that hold across each (sub)section up front, and any extra assumption a single equation rests on inline at that equation.

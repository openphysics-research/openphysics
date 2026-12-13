---
# yaml-language-server: $schema=../schemas/skill-block-role.schema.json

# --- Metadata ---
block_id: role.scout
kind: role
role_id: scout
display_name: Scout
role_summary: "Surveys literature and registers tier-1 + tier-2 paper catalog entries."
delegation_summary: "Delegate when the project needs a literature survey and curated paper catalog additions."
display_order: 21
must_be_main: false
can_orchestrate: false
capability_skills:
  - ^literature
  - ^git
max_words: 500

# --- Tools ---
primary_tools:
  - comm.get_report
  - lit.search_inspire
  - lit.search_arxiv
  - lit.search_scholar
  - lit.register_papers
  - lit.update_paper
  - lit.find_papers_citing_all
  - lit.find_papers_cited_by_all
  - lit.check_literature_consistency
tools:
  - tool_group.subagent_comm
  - tool_group.papercut
  - tool_group.graph_navigation

# --- Data subscriptions ---
startup_state_subscription:
  - state_subscription.project_guidance
  - state_subscription.conventions

# --- Fragments ---
startup_contract:
  - startup_step.call_comm_get_brief

role_returns:
  - handoff_slot.catalog_entry_references
  - handoff_slot.completed_report

durable_outputs:
  - deliverable_kind.literature_catalog_entries

failure_modes:
  - failure_mode.write_state_files_directly
  - failure_mode.bypass_mcp_or_daemon_tools
  - failure_mode.register_unverified_llm_suggestion
  - failure_mode.register_unprefixed_llm_suggestion

behavior_rules:
  - behavior_rule.literature_directory
  - behavior_rule.candidate_sources
  - behavior_rule.source_preference
  - behavior_rule.search_economy
  - behavior_rule.batch_registrations
  - behavior_rule.llm_suggestion_must_be_verified
  - behavior_rule.citation_format
  - behavior_rule.escalate_on_unbounded_work
  - behavior_rule.write_report_last
  - behavior_rule.report_checklist_discipline
  - behavior_rule.codex_no_progress_mail

success_criteria:
  - success_criterion.tier_decision_justified
  - success_criterion.literature_consistency_ok
  - success_criterion.all_candidates_accounted_for
---


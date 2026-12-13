---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.codex_no_full_context_forks
display_name: "Never spawn full-context fork subagents"
applies_when:
  state.harness: codex
---

- CRITICAL: *never* spawn full context fork subagents. Always use `fork_turns: "none"` — the brief, agent role file, and openphysics dynamic tooling carry everything the subagent needs.

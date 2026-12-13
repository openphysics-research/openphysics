---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.llm_suggestion_must_be_verified
display_name: "Verify LLM-suggested papers before registering"
applies_when:
  state.knowledge_source_strictness: graph-papers-or-llm
---

- You may propose papers from training-time recall, but drop any whose identifier doesn't resolve to a real paper key.

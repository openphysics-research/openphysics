---
# yaml-language-server: $schema=../../schemas/fragment-failure-mode.schema.json
fragment_id: failure_mode.register_unprefixed_llm_suggestion
display_name: "Do not register an LLM-suggested paper without prefixing its relevance note"
applies_when:
  state.knowledge_source_strictness: graph-papers-or-llm
---

DO NOT register an LLM-suggested paper without prefixing its relevance note with `[LLM-suggested]`.

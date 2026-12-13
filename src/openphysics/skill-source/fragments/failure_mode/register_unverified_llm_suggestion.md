---
# yaml-language-server: $schema=../../schemas/fragment-failure-mode.schema.json
fragment_id: failure_mode.register_unverified_llm_suggestion
display_name: "Do not register an unverified LLM-suggested paper"
applies_when:
  state.knowledge_source_strictness: graph-papers-or-llm
---

DO NOT register an LLM-suggested paper before resolving its identifier through `lit.search_inspire` or `lit.search_arxiv`.

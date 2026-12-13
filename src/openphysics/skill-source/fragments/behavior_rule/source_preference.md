---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.source_preference
display_name: "Source preference: INSPIRE primary, arXiv fallback, Scholar opt-in"
---

- Prefer INSPIRE (`lit.search_inspire`) for HEP papers; fall back to arXiv (`lit.search_arxiv`) when no INSPIRE record exists. Scholar is opt-in; treat its warnings as diagnostic.

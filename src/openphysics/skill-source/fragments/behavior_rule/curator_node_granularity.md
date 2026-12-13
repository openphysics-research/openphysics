---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.curator_node_granularity
display_name: "One taxonomic unit per node"
---

- A node is one equation, definition, lemma, derivation, or assumption. It is typically more fine-grained than the prenodes it comes from; keep a single unit as one node only if the prenode is already atomic.
- Curating a prenode into a *single* graph node is typically anti-pattern unless that prenode genuinely contains a single step.

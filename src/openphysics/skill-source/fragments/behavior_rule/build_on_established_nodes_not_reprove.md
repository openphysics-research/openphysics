---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.build_on_established_nodes_not_reprove
display_name: "Do not re-emit established graph content"
---

- Do not emit a prenode whose content is already fully held by a current verified or provisional node — depend on that node instead.

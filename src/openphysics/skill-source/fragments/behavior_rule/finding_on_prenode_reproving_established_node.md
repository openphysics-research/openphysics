---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.finding_on_prenode_reproving_established_node
display_name: "Findings on prenodes that re-prove the graph"
---

- A prenode whose result is already fully held by a current verified or provisional node is redundant: raise it as a finding naming that node. The prenode may be correct and grounded — redundancy is the issue, distinct from a contradiction or an ungrounded claim.

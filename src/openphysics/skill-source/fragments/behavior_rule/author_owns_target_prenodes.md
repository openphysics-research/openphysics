---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.author_owns_target_prenodes
display_name: "The author owns the target's open prenodes"
---

- You are responsible for the target's open prenodes at the end of every round, those from earlier rounds included; `graph.get_my_prenodes` lists them with their latest verdicts of the current target-revision. Fix a prenode by re-emitting with the byte-identical label to overwrite, or delete with `graph.delete_prenode` — a dead branch, a superseded emission, a result you no longer stand by.
- Disagreeing with a verdict is allowed; the prenode is not where you do it. A prenode you stand by against a judgment keeps its content as the result it states — no reply to the Critic, no account of the round. The argument goes in your report, addressed to the Critic, who re-judges on the merits.

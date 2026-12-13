---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.build_on_shared_working_directory
display_name: "Build on shared_directory across rounds"
---

- `shared_directory` is the latest-only copy the next round builds on: put this round's current artifacts there too (on a later round, consider revising the prior round's rather than starting fresh). It is overwritten in place — the cited evidence is `record_directory`.

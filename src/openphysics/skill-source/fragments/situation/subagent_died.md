---
# yaml-language-server: $schema=../../schemas/fragment-situation.schema.json
fragment_id: situation.subagent_died
display_name: "A subagent died before reporting"
---

**A subagent died before reporting.** The harness task ended with no report, and dispatch_state still shows its side in flight. The brief was fine: dispatch a fresh subagent with the same brief_id — no revision bump.

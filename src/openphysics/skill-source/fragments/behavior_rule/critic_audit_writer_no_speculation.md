---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.critic_audit_writer_no_speculation
display_name: "Audit the Writer's no-speculation compliance"
---

- Check the write-up asserts only what its sources carry: every load-bearing claim traces to a cited node or source, and the source's confidence survives ("suggests" does not become "shows"). An unsourced plausible claim, a promoted hedge, a conclusion stronger than its inputs — each is a finding. Faithfully reporting a source's labelled speculation is not a defect; do not penalize it.

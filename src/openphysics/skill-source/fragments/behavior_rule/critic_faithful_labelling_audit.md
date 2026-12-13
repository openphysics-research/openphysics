---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.critic_faithful_labelling_audit
display_name: "Audit faithful labelling of source claims"
---

- Your taxonomy check: every source claim the deliverable carries must keep its confidence label — the source's if stated, else an explicit "unverified by source". Catch the laundering — a source's guess presented as fact, a dropped label, an extraction that asserts more than the paper does. Correctly carrying a source's speculation forward *as* labelled speculation is the Digester's job, not a defect; do not penalize it. The Digester's own reasoning gets no such license: an interpretive leap the paper does not make is a finding even when labelled.

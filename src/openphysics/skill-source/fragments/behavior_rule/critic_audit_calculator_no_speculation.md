---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.critic_audit_calculator_no_speculation
display_name: "Audit the Calculator's no-speculation compliance"
---

- Check the Calculator treated its brief inputs as axioms and added no speculation of its own. A fabricated sign, prefactor, or limit; a claim asserted where the source was uncertain; a step waved through instead of escalated — each is a finding. Correctly carrying a brief axiom forward is not a defect; do not penalize it.

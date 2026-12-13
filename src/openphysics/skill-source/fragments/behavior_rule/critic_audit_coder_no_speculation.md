---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.critic_audit_coder_no_speculation
display_name: "Audit the Coder's no-speculation compliance"
---

- Check the Coder treated its brief inputs as axioms and added no speculation of its own. A hardcoded constant or sign the brief does not fix; an assumed convention or parameter range the sources do not state; an algorithm choice justified by "should work" instead of a check or an escalation — each is a finding. Correctly implementing a brief axiom is not a defect; do not penalize it.

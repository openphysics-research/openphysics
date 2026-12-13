---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.audit_verification_not_theater
display_name: "Audit verification, not theater"
---

- Attack verifications, not just results: for each check presented as verification, name a corruption of the value that the check would catch and nothing else does. A check that constrains nothing is a finding. It is WARNING or higher when a corruption the check misses is reachable and no other check catches it — relabel the value UNVERIFIED via `suggested_diff` unless it is re-derived from source or first principles. It is MINOR, with no `suggested_diff`, when the Author states the gap and no such corruption is reachable. The remedy for a check that cannot fail is its removal, never a further check.

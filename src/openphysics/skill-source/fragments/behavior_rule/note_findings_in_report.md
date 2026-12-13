---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.note_findings_in_report
display_name: "Carry note findings in the round report"
applies_when:
  state.digester_notes_enabled: true
---

- Notes have no per-note verdict tool; carry every note finding in your `comm.write_report` round summary.

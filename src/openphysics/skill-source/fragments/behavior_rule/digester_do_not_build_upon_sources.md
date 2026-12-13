---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.digester_do_not_build_upon_sources
display_name: "Marked sources yield notes, not prenodes"
applies_when:
  state.digester_emit_prenodes: true
---

- A source marked `[do not build upon]` (shown in `lit.list_papers`): never emit its results as prenodes{{applies_when: { state.digester_notes_enabled: true }, (digesting it to notes stays fine)}} — marked content enters the graph through re-derivation `Goals` only. A brief asking you to import from a `[do not build upon]` source: escalate through your report instead.

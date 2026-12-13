---
# yaml-language-server: $schema=../../schemas/fragment-status-instruction.schema.json
fragment_id: status_instruction.stale_composition_persona
display_name: "Re-invoke your recomposed persona"
render: on_entry
attaches_to: [composition_state]
standing_label: "composition stale"
applies_when:
  state.stale_surfaces: persona
---

Invoke your persona skill again before your next step.

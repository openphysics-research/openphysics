---
# yaml-language-server: $schema=../../schemas/fragment-status-instruction.schema.json
fragment_id: status_instruction.staffing_choice
display_name: "Raise staffing with the user"
render: on_entry
attaches_to: [system_use]
applies_when:
  state.first_serve: true
  state.system_refresh_due: true
---

Raise staffing once this session at the end of your turn-end message. Offer to suggest a staffing layout with {{skill:config}}.

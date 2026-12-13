---
# yaml-language-server: $schema=../../schemas/fragment-status-instruction.schema.json
fragment_id: status_instruction.system_refresher
display_name: "Offer a refresher on how OpenPhysics works"
render: on_entry
attaches_to: [system_use]
applies_when:
  state.first_serve: true
  state.system_refresh_due: true
---

Offer, in one line, a refresher on how the system works: {{skill:new_user}} for workflow and orientation, {{skill:help}} for systems and operation.

---
# yaml-language-server: $schema=../../schemas/fragment-status-instruction.schema.json
fragment_id: status_instruction.system_refresher_orchestrator
display_name: "Point the user at the Assistant for a refresher"
render: on_entry
attaches_to: [project_description]
applies_when:
  state.first_serve: true
  state.system_refresh_due: true
---

Tell the user, in one line, they can receive a refresher on how OpenPhysics works from the assistant. They can access the assistant in a new thread using {{skill:assistant}}. You remain the Orchestrator.

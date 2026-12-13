---
# yaml-language-server: $schema=../../schemas/fragment-status-instruction.schema.json
fragment_id: status_instruction.reopened_target
display_name: "Continue a reopened target's loop"
render: on_entry
attaches_to: [dispatch_state]
standing_label: "reopened target awaiting its continuation round"
applies_when:
  state.reopened_target_active: true
---

Brief the next round as a revision of the prior rounds' work, not a fresh start.

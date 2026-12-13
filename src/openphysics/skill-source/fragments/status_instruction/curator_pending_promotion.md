---
# yaml-language-server: $schema=../../schemas/fragment-status-instruction.schema.json
fragment_id: status_instruction.curator_pending_promotion
display_name: "Dispatch the Curator on the curation poke"
render: on_entry
attaches_to: [pokes]
standing_label: "curator poke active"
applies_when:
  state.curator_poke_active: true
---

Dispatch the Curator. A single dispatch works the whole queue; never send a second while one is inflight. Only prenodes on `completed` targets are curatable — the poke counts those alone.

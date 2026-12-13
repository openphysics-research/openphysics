---
# yaml-language-server: $schema=../../schemas/fragment-status-instruction.schema.json
fragment_id: status_instruction.cartography_pass
display_name: "Propose a Cartographer pass on the cartography poke"
render: on_entry
attaches_to: [pokes]
standing_label: "cartography poke active"
applies_when:
  state.cartography_poke_active: true
---

Propose a Cartographer pass to the user.

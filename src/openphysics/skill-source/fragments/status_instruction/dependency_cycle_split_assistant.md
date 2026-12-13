---
# yaml-language-server: $schema=../../schemas/fragment-status-instruction.schema.json
fragment_id: status_instruction.dependency_cycle_split_assistant
display_name: "Report a dependency cycle for repair"
render: while_active
attaches_to: [dependency_cycles]
standing_label: "dependency cycle standing"
applies_when:
  state.dependency_cycle_active: true
---

The graph holds a dependency cycle; the path is listed above. This indicates circular logic which must be investigated. Investigate as you would a `blocked` or `incomplete`, then report to the user with the path and the alteration required: the repair is a Curator dispatch from the Orchestrator's thread, and a cycle among open prenodes goes back to its Author the same way. The cycle clears on the reconcile tick after the repair.

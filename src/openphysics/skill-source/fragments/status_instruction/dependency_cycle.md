---
# yaml-language-server: $schema=../../schemas/fragment-status-instruction.schema.json
fragment_id: status_instruction.dependency_cycle
display_name: "Repair a dependency cycle"
render: while_active
attaches_to: [dependency_cycles]
standing_label: "dependency cycle standing"
applies_when:
  state.dependency_cycle_active: true
---

The graph holds a dependency cycle; the path is listed above. This indicates circular logic which must be investigated. Investigate as you would a `blocked` or `incomplete`, then report to the user. After root-causing, resolve by dispatching the Curator for repair with the path in the brief and the alteration required. The cycle will clear on the subsequent reconcile tick. A cycle among open prenodes is the Author's: re-dispatch it with the path.

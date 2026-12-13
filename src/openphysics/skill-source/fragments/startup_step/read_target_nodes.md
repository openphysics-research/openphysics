---
# yaml-language-server: $schema=../../schemas/fragment-startup-step.schema.json
fragment_id: startup_step.read_target_nodes
display_name: "Read the nodes your work builds on"
---

Read your target's `suggested_nodes`, named in `comm.get_brief`, with `graph.get_nodes`. Use `graph.get_contexts` for the upstream variables, assumptions, and results you inherit. Follow dependencies beyond the suggested set the same way{{applies_when: {role: [calculator, coder]}, (stable labels with `graph.get_nodes`; `draft:` handles with `graph.get_prenode`)}}.

---
# yaml-language-server: $schema=../../schemas/fragment-startup-step.schema.json
fragment_id: startup_step.read_target_sections
display_name: "Read the sections to assemble"
---

Read the sections named in your brief (the Critic-approved ones; with Critic review off, as the Writer left them) from the write-up area (`write-up/`); use `graph.get_node` for any node a section anchors to.

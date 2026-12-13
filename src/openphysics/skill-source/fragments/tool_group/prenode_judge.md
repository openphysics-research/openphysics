---
# yaml-language-server: $schema=../../schemas/fragment-tool-group.schema.json
fragment_id: tool_group.prenode_judge
display_name: "Prenode judgment"
tool_ids:
  - graph.get_prenode_queue
  - graph.get_prenode
  - comm.judge_prenode
---

Inspect the prenode queue and record a verdict on each prenode against the hash served with it.

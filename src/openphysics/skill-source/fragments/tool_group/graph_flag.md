---
# yaml-language-server: $schema=../../schemas/fragment-tool-group.schema.json
fragment_id: tool_group.graph_flag
display_name: "Node flagging"
tool_ids:
  - graph.flag_node
---

Flag a node for a defect noticed outside a review. Read {{skill:raise_flag}} before the first call: it says when a flag is warranted and how to construct it with the `graph.flag_node` tool.

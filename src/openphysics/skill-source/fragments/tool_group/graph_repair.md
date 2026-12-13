---
# yaml-language-server: $schema=../../schemas/fragment-tool-group.schema.json
fragment_id: tool_group.graph_repair
display_name: "Graph repair tools"
tool_ids:
  - graph.delete_node
  - graph.unflag_node
---

Tools for repairing a flagged region of the graph: delete a broken node
(rewriting its dependents) and clear a flag once the underlying issue is fixed.

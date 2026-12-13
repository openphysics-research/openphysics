---
# yaml-language-server: $schema=../../schemas/fragment-tool-group.schema.json
fragment_id: tool_group.graph_navigation
display_name: "Graph navigation tools"
tool_ids:
  - graph.search
  - graph.grep
  - graph.get_subgraph
  - graph.get_neighborhood
  - graph.get_chain
  - graph.get_node
  - graph.get_nodes
  - graph.get_context
  - graph.get_contexts
  - graph.get_index
  - graph.get_nodes_by_status
  - graph.get_topology
  - graph.get_frontier
  - graph.get_flag_tips
---

Tools for navigating and inspecting the node graph and its dependencies. Read narrowly — a node, a neighborhood, a grep for a label or a term — and never dump the index into the thread{{applies_when: {role: [orchestrator, assistant]},; for a wide question about what the graph holds, dispatch an Analyst}}.

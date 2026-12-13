---
# yaml-language-server: $schema=../../schemas/fragment-deliverable-kind.schema.json
fragment_id: deliverable_kind.cluster_graph_state
display_name: "Cluster-graph state"
applies_when:
  state.cartography_enabled: true
---

Cluster definitions and per-cluster summaries kept in the cluster-graph
tables. Authored via `cluster.*` MCP tools; rendered into the extension
cluster panel by the daemon.

---
# yaml-language-server: $schema=../../schemas/fragment-tool-group.schema.json
fragment_id: tool_group.cluster_read
display_name: "Cluster-graph read"
tool_ids:
  - cluster.get_index
  - cluster.get_cluster
applies_when:
  state.cartography_enabled: true
---

Read the cluster graph — a navigational overlay over the base graph that
indexes what exists and where. `cluster.get_index` lists clusters (the map);
`cluster.get_cluster` reads one (its summary, members, and derived edges). When
you need a result that may already exist but isn't on the frontier, browse the
index, then pull a cluster's members with the `cluster:<slug>` search tag
instead of searching the whole graph. Composed when cartography is enabled.

---
# yaml-language-server: $schema=../../schemas/fragment-tool-group.schema.json
fragment_id: tool_group.cluster_author
display_name: "Cluster-graph author"
tool_ids:
  - cluster.store_cluster
  - cluster.delete_cluster
applies_when:
  state.cartography_enabled: true
---

Author the cluster graph. `cluster.store_cluster` upserts one cluster keyed on
`cluster_id` (omitted fields unchanged; `member_ids` is a full-list replace);
`cluster.delete_cluster` removes one. Cartographer-only. Composed when
cartography is enabled.

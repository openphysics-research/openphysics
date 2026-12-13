---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.cluster_by_coherent_subgraph
display_name: "Cluster by coherent subgraph"
---

- Group nodes into a cluster when they form a coherent, weakly-connected subgraph of a shared derivation, subject, or result-family — sized as a small searchable slice, not the whole graph. Aim for clusters that map to how a researcher asks "where is the result about X?".

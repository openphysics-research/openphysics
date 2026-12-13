---
# yaml-language-server: $schema=../schemas/skill-block-capability.schema.json
block_id: capability.cartography
kind: capability
capability_id: cartography
display_name: Cartography

render_as_separate_skill_file: true
render_when_unattached: true

skill_summary: "Author the cluster graph — the navigational overlay indexing what the base graph holds and where."

pointer: "You author the cluster graph with the `cluster.*` tools. The `openphysics-cartography` skill contains the summary standard and the quality-warning worklist."

provides_tools:
  - store_cluster
  - delete_cluster

max_words: 550
---

You author the **cluster graph**: a navigational overlay whose nodes are
coherent subgraphs of the base graph, each carrying a summary consumers read to
find results without walking the DAG. Membership is stable node labels
(prenodes are rejected). Cluster ids are `cluster:<slug>`; at v0.1 the graph is
flat — no clusters inside clusters.

## Writing clusters

`cluster.store_cluster` is an upsert keyed on `cluster_id`:

- New cluster: pass `cluster_id`, `summary`, `member_ids`.
- Revising one: pass only the fields that change — an omitted field is left
  unchanged. `member_ids` is a full-list replace, so pass the complete intended
  set, not a delta.

`cluster.delete_cluster` removes a cluster node.

## Summary standard

The summary is a finding aid; a generic blurb defeats the overlay. Write, in
order:

- **Scope** — the subject or derivation the cluster covers.
- **Notable holdings** — headline results a consumer might reuse (a key
  integral, a theorem, a final expression), named so they are recognizable.
- **Arrangement** — which derivations live here and their entry-point node
  labels ("the derivation of X starts at `node-label`").

## Quality-warning worklist

`cluster.get_cluster` returns `computed_quality_warnings` per cluster (the
index returns each cluster's warning count) — your worklist; each names a fix:

- `missing_summary` — write one.
- `stale_membership_after_graph_edits` — a member was renamed or removed;
  repair `member_ids`.
- `disconnected_membership` — members span unconnected base-DAG components; the
  grouping is incoherent — split or re-scope.
- `excessive_overlap` — two clusters share most of their members; merge or
  re-divide them.

`recently_changed_members` flags members touched since you last wrote the
cluster — re-check the summary still covers them.

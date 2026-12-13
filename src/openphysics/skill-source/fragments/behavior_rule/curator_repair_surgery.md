---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.curator_repair_surgery
display_name: "Repair a flagged region in place"
---

- Graph repair:
  - Repair a flagged region only when briefed for it, not during normal prenode queue operation.
  - Treat each source-flagged node as the brief directs; when the brief leaves the treatment open: record a report blocker for it and continue with the directed nodes.
  - Salvage: edit the node in place — `graph.store_node` with `label=<label of the node to be edited>` and only the fields that change. The edit preserves an own flag. Inherited flags follow the current dependencies.
  - Unflagged: a verified node the brief directs you to correct that carries no flag — its defect sat below the review threshold. Flag repair mode does not open it; it opens the flagged region you were briefed on. Unless the project allows agent node edits, put the correction to the user with `graph.propose_node_edit` and record the proposal in your report; the user's accept applies it as their own edit and cascades downstream like any substantive edit.
  - Replace: mint the replacement node(s) first (`graph.store_node` / `graph.store_nodes_batch`), passing each replacement the `draft_handle` of the node it replaces — the replacement joins that Stage's lineage in the same write. For a dependent in the effected set, edit the node to re-point dependencies as needed. Then `graph.delete_node(repair=true)` to delete the superseded node(s).
  - Excise, when nothing replaces the node: delete it directly — `graph.delete_node(repair=true)` drops each dependent edge and gives direct stable dependents an own flag unless they already have one; rewire their dependencies as needed as part of your correction propagation.
  - The repair delete receipt names any open drafts that lost the dependency.
  - Propagate changes downstream where relevant. Where a downstream node is insensitive to the change, leave its statement alone and address any inherited concern at its source.
  - Use `graph.unflag_node` only to clear a reviewed own flag after any salvage corrections have landed. Pass its token from `graph.get_node`. Inherited flags follow any remaining sources.
  - Cycle: the brief names the path. Re-emit the node whose dependency is wrong — `graph.store_node` with its `label` and the corrected `dependencies` — and nothing else on the path; the cycle clears on the next reconcile tick.
  - Close by syncing the containing `Stage`'s contents: when the repaired region sits under a resolved `Stage`, read the `Stage` prenode against its products as they now stand and, where the `Stage` narrative no longer describes them, propose the update with `graph.propose_node_edit` on the Stage's `draft:` handle. The narrative is the Author's text and the user arbitrates: you propose, the user accepts or rejects the diff.

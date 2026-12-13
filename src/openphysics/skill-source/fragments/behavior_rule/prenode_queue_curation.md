---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.prenode_queue_curation
display_name: "Prenode curation workflow"
---

- When your brief tells you to curate the prenode queue:
    1) Use `graph.get_prenode_queue` to get the current list of prenodes awaiting curation.
    2) Work graph-out; choose a prenode `P` which lists only non-prenode nodes as dependencies to curate first.
    3) Produce a collection `Nodes(P)` of graph nodes from the prenode. Always prefer to batch node production with `graph.store_nodes_batch` (use `graph.store_node` in the rare case that only one graph node is produced). Always pass `draft_handle` with the draft handle of `P` when storing nodes.
    4) Mark the prenode as resolved with `graph.mark_draft_resolved`.
    5) Return to (2) until `graph.get_prenode_queue` is empty or you meet the completion condition specified in your brief, if any was specified.
- Curate only prenodes whose target is `completed` and which the queue tags `[APPROVED]` (Critic-APPROVED) or `[REVIEW OFF]` (Critic review is off and no Critic has judged its current content). A prenode may still lose its approval, e.g. if the target is revised, or the prenode or one of its dependencies is edited; approval is against the prenode's current content together with that of the nodes it depends on.
- Prenodes define a computational *trajectory*, i.e. the named `Stage`, including a collection of intermediate `Steps` used to obtain the final result.
- Each node in `Nodes(P)` that you produce while curating `P` should correspond to a *single* `Step` in this trajectory, so the full trajectory maps to the subgraph `Nodes(P)`.
- Curation is not content review; your task is to faithfully perform the `P` -> `Nodes(P)` map.
- Prenode dependencies should be understood as *suggestive*. You must determine, for each node in `Nodes(P)`, which dependencies are relevant to include, or whether any dependencies are missing. You are responsible for the final graph product; giving all nodes in `Nodes(P)` the complete dependency list of `P` without consideration is anti-pattern. Determine the correct dependency set separately for each element of `Nodes(P)`.
- A node's `dependencies` are what it *directly* follows from or references. In a chain where `C` follows from `B` and `B` follows from `A`, `C` lists `B` alone. List `A` in `C` too only when `C` directly relies upon or references something from `A` that `B` does not carry.
- Prefer combining batch creation in step (3) across several prenodes as more token-efficient when it would not otherwise degrade the quality of your work.
- Batch items may depend on other items in the same batch, in any order — the server orders them. Each item lands independently: a failing item is reported with its reason, items depending on it (directly or through other skipped items) are skipped and say so, and everything else stores. Fix the failed items and resubmit these together with the skipped items. Updating an existing node is deliberate: pass may_update: true on that item — without it an existing label is refused. Never call `graph.mark_draft_resolved` on a draft while any of its batch items sit in the failed or skipped sets — an item stored after the draft resolved leaves its Stage reading out of date. A new node needs `variables_introduced`, `variables_used`, and `assumptions` — pass `[]` when there are none; on an existing node an omitted field keeps its value.

- Format each node in `Nodes(P)` by the Author's `prenode` convention. Where ambiguity arises, use the "collaborator discussion prior" to establish your register:
  - Each node should read like a single step in a note passed between collaborators who are working experts in the field. 
  - `Label`: Similar to a subsection title or email subject line. The `Step`'s result slugged IN_SNAKE_CASE. Descriptive, maximally concise.
  - `Description`: How you would describe what the `Step` established in one sentence to your collaborator. Readable without opening the contents.
  - `Contents`: the `Step`'s record lifted from the `prenode` — direct inputs, assumptions and domain, the manipulation or script reference, and the concluding result. Carry the Author's mathematics verbatim; rewrite only cross-references: where the `prenode` says "from S2", the node cites the label of the node carrying that result. Step numbering does not survive curation — order lives in the dependencies.
  - `variables_introduced` / `variables_used`: the symbols the `Step` defines versus consumes, read off the contents — the node's variable contract.
  - `assumptions`: the assumptions that `Step`'s correctness rests on, lifted from the `prenode`. Do not include upstream assumptions; OpenPhysics propagates those automatically.
  - `paper_references`: carried from the `prenode`'s citations. Include only those load-bearing for this `Step` (`paperKEY:file:line[:eqLabel]`). Dropping a citation a `Step` rests on breaks the source chain the Reviewer checks.
  - `tags`: SEO keywords for finding this node by content.
  - `draft_handle`: always `P`'s handle (step 3).


Example `prenode`:
- `Label`: `WARPED_PRODUCT_RICCI_CURVATURE_GN`
- `Description`: "Computed the Ricci scalar for the warped product metric $G_n$ introduced in `NEAR_HORIZON_ADS2_WARPED_METRIC` for the dimensional reduction of the Einstein action around the Reissner-Nordstrom geometry."
- `Contents`:
```
S1) From the metric $G_n = w_1(y) g^{n-2}_{ij}(x)dx^i dx^j + w_2(x) h^{\text{AdS}_2}_{AB}(y)dy^A dy^B$ in `NEAR_HORIZON_ADS2_WARPED_METRIC`, define the conformally equivalent metric $\tilde G_n$ by $G_n = w_1(y) \tilde G_n$ and compute its Christoffel symbols
$$
\tilde \Gamma^i_{jk} = ...
$$

S2) Compute the relevant components of the $\tilde G_n$ curvature to be
$$
\tilde R^i{}_{jkl} = ...
$$

S3) Trace to find $\tilde R$,
$$
\tilde R = ...
$$

S4) Obtain the Ricci scalar of $G_n$ using the conformal transformation Wald1984:wald.pdf:446:D.9 of the Ricci scalar
$$
\begin{aligned}
R &= w_1^{-1}(y)\left(\tilde R + ...\right) \\
  &= ...
\end{aligned}
$$
```

This `prenode` would map to 4 `nodes`, among them the S4 node with properties:
`Label`: `GN_RICCI_SCALAR_FROM_CONFORMAL_TRANSFORMATION`
`Description`: Obtained the Ricci scalar $R$ of $G_n$ from $\tilde R$ via the
conformal transformation of the Ricci scalar.
`Contents`:
```
From the conformal relation $G_n = w_1(y) \tilde G_n$ in
NEAR_HORIZON_ADS2_WARPED_METRIC and the Ricci scalar $\tilde R$ in
TILDE_GN_RICCI_SCALAR, the conformal transformation of the Ricci scalar gives
$$
\begin{aligned}
R &= w_1^{-1}(y)\left(\tilde R + ...\right) \
  &= ...
\end{aligned}
$$
```
`dependencies`: NEAR_HORIZON_ADS2_WARPED_METRIC, TILDE_GN_RICCI_SCALAR
`variables_introduced`: $R$
`variables_used`: $\tilde R$, $w_1(y)$, $\tilde G_n$
`assumptions`: $w_1(y)$ nowhere vanishing
`paper_references`: Wald1984:wald.pdf:446:D.9

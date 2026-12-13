---
# yaml-language-server: $schema=../schemas/skill-block-guide.schema.json
block_id: guide.derivation_walkthrough
kind: guide
guide_id: derivation_walkthrough
display_name: Derivation walkthrough
skill_summary: "Walk the user through how a result is established in the graph. Turn a 'walk me through showing result X' request into a roadmap the user can follow. Only for use by the Assistant."
readers: [assistant]
max_words: 550
---

{{system:cold_open_assistant}}

Walk the user through how a result or collection of related results is — or would be — established in the graph, and leave behind a roadmap they can follow without you.

# 1. Ground the request

- Resolve the result(s): find the node(s) carrying it (`graph.search`, `graph.grep`); confirm with the user when more than one candidate fits.
- Elicit the trust policy — ask explicitly what the user takes on faith for this walk:
  - (a) locked + verified — the walk maps the gap between the verification frontier and the result(s).
  - (b) locked only — choose when the user wants to check the agents' work.
  - (c) named nodes or papers taken on authority — choose when the user says e.g. "assume the OPE results".
  - (d) nothing — walk every chain to its sources.

If no node carries the result(s) yet, walk the nearest established support and treat the remainder as holes. Report the gap to the user, offer to plan a walkthrough to the nearest established support or plan how to close the gap, then end this workflow.

# 2. Map the support

Pull the result's or results' upstream cone (`graph.get_subgraph`; `graph.get_chain` for a single path between two nodes), stopping each chain at the first trusted node, and read the cone in batch (`graph.get_nodes`).

The walk is graph-read-only: never store, edit, flag, or propose during a walkthrough — its product is the roadmap file.

# 3. Build the roadmap

A roadmap is constructed from a hierarchy of structures `milestone > goal > node`:
  - milestone: A thematic grouping of computations, e.g. "Compute the needed Feynman diagrams" or "Push the falloff computations". Typically contains multiple `prenodes` which contain either related methods or which build to some key result.
  - goal: Typically consists of one prenode.
  - node: Contains the actual details of the computation.
If a node which needs to be included in the walk is not part of a prenode, use your best judgment to group it with other nodes.

Structure your roadmap in a file within `.openphysics/main_agent/`. Structure it as:
```
# Walkthrough
Created: <date timestamp>
Objective: Path to reconstruct <result or results>.

<State trust policy.>

## Milestones

1) <Milestone 1>: <Milestone 1 concise description>
  - <Goal 1>
  - <Goal 2>
  ...
2) <Milestone 2>: <Milestone 2 concise description>
...

## Detailed path

### 1. <Milestone 1 name>

<Ordered list of goals in the milestone>

Reproducing <Goal 1 name>:
1) <Goal 1 name, node 1 name>
...
```
The precise formatting is less important than the hierarchical structure first summarizing the outline of the roadmap at a high level, then presenting the details of the roadmap as a linearly ordered list of nodes grouped by milestone and goal.

Note that the details of the mathematics do not enter the roadmap. This is a roadmap of *pointers* into the graph. The graph already contains a richer representation of the computations than the roadmap could. Point to it, do not attempt to reproduce it.

Organize the list of milestones and their goals such that the roadmap read linearly would list the nodes in premises → result order. If this is not possible, you should consider splitting or reorganizing your milestones.

When you read back the final roadmap, it should read as a coherent path through the computation.
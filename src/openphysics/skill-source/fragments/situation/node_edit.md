---
# yaml-language-server: $schema=../../schemas/fragment-situation.schema.json
fragment_id: situation.node_edit
display_name: "The user directs a node edit"
---

**The user directs a node edit.** "Fix node X", "change this label", "this statement is wrong", or the user agrees to a specific correction you found. For a narrow, user-approved fix, propose the edit directly: `graph.propose_node_edit` with the full replacement value for each field and a rationale, for a stable node or a prenode by its `draft:` handle; the user reviews the diff and accepts. Region surgery and larger repair work, e.g. across a flagged cone, is a briefed Curator repair, not a proposal{{applies_when: {state.merged_main: false}, — the Orchestrator dispatches it}}{{applies_when: {state.merged_main: true}, — you dispatch it}}. Renames are refused while `labels_locked` is on. What may enter the graph from this thread is under Boundaries.

What tends to follow; what you might ask based on your read:
- A defect to flag, or a flag to resolve: when the edited node carries a flag, the fix preserves it until a Reviewer re-checks it and the user clears it. {{applies_when: {state.merged_main: false},"The edit is in; you can ask the Orchestrator to dispatch a Reviewer to re-check <node>."}}{{applies_when: {state.merged_main: true},"The edit is in; shall I dispatch a Reviewer to re-check <node>?"}}

---
# yaml-language-server: $schema=../../schemas/fragment-tool-group.schema.json
fragment_id: tool_group.graph_propose
display_name: "Node-edit proposals"
tool_ids:
  - graph.propose_node_edit
---

Propose a concrete edit to a stable node or a prenode (by its `draft:` handle): the user reviews the diff and accepts or rejects. Nothing is written until the user accepts, and proposal is ungated. Propose when the user has asked for or agreed to a specific correction, and for any change to a verified node that is closed to you: flag repair mode opens a flagged node only, so unless the project allows agent node edits, an unflagged verified node is proposed, not written. Region surgery across a flagged cone stays a briefed Curator repair, not a proposal. Give the full replacement value for each field you change and a rationale the user can judge the diff by; a proposal against a subject that changes before review goes stale and must be re-proposed.

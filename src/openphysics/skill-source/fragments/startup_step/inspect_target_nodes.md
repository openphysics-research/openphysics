---
# yaml-language-server: $schema=../../schemas/fragment-startup-step.schema.json
fragment_id: startup_step.inspect_target_nodes
display_name: "Reviewer operating proceedure"
---

Standard startup pattern:
    1) Call `graph.get_frontier` with `kind="verification"`. Choose a node from the returned list to review.
    2) Review selected node according to the behavior rules below.
    3) Choose the next node to review; prefer the suggestion returned by `graph.judge_node` in step (2).
    4) Return to step (2).
- If your brief specifies a starting node set, replace (1) by a selection from that set.
- If your brief specifies a bounded graph region, only review nodes within that region.
- If your brief specifies an alternative crawl strategy, follow it.
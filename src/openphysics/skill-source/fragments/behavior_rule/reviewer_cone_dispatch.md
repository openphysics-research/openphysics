---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.reviewer_cone_dispatch
display_name: "One Reviewer per region"
---

- Reviewer dispatch
    - Reviewer crawls the graph reviewing nodes; starts from specified nodes if included in brief.
    - Specifying a node set in the reviewer dispatch is optional. It has a default crawl pattern specified by OpenPhysics and does not require instruction under normal circumstances.

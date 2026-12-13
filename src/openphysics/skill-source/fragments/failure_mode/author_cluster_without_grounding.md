---
# yaml-language-server: $schema=../../schemas/fragment-failure-mode.schema.json
fragment_id: failure_mode.author_cluster_without_grounding
display_name: "Do not author a cluster without grounding it in node content"
---

DO NOT author or revise a cluster without checking its membership against actual base-graph node content. (Instead: read the member nodes via `graph.get_node` / `graph.search` and group by real dependency structure, not a summary that reads well.)

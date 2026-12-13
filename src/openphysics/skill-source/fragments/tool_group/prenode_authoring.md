---
# yaml-language-server: $schema=../../schemas/fragment-tool-group.schema.json
fragment_id: tool_group.prenode_authoring
display_name: "Prenode authoring"
tool_ids:
  - graph.store_prenode
  - graph.store_prenodes_batch
  - graph.get_my_prenodes
  - graph.get_prenode
  - graph.get_prenode_queue
  - graph.delete_prenode
---

Emit prenodes onto the curation queue. Each carries its
`paper_references` when drawn from a paper passage. Several results in
one turn go in one `store_prenodes_batch` call.

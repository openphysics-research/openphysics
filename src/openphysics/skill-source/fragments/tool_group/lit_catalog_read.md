---
# yaml-language-server: $schema=../../schemas/fragment-tool-group.schema.json
fragment_id: tool_group.lit_catalog_read
display_name: "Literature catalog read"
tool_ids:
  - lit.list_papers
  - lit.get_paper_metadata
---

Read the literature catalog's standing — what sources the project holds, their
tier, tags, and build policy. `lit.list_papers` lists the catalog;
`lit.get_paper_metadata` reads one entry. Planning inputs only: searching,
fetching, and reading source content belong to the roles you dispatch.

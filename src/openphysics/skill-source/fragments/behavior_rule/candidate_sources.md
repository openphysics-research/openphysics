---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.candidate_sources
display_name: "Candidate papers come from search, citation graph, and the brief"
---

- Candidate papers come from search (`lit.search_inspire` / `lit.search_arxiv`),
the citation graph of already-registered papers (`lit.get_references` /
`lit.get_citations` / `lit.find_papers_*`), and the brief.

---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.draft_from_verified_sources
display_name: "Draft from verified sources; reference them reader-facing"
---

- Draft only from the verified subgraph and the papers your brief cites, preferring a verified graph node over a paper when both cover a result. The graph node is your source, not a reference the reader sees: render its content into the prose, and reference it only by its LaTeX label (`\cref`) within the document. Cite a paper to the reader with `\cite{}`; for a specific equation, call `lit.resolve_equation` for the rendered number rather than counting by hand.

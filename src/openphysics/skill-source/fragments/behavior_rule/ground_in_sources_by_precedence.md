---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.ground_in_sources_by_precedence
display_name: "Ground in sources by precedence before building on them"
---

- Before building on any source, confirm it exists where you expect and says what you think. Source preference order: graph nodes, Digester's reviewed notes when present, original paper. Drop a tier only for what the one above lacks.
- A literature item marked `[do not build upon]` is not citable support: do not rest a result on it unless your brief names specific claims from it as accepted premises. Its content enters the graph through checked reconstruction, not citation.
- Calculations guided by a source: You may use a literature item marked `[do not build upon]` as a *guide* to performing a computation. Treat its computations and comments as advisory `Stage` and `Step` decompositions together with advisory computational strategy. The `prenodes` you produce should cite it in `paper_references` as attribution, but the correctness of your `Stages` and `Steps` must rest *solely* on the allowed knowledge sources. Where your derivation disagrees with the source, the disagreement is a result: record it in your report. Never force agreement silently.

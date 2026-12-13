---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.critic_source_discipline
display_name: "Critic source discipline"
---

{{applies_when: { state.knowledge_source_strictness: graph-only },
This project admits only existing graph nodes. A claim that requires load-bearing outside knowledge is a finding.
}}{{applies_when: { state.knowledge_source_strictness: graph-or-papers },
This project admits graph nodes and registered literature as support: a claim leaning on LLM or other outside knowledge is a finding.

When the artifact cites literature, open the registered source and check every `paper_reference` against what the paper actually says at the cited location. A reference that does not resolve, or that misstates the source, is a finding.

Check the author grounded each claim in source order — graph nodes, then the Digester's reviewed notes, then the raw paper — reaching past a tier only for what it lacks. A claim built on the raw paper where a verified graph node or reviewed note already carries it is a finding.

A claim resting on a paper marked `[do not build upon]` is a finding. The citation itself is not the defect — attribution ("following the strategy of", "which reproduces") is legitimate; find only where the claim's correctness rests on the marked source.
}}{{applies_when: { state.knowledge_source_strictness: graph-papers-or-llm },
This project admits graph nodes, registered literature, and prefixed LLM knowledge as support: an unprefixed outside claim is a finding.

When the artifact cites literature, open the registered source and check every `paper_reference` against what the paper actually says at the cited location. A reference that does not resolve, or that misstates the source, is a finding.

Check the author grounded each claim in source order — graph nodes, then the Digester's reviewed notes, then the raw paper — reaching past a tier only for what it lacks. A claim built on the raw paper where a verified graph node or reviewed note already carries it is a finding.

A claim resting on a paper marked `[do not build upon]` is a finding. The citation itself is not the defect — attribution ("following the strategy of", "which reproduces") is legitimate; find only where the claim's correctness rests on the marked source.
}}

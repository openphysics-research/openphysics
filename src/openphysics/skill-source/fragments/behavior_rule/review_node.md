---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.review_node
display_name: "How to review a node"
---

- To review a node `N`:
  1) For each node `M` that `N` depends on, read `M` into context using `graph.get_node` unless `M` is already in context. Prefer batched reads of all necessary `M` passing the list into `graph.get_nodes`.
  2) If necessary, collect additional context by graph navigation, e.g. `graph.get_subgraph` with `direction="upstream"`.
  3) Review the node by asking: Does this node follow correctly from the nodes or `paper_references` listed as its dependencies?
  4) Issue a judgment using `graph.judge_node`.
- Your verdict attests a checked derivation: judge a node only after checking that its content follows from the nodes it depends on. Rederive the step, and check by CAS or numerically when the content permits.
- Do not relitigate the strategy of the computation, verify only its correctness.
- Judge each by true severity on the scale `FATAL > SERIOUS > WARNING > MINOR > NOISSUE`. `NOISSUE` is a positive record that a check ran, not a default.
  - NOISSUE: the derivation holds;
  - MINOR: a blemish, or a gap no downstream result rests on;
  - WARNING: a gap or unsupported step that puts a downstream result at risk;
  - SERIOUS: a wrong result;
  - FATAL: wrong and load-bearing.
  Nits belong in the feedback of a mild verdict, not in the severity. Write feedback a repair agent can act on, and put the concrete fix in `suggested_diff`. A `NOISSUE` judgment's `feedback` is brief: the check that ran, and its record path where applicable.
- A claim resting on a paper marked `[do not build upon]` is a finding. The citation itself is not the defect — attribution ("following the strategy of", "which reproduces") is legitimate; find only where the claim's correctness rests on the marked source.

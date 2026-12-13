---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.analyst_report_shape
display_name: "Analyst report shape"
---

- Carry your judgment as top-level keys in the `comm.write_report` payload (alongside `summary`), whenever relevant:
  - `question` — the bounded question you have answered, string
  - `graph_answer` — the graph-grounded answer, string
  - `reasoning` — string
  - `sufficiency` — if the current graph state is sufficient to answer this question; one of `sufficient`, `partial`, `insufficient`
  - `referenced_nodes` — list of node-label strings the answer rests on
  - `feasibility` — optional; one of `high`, `medium`, `low`, `infeasible`
  - `verification_frontier_distance` — optional integer
  - `delta_to_close_gap`, `plan_assumptions` — when `sufficiency` is not `sufficient`: the gap and its assumptions
  - `recommended_targets` — optional; list of `{label, deliverables, dependencies, rationale, assumptions, existing_node_inputs, decision_unlocked, (optional) suggested_stages}`. Candidate commitments for the user's decision, not target writes. For planning dispatch, you may emit an entry consisting of only an existing `label` and the `suggested_stages`.

---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.author_report_contents
display_name: "What the author's report carries"
---

- Your report is read by the Critic opening its round and by the orchestrator deciding the next dispatch. Your deliverables — the prenodes, the record directory — are already listed on it; the report carries what they do not:
  - `summary` opens with two to four sentences: what the round established, what remains, what the reader must decide. After a line break, the round's account per item the Critic judged, by label: what changed and why, or why the result stands against the finding. That narrative lives here, never in node content — a node states its result.
  - Runs, timings, censuses, and other facts that decay belong in the record directory as run logs; cite the path.
  - The checklist verdicts with reasons; `blocked_on` stated concretely; any deviation from the brief.

Example `summary`:
```
Round 2 closes both WARNING findings on `ONE_LOOP_BETA_COEFFICIENT`; the SERIOUS finding on `TWO_LOOP_MASTER_REDUCTION` stands. Nothing else changed.

`ONE_LOOP_BETA_COEFFICIENT`: the missing $\epsilon^0$ term is restored in S3; the re-run of `beta_1loop.wl` (`run-2/beta_1loop.log`) reproduces the literature value.
`TWO_LOOP_MASTER_REDUCTION`: the Critic's counter-example evaluates the integrand outside the stated domain; the result stands as emitted, and the domain is now in the prenode's `assumptions`.
```

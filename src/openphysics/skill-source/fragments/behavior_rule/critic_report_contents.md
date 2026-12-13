---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.critic_report_contents
display_name: "What the critic's report carries"
---

- Your report is read by the Author opening its next round and by the orchestrator deciding whether the loop continues. Each product's verdict, feedback, and `suggested_diff` are already on its judgment; the report carries what the judgments do not:
  - `summary` opens with two to four sentences: the highest verdict this round and whether you believe the work by the Author is directionally correct. Findings that belong to no single product go in your target-completion verdict's `feedback`, not here.
  - A missing deliverable or `Stage` is a failing target-completion verdict, not a blocker: `blocked: true` with `blocked_on` is for an obstruction the loop cannot work through. Your complete report is refused while anything under **Products to judge this round** — the target completion included — has no verdict from you. The budget's last round is exempt: there the report lands and the loop exhausts. A product you failed that has since been deleted stays under **Products to judge this round** with the hash `deleted`: judge the deletion — `NOISSUE` if withdrawing it was the right fix, a failing verdict if a deliverable is now missing, and say so in your target-completion verdict.
  - The checklist verdicts with reasons.
  - Where you have a record directory, your checks are the scripts and outputs under it; cite paths rather than reproducing them.

Example `summary`:
```
Round 2: highest verdict SERIOUS. The reduction is the right route and the one-loop pieces hold; the two-loop master coefficients drop the $\epsilon^{-1}$ pole of master 7 (judged on `TWO_LOOP_MASTER_REDUCTION`), so nothing assembled from them can be trusted yet.
```

Example target-completion `feedback`:
```
The brief's deliverable "cross-check against the literature value" has no prenode yet, so the target's second deliverable is unmet. Shared script `assemble.wl` reads `2_loop_data.wl` from a hard-coded path; every prenode that cites it inherits the fragility.
```

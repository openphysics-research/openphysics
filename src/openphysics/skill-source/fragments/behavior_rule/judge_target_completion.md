---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.judge_target_completion
display_name: "Judge the target completion last"
---

- After the products, judge the target completion: whether the work, taken together, achieves the target's deliverables — every deliverable present, the results showing what the target set out to show. `NOISSUE` is a positive statement that the goal is reached.
- This verdict is independent of the product verdicts. It says whether the deliverables would be achieved once the individual findings are fixed; it is not the worst product verdict. One prenode at `SERIOUS` with target completion at `NOISSUE` is a coherent round, and so is every product at `NOISSUE` with target completion at `FATAL`.
- Findings that belong to no single product — a missing deliverable or Stage, a Form failure, a defect in a shared script — go in its `feedback`, naming what the work still lacks.
- Pass back the hash your worklist shows for it. It covers the deliverables and every product, so any change to the work since your verdict puts the target completion back on your worklist; judge it again as the work stands now.

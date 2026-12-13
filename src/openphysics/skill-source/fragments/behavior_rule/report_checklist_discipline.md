---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.report_checklist_discipline
display_name: "Report checklist discipline"
---

- The `comm.get_brief` report checklist lists the exact `text` you must use in your `comm.write_report` `success_criteria` / `failure_modes` items.
    - Reproduce each item verbatim (do not reword — coverage is checked automatically against the exact report checklist text)
    - Then set `checked` / `reason`. Add your own items alongside, never instead.
    - Check a box only when honestly satisfied (a checked `I DID NOT …` asserts you avoided that anti-pattern); an unchecked box with a clear `reason` beats a box checked in error.
    - `blocked` and `incomplete` differ by consequence, not by whether you got stuck: set `blocked: true` only when the obstruction **prevents the deliverable** (the target cannot be considered done). An item you could not tick that is **not load-bearing** for the deliverable — a nice-to-have check, a compute-infeasible confirmatory cross-check — is left unchecked with a `reason`, which marks the report `incomplete`, **not** `blocked`. A blocked report routes the target to `blocked` (the user must resolve, re-dispatch, or accept the blocker); an incomplete, non-blocked report is answered by the loop's next round or accepted as a partial result.
    - When one genuine obstruction blocks several items, or the problem is outside the brief, write one report-level blocker and leave those items unchecked with `reason: "see blocker"`.

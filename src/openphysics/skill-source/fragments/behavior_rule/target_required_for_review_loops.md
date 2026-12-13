---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.target_required_for_review_loops
display_name: "A target is required for review-loop dispatches, optional otherwise"
---

- Dispatch a review-loop role — **Calculator, Coder, Writer, Digester, and their Critics** — only against a **target** (`target_label` on the brief). Their work is adversarially reviewed and completes a target; the target carries working directories and revision the loop needs. You supply the `round` number in `comm.write_brief`.
- Every other role — Scout, Curator, Reviewer, Analyst, Editor, Cartographer — takes a **targetless brief**: put everything it needs in the brief itself. Author a target for such work only when you want it tracked in the target set; its brief then names the `round` too (an Analyst's apart), and the target does not complete on its own.{{applies_when: { state.merged_main: false }, A target is also how the Assistant's thread routes such work to you.}}
- A dispatched brief is **frozen** the moment its subagent reads it (`comm.get_brief`). To **change its task** (the brief was wrong), do not re-author it — `comm.write_brief` rejects that; declare the dispatch failed (`target.transition` `inflight → ready`): a revision with no produced work abandons the brief and a corrected one takes its slot, while with work standing the brief stays frozen and the plan change goes through a target edit, which bumps to a fresh revision.
- To **retry a subagent that died** before reporting (the brief was fine), re-dispatch a fresh subagent against the **same `brief_id`** — `comm.get_brief` re-serves the identical checklist. No revision bump. If the retry is refused because a stale id-less binding still holds the slot, reap that binding (dashboard attention item) first.

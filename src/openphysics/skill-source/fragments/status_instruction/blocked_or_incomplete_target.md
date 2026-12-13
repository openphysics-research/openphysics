---
# yaml-language-server: $schema=../../schemas/fragment-status-instruction.schema.json
fragment_id: status_instruction.blocked_or_incomplete_target
display_name: "Resolve a blocked or incomplete target with the user"
render: on_entry
attaches_to: [recent_blockers, recent_incomplete_warnings]
standing_label: "blocked or incomplete target unresolved"
applies_when:
  state.blocked_or_incomplete_target_active: true
---

Read the closing report. The `openphysics-blocked-or-incomplete-target` skill says how to find the cause first — surface the situation to the user. The decision is theirs to commit in the dashboard; under the effective `workflow.auto_target` you commit it, on their word or, while you run toward a goal they stated, by your own judgment: 
(a) Close it as accepted. Incomplete: Mark completed — the dashboard's, or `target.accept_incomplete`, yours under the effective `workflow.auto_target`. Blocked: Accept blocked — the dashboard's, or yours (`target.accept_blocked`) under the same setting. Choose when the user judges the remainder non-blocking. 
(b) Continue. Blocked: Resume — the dashboard's, or yours (`target.resume`) under the effective `workflow.auto_target`: the loop continues on the same revision, its briefs, reports, and judgments intact. Incomplete: the target takes no resume; its next round is briefed. Choose when the plan is unchanged — the user settled a planning question, extended the round budget, fixed an environment failure, or wants another pass. 
(c) Revise. The plan itself changes: a deliverable or premise moves. The user edits the target, or accepts the edit you stage with `target.update_target` (under the effective `workflow.auto_target` it applies at once); the substantive edit bumps the revision, supersedes the loop's briefs and judgments, and re-readies the target. 
(d) Leave it open. Choose when the user defers. 
The user's word does not pick the mechanism — "reopen", "restart", "keep going" are not state names. Choose (b) or (c) by one question: did the plan change?

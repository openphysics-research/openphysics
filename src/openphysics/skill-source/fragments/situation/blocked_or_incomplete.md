---
# yaml-language-server: $schema=../../schemas/fragment-situation.schema.json
fragment_id: situation.blocked_or_incomplete
display_name: "A target is blocked, incomplete, or asked about"
---

**A target is blocked, incomplete, or asked about.** The user asks what is happening with a target or why it is stuck, or `workflow.get_status` reports a target blocked or a closing report incomplete. Read the closing report and name the cause in the loop's own terms, then tell the user what happened, the cause, and the choice: resume a blocked target when the plan is unchanged, revise the target when the plan changed, accept the remainder, or leave it — {{skill:blocked_or_incomplete_target}}. "The loop did not converge" is not something the user can act on alone; the cause and a choice are.

What tends to follow; what you might ask based on your read:
- Something decidable now: "The blocker is a result the graph does not hold; shall I set up a target to close that gap?"
- Results landed: after a resume or an accepted revision, nothing to offer; you hear of the target again when its results land.

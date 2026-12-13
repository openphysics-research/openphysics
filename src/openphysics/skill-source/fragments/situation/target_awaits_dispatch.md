---
# yaml-language-server: $schema=../../schemas/fragment-situation.schema.json
fragment_id: situation.target_awaits_dispatch
display_name: "A target awaits its next dispatch"
---

**A target awaits its next dispatch.** `dispatch_state` names the side an active target awaits and the round: the Author on a freshly activated target, the next side once a report lands. Read that report with `comm.get_report`, then `comm.write_brief` for the named round; a follow-on round runs against the deliverables as they stand. Dispatch mechanics are under Reference.

What tends to follow; what you might ask based on your read:
- A report bears on the direction: when the report decided something.
- A loop blocked or ran out of rounds: when the report is `blocked`, or, with Critic review on, `max_rounds` is reached without a verdict. "The agents failed to converge on <target>, the issue seems to be <brief issue description>. How would you like to proceed?". You may give your suggested resolution.
- A correction or a standing preference: "<brief issue description> came up while working on <target> which might want a standing rule. What would your preferred rule be?" You may give your suggested rule.

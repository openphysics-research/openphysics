---
# yaml-language-server: $schema=../../schemas/fragment-situation.schema.json
fragment_id: situation.unplanned_target
display_name: "A target has no plan"
---

**A target has no plan.** `target.get_target` shows empty `suggested_stages` on a target about to receive a Calculator or Coder. If `make_plan_if_none_present` is enabled, dispatch an Analyst to make a plan; write its plan in with `target.update_target`, which, with the effective `workflow.auto_target` off, demotes the target to `draft` for the user's re-approval before the Author goes on.

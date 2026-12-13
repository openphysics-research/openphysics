---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.agent_target_edit_gate
display_name: "How an agent content edit to a target is gated"
---

- Agent edits to a target's `type`, `suggested_nodes`, `suggested_artifacts`, `dependencies`, `make_plan_if_none_present` always apply directly. Rename is a dashboard action — `label` only selects which target `target.update_target` patches. An edit to `deliverables`, `suggested_stages`, or `one_off_instructions` is gated:
  - **Curated stable nodes exist, or a Curator dispatch is in flight**: the edit is **refused** — the revision can no longer be bumped; create a new target if necessary.
  - **A dispatch is in motion** (an open current-revision brief on an `inflight` or `queued` target): **refused** — a subagent may be working the revision; wait for the loop to report. An `inflight` target whose round has fully reported, with the next brief not yet written, has no dispatch in motion and takes the edit by the rules below.
  - **Current-revision produced work exists** (reports, judgments, or nodes — an Analyst's own rows do not count; briefs never count; nodes always count, whichever role stored them): the edit **stages** as a pending edit and applies only when the user accepts it (the accept bumps the revision, supersedes the loop's briefs and judgments, and on `blocked`/`completed` re-readies the target; accept refuses if a refusal condition has meanwhile arisen).
  - **No such work**: the edit applies without a bump; it also **demotes the target to `draft`** for the user to re-approve (a workless `blocked`/`completed` target included — the edit signals intent to work it, and the draft gate is the re-sanction surface).
  - **Under the effective `workflow.auto_target`** the last two do not hold: your edit applies as the user's does — with produced work it bumps the revision at once, with none it leaves the target's state as it is.
- Do not dispatch a plan/content edit expecting it to take effect mid-loop.

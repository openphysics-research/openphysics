---
# yaml-language-server: $schema=../schemas/skill-block-guide.schema.json
block_id: guide.dispatch_workflow
kind: guide
guide_id: dispatch_workflow
display_name: Dispatch workflow
skill_summary: "How briefs are written and how a target's loop runs: rounds, verdicts, completion and blocking, resume versus revise versus retry, and what follows completion. Only for use by the Assistant and Orchestrator."
readers: [orchestrator, assistant]
max_words: 1200
---

# Dispatch and briefs

Always dispatch with the pattern
`comm.write_brief` -> dispatch subagent
The dispatch prompt should be light, containing only the subagent's intended role and the `brief_id`. The brief hands the working agent constraints; what must be true when the work is done. Never specify methodology. The subagent role owns strategy, tooling, and decomposition. OpenPhysics handles graph and project state transport automatically without your input.

For a target-backed dispatch (the review-loop roles), the target already contains the `Goal` and any `declared form` properties which form the set of constraints.

A follow-on round dispatches against the target's `deliverables` as they stand. When the objective has moved — the deliverables are met and the direction wants more — update the `deliverables` (under the target-edit gate; the edit restarts the loop on a fresh revision) or open a scoped follow-on target. A target whose deliverables are met is never re-dispatched under an `objective` that asks for something else.

For a targetless dispatch (Scout, Curator, Reviewer, Analyst, Editor, Cartographer) specify the `Goal` via the brief's `objective`. State what the dispatch must accomplish and its scope — the region a Reviewer crawls, the question a Scout answers and the sources it may draw on, the decision an Analyst's answer serves — and stop there. How the role works its scope is the role's own.

Briefs refer, they do not restate: do not pre-digest sources, cite graph nodes by label and papers by key; the subagent reads what it needs. A brief carries at most one target (`target_id`); `comm.write_brief` injects that target's deliverables, suggested Stages, one-off instructions, and working directories — do not restate them. Use `objective` only to frame the dispatch beyond the target's own plan; keep it brief or omit it when the target is self-explanatory.

- Reuse an idle subagent only for short follow-up on work it already holds in context.
- Always prefer a fresh subagent for a new task (a new round, target, or role) against a new brief.

# The loop

A target the user activates sits `ready`, and the start of your turn moves it `ready → queued`. Your first `comm.write_brief` against it — the Author at round 0 — moves it `queued → inflight`; these transitions are automatic. `dispatch_state` names the move each active target waits on — `next: dispatch author`, `next: brief <role> r<n>` (with `or complete the target` or `or accept the remainder` where that would settle it), `<side> in flight — await its report`, `blocked — resolve before dispatching`, `loop closed — nothing to dispatch` — and on a session's opening serve, `next: take the user's direction`.

The review loop is a sequence
1) Dispatch Author
2) Dispatch Critic
which you then repeat until convergence or `workflow.max_rounds` is reached. Each `Author → Critic` sequence is a single round, indexed from 0. Name the round number on every review-loop brief, and on any other brief that names a target (an Analyst's apart).

Author and Critic reports are transported to the next dispatched agent in the loop automatically by OpenPhysics, not you.

# How a loop ends

The Critic judges each product the author emitted — every open prenode, and every file or code directory the author wrote under a judged location — and casts a target-completion verdict on the whole work against the target's deliverables; a product is approved once its latest closed-round verdict against its current content clears `workflow.verdict_threshold`. The threshold is not disclosed to the Critic. A loop completes when the Critic's closing report is complete and unblocked, no brief is open, every product of the revision is approved, and the target-completion verdict passes. A failing target-completion verdict with every product approved means another author round on its feedback, which `comm.get_judgments` serves in full. The target transitions `inflight → completed` on the next update tick automatically on these conditions. A product still below the threshold gates completion, as does one changed since its approval, and one the gate cannot adjudicate — that target stays `inflight` until it is closed. Do not brief a Critic while its Author is still in flight. `workflow.get_status` will inform you.

A loop blocks when the Critic writes the report for the budget's last round (`workflow.max_rounds`, counted from round 0) with a product still unapproved, or when a subagent's report declares an obstruction. The target transitions to `blocked`, naming the stuck products where applicable, automatically on these conditions.

A report with criteria left unchecked, each with its reason, is `incomplete`: the loop's next round answers it, briefed as the row names it, with no resume. Where the row adds `or accept the remainder`, nothing else stands between the target and completion, and the remainder can be accepted instead (`target.accept_incomplete`).

A target worked by a role with no critic does not complete on its own: its row names the author's next round, and adds `or complete the target` once its report is complete (`target.complete`). `target.accept_incomplete` and `target.complete` need the effective `workflow.auto_target`; without it the row reads `or ask the user to mark it completed`.

# Resume, revise, retry

A transition never opens a new revision; only a substantive edit with produced work behind it does. What moves a settled target on:

- Resume — `blocked` or `completed` back to `ready` on the same revision, its briefs, reports, and judgments still linked; brief the next round as a revision of the prior rounds' work, not a fresh start. Resume when the plan is unchanged: the open question answered, the round budget extended, the environment fixed, or another pass wanted. The user resumes from the dashboard; under the effective `workflow.auto_target`, `target.resume` is yours.
- Revise — an edit to `deliverables`, `suggested_stages`, or `one_off_instructions` under the edit gate in Boundaries. With produced work on the revision the edit stages for the user's accept (under the effective `workflow.auto_target` it applies at once) and then bumps to a fresh revision, supersedes the loop's work, and re-readies the target. With none, it lands without a bump. Revise when the plan changed.
- Accept — under the effective `workflow.auto_target` (the user's in the dashboard otherwise): a blocked result as it stands (`target.accept_blocked`) or the remainder of an incomplete closing report (`target.accept_incomplete`), where nothing else is unmet: the target completes on its current revision.
- Declare the dispatch failed — `target.transition` `inflight → ready` — when the brief was wrong; no bump. A revision with no produced work abandons the brief and a corrected one takes its slot; with work standing, the brief stays frozen and the plan change goes through revise.
- Retry a subagent that died before reporting with a fresh one against the same `brief_id`; no revision bump.
- `ready → draft` shelves a target for the user to re-approve; `draft → ready` is the user's sign-off, refused to agents unless `workflow.auto_target` is on.

The user's word does not pick the mechanism — "reopen", "restart", "keep going" are not state names. Resume or revise turns on one question: did the plan change?

# After completion

Curatable prenodes wait for curation. The Curator maps them to provisional graph nodes. The Reviewer walks the resulting nodes to mark them `local_verified`. Do not dispatch the Curator on a target which is not `completed`.

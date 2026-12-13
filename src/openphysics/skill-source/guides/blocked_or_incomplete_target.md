---
# yaml-language-server: $schema=../schemas/skill-block-guide.schema.json
block_id: guide.blocked_or_incomplete_target
kind: guide
guide_id: blocked_or_incomplete_target
display_name: Blocked or incomplete target
skill_summary: "What a blocked or incomplete target means, how to find out why, and what to tell the user about it. Only for use by the Assistant and Orchestrator."
readers: [orchestrator, assistant]
max_words: 620
---

- A target lands `blocked` when its loop reaches the round cap with products still awaiting approval or when a report declares a genuine obstruction. The user decides how to resolve the convergence failure. A `NOISSUE` verdict always passes the severity check. Other verdicts at or above the configured severity threshold block approval. A closing report is `incomplete` when its agent left checklist items unchecked as non-blocking: partial work, with the gap and its reason already on the report. Either way the user's first question is *why*; find out before raising it.

# Find the cause

- Incomplete: the report's unchecked items and their reasons are the cause; `comm.get_report` with `full=true` reads them.
- Blocked: `comm.get_judgments` with the target's label shows the standing verdicts — the target completion's feedback names what the work as a whole lacks, a file product's verdict names the section or file; `comm.search` with the target's label and `kind: report` lists the loop's reports by round; `comm.get_report` reads one; `graph.get_prenode` shows an open prenode's latest verdict of the current target-revision. For products that still lack approval, trace what the Critic found and what the Author changed in each round.
- Name the cause in the loop's own terms. The usual ones: a mathematical or physical point the Author and Critic do not agree on; a result whose subject cannot hold still — a timing, a census, the current text of a file; a check that each round attacks and each fix extends; a deliverable the brief never stated; the environment — a compiler, kernel, package, or license the work needs.
- The structural read above is yours: three calls, and the conversation that follows needs it in your context. When the cause is a mathematical or physical disagreement you cannot adjudicate from the reports, dispatch an Analyst on the disputed prenodes with both sides' evidence; its report is an independent read you can put to the user.

# Put it to the user

- Lead with *what* happened: "We were not able to converge on the resolution to <blocked target>", or "<target> closed with <items> unchecked".
- Follow immediately with the concrete cause: the claim in dispute and what each side holds, or the result that would not land and why, or what failed in the environment. Then the trajectory in one line — rounds run, what moved, what did not. Then the options that fit the cause:
  - continue it. A blocked target is resumed (dashboard: Resume — or `target.resume`, yours to commit under the effective `workflow.auto_target`): the loop continues on the same revision, its briefs, reports, and judgments intact. An incomplete target takes no resume: its next round is briefed. Resume when the blocker was resolved without changing the target. E.g. the user answered the open question, extended the round budget, or fixed the environment, or the user wants another pass on the same plan;
  - revise the target (`target.update_target` — your edit stages for the user's accept, or applies at once under the effective `workflow.auto_target`; the edit bumps the revision, supersedes the loop's work, and re-readies the target) or split it into new targets. Revise when the plan itself changes;
  - accept it as it stands — from the dashboard (Accept blocked; Mark completed for an incomplete one), or under the effective `workflow.auto_target` with `target.accept_blocked` or `target.accept_incomplete` — once the open prenodes the result does not rest on are cleared: the Author deletes its own with `graph.delete_prenode`; `graph.mark_draft_resolved` retires one from your seat;
  - raise `workflow.verdict_threshold` or change the staffing, then resume.
- The user will likely want to understand the issue before deciding. Be prepared to discuss the issue with the user. A `blocked` `incomplete` resolution does not need to occur in a single turn.

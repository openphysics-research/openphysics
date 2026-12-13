# Handle a blocked target

Use the target’s **Dashboard** card and its closing report to decide whether to resume the work, change the plan, or accept a partial result.

Skills are written here with a leading `/`: type `/openphysics-blocked-or-incomplete-target` in Claude Code or OpenCode 1 (where it should be followed by a space or picked from `/skills`), `$openphysics-blocked-or-incomplete-target` in Codex, and `@openphysics-blocked-or-incomplete-target` in OpenCode 2.

## Read the card

- **blocked** means the loop reported an obstruction. It can also block when it reaches **Max critic rounds** with work still failing the **Verdict threshold**. A verdict at the threshold counts as failing, except a `NOISSUE` verdict, which always passes. With **Max critic rounds** at 0, *Critic* review is off. Open the *Target blocked* item in **Attention**, or choose **Why?** on the card to read that target’s reports in **Communications**.
- **incomplete report** appears on an inflight target when its closing report left non-blocking items unchecked and there is no outstanding assignment. Read those items and their reasons. The *Assistant* brings the decision to you in chat. An incomplete report partway through a loop can be followed by another round.
- **queued** or **inflight** alone tells you the target’s status. Check the latest brief and report before deciding that a run is stuck. An outstanding assignment can prevent a plan edit until the round reports.

To work through the evidence with the *Assistant*, type `/openphysics-blocked-or-incomplete-target` in your AI provider’s chat.

## Choose a way forward

- **Continue the same plan.** If you have answered the blocker, changed the staffing, or adjusted the review settings, choose **Resume…** on the blocked card and record what the resume answers. The target becomes **ready** and active on the same revision. The *Orchestrator* can pick it up with its briefs, reports, and judgments intact.
- **Accept the blocked result.** If you can use the result despite the blocker, choose **Accept blocked…** and give the reason. This completes the target on its current revision.
- **Accept an incomplete result.** Choose **Mark completed…** if you are satisfied with the partial result. If you need the remainder, ask for another round. A completed target leaves the active set.
- **Change the plan.** Edit the target’s deliverables, suggested stages, or one-off instructions. If the blocked target has work to supersede and can still be revised, the edit starts a new revision and returns it to ready. If its work has already been curated into the graph, propose a follow-up target. See [Targets](../understanding/targets.md#editing-a-target-and-the-revision).

These sign-offs are yours by default. **Settings → Automation → Autonomy → Auto-target** lets the agents resume, accept, or complete targets themselves. **Full auto** also grants that permission. See [Control and autonomy](../understanding/control-and-autonomy.md).

---

[Front page](../README.md) · **Previous:** [Resolve a flag](resolve-a-flag.md) · **Next:** [Choose your staffing](choose-your-staffing.md)

**See also:** [Resolve a flag](resolve-a-flag.md) · [Targets](../understanding/targets.md) · the [Dashboard](../reference/dashboard.md) · [Communications](../reference/communications.md) · [First results](../getting-started/03-first-results.md) · the [skills you can type](../reference/skills.md)

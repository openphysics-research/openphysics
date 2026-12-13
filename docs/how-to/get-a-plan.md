# Get a plan

Use the *Assistant* to turn a research goal into targets you can start now and a roadmap for the work that depends on their results.

Skills are shown with a leading `/`: type `/openphysics-strategic-planning` in Claude Code or OpenCode 1 (where it should be followed by a space or picked from `/skills`), `$openphysics-strategic-planning` in Codex, and `@openphysics-strategic-planning` in OpenCode 2.

## Plan with the Assistant

1. In your AI provider’s chat, type `/openphysics-strategic-planning` and describe your goal.
2. Work through the milestones with the *Assistant*. It reads the graph and can ask the *Analyst* to investigate a specific question, such as which integrals the project has already computed.
3. For each milestone you can define now, agree on deliverables and have the *Assistant* propose a target. Review the draft on the **Dashboard** and choose **Mark ready** to activate it.
4. For a milestone whose deliverables depend on an earlier result, the *Assistant* records what it is waiting for in a roadmap under `.openphysics/main_agent/`. Return to that milestone when the result lands.

## Get stages for a single target

On the target’s Dashboard card, select **Make a plan if the target has none**. If the target has no suggested stages, the *Orchestrator* calls on the *Analyst* for a plan before assigning the calculation or coding work. The checkbox starts with the value of **Settings → Workflow → Make a plan if none present** when the target is created. Change an existing target’s checkbox to change its behavior.

With the default approval settings, a new plan for a ready target with no work on its current revision returns it to **draft**. Read the stages and choose **Mark ready** again. If the current revision already has work, the proposed changes wait for **Accept** or **Reject**. With **Auto-target** enabled, the agents can apply a plan themselves. See [Targets](../understanding/targets.md#editing-a-target-and-the-revision).

---

[Front page](../README.md) · **Previous:** [Build the literature](build-the-literature.md) · **Next:** [Import a chat or document](import-a-chat-or-document.md)

**See also:** [Targets](../understanding/targets.md) · [The agents](../understanding/the-agents.md) · the [Dashboard](../reference/dashboard.md) · the [skills you can type](../reference/skills.md)

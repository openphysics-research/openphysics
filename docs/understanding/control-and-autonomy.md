# Control and autonomy

This page explains which research decisions stay yours, which you can delegate, and how to authorize a correction to a verified result.

## The rule underneath everything

Agents **verify or escalate**: they do not speculate and they do not assert. When an agent cannot verify a claim it needs — a sign, a limit, which paper is authoritative, which approach to take — it stops and asks rather than stating the claim anyway. An open question reaches you instead of turning quietly into a stated fact. This holds for every agent, the *Orchestrator* included, and it is why a result arrives with its reasoning you can check rather than as an answer you must trust. What the review loop does with that rule is the subject of [The graph](the-graph.md).

## What stays yours by default

Four decisions are yours to make, and under the default settings no agent makes them for you.

- **Readying and activating a target.** A target an agent proposes arrives as a **draft**. It is worked only once you accept it with **Mark ready**, which also makes it active. Which targets are in play stays your decision.
- **Sealing a result.** Use **Lock** on an unflagged verified result you have checked yourself. A locked result's mathematical content is sealed to agents.
- **Correcting a verified result.** Under the default settings agents propose corrections to verified results for you to review.
- **Clearing a flag.** A flag is your check on a result. You can always clear a result's own flag yourself, and under the default settings only you can. A flag a result only inherits is cleared at the result above that has it as its own.

Two more decisions are staged for you rather than taken:

- **A change to a target you already accepted.** If the current revision has produced work, an agent's change to the deliverables, stages, or one-off instructions waits for your **Accept** or **Reject**. With no work yet to supersede, the change applies and the target returns to **draft** for your approval before work resumes. Changes to hints, such as suggested nodes, apply at once.
- **A proposed change to a result.** When the *Assistant* proposes a node edit, you review the diff and decide whether to accept it. You can also accept a correction and clear the node's own flag together. See [Correct a verified node](../how-to/correct-a-verified-node.md).

## How a setting an agent writes is handled

An agent can read and change project settings too. Each change it writes lands in one of three ways, so that choosing what runs on your machine and revisiting a decision you already made stay yours:

- For an ordinary setting still at its inherited value, with nothing set for this project, the agent's value **applies at once**. **Attention** collects these changes in one notice.
- If the setting already has a value set for this project, the agent's change **waits for approval** beside that setting, in **Settings** or on the **Project** page, with **Accept** and **Reject**. Some choices always come to you, including the autonomy switches, **Flag repair mode**, **Max critic rounds**, **Verdict threshold**, integration permissions, changes to staff assignments, and settings that select an executable or its command.
- An agent cannot change your provider or whether project setup is complete; such a change is refused.

A value an agent writes for a whole group of settings is taken apart, and each setting in it is handled on its own.

Which settings this covers, with their defaults, is in [Settings](../reference/settings.md); this page is the principle behind it.

## Knowledge-source strictness

One setting bounds what a calculation is allowed to build on, rather than who decides something. **Knowledge-source strictness** has three levels, strictest first:

- **graph-only** — a calculation may build only on results already in your graph.
- **graph-or-papers** — the graph, and the contents of your registered papers. This is the default.
- **graph-papers-or-llm** — the graph, the papers, and the model's own knowledge.

At the default level a result is derived from your graph and your papers, not recalled from the model's memory. The *Critic* enforces the level you set.

## The autonomy switches

Four settings, under **Settings → Automation → Autonomy**, each hand one of the decisions above to the agents. All four are off by default, and turning one on is a deliberate choice to delegate that decision. An agent's change to any of the four, or to **Full auto**, waits for your approval under **Settings**.

- **Auto-target** hands the target decisions to the *Assistant* and *Orchestrator*: readying and activating a draft target, resuming a blocked or completed target, accepting a blocked result or an incomplete report's remainder, marking a target completed, and editing a target without your accept. A target they mark completed still raises *Completed — confirm done* for you on the Dashboard. They take these decisions as they work toward a goal you stated. With it off, every one of those moves waits for you.
- **Auto-enable project guidance** makes a lesson an agent records take effect at once, instead of arriving disabled and waiting for your approval.
- **Allow agent node edits** lets agents directly edit verified results, including unflagged ones. A substantive edit demotes the result to provisional for review. It also permits deletion of a verified node and repair of a deletion where other results depend on that node. Each graph result that depended on it directly loses that dependency and gains its own flag if it had none. A locked dependent prevents the deletion.
- **Allow agent flag-clearing** lets agents clear own flags. A passing review of a result can then clear its own flag. If agents currently lack this permission, switching it on in the panel prompts you to confirm with **Enable and sweep**. Granting the permission clears every own flag whose current concern already has a passing review, including when you grant it through **Full auto**.

**Full auto** makes all four switches effective while it is on. Turning it off restores their individual settings.

**Flag repair mode**, under **Workflow**, gives an agent permission to repair a verified result that carries an own or inherited flag. It stays under your separate control when **Full auto** is on.

## Authorizing a repair and signing it off

To let agents repair a flagged verified result while keeping the final sign-off yourself, leave **Allow agent flag-clearing** and **Full auto** off.

1. Turn on **Flag repair mode**. The first substantive edit demotes the verified result to provisional and clears its review pass. An own flag and its reason stay on the edited node. If the edit changes dependencies, its inherited flag follows the new dependencies.
2. Have the reworked result reviewed again. A passing review can stand while a remaining flag or a provisional dependency holds back verification.
3. Clear each resolved concern at the result with the own flag. If the repaired result only inherits a flag, follow **Inherited from** in the **Node Inspector** to its source. Once the review has passed, every dependency is verified or locked, and no flag remains, the result becomes verified.

**Allow agent node edits** also authorizes the edit. The same review and flag rules apply. If the edited result was unflagged, the edit sends it back for review without adding a flag.

A lock seals the mathematical content under all these settings. Unlock the result before changing it. For the steps to propose, review, and apply a correction, see [Correct a verified node](../how-to/correct-a-verified-node.md).

## After you change a setting

Ask a running thread to “check OpenPhysics updates” to pick up current project settings and guidance. If you change which tools are available or the Dashboard reports an outdated persona after a staffing change, start a fresh provider session for the new tools or role instructions.

## A refresher when you return

The first time you use OpenPhysics, and when you open it again after time away, the *Assistant* may offer a one-line refresher on how the system works. Once in that session it may also offer to suggest a staffing layout. Both are offers; whether to take them stays your choice.

---

[Front page](../README.md) · **Previous:** [Your project folder](your-project-folder.md) · **Next:** [Sharing](sharing.md)

**See also:** [The graph](the-graph.md) · [Correct a verified node](../how-to/correct-a-verified-node.md) · [Settings](../reference/settings.md) · [Project Guidance](../reference/project-guidance.md) · [glossary](glossary.md)

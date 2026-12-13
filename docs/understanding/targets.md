# Targets

Use the **Targets** section of the **Dashboard** to define a research goal, see its plan and progress, and decide when its deliverables are complete.

## What is in a target

You write a target in the target editor — on the Dashboard card, or in the setup wizard. Its fields are:

- **Label.** A short name for what the target achieves.
- **Deliverables (one per line).** What must be produced for the goal to be met. A target needs at least one deliverable before you can mark it ready.
- **Type.** **essential** — core scope the project needs — or **stretch** — a nice-to-have beyond the core.
- **Suggested stages.** Hints on how to break the work up (below).
- **One-off instructions (one per line).** Directions for this target only, such as “work in Lorenz gauge”.

Expand **More fields (dependencies, suggested nodes…)** for the following:

- **Suggested nodes.** Existing graph results the work should build on.
- **Suggested artifacts.** Files or references to start from — notes, imported documents, DOIs, or arXiv ids.
- **Dependencies.** Other targets this one depends on.

The same group contains **Make a plan if the target has none** on the Dashboard, labelled **Make a plan if none present** in the wizard. A new target inherits the project's **Make a plan if none present** setting.

## Plans and stages

A **Stage** is a unit of work between the whole target and a single **Step** of a calculation. If the target is *Compute the one-loop correction to the gluon propagator*, a Stage might be *Write the correction in terms of a basis of integrals*. The agents decompose a target into Stages and each Stage into finer Steps.

The **Suggested stages** you write guide the agents' decomposition. If you leave them empty and the make-a-plan checkbox is on (the default), the *Orchestrator* asks the *Analyst* to plan before briefing a *Calculator* or *Coder*. With **Auto-target** off, a change to an accepted target's stages needs your approval before work continues. See [Get a plan](../how-to/get-a-plan.md).

## Statuses

A target's card carries a status pill. The statuses are:

- **draft** — a proposal awaiting your acceptance. Accept it to make it available to work on.
- **ready** — accepted. If the target is active, the *Orchestrator* will pick it up at its next pass.
- **queued** — picked up by the *Orchestrator*. Its first brief to an agent moves the work toward **inflight**.
- **inflight** — work has started. The card can show **incomplete report** when the last run left a decision for you.
- **blocked** — the last run ended on a blocker; resume it once the blocker is answered.
- **completed** — work on this target has ended. It leaves the active set. You can mark a target completed yourself, including when you accept a partial result.

You move a draft to ready with **Mark ready**, which also makes it active in the same step. From a completed or blocked target, **Resume…** continues the work on the same plan. With **Auto-target** on, the *Assistant* and *Orchestrator* may take these steps themselves as they work toward a goal you stated; see [Control and autonomy](control-and-autonomy.md).

The **Mark completed…** action lets you end work on a target as it stands.

With **Max critic rounds** set to 0, an author who normally works with a *Critic* sends no work for *Critic* review. You can mark the target completed when you are satisfied with the result.

## The active set

The **Active** checkbox on a card marks a target as one you are focusing on. Active targets are the ones the *Orchestrator* is shown and works on. Whether a target is active is yours to set: no agent checks or unchecks the box under the default settings, so which targets are in play stays your decision. When a target completes, it leaves the active set on its own.

## Editing a target, and the revision

A target carries a **revision** — the record of one body of work done against it. Editing a target interacts with any work already done, and OpenPhysics keeps that work rather than discarding it.

A change to the **deliverables**, **suggested stages**, or **one-off instructions** is substantive. Once there is work to supersede, accepting or making such a change starts a fresh revision. Earlier work remains available as history. An editable blocked or completed target returns to **ready**.

If the current revision has produced nothing yet, your edit applies in place. By default an agent's substantive edit to an accepted target without work returns it to **draft** for your approval. If there is work to supersede, the proposed change waits for your **Accept** or **Reject**. With **Auto-target** on, the agent's edit follows the same rules as yours.

Changes that only adjust priorities or hints — the **label**, **type**, **suggested nodes**, **suggested artifacts**, **dependencies**, and the make-a-plan checkbox — never start a new revision.

A substantive edit has to wait while an agent holds an open brief to work on the current revision's deliverables. An *Analyst* can still investigate the plan while you edit it. A target whose last report has closed can still read **inflight**, so the status alone does not tell you an agent is working. If curation is in progress, wait for the *Curator*'s report. Once a revision has produced curated graph nodes, create a new target for a changed goal.

## When a target does not complete

A closing report marked **incomplete** leaves a decision for you. Once no agent is working on the target, its card shows **incomplete report** in place of **inflight**. The *Assistant* asks in conversation whether to accept the partial result as **completed** or continue the work. An incomplete report in the middle of a loop goes to the next round. See [Handle a blocked target](../how-to/handle-a-blocked-target.md) for the steps to resume, accept, or revise a target.

---

[Front page](../README.md) · **Previous:** [The agents](the-agents.md) · **Next:** [The graph](the-graph.md)

**See also:** [The agents](the-agents.md) · [The graph](the-graph.md) · the [Dashboard](../reference/dashboard.md) · [Get a plan](../how-to/get-a-plan.md) · [Handle a blocked target](../how-to/handle-a-blocked-target.md) · [glossary](glossary.md)

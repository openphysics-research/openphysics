# The agents

Use this page to find the agent for a task and the skill that starts an exploration, a plan, or work on an active target.

Skills you type are shown with a leading `/`: type `/openphysics-assistant` in Claude Code or OpenCode 1 (where it should be followed by a space or picked from `/skills`), `$openphysics-assistant` in Codex, and `@openphysics-assistant` in OpenCode 2.

## The staff at a glance

Sixteen roles make up the team: two main agents and fourteen that are sent to do one task at a time.

- **Assistant** — the user-facing thread; runs the conversation.
- **Orchestrator** — runs the workflow and starts the other agents.
- **Analyst** — judges feasibility and proposes a staged plan.
- **Scout** — surveys the literature and builds the catalog.
- **Digester** / **Digester-Critic** — read papers into notes and draft results, and review that reading.
- **Calculator** / **Calculator-Critic** — carry out derivations, and review them.
- **Coder** / **Coder-Critic** — write runnable code, and review it by running it.
- **Reviewer** — verifies promoted results against their dependencies.
- **Curator** — promotes eligible draft results into the graph after a target completes.
- **Writer** / **Writer-Critic** — draft write-up sections, and review them.
- **Editor** — assembles the finished document.
- **Cartographer** — builds the **Cluster Graph**, the high-level map. A new project does not staff it.

Which model and level of effort each role runs at is yours to set; see [staffing](../reference/staffing.md).


## The two main agents

Two roles run the project from the top:

- **The Assistant** is the agent you talk to. It runs the conversation, raises the decisions you need to make, and records the ones you make.
- **The Orchestrator** runs the workflow. It starts the other agents on their tasks and reads their reports, doing the substantive work through them rather than itself.

Under the default joint staffing, one agent wears both roles in a single chat thread. You can instead staff them as two separate threads (split staffing); either way the division of labour below holds.

The *Assistant* can ask the *Analyst* to investigate a strategic question. The *Orchestrator* starts the workflow agents, including an *Analyst* when a calculation or coding target needs a plan.

## The arc of a project

A project moves through exploration, execution, and writing, with a strategic-review loop back to exploration whenever the direction needs rethinking. This is a shape, not a fixed track: you move between these freely, and nothing in OpenPhysics locks you into a stage. Each agent enters where its job belongs.

### Exploring

Early on, the question itself is often still forming. Talking with the *Assistant* is how you settle what you are actually asking and take stock of what you already have — the work of deciding your intent as much as making sense of the results. Two routes help here:

- `/openphysics-assistant` turns a chat into the *Assistant*, for an idea-forming conversation before any target exists.
- `/openphysics-exploratory-computation` sketches a computation with the *Assistant* at sketch level, without the rigour of a real derivation and without writing anything into the graph. The product is an outline a *Calculator* can later follow.

To build a literature foundation, the *Scout* surveys the literature and registers papers into your catalog, and the *Digester* reads a paper into notes and, when enabled, into draft results. Building the literature is its own task — see [Build the literature](../how-to/build-the-literature.md).

### Planning

Ask the *Analyst* whether a target is feasible or which stages could reach it. It examines the graph and the evidence behind it, then reports its recommendation. You decide whether to adopt the plan. For a longer research program, `/openphysics-strategic-planning` helps the *Assistant* agree targets with you for the work you can define now and keep a roadmap for what depends on earlier results. See [Get a plan](../how-to/get-a-plan.md).

### Executing

When you start the *Orchestrator* with `/openphysics-orchestrator`, it works your active targets. Per target it sends out one of three authors:

- a *Calculator* for derivations, which records its results as draft work;
- a *Coder* when the deliverable is runnable code you will run;
- a *Digester* to bring a paper's results into the graph.

Each author has a corresponding *Critic* who looks for errors. By default they work in rounds until the work passes review or a blocker needs your decision. Set **Max critic rounds** to 0 to turn off those rounds. [The graph](the-graph.md) explains when a draft can then be curated.

### Into the graph

Once a target is completed, the *Curator* brings eligible drafts into the graph as provisional nodes. The *Reviewer* checks each node against its dependencies. See [The graph](the-graph.md) for what makes a node verified.

### Writing

The *Writer* drafts sections from verified results and registered papers. With review on, the *Writer-Critic* reviews the sections before the *Editor* assembles them. With review off, the *Editor* works from the sections its brief names as the *Writer* left them.

### The map

For a graph too large to read whole, the *Cartographer* builds the **Cluster Graph**, a high-level map that groups nodes into named regions. Cartography is off by default, and a new project staffs no *Cartographer*; [Capabilities](../reference/capabilities.md#cartography) says how both are turned on.

## What the agents may not do

Several things stay yours to decide.

- **They verify or escalate; they never guess.** An agent that cannot verify a claim it needs stops and asks rather than asserting it. An open question reaches you instead of turning quietly into a stated fact.
- **You decide when to unlock a result.** A lock seals its mathematical content.
- **You decide who can correct verified work.** By default an agent proposes a change for you to accept. **Flag repair mode** opens a flagged verified node to direct repair. Editing it sends it back for review and preserves any own flag. Clearing an own flag requires your action unless you delegate flag-clearing.
- **Target and settings edits can need your approval.** With the default settings, a substantive change an agent makes to an accepted target either returns it to draft or waits for your **Accept** or **Reject**. Changes to a target's hints, such as its suggested nodes, apply at once. Agents can directly set an ordinary setting still at its inherited value. Changing a value already set for this project, integration permissions, staffing, executables, or the review budget needs your approval.

Four autonomy settings — **Auto-target**, **Auto-enable project guidance**, **Allow agent node edits**, and **Allow agent flag-clearing** — can each hand one of these decisions to the agents, and all four are off by default. What they are and when to use them is the subject of [Control and autonomy](control-and-autonomy.md).

## Skills you can type

Any of these can be typed into your AI provider's chat to start a route:

- `/openphysics-assistant` — talk to the *Assistant*.
- `/openphysics-orchestrator` — start the *Orchestrator* on your active targets.
- `/openphysics-wizard` — set up a project, or fill in its details later.
- `/openphysics-strategic-planning` — plan a longer research program with the *Assistant*.
- `/openphysics-exploratory-computation` — sketch a computation with the *Assistant*, without touching the graph.
- `/openphysics-derivation-walkthrough` — have the *Assistant* walk you through how a result was established.
- `/openphysics-resolve-flag` — work through a flagged result.
- `/openphysics-new-user` — a guided walkthrough of the workflow and the panels.
- `/openphysics-help` — answers to how-do-I and where-do-I questions.

The full list, with the per-provider prefix, is in the [skills reference](../reference/skills.md).

---

[Front page](../README.md) · **Previous:** [What OpenPhysics is](what-openphysics-is.md) · **Next:** [Targets](targets.md)

**See also:** [The graph](the-graph.md) · [Control and autonomy](control-and-autonomy.md) · [staffing](../reference/staffing.md) · the [skills you can type](../reference/skills.md) · [glossary](glossary.md)

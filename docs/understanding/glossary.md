# Glossary

This glossary explains the research, review, and interface terms used in the guide.

**`.openphysics/` folder.** The private folder inside a project that the engine owns and manages. It holds your research graph and the project's internal state. You do not edit it by hand.

**Activity.** The section of the Dashboard that lists recent changes to the project, newest first: who made each change and what changed. For the complete record with filters, see **Activity Log**. Whether an agent is working right now is shown by the **agent** indicator at the top of the Dashboard.

**Activity Log.** The project's change history, with filters for what changed and who made the change. The Dashboard's **Activity** section shows recent entries.

**Adversarial review.** The loop in which one agent produces a result and a second agent, its *Critic*, tries to find what is wrong with it. They go back and forth until the reviewer is satisfied or the question comes back to you. See [What OpenPhysics is](what-openphysics-is.md).

**Agent.** One AI worker with a defined job. OpenPhysics staffs a team of them.

**Allow agent flag-clearing.** A setting that lets agents clear a node's own flag themselves; turning it on clears each own flag whose current concern already has a passing review. You can always clear an own flag yourself, whether or not this is on.

**Allow agent node edits.** A setting that lets agents edit verified results directly. A substantive edit demotes the result to provisional for review. It also lets an agent delete a verified node and repair a deletion by removing the dependency from other results. Each graph result that depended on it directly and had no own flag takes one. A locked dependent prevents the deletion. **Full auto** includes this setting.

**Analyst.** The agent that assesses feasibility and proposes a plan: whether a target is reachable and what steps would get there. It advises; you decide.

**Assistant.** The agent you talk to about the project. It raises decisions with you and records your choices. By default one agent holds both the *Assistant* and *Orchestrator* roles.

**Attention.** The Dashboard section for decisions and problems that need you, including proposed or blocked targets, completed targets to confirm, own flags, new lessons awaiting approval, and proposed edits.

**Auto-enable project guidance.** A setting that makes the lessons agents record take effect at once, instead of waiting for your approval.

**Auto-target.** A setting that hands the target decisions that are otherwise yours to the *Assistant* and *Orchestrator*: readying and activating a draft target, resuming a blocked or completed target, accepting a blocked result or an incomplete report's remainder, marking a target completed, and editing a target without your accept. They take these decisions as they work toward a goal you stated.

**Brief.** The bounded set of instructions the *Orchestrator* hands an agent for a single task.

**Build-upon stance.** The choice recorded on a registered paper saying whether the agents may build on its contents.

**Calculator.** The agent that carries out a calculation and records the result as draft work.

**Capability.** An optional tool OpenPhysics can give the agents — Mathematica, Maple, LaTeX, Python, Julia, git, or literature search. Enabled per project in the **Capabilities** settings.

**Cartographer.** The agent that builds the cluster graph.

**Checkpoint.** A snapshot of the research state and any optional material you pushed to an origin. Its contents are fixed once it is pushed. It records the checkpoints it was built from and the collaborator name of the person who pushed it. See [Sharing](sharing.md).

**Cluster Graph.** A high-level map of your research graph that groups nodes into named regions, for a graph too large to read whole.

**Coder.** The agent that writes runnable code for you to run; here the code itself is the deliverable.

**Communications.** The panel that shows the messages between agents: briefs, reports, relays, and review judgments.

**Critic.** An agent whose job is to review another agent's work adversarially and record a verdict on it.

**Curator.** Once a target is completed, the agent that promotes eligible draft results into the graph as provisional nodes.

**Dashboard.** Your main overview and control window, holding Attention, Activity, and Targets.

**Dependency graph.** The graph of your results and the dependencies between them — the core of an OpenPhysics project. Also called the research graph. See [What OpenPhysics is](what-openphysics-is.md).

**Digester.** The agent that reads a paper and extracts its content into notes, and, when enabled, into draft results.

**Editor.** The agent that assembles reviewed write-up sections into the finished document.

**Engine.** The local process that serves the project graph, settings, and workflow to the extension and your provider. The extension starts it when needed. For a foreground engine, run `openphysics daemon --project-root .` from the project folder. See [Install OpenPhysics](../getting-started/01-install.md).

**Flag.** A possible defect in a result. An **own flag** records a concern on that result. An **inherited flag** points to the nearest result with an own flag among its direct or indirect dependencies. A result can carry both. Clear a resolved concern where it was raised. Results that still depend on another own flag remain flagged. See [Resolve a flag](../how-to/resolve-a-flag.md).

**Flag repair mode.** A setting that lets agents repair a flagged verified node. A substantive edit demotes it to provisional, keeps its own flag, and updates inheritance if its dependencies change. With agent flag-clearing off, you decide when to clear the concern at its source. **Full auto** leaves this setting at your chosen value.

**Form.** The shape a target's result must take — an analytic expression, say, or a numerical table. One of the four levels work decomposes into (Goal, Form, Stage, Step). See [The graph](the-graph.md).

**Full auto.** A single setting that turns on all of the autonomy settings at once. Each keeps its own value underneath, so turning **Full auto** off restores them.

**Goal.** The whole of one target: the top of the four levels work decomposes into (Goal, Form, Stage, Step). See [The graph](the-graph.md).

**Graph Viewer.** The panel that draws your dependency graph, where you inspect results and act on them.

**Hooks.** Entries OpenPhysics registers with your provider so it learns about the work happening there, such as which agent made a change. Codex asks you to approve them once per machine. See your provider's page: [Claude Code](../reference/providers/claude-code.md), [Codex](../reference/providers/codex.md), or [OpenCode](../reference/providers/opencode.md).

**Integration consent.** The two permissions the wizard asks for so OpenPhysics and your provider work together: reading your provider's transcripts, and auto-approving OpenPhysics tools. See [What OpenPhysics is](what-openphysics-is.md).

**Integration files.** The per-project files OpenPhysics generates and keeps up to date so your provider knows about the project — for example `CLAUDE.md` or `AGENTS.md`, and the tool routing your provider reads.

**Knowledge-source strictness.** A setting that limits which sources a calculation may build on: the graph only; the graph and papers; or the graph, papers, and the model's own knowledge.

**Lesson.** A working rule a main agent records after a correction. By default, you review and enable it before agents use it.

**Literature.** The panel listing the papers registered in your project, where you set each paper's build-upon stance and import documents or chats.

**Locked.** A result whose mathematical content you have sealed after checking it yourself. You can unlock it in the Node Inspector.

**Max critic rounds.** The limit on author-and-review rounds for a target's loop. At 0, *Critic* review is off. Then, once the target is completed, a draft of its current revision can be curated with no verdict applying to it. A failing verdict that still applies blocks its curation.

**MCP.** The standard connection your provider uses to reach OpenPhysics's tools. OpenPhysics writes a small connection file per project — for Claude Code, `.mcp.json` — that points your provider at those tools.

**Node.** One result in the graph: an equation, a derivation, a parameter definition, an assumption, or a theorem, together with the results it depends on.

**Node Inspector.** The panel showing everything about one node — its content, its dependencies, where it came from, its review status, and the actions you can take on it.

**Orchestrator.** The main agent that runs the workflow. It starts the other agents on their tasks and reads their reports, but does the substantive work through them rather than itself. By default one agent holds both the *Assistant* and *Orchestrator* roles.

**Origin.** A folder holding a history of checkpoints, through which a project is shared with a collaborator or carried between your own machines. Its audience, **personal** or **collaborators**, sets what its checkpoints may carry beside the research graph. See [Sharing](sharing.md).

**Prenode.** Draft mathematical work awaiting curation. A *Critic* records verdicts on it when review is on.

**Project Guidance.** Where you keep standing instructions for the agents — your preferences and working rules — together with the lessons the agents have recorded from your corrections. Your conventions live on the **Project** page, and your own notes in `user-notes/`; neither is a graph node. Edited on the **Project Guidance** page.

**Provider.** The AI tool OpenPhysics works through, chosen per project: Claude Code, Codex, or OpenCode. The wizard's field is labelled **Provider**; this guide says your provider, or your AI provider. See [Install OpenPhysics](../getting-started/01-install.md).

**Provisional.** A result that has been promoted into the graph but is still awaiting full verification.

**Relay.** A note one main session leaves for the next, carrying context that would otherwise be lost between them.

**Report.** An agent's structured account of a task it has finished, which the *Orchestrator* reads. A report that leaves some items unchecked as non-blocking is *incomplete*. In the middle of a loop, an incomplete report needs nothing from you, because the next round is briefed.

**Review threshold.** The setting that fixes how severe a *Reviewer*'s verdict must be to flag a node; milder verdicts record the local review pass. Distinct from the **Verdict threshold**, which governs the *Critic*'s loop on draft results.

**Reviewer.** The agent that records a review pass on a provisional node, which can promote it to verified.

**Round.** One attempt by an author and the accompanying *Critic* review in a target's review loop.

**Scout.** The agent that builds and maintains your literature catalog.

**Session.** One run of your provider working on the project, from when you start it to when you stop it. The **Activity Log** can group changes by session, and the **agent** indicator at the top of the Dashboard lights up while a session is working.

**Skill.** A command you type into your provider's chat to put it into an OpenPhysics role or start a task, such as the one that starts the *Orchestrator*. See [Skills you can type](../reference/skills.md) for each skill and the form it takes on your provider.

**Staffing.** Your choice of which agents do which jobs, and with which model and level of effort. Set in the **Staffing** settings.

**Stage.** A unit of work between the whole target and a single Step of a calculation. The agents break a target into Stages, and each Stage into Steps. See [Targets](targets.md).

**Step.** The smallest unit of a calculation. One graph node records one Step, so a Stage's worth of work becomes several connected nodes. See [The graph](the-graph.md).

**Target.** A research goal you set, with one or more deliverables, a plan, and a status. Work in OpenPhysics is organised around targets, shown on the Dashboard. A target is marked **essential** or **stretch**.

**Tier.** How much of a catalogued paper is available locally. Tier 1 holds metadata. Tier 2 means the source, the PDF, or both have been fetched.

**User Guide.** This guide. The side panel's **User Guide** item opens it in Markdown preview, as does the command **OpenPhysics: Open the User Guide**; the last step of the **Get started with OpenPhysics** walkthrough opens it too.

**Verdict.** A *Critic*'s rating of a finding, one of five levels, from most to least severe: FATAL, SERIOUS, WARNING, MINOR, NOISSUE.

**Verdict threshold.** The setting that fixes how severe a *Critic*'s finding must be to block a result from passing review.

**Verified.** A result that has passed review and was promoted when its dependencies were verified or locked and neither it nor any of them carried a flag.

**Wizard.** The two-step setup that turns a folder into a project. Step 1 includes your provider, main-agent staffing, and integration consent. Step 2 covers the research question, optional imports under **Bring your work**, targets, conventions, project guidance, and capabilities.

**Writer.** The agent that drafts write-up sections from verified results and the registered papers.

---

[Front page](../README.md) · **Previous:** [Sharing](sharing.md) · **Next:** [Explore with the Assistant](../how-to/explore-with-the-assistant.md)

**See also:** [What OpenPhysics is](what-openphysics-is.md) · [Install OpenPhysics](../getting-started/01-install.md)

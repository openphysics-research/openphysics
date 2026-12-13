# OpenPhysics

OpenPhysics is an open source research environment built by and for working theoretical physicists. You and LLM agents work on a shared research record, with results organized as a dependency graph that grows at your direction and only after adversarial review.

OpenPhysics runs on your machine, where your project lives. It works through your AI provider, Claude Code, Codex, or OpenCode. Each project has a folder for its research, including a dependency graph of mathematical results, a literature library, derivations, computer algebra code, and write-ups you can compile to PDF.

You set the research question and choose a target. For a calculation, one agent derives the result and another reviews the work. In the VS Code extension, the **Dashboard** shows your targets, recent activity, and decisions that need your attention. Open **Communications** to read what the agents were asked to do and what they reported. In the **Graph Viewer**, you can follow a result back to its assumptions, see which steps have passed review, and lock a verified result you have checked yourself. In **Sharing**, you push a checkpoint of the project to a folder your collaborators can reach, and pull in the checkpoints they push.

![OpenPhysics in VS Code: the Graph Viewer zooming in on a result, the Assistant proposing a target in OpenCode beside the Dashboard, a paper opened in Literature, and a report opened in Communications](img/tour_v1.0.0.gif)

## Where to start

New here? Install OpenPhysics and set up your first project with the [Getting started](getting-started/01-install.md) section of the User Guide. For the fastest path to a first calculation, see the [quick start](../QUICK-START.md).

## The guide

- **Getting started** — you have not installed OpenPhysics yet, and want to set up your first project step by step: [Install OpenPhysics](getting-started/01-install.md), then [Set up your first project](getting-started/02-first-project.md) and [First results](getting-started/03-first-results.md).
- **Understanding OpenPhysics** — you want to know what the graph, the agents, and the targets are before you begin: [What OpenPhysics is](understanding/what-openphysics-is.md), [The agents](understanding/the-agents.md), [Targets](understanding/targets.md), [The graph](understanding/the-graph.md), [Literature](understanding/literature.md), [Your project folder](understanding/your-project-folder.md), [Control and autonomy](understanding/control-and-autonomy.md), [Sharing](understanding/sharing.md), and the [glossary](understanding/glossary.md) for any unfamiliar word.
- **How do I…** — you have one task in mind and want the steps for it: [explore with the Assistant](how-to/explore-with-the-assistant.md), [build the literature](how-to/build-the-literature.md), [get a plan](how-to/get-a-plan.md), [import a chat or document](how-to/import-a-chat-or-document.md), [correct a verified node](how-to/correct-a-verified-node.md), [resolve a flag](how-to/resolve-a-flag.md), [handle a blocked target](how-to/handle-a-blocked-target.md), [choose your staffing](how-to/choose-your-staffing.md), [switch provider](how-to/switch-provider.md), [write up](how-to/write-up.md), [work headless](how-to/work-headless.md), [move, back up, or remove a project](how-to/move-back-up-or-remove.md), or [share a project](how-to/share-a-project.md).
- **Reference** — you want to look up a panel, a command, or a setting. Panel guides include [the Dashboard](reference/dashboard.md), [Communications](reference/communications.md), [Literature](reference/literature-panel.md), [the Activity Log](reference/activity-log.md), [the Graph Viewer](reference/graph-viewer.md), [the Node Inspector](reference/node-inspector.md), [the Cluster Graph](reference/cluster-graph.md), and [Sharing](reference/sharing.md). You can also look up [the Project page](reference/project.md), [Settings](reference/settings.md), [Capabilities](reference/capabilities.md), [Staffing](reference/staffing.md), [Project Guidance](reference/project-guidance.md), [the skills you can type](reference/skills.md), [Commands](reference/commands.md), your provider ([Claude Code](reference/providers/claude-code.md), [Codex](reference/providers/codex.md), or [OpenCode](reference/providers/opencode.md)), [the headless command line](reference/headless-cli.md), and [where things are](reference/where-things-are.md).
- **Troubleshooting** — something has stopped working (the engine, a capability, your provider's hooks, a target, a dependency cycle, or an update) and you want the symptom, its likely cause, and what to do: [Troubleshooting](troubleshooting.md).

## Contributing

We welcome contributions to OpenPhysics. See [CONTRIBUTING.md](https://github.com/openphysics-research/openphysics/blob/main/CONTRIBUTING.md).

---

**Next:** [Install OpenPhysics](getting-started/01-install.md)

**See also:** the [quick start](../QUICK-START.md) · [What OpenPhysics is](understanding/what-openphysics-is.md) · [glossary](understanding/glossary.md) · [CONTRIBUTING.md](https://github.com/openphysics-research/openphysics/blob/main/CONTRIBUTING.md)

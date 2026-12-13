# Skills you can type

A skill is a command you type into your AI provider's chat to put it into an OpenPhysics role or start a task. This page lists every skill you can type, the form it takes on each provider, and which skills only the agents use.

## How to type a skill

A skill's name is `openphysics`, or `openphysics-` followed by the skill's stem. What you type before the name depends on your provider: type `/openphysics-orchestrator` in Claude Code or OpenCode 1 (where it should be followed by a space or picked from `/skills`), `$openphysics-orchestrator` in Codex, and `@openphysics-orchestrator` in OpenCode 2.

The rest of this page writes the Claude Code and OpenCode 1 form. On Codex, replace the leading `/` with `$`; on OpenCode 2, replace it with `@`.

Project setup writes the skills for your provider. Start a chat in that project to use them.

## Skills you type

These are the skills meant for you. Each one either puts your provider into a role or starts a specific task.

### Every day

| Skill | What it does |
| --- | --- |
| `/openphysics` | Start a main thread. Under **Joint** staffing it opens the one thread that carries both roles; under **Split** staffing it asks which of the two you want. |
| `/openphysics-assistant` | Start a conversation with the *Assistant* — the role that talks through the physics with you and escalates decisions to you. |
| `/openphysics-orchestrator` | Start the *Orchestrator* — the role that works the active targets and sends the other agents to do the physics. |
| `/openphysics-help` | Ask how to do something in OpenPhysics, or where to find a panel or a control. |
| `/openphysics-new-user` | Walk through OpenPhysics for the first time: the workflow, the panels, and how a result is made. |

The *Assistant* and the *Orchestrator* are two roles. Under **Joint** staffing (the default) one chat thread carries both, and `/openphysics`, `/openphysics-assistant` and `/openphysics-orchestrator` all open it. Under **Split** staffing they are two threads: type the one you want, or type `/openphysics` and say which.

### Setting up and steering

| Skill | What it does |
| --- | --- |
| `/openphysics-wizard` | Run the setup interview in chat: the *Assistant* proposes the research question, conventions, targets, and guidance, and you accept each. |
| `/openphysics-strategic-planning` | Ask the *Assistant* for a staged route: what is decidable now as targets, and a roadmap for what waits. |
| `/openphysics-exploratory-computation` | Sketch a computation with the *Assistant* at rough precision, without writing anything into the graph. |
| `/openphysics-config` | Have the *Assistant* read or change a project setting for you. |

### When you hit something

| Skill | What it does |
| --- | --- |
| `/openphysics-derivation-walkthrough` | Ask for a walk-through of how a result in the graph was established. |
| `/openphysics-resolve-flag` | Work through a flagged node with the *Assistant* and decide what to do about it. |
| `/openphysics-raise-flag` | Flag a node for a possible defect you noticed. |
| `/openphysics-blocked-or-incomplete-target` | Find out why a target is blocked or came back incomplete, and what your options are. |
| `/openphysics-auto-target` | Used when the auto-target setting is on and you want the *Assistant* to run toward a goal you state in words. |
| `/openphysics-troubleshooting` | Ask the *Assistant* to look into a technical or mechanical problem with the OpenPhysics system itself. |
| `/openphysics-sharing` | Ask the *Assistant* what a collaborator pushed to a shared origin and how it differs from your workspace. Pulling it in stays with you. |

## Skills the agents use

Agents load the following skills when they need them.

The subagents that carry out calculations and code use these:

- `openphysics-amplitudes-toolchain`
- `openphysics-parallel-codes`
- `openphysics-pde-solvers`
- `openphysics-performance`
- `openphysics-wl-package`

The *Assistant* and the *Orchestrator* draw on three more as reference while they work — how a brief is written and a target's loop runs, how a target is formed, and how a session is handed to the next one:

- `openphysics-dispatch-workflow`
- `openphysics-propose-target`
- `openphysics-relay`

## Capability skills

An active capability can supply its own skill — for example `openphysics-mathematica`, `openphysics-python`, and `openphysics-latex`. These tell an agent how to use that tool and load when the agent reaches for it. See the [capabilities reference](capabilities.md) for what each capability does.

---

[Front page](../README.md) · **Previous:** [project guidance](project-guidance.md) · **Next:** [commands](commands.md)

**See also:** [The agents](../understanding/the-agents.md) · [Set up your first project](../getting-started/02-first-project.md) · [First results](../getting-started/03-first-results.md) · [glossary](../understanding/glossary.md)

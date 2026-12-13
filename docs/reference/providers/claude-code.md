# Claude Code

How OpenPhysics connects to Claude Code: the files it writes, how your tools and hooks are routed, what Claude Code honors from your staffing, and the checks OpenPhysics runs for it.

## Install and sign in

Claude Code is a VS Code extension. Install **Claude Code for VS Code** from the Extensions view and sign in from its sidebar. The full steps, alongside the other providers, are in [Install OpenPhysics](../../getting-started/01-install.md).

OpenPhysics never needs an API key. Every exchange with the model goes through Claude Code, which you signed in and control.

## What OpenPhysics writes into your project

When you choose Claude Code, OpenPhysics writes these into the project folder:

- **`.mcp.json`** — the connection to the OpenPhysics tools (see *Tool routing* below).
- **`.claude/settings.json`** — the hooks OpenPhysics registers (see *Hooks* below).
- **`.claude/settings.local.json`** — enables the OpenPhysics tool connection and, unless you declined auto-approval, pre-approves its tool calls so you are not asked on every graph action.
- **`CLAUDE.md`** — a managed block whose one line, `@.openphysics/generated/claude_code/CLAUDE.md`, includes the project's composed guidance. Anything you write elsewhere in `CLAUDE.md` is yours and is left untouched.
- **`.claude/agents/openphysics-<role>.md`** — one file per subagent role (the *Calculator*, the *Coder*, and the rest). Claude Code starts these as subagents.
- **`.claude/skills/openphysics-<name>/SKILL.md`** — the [skills you can type](../skills.md), and instructions for the active capabilities that supply their own skills.

The *Assistant* and *Orchestrator* persona is one of those skills: `openphysics-assistant` and `openphysics-orchestrator`, and `openphysics` for the thread that carries both.

## Tool routing

OpenPhysics exposes its tools as an MCP server named `openphysics`, configured in `.mcp.json`. Claude Code starts the OpenPhysics tool server with `--project-root` set to this project, so its tools reach the right graph. The tools are loaded at the start of a session.

## Hooks

OpenPhysics registers its hooks in `.claude/settings.json`. They let OpenPhysics attribute each change to the agent that made it, keep track of which subagent is working, and notice when a turn starts and ends. **Claude Code needs no approval for these** — a hook written into the settings file runs.

## Skills

You type a skill as `/openphysics-<name>`, for example `/openphysics-orchestrator`. See [Skills you can type](../skills.md).

## What Claude Code honors

Claude Code applies a per-member **model** and **effort** to each subagent, so the choices you make in the Staffing panel take effect. The model list, the effort levels, and the three staffing presets Claude Code offers are in [staffing](../staffing.md); a new Claude Code project starts on **Balanced**.

With transcript reading enabled, OpenPhysics reads Claude Code’s per-session transcripts. It grades the provider’s transcript evidence **exact**. You can see the confidence of an individual change in the [Activity Log](../activity-log.md).

## Checks OpenPhysics runs for Claude Code

OpenPhysics runs readiness checks over the project. The **Readiness** group of the Settings panel lists them all, as does `openphysics dashboard readiness` in a terminal. How the checks show up — that group, the status bar, the Dashboard's **Attention** section — is described in the Readiness section of [settings](../settings.md), along with the checks common to every provider: Project, Provider settings, Skills, the capability rows, and the ones OpenPhysics assembles centrally.

Claude Code adds three of its own:

- **MCP config** — checks that `.mcp.json` carries the OpenPhysics server and points it at this project.
- **Attribution hooks** — checks that `.claude/settings.json` registers the OpenPhysics hook. Without it, two parallel subagents can be confused for one another, so this check blocks.
- **Root guidance** — checks that `CLAUDE.md` carries the managed line that includes the composed guidance. A missing line warns. Where OpenPhysics cannot write that file, the check warns, naming the file and the reason, and its remedy is the edit to make by hand.

When either of the first two blocks it raises a tier-1 Attention item carrying the check's own message, whose **Resolve** opens the **Readiness** group on that check, where its **Configure MCP** button writes the files both checks look for. An unapproved or silent attribution hook raises its own item instead, with **Recheck**.

## Setup action

Claude Code has one setup action, **Configure MCP**. It first retires the OpenPhysics files and entries Codex and OpenCode left in the project: their OpenPhysics skill folders and agent files, every OpenPhysics guidance block in `AGENTS.md` and `CLAUDE.md`, and the OpenPhysics entries in `.codex/config.toml` and `.opencode/opencode.json`. Then it writes `.mcp.json`, the two `.claude/settings*.json` files, and the managed line in `CLAUDE.md`. What it leaves is listed in [Switch provider](../../how-to/switch-provider.md). OpenPhysics runs it for you when you initialize a project and when you switch to Claude Code; otherwise it runs only when you ask.

The setup action's result names what it retired, what it could not remove, and what it left in place as yours. Where it lists anything, its notification offers **Open details**, which shows the lists in the OpenPhysics output.

## Known limitations

A running chat thread keeps the tools it started with. When a setting or a capability changes the tool set, OpenPhysics shows an **MCP tool list out of date** check; start a new thread to refresh the tools. This is not specific to Claude Code — every provider pins a session's tool set the same way.

---

[Front page](../../README.md) · **Previous:** [commands](../commands.md) · **Next:** [Codex](codex.md)

**See also:** [Install OpenPhysics](../../getting-started/01-install.md) · [staffing](../staffing.md) · [Skills you can type](../skills.md) · [Troubleshooting](../../troubleshooting.md) · [glossary](../../understanding/glossary.md)

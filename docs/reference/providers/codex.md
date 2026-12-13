# Codex

How OpenPhysics connects to Codex: the files it writes, how your tools and hooks are routed, the one approval Codex asks for, what it honors from your staffing, and the checks OpenPhysics runs for it.

## Install and sign in

Codex is a VS Code extension. Install **Codex – OpenAI’s coding agent** from the Extensions view and sign in from its sidebar. The full steps, alongside the other providers, are in [Install OpenPhysics](../../getting-started/01-install.md).

OpenPhysics never needs an API key. Every exchange with the model goes through Codex, which you signed in and control.

## What OpenPhysics writes into your project

Codex reads its instructions as plain files rather than through an include line, so OpenPhysics writes directly into the places Codex looks:

- **`AGENTS.md`** — the project's composed guidance, inside a managed block. Anything you write elsewhere in `AGENTS.md` is yours and is left untouched. Codex loads this once when a session starts, so regenerated guidance reaches the next session, not a running one.
- **`.codex/config.toml`** — the connection to the OpenPhysics tools (see *Tool routing* below).
- **`.codex/skills/openphysics-<name>/SKILL.md`** — the [skills you can type](../skills.md), and instructions for the active capabilities that supply their own skills.
- **`.codex/agents/openphysics-<role>.toml`** — one file per subagent role. Each appears in Codex's list of agents to spawn, in a session started after the file exists.

The *Assistant* and *Orchestrator* persona is one of those skills: `openphysics-assistant` and `openphysics-orchestrator`, and `openphysics` for the thread that carries both.

## Tool routing

OpenPhysics exposes its tools as an MCP server named `openphysics`. The entry is written per project, in `.codex/config.toml`, and starts the OpenPhysics tool server with `--project-root` set to this project. A per-project entry takes precedence over any machine-wide one once you trust the workspace, so each trusted project reaches its own graph.

OpenPhysics sets three keys of that entry: `command`, `args`, and `default_tools_approval_mode` when you allow it to pre-approve its own tools. Any other key you add to the entry, a `startup_timeout_sec` for one, stays as you wrote it.

## Hooks, and the one approval Codex asks for

OpenPhysics registers its hooks in Codex's machine-wide `~/.codex/config.toml`, because Codex keeps hooks there rather than per project. The hooks do nothing outside an OpenPhysics project.

Codex asks you to approve the hooks once per machine. When the wizard shows approval pending, open Codex’s settings from its sidebar and approve the OpenPhysics hooks under **Hooks**. Return to the wizard and choose **Check hooks now**. The approved hooks can then identify parallel subagents in any OpenPhysics project on that machine. If you choose **Use sequential mode**, subagents take turns so their work can be identified without the hook.

## Skills

You type a skill as `$openphysics-<name>`, for example `$openphysics-orchestrator` — note the leading `$`, which is Codex's skill character. See [Skills you can type](../skills.md).

## What Codex honors

Codex honors a per-subagent model and effort exactly. Each is written into that subagent's `.codex/agents/openphysics-<role>.toml` file — its `model` and `model_reasoning_effort` — and Codex applies them when it spawns the agent. A staffing change rewrites the role file, so it reaches the next agent Codex spawns.

The main role is the exception: its model and effort stay advisory, chosen when you start the Codex session rather than written into a file.

The Staffing panel offers a model list and, for each model, the effort levels Codex accepts for it. It also offers three staffing **presets** — **Economy**, **Balanced**, and **High-end** — each a model-and-effort layout over the subagent roles, applied in one write; a new Codex project starts on **Balanced**. See [staffing](../staffing.md) for the model list, the levels, and the presets.

With transcript reading enabled, OpenPhysics reads Codex’s per-session files. It grades the provider’s transcript evidence **exact**. The [Activity Log](../activity-log.md) shows the confidence of each change.

OpenPhysics instructs a Codex subagent not to send progress updates to the agent that started it, only a question it cannot proceed without; its work returns through its report and its final answer.

## Checks OpenPhysics runs for Codex

OpenPhysics runs readiness checks over the project. The **Readiness** group of the Settings panel lists them all, as does `openphysics dashboard readiness` in a terminal. How the checks show up — that group, the status bar, the Dashboard's **Attention** section — is described in the Readiness section of [settings](../settings.md), along with the checks common to every provider: Project, Provider settings, Skills, the capability rows, and the ones OpenPhysics assembles centrally.

Codex adds:

- **MCP routing** — checks that the per-project entry in `.codex/config.toml` points at this project.
- **MCP transport** — reports how the tools reach Codex. A local connection is the expected one.
- **Project-root markers** — checks that Codex recognizes the two marks of a project root, `.git` and `.openphysics`, so a project that is not a git repository is still found by the other.
- **Root guidance** — checks that the guidance block is installed in `AGENTS.md`. Where OpenPhysics cannot write that file, the check warns, naming the file and the reason, and its remedy is the edit to make by hand.
- **Skills** — checks that the skills are written to `.codex/skills/`.
- **Subagents** — checks that the subagent files are written to `.codex/agents/`.
- **Attribution hooks** — checks that the hook that tells agents apart is registered. A failing check blocks.
- **Liveness/advisory hooks** — checks the remaining hooks, which report agent presence and completion. A failing check warns rather than blocks.

Each of these raises a tier-1 Attention item when it blocks — *MCP routing needs attention*, and so on, carrying the check's own message — whose **Resolve** button opens the **Readiness** group on that check, where the check's button runs the action it names (**Fix MCP Routing** for routing). An unapproved or silent attribution hook raises the hook item instead, with **Recheck**.

The **Attribution hooks** check can read *ready* while the hook is still unapproved: it sees the registration in the file, not Codex's approval. When the hooks are registered but not yet approved, OpenPhysics adds an **Attribution hook approval** check — a warning — which is the one that tells you to approve in Codex. (Once they are approved and running, an **Attribution hook firing** check confirms it; both are described in the Readiness section of [settings](../settings.md).)

## Setup action

Codex has one setup action, **Fix MCP Routing**. It first retires the OpenPhysics files and entries Claude Code and OpenCode left in the project: their OpenPhysics skill folders and agent files, the OpenPhysics blocks in `CLAUDE.md` and the guidance blocks in `AGENTS.md` other than Codex's own, and the OpenPhysics entries in `.mcp.json`, the two `.claude/settings*.json` files, and `.opencode/opencode.json`. Then it writes the per-project tool connection, removes a stale machine-wide one if present, marks `.git` and `.openphysics` as project roots, and registers the hooks in the machine-wide config. What it leaves is listed in [Switch provider](../../how-to/switch-provider.md). OpenPhysics runs it for you when you initialize a project and when you switch to Codex; otherwise it runs only when you ask.

The setup action's result names what it retired, what it could not remove, and what it left in place as yours. Where it lists anything, its notification offers **Open details**, which shows the lists in the OpenPhysics output.

## Known limitations

The main role's model and effort cannot be set from OpenPhysics; you choose them when you start the Codex session. The hooks need the one-time approval described above before OpenPhysics can tell parallel agents apart.

---

[Front page](../../README.md) · **Previous:** [Claude Code](claude-code.md) · **Next:** [OpenCode](opencode.md)

**See also:** [Install OpenPhysics](../../getting-started/01-install.md) · [staffing](../staffing.md) · [Skills you can type](../skills.md) · [Troubleshooting](../../troubleshooting.md) · [glossary](../../understanding/glossary.md)

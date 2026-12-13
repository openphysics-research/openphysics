# OpenCode

How OpenPhysics connects to OpenCode: the files it writes, how your tools and hooks are routed, what OpenCode honors from your staffing, and the checks OpenPhysics runs for it.

## Install and sign in

OpenCode is a command-line tool. Install it following [its own instructions](https://opencode.ai/docs/) and run it in a terminal alongside VS Code. Sign in to a model provider with `/connect`. The full steps, alongside the other providers, are in [Install OpenPhysics](../../getting-started/01-install.md).

OpenPhysics never needs an API key. Every exchange with the model goes through OpenCode, which you signed in and control.

## OpenCode 1 and OpenCode 2

OpenPhysics works with both OpenCode 1 and OpenCode 2. It asks the installed `opencode` for its version and writes the project's files in the form that version reads. When neither the binary nor OpenCode's session database says which version is installed, it writes the OpenCode 2 form. The sections below say where the two versions differ.

After you change OpenCode versions, OpenPhysics rewrites its entries in `.opencode/opencode.json` in the new version's form the next time it composes, when it can; start a new OpenCode session afterwards.

On OpenCode 2, run OpenCode the usual way: the terminal interface (`opencode`) or `opencode run`. Each of these connects to OpenCode's background service, which is the setup OpenPhysics is built for. A headless `opencode run --standalone` exits as soon as its turn ends and can cut short the hook that records the end of the turn, so a session run that way can stay marked as in a turn until its next one.

## What OpenPhysics writes into your project

OpenCode reads its instructions as plain files, so OpenPhysics writes directly into the places OpenCode looks:

- **`AGENTS.md`** — the project's composed guidance, inside a managed block. Anything you write elsewhere in the file is yours and is left untouched. OpenCode 2 reads `AGENTS.md` only, so the block always goes there, and an `AGENTS.md` is created when none exists. OpenCode 2 re-reads `AGENTS.md` before each request to the model, so regenerated guidance reaches a session that is already running. OpenCode 1 reads `AGENTS.md`, or `CLAUDE.md` when that is the file it already reads, and reads it at the start of a session.
- **`.opencode/opencode.json`** — the tool connection and the hook (see *Tool routing* and *Hooks* below). Every other entry in this file is yours.
- **`.opencode/skill/openphysics-<name>/SKILL.md`** — the [skills you can type](../skills.md), and instructions for the active capabilities that supply their own skills.
- **`.opencode/agent/openphysics-<role>.md`** — one file per subagent role, plus `openphysics-main.md`, the main agent that carries the *Assistant* and *Orchestrator* persona.

The same persona is also written as the skills `openphysics-assistant`, `openphysics-orchestrator`, and `openphysics` for the thread that carries both.

## Tool routing

OpenPhysics adds a tool connection named `openphysics` to `.opencode/opencode.json`: under `mcp.servers` on OpenCode 2, under `mcp` on OpenCode 1. It starts the OpenPhysics tool server with `--project-root` set to this project, and sets an explicit per-call time budget so a long tool call is not cut off. On OpenCode 2 the entry also turns Code Mode off for this one connection, so the OpenPhysics tools reach the model as tools of their own. Your other tool connections keep whatever Code Mode setting you gave them.

## Hooks

OpenPhysics registers one plugin entry in `.opencode/opencode.json`: in the `plugins` list on OpenCode 2, as the `plugin` entry on OpenCode 1. It names a small program shipped inside the installed OpenPhysics package — a folder on OpenCode 2, a single file on OpenCode 1 — so your project carries no OpenPhysics code of its own and upgrading OpenPhysics upgrades the program. The hook lets OpenPhysics attribute each change to the agent that made it. **OpenCode needs no approval for it** — once it is registered, it runs.

## Skills

Type `/openphysics-orchestrator` in Claude Code or OpenCode 1 (where it should be followed by a space or picked from `/skills`), `$openphysics-orchestrator` in Codex, and `@openphysics-orchestrator` in OpenCode 2. Use the prefix for your installed OpenCode version with any active OpenCode agent. See [Skills you can type](../skills.md).

## What OpenCode honors

OpenCode accepts any `provider/model` string and checks it itself. Type a subagent's model into the free-text box on its Staffing row, provider prefix included — `anthropic/claude-opus-5`, not `claude-opus-5` — and it reaches OpenCode as typed. OpenCode does not take an effort level, and offers no staffing presets; see [staffing](../staffing.md).

OpenCode runs each subagent in its own session, so OpenPhysics can tell subagents apart. OpenPhysics reads OpenCode's sessions straight from OpenCode's own session database, keeping those it has matched to this project, and the reading is graded approximate rather than exact.

## Checks OpenPhysics runs for OpenCode

OpenPhysics runs readiness checks over the project. The **Readiness** group of the Settings panel lists them all, as does `openphysics dashboard readiness` in a terminal. How the checks show up — that group, the status bar, the Dashboard's **Attention** section — is described in the Readiness section of [settings](../settings.md), along with the checks common to every provider: Project, Provider settings, Skills, the capability rows, and the ones OpenPhysics assembles centrally.

OpenCode adds:

- **OpenCode CLI** — names the `opencode` version it found and the form OpenPhysics writes for it. On OpenCode 1 it also checks the version meets the 1.18.26 that OpenPhysics was built against.
- **OpenCode configuration** — checks that `.opencode/opencode.json` carries the tool connection and the hook in the installed version's form.
- **MCP call budget** — checks that the tool connection sets the per-call time budget.
- **Attribution plugin** — checks that the hook is registered and resolves.
- **Root guidance** — checks that the guidance block is installed in the file OpenCode reads: `AGENTS.md` on OpenCode 2. Where OpenPhysics cannot write that file, the check warns, naming the file and the reason, and its remedy is the edit to make by hand.
- **Agents** — checks the subagent files and the main agent in `.opencode/agent/`.
- **Skills** — checks the skills in `.opencode/skill/`.
- **Session database** — checks that the database OpenPhysics reads for agent activity is the one OpenCode's command line names: `opencode debug paths db` on OpenCode 2, `opencode db path` on OpenCode 1. On OpenCode 2 a database you gave the background service with `opencode service set env OPENCODE_DB` is not visible to this check, and the check says so.

Two more appear only when they apply: **OpenCode configuration (jsonc)**, when a sibling configuration file could override the entries OpenPhysics owns, and **Unreadable paths**, when a folder or a file could not be read. A blocking check raises a tier-1 Attention item carrying the check's own message, whose **Resolve** opens the **Readiness** group on that check; **Configure OpenCode for this project** writes the files these checks look for. An unapproved or silent attribution hook raises its own item instead, with **Recheck**.

### When a previous provider left files behind

If you switched to OpenCode from another provider, OpenPhysics also checks what the previous one left in the project, and may add any of these:

- **Duplicate skill names** — an `openphysics-` skill of the same name sits where OpenCode would also read it, under `.claude/skills` in the project or in your home directory. On OpenCode 1 this one blocks, because OpenCode 1 can load either copy. On OpenCode 2 it warns once per skill name: OpenCode 2 loads the `.opencode` copy and ignores the other.
- **Skills from a previous compose** — OpenPhysics skills left by an earlier setup.
- **Claude Code skills in the listing** — a `.claude/skills` tree OpenCode also reads. OpenCode 2 reads it at a lower precedence than `.opencode/skill`.
- **Global Claude Code guidance** — on OpenCode 1, a machine-wide Claude Code guidance file that reaches this project.
- **Unread CLAUDE.md** — a `CLAUDE.md` holding guidance of its own that OpenCode does not read: on OpenCode 1 because your `AGENTS.md` hides it, on OpenCode 2 because OpenCode 2 reads `AGENTS.md` only. Move the guidance you want OpenCode to see into `AGENTS.md`; OpenPhysics never copies your prose.
- **Artifacts from an earlier compose or configure** — other OpenPhysics files and configuration entries a previous provider's setup left.

Each of these, except the blocking one, can be silenced with **Dismiss the OpenCode coexistence warnings** once you have decided the file is harmless. Running **Configure OpenCode for this project** retires the OpenPhysics copies in the project, which clears the blocking one for them. A same-named skill under your home directory is yours, and OpenPhysics never removes it; the check's own message says what to do with it.

## Setup actions

OpenCode has two setup actions:

- **Configure OpenCode for this project** — first retires the OpenPhysics files and entries the other providers left in the project, as [Switch provider](../../how-to/switch-provider.md) lists, then writes the tool connection, the hook, and the discovery folders in the installed version's form. OpenPhysics runs it for you when you initialize a project and when you switch to OpenCode; otherwise it runs only when you ask.
- **Dismiss the OpenCode coexistence warnings** — silences the warnings about files a previous provider left behind, when you have decided they are harmless. It runs only when you ask.

The setup action's result names what it retired, what it could not remove, and what it left in place as yours. Where it lists anything, its notification offers **Open details**, which shows the lists in the OpenPhysics output.

---

[Front page](../../README.md) · **Previous:** [Codex](codex.md) · **Next:** [Headless CLI](../headless-cli.md)

**See also:** [Install OpenPhysics](../../getting-started/01-install.md) · [Switch provider](../../how-to/switch-provider.md) · [staffing](../staffing.md) · [Skills you can type](../skills.md) · [Troubleshooting](../../troubleshooting.md) · [glossary](../../understanding/glossary.md)

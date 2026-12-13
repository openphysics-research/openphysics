# Switch provider

Switch the AI provider for an existing project and check that the new chat can connect to it.

## Switch

1. Install the new provider and sign in, as in [Install OpenPhysics](../getting-started/01-install.md#before-you-start).
2. Run **OpenPhysics: Set Provider** from the Command Palette and choose the provider. You can also use **Settings → Staffing → Provider**, or run `openphysics settings provider <name>` in the project folder. Use `claude_code`, `codex`, or `opencode`.
3. OpenPhysics configures the incoming provider and writes its skills and agent roles. It restores the staffing you last used with that provider in this project. On the first switch to a provider, its subagents start on **Balanced** for Claude Code or Codex, or inherit the model on OpenCode. The main agents use your provider’s session settings.
4. Open **Settings → Readiness** or run `openphysics dashboard readiness`. Look for the new provider and follow the remedy on any check that needs attention. If Codex asks you to approve the OpenPhysics hooks, approve them as the [Codex](../reference/providers/codex.md#hooks-and-the-one-approval-codex-asks-for) page describes.
5. Start a fresh chat in the project so the new provider loads its tool connection.

## What changes in the project

Claude Code uses `.mcp.json` and `CLAUDE.md`. Codex uses `.codex/` and `AGENTS.md`. OpenCode uses `.opencode/` and `AGENTS.md`, or an existing `CLAUDE.md` when that is OpenCode 1’s guidance file.

The setup action reports which OpenPhysics skills, agent files, guidance blocks, and tool connections it removed from the previous providers. It recognizes its skill directories by name and by the matching `SKILL.md` inside. A directory containing additional files stays. Text outside OpenPhysics’s guidance blocks, unrelated configuration entries, and your other skills stay in place. The Codex hooks in `~/.codex/config.toml` apply across projects and stay registered.

When checking what the switch retired, look in the previous provider’s project files:

| Previous provider | OpenPhysics entries the setup action looks for |
| --- | --- |
| Claude Code | Skills in `.claude/skills/`, agents in `.claude/agents/`, the server in `.mcp.json`, its approvals in `.claude/settings.local.json`, and hooks in `.claude/settings.json`. |
| Codex | Skills in `.codex/skills/`, agents in `.codex/agents/`, and the `[mcp_servers.openphysics]` table in `.codex/config.toml`. |
| OpenCode | Skills in `.opencode/skill/` or `.opencode/skills/`, agents in `.opencode/agent/`, and the OpenPhysics connection, plugin, and generated instruction entries in `.opencode/opencode.json`. |

A configuration file or an empty directory may remain after the action removes its OpenPhysics entries.

If setup could not finish, run **OpenPhysics: Run Provider Setup Action** and choose **Configure MCP** for Claude Code, **Fix MCP Routing** for Codex, or **Configure OpenCode for this project** for OpenCode. For example, if the action reports an unwritable file, make it writable and rerun the action. On OpenCode the **Artifacts from an earlier compose or configure** readiness check lists remaining managed files; see [OpenCode](../reference/providers/opencode.md#when-a-previous-provider-left-files-behind).

---

[Front page](../README.md) · **Previous:** [Choose your staffing](choose-your-staffing.md) · **Next:** [Write up](write-up.md)

**See also:** [Settings](../reference/settings.md) · [Commands](../reference/commands.md) · [Claude Code](../reference/providers/claude-code.md) · [Codex](../reference/providers/codex.md) · [OpenCode](../reference/providers/opencode.md) · [Install OpenPhysics](../getting-started/01-install.md)

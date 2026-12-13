# Connect your AI provider

OpenPhysics does the bookkeeping — your AI provider does the physics with
you. OpenPhysics works with more than one provider; install whichever you
use, and pick it when you set up a project. Claude Code and Codex are VS Code extensions you install and sign in to in the editor; OpenCode runs in a terminal alongside the editor.

**Claude Code**
1. Install the **Claude Code for VS Code** extension (Extensions view → search
   "Claude Code", or the [setup guide](https://docs.claude.com/en/docs/claude-code/ide-integrations)).
2. Open its sidebar icon and sign in with your account.

**Codex**
1. Install the **Codex** extension (Extensions view → search "Codex", or the
   [IDE guide](https://developers.openai.com/codex/ide)).
2. Open Codex from the editor sidebar and sign in.

**OpenCode**
1. OpenCode is a command-line tool. Install it following [its own instructions](https://opencode.ai/docs/) and run it in a terminal alongside VS Code.
2. Sign in to a model provider with `/connect`.

OpenPhysics never needs your API keys — all AI conversation happens through
the provider you installed and control. (Prefer the command line? All three work from a terminal too; the OpenPhysics
project files work the same either way.)

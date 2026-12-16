# OpenPhysics — Quick start

Fresh machine to first calculation in about 10 minutes, plus a one-time backend download (~80 MB) on the GUI path.

## GUI (recommended)

1. **Install VS Code** — <https://code.visualstudio.com>.

2. **Install the OpenPhysics extension.** In the Marketplace, search `@id:openphysics.openphysics` and click Install.

3. **Finish installing.** The OpenPhysics side panel shows a **Finish installing** button, with the install location shown above it (click the pencil to change it). One click downloads and verifies the required software for the backend (a Python runtime and its libraries) into a single folder. Remove it any time with **OpenPhysics: Remove Installed Files…**.

4. **Install your AI provider and sign in.** OpenPhysics works with [Claude Code](https://docs.claude.com/en/docs/claude-code/ide-integrations), [Codex](https://developers.openai.com/codex/ide), and [OpenCode](https://opencode.ai/docs/). Claude Code and Codex are VS Code extensions: install one from the Extensions view and sign in from its sidebar. OpenCode is a command-line tool. Install it following [its own instructions](https://opencode.ai/docs/) and run it in a terminal alongside VS Code. Sign in to a model provider with `/connect`. OpenPhysics never needs any API keys — all AI conversation goes through the provider you control.

5. **Create your first project.** Open an empty folder (**File → Open Folder…**), then open the OpenPhysics extension by selecting the $\mathcal O \vec P$ symbol on the left of the VS Code window and click **Set Up OpenPhysics** in the side panel and follow the wizard. First, select your AI provider. Second, describe your research question, define targets with deliverables, and specify conventions. This step can be done manually in the wizard, or by opening your provider's chat from its sidebar and discussing the intended project with it.

6. **First calculation.** Open your provider's chat and ask for a warm-up, e.g. *"Propose a warm-up target: the one-loop beta function of φ⁴ theory."* The target arrives as a **draft** on the Dashboard: click **Mark ready**, then give the *Assistant* the go-ahead in the chat to start the work. The agents will follow the OpenPhysics adversarial-review workflow until the results land in the graph (**OpenPhysics: Open Graph Viewer**). The tutorial [First results](docs/getting-started/03-first-results.md) walks this through step by step.

<!-- The wizard's backend flow is pinned by tests/smoke/runner.py, scenario quickstart-gui. -->

## How a result is obtained

1. A *Calculator* does the calculation and records its results as draft results, called **prenodes**.
2. Its *Critic* reviews them and points out what is wrong.
3. The two go back and forth until the *Critic* approves. If the round budget (**Max critic rounds**, default 4) runs out first, the target is reported blocked and the question comes back to you. You can of course choose to raise the max rounds limit, or re-evaluate the target.
4. Once the target is completed, the *Curator* splits the approved results into atomic steps and puts them in the graph as **provisional** nodes.
5. The *Reviewer* checks each node and the dependencies it declares. When the check passes (and all of the nodes dependencies are also verified and unflagged), the node becomes **verified**. You can then **lock** a result you have checked yourself.

A **flag** marks a possible defect on a node, raised by you or by an agent's review; the doubt propagates to the results that depend on it. Agents may rework a flagged node that is still provisional. A flagged verified node is opened to them only when you switch on **Flag repair mode** or **Allow agent node edits**, and the first edit demotes it to provisional. Clearing the flag is yours to do, and is your sign-off on the fix.

## Headless (technical users)

Prerequisites: `git` and [uv](https://docs.astral.sh/uv/).

<!-- smoke:headless:begin -->
```sh
git clone {{REPO_URL}} openphysics
cd openphysics
uv sync --frozen
uv run openphysics init {{PROJECT_DIR}}
uv run openphysics target propose --project-root {{PROJECT_DIR}} --label "Warm-up: verify the toolchain"
uv run openphysics dashboard show --project-root {{PROJECT_DIR}}
```
<!-- smoke:headless:end -->

`{{REPO_URL}}` is the repository URL (a local checkout path works); `{{PROJECT_DIR}}` is an empty directory for your first project.
<!-- tests/smoke/runner.py, scenario quickstart-headless, executes the block above verbatim with exactly those two substitutions. -->

`init` writes the integration files for the chosen assistant: the default (`claude_code`) produces `CLAUDE.md` and `.mcp.json`; `--provider codex` produces `AGENTS.md` and `.codex/`; `--provider opencode` produces `AGENTS.md` and `.opencode/`. Run your provider (`claude`, `codex`, or `opencode`) inside the project directory to start working. The full headless command surface is documented in `docs/reference/headless-cli.md`.

## What got installed where (GUI path)

| What | Where |
| --- | --- |
| OpenPhysics runtime (Python, libraries, tools) | `%LOCALAPPDATA%\openphysics` (Windows), `~/Library/Application Support/openphysics` (macOS), `~/.local/share/openphysics` (Linux; `$XDG_DATA_HOME/openphysics` when that variable is set) — one folder, deleted by **Remove Installed Files…** |
| Your research projects | The folders you choose; each is self-contained |
| The extension | VS Code's normal extensions directory |

---

**Previous:** [Front page](docs/README.md)

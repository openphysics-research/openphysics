# Install OpenPhysics

Install the VS Code extension and its engine so you can set up your first research project.

The engine is the local process that serves your project's graph, settings, and workflow to the extension and to your AI provider. The extension starts it when needed.

## Before you start

You need VS Code 1.90 or newer, a network connection for the engine download, and one AI provider. The extension is packaged for Linux, macOS, and Windows on x64 and arm64.

1. Install [VS Code](https://code.visualstudio.com).
2. Set up the provider you want to use. Claude Code and Codex may be used through their VS Code extensions (or any CLI or standalone app). To install one in VS Code, open **Extensions** using the square-blocks icon ![the Extensions icon](../img/vscode-extensions-view-icon.png) in the activity bar, the column of icons at the edge of the VS Code window.
   - **Claude Code.** Search for **Claude Code for VS Code** ![the Claude Code icon](../img/ext-icon-claude-code.png) and select **Install**. It is also on the [Marketplace](https://marketplace.visualstudio.com/items?itemName=anthropic.claude-code). Open its sidebar icon and sign in. See the [Claude Code setup guide](https://docs.claude.com/en/docs/claude-code/ide-integrations).
   - **Codex.** Search for **Codex – OpenAI’s coding agent** ![the Codex icon](../img/ext-icon-codex.png) and select **Install**. It is also on the [Marketplace](https://marketplace.visualstudio.com/items?itemName=openai.chatgpt). Open Codex from the sidebar and sign in. See the [Codex IDE guide](https://developers.openai.com/codex/ide).
   - **OpenCode.** Install OpenCode following [its own instructions](https://opencode.ai/docs/). Run it in a terminal alongside VS Code and use `/connect` in its chat to sign in to a model provider.

## Install the extension and engine

1. Open **Extensions** using the square-blocks icon ![the Extensions icon](../img/vscode-extensions-view-icon.png) in the activity bar, the column of icons at the edge of the VS Code window. Search for `@id:openphysics.openphysics` and select **Install**. If you received a `.vsix` file, choose **Install from VSIX...** in the Extensions view's menu and select the file for your platform.
2. Click the **OpenPhysics** icon in the activity bar. The side panel reads *OpenPhysics needs to finish installing before it can work.* The **Install location** line shows where the engine will go. To change it, click the pencil and pick a parent folder. OpenPhysics creates an `openphysics` folder inside it.
3. Click **Finish installing** to download and verify the Python runtime and libraries. You can cancel the progress notification and resume from the side panel. Completed downloads are reused.

![The OpenPhysics side panel before the engine is installed: the install message, the Install location line with its pencil, and Finish installing](../img/install-prompt_v1.0.0.png)

The usual install location depends on your operating system.

| System | Install location |
| --- | --- |
| Windows | `%LOCALAPPDATA%\openphysics` |
| macOS | `~/Library/Application Support/openphysics` |
| Linux | `~/.local/share/openphysics`, or `$XDG_DATA_HOME/openphysics` if `XDG_DATA_HOME` names an absolute path |

You should now see a notification that your version of OpenPhysics is ready. Continue to [Set up your first project](02-first-project.md).

## Keeping OpenPhysics up to date

After you update the extension, open the **OpenPhysics** side panel. If it offers **Update the backend**, click it and confirm with **Update**. The installer reuses the downloaded runtime and dependency cache. If it finds edits to the installed agent instruction files, it shows **OpenPhysics update postponed**. Choose **Show edits** to see the files or **Upgrade anyway** to back them up and continue.

When the update finishes, choose **What's new** in the ready notification to read the release notes. On the **Dashboard**, **Read** opens unread notes. The side-panel footer says **What's new in** followed by the version until you read them, then **Release notes**.

The extension restarts the running project engine it manages. The notification reads *OpenPhysics engine restarted on the installed version.* If you supplied your own interpreter in `openphysics.daemon.pythonPath`, it reads *OpenPhysics engine restarted.* At startup the engine refreshes the agents' instructions. From the project folder, `openphysics dashboard readiness` reports a `skills` warning while that work is in progress.

**OpenPhysics: Roll Back Last Update** restores the previous engine. If your project database has already moved to a newer format, use a compatible engine or restore a project backup from before the update.

## Removing OpenPhysics

Open the **Command Palette** with `Ctrl+Shift+P` (`Cmd+Shift+P` on macOS). Run **OpenPhysics: Remove Installed Files…**, check the location, and confirm with **Remove**. This removes the engine's downloaded runtime, libraries, and tools. Research projects keep their files and database. A project's Python environment can need the matching runtime installed again before it will run. To remove the extension too, uninstall it from **Extensions**.

See the [commands reference](../reference/commands.md) for the other commands available in the Command Palette.

---

[Front page](../README.md) · **Next:** [Set up your first project](02-first-project.md)

**See also:** [What OpenPhysics is](../understanding/what-openphysics-is.md) · [glossary](../understanding/glossary.md) · the [quick start](../../QUICK-START.md) · [where things are](../reference/where-things-are.md) · [Move, back up, or remove a project](../how-to/move-back-up-or-remove.md) · [Troubleshooting](../troubleshooting.md)

# Commands

Open the Command Palette with **Ctrl/Cmd+Shift+P** and type the title of the OpenPhysics command you want. The commands below are grouped by task. The last table lists the `openphysics.*` settings VS Code keeps for the extension.

<!-- The command tables below are hand-written from package.json contributes.commands; the contract test user-guide-commands-match-manifest compares the titles. -->

## Install and maintain

| Command | What it does |
| --- | --- |
| **OpenPhysics: Install or Update** | Downloads or updates the OpenPhysics backend into its install folder. |
| **OpenPhysics: Change Install Location** | Picks where the backend is installed, before you finish installing. |
| **OpenPhysics: Roll Back Last Update** | Restores the previous backend after an update. |
| **OpenPhysics: What's New** | Opens the shipped release notes in Markdown preview, newest entry first. |
| **OpenPhysics: Remove Installed Files…** | Removes the installed backend and its caches. See [Where things are](where-things-are.md) for the two graph-layout files it leaves. |
| **OpenPhysics: Start Engine** | Starts the background engine for this project. |
| **OpenPhysics: Restart Engine** | Restarts the engine for this project. |
| **OpenPhysics: Stop Engine** | Stops the engine for this project and leaves it stopped until you start or restart it. |
| **OpenPhysics: Show Output** | Opens the OpenPhysics output log. |
| **OpenPhysics: Refresh** | Re-polls the engine and refreshes the open panels. |
| **OpenPhysics: Retry Native Graph Layout** | Clears a remembered native launch rejection. The next layout solve checks native execution again before using the WebAssembly fallback. |

Where the project's recorded engine is still running but does not answer, **Start Engine** and **Restart Engine** start no second engine beside it: the error names the recorded process and the command that stops it.

Where these appear on the install path is covered in [Install](../getting-started/01-install.md); where files land is [Where things are](where-things-are.md).

## Set up a project

| Command | What it does |
| --- | --- |
| **OpenPhysics: Initialize Project** | Sets up OpenPhysics in the open folder — the same as **Set Up OpenPhysics** in the side panel. |
| **OpenPhysics: Finish Project Setup** | Ends the setup wizard when it was left unfinished. |

## Provider

| Command | What it does |
| --- | --- |
| **OpenPhysics: Set Provider** | Switches the project to a different AI provider and rewrites its integration files. |
| **OpenPhysics: Show Provider Status** | Shows how the current provider is connected. |
| **OpenPhysics: Run Provider Setup Action** | Lists the current provider's setup actions by their own names — **Configure MCP**, **Fix MCP Routing**, **Configure OpenCode for this project**, and so on. An action you pick that asks for confirmation runs once you press **Run** in the dialog that names it and says what it does. |

## Open a panel or page

| Command | Opens |
| --- | --- |
| **OpenPhysics: Open Dashboard** | the [Dashboard](dashboard.md). |
| **OpenPhysics: Open Communications Browser** | the [Communications](communications.md) panel. |
| **OpenPhysics: Open Literature** | the [Literature](literature-panel.md) panel. |
| **OpenPhysics: Open Activity Log** | the [Activity Log](activity-log.md). |
| **OpenPhysics: Open Graph Viewer** | the [Graph Viewer](graph-viewer.md). |
| **OpenPhysics: Open Cluster Graph** | the [Cluster Graph](cluster-graph.md) when cartography is enabled. |
| **OpenPhysics: Open Sharing** | the [Sharing](sharing.md) panel: the attached origins and their checkpoints. |
| **OpenPhysics: Open Node Inspector** | the [Node Inspector](node-inspector.md). |
| **OpenPhysics: Review Node-Edit Proposals** | the node-edit proposal queue (part of the [Node Inspector](node-inspector.md)). |
| **OpenPhysics: Open Project Page** | the [Project](project.md) page: the research question and conventions. |
| **OpenPhysics: Open Settings** | [Settings](settings.md). |
| **OpenPhysics: Edit Project Guidance** | the [Project Guidance](project-guidance.md) editor. |
| **OpenPhysics: Open the User Guide** | the guide's [front page](../README.md), in Markdown preview. |
| **OpenPhysics: Resolve Subagent Attribution** | the panel for untangling subagent attribution (see [Troubleshooting](../troubleshooting.md)). |

## Workflow

| Command | What it does |
| --- | --- |
| **OpenPhysics: Toggle Flag Repair Mode** | Turns Flag repair mode on or off. |
| **OpenPhysics: Toggle Allow Agent Node Edits** | Turns Allow agent node edits on or off. |
| **OpenPhysics: Toggle Allow Agent Flag-Clearing** | Turns Allow agent flag-clearing on or off. |
| **OpenPhysics: Lock Labels** | Locks stable-label renames. |
| **OpenPhysics: Unlock Labels** | Unlocks stable-label renames. |
| **OpenPhysics: Compose Skills** | Recomposes your AI provider's integration files from the current settings. |

The flag, node-edit, and label commands also appear as switches under **Settings → Workflow** and **Settings → Automation**. See [Settings](settings.md).

## Authoring and developer commands

OpenPhysics also registers commands for editing its own skill library. Each palette title begins with **OpenPhysics:**, as the others on this page do, followed by: Show Skill Workshop, Open Skill Source, Show Skill Manifest, Scaffold New Role, Scaffold New Capability, Open Predicate Playground, Open Substitution Inspector, Open References View, Open Authoring Test Config (.tmp/config.json), and Restore Authoring Backup…. These are for contributors working from a source checkout; see [CONTRIBUTING.md](https://github.com/openphysics-research/openphysics/blob/main/CONTRIBUTING.md).

## The `openphysics.*` settings

These are VS Code settings (Settings → Extensions → OpenPhysics), distinct from the project settings in the [Settings](settings.md) panel.

| Setting | What it does | Default |
| --- | --- | --- |
| `openphysics.backend.home` | Where the backend is installed; empty means the platform default. | empty |
| `openphysics.daemon.startupTimeoutMs` | How long to wait for the engine to announce itself before warning. It announces itself as soon as it is listening, before it rebuilds the agents' instructions. Where another process is bringing the project's database to a new version, the engine listens once that has ended. | `30000` |
| `openphysics.daemon.heartbeatIntervalMs` | How often the extension refreshes engine health. | `30000` |
| `openphysics.daemon.idleTimeoutSeconds` | The engine idle timeout requested when the extension starts it. | `900` |
| `openphysics.literature.pdfViewer` | How to open downloaded PDFs. **Prefer VS Code** uses your editor association when available. **System viewer** opens the operating system’s PDF application. | `vscode` |
| `openphysics.layout.wasmIdleTimeoutMinutes` | How long to keep the graph layout worker warm after its queue empties. Shorten this to release memory sooner; active solves are never interrupted. | `180` |

When native graph layout cannot start, OpenPhysics remembers the rejection and uses its WebAssembly fallback. It checks native execution again before a solve once the last failed check is at least a week old, or when the native engine changes. The retry command lets you request that check sooner. Switching backends preserves the previous layout and incremental history.

Two further settings — `openphysics.daemon.pythonPath` and `openphysics.daemon.urlOverride` — are developer-only overrides.

---

[Front page](../README.md) · **Previous:** [Skills](skills.md) · **Next:** [Claude Code](providers/claude-code.md)

**See also:** the [Dashboard](dashboard.md) · [Settings](settings.md) · [Install](../getting-started/01-install.md) · [glossary](../understanding/glossary.md)

# Move, back up, or remove a project

Stop the project safely before you move its folder, make a backup, or remove it.

## Stop the engine

1. Finish any work in your AI provider’s chat and leave the agents idle. An agent’s first tool call after an update can start a database upgrade.
2. In VS Code, run **OpenPhysics: Stop Engine** from the Command Palette, or choose **Stop engine** under **Settings → Diagnostics**. Wait while the status bar reads **OpenPhysics: stopping engine…**. The engine allows up to 120 seconds for a refresh of the agents' instructions or a write to the project’s Python environment to finish.
3. Check the OpenPhysics output if the stop is uncertain. If it says *OpenPhysics engine did not confirm it stopped; it may still be finishing work in the project.*, verify that the engine process has exited and work in the project has finished before copying or moving anything.

From a terminal, substitute the path to the project folder for `<dir>`.

```bash
openphysics daemon stop --project-root <dir>
```

Wait for *The daemon has stopped.* With `--no-wait`, the command only confirms the shutdown request. If the stop times out, check the process and any work still running before you copy. In VS Code, run **OpenPhysics: Start Engine** or **OpenPhysics: Restart Engine** when you want to resume.

## Move a project

1. With the engine stopped, move the whole folder, including its hidden files. Choose a local folder. To work across machines, share an origin folder through your sync service, as [Share a project](share-a-project.md) describes.
2. Open the moved folder in VS Code with **File → Open Folder…**. Check **Settings → Readiness** before starting agents. A provider’s tool connection can still name the old absolute path.
3. Run **OpenPhysics: Run Provider Setup Action** in the moved project and select the action for your provider to refresh the connection. For Claude Code, choose **Configure MCP**; [Switch provider](switch-provider.md) names the action for each provider. Then start a fresh provider session.

## Back up a project

Copy the whole stopped folder, including `.openphysics/`, which holds the graph database and configuration. Include your notes, calculations, and `write-up/`. An attached sharing origin has its own folder and checkpoints. To back up that history as well, keep a separate copy of the origin when the Push and synchronization have finished.

With the **Git** capability enabled, Git versions research files as the project progresses. The graph database is excluded from that history. See [Your project folder](../understanding/your-project-folder.md#how-git-fits).

## Remove a project, or OpenPhysics

- **One project.** Stop its engine and delete its folder. This removes its local graph and files. Checkpoints already pushed to an origin live in that origin’s folder.
- **OpenPhysics itself.** Run **OpenPhysics: Remove Installed Files…** from the Command Palette. Check the installation path in the confirmation and choose **Remove**. This removes the downloaded runtime, libraries, and tools. Your projects stay in their folders. A project Python environment linked to the removed runtime needs the matching Python build again. Then uninstall the extension in the **Extensions** view. [Where things are](../reference/where-things-are.md) shows what the install folder holds.

---

[Front page](../README.md) · **Previous:** [Work headless](work-headless.md) · **Next:** [Share a project](share-a-project.md)

**See also:** [Your project folder](../understanding/your-project-folder.md) · [Where things are](../reference/where-things-are.md) · [Install OpenPhysics](../getting-started/01-install.md) · [Commands](../reference/commands.md) · [Share a project](share-a-project.md)

# Troubleshooting

Find your symptom below to see what to check and how to tell whether it is fixed.

Start with **Settings → Readiness**. It groups checks by status and shows a remedy where one is available. You can also run `openphysics dashboard readiness` from your project folder for a count and a list of checks that need attention. Run **OpenPhysics:** commands from the VS Code Command Palette. See [Settings](reference/settings.md) for blocking checks on the status bar and in **Attention** on the Dashboard.

## The engine is not responding

**Symptom.** The Dashboard shows *The OpenPhysics engine isn't responding* and a banner says actions are paused until it reconnects. The status bar at the bottom of the window reads *OpenPhysics: disconnected*.

**Likely cause.** The engine for this project stopped or failed its heartbeat check. The extension checks the recorded engine's identity before starting another. If the recorded process is still alive but unresponsive, **OpenPhysics: Start Engine** and **OpenPhysics: Restart Engine** identify it and give you the command to stop it. Run the displayed command for this project, then start the engine again.

**What to do.** When a heartbeat check fails, the extension tries to reconnect. If it does not, run **OpenPhysics: Restart Engine** from the Command Palette, or press **Restart engine** under **Settings → Diagnostics**. To stop the engine yourself, run **OpenPhysics: Stop Engine** or press **Stop engine** under **Settings → Diagnostics**; from a terminal, `openphysics daemon stop` in the project folder does the same. By default the engine stops after 15 minutes without a request or an open connection streaming updates. Stopping and moving a project is [Move, back up, or remove a project](how-to/move-back-up-or-remove.md).

**You should see** the disconnected warning clear. With the project initialized and no blocking check, the status bar shows the graph counts once they are available.

## A capability is missing or broken

**Symptom.** A capability tool fails, or a card under **Settings → Capabilities** reads **not detected**, **could not be accessed**, or **enabled · 1 note**. A blocking readiness check also puts *OpenPhysics: «check» needs attention* on the status bar.

**Likely cause.** OpenPhysics cannot find the capability's executable, finds it but it will not run, or — for a computer-algebra system — the install is not licensed.

**What to do.** Open **Settings → Readiness**, click the blocking warning in the status bar, or run `openphysics dashboard readiness`. Read the check's message and remedy. For a provider setup problem, use the action on the check if it has one, or choose **OpenPhysics: Run Provider Setup Action**. See your AI provider's page for [Claude Code](reference/providers/claude-code.md), [Codex](reference/providers/codex.md), or [OpenCode](reference/providers/opencode.md). For a capability's check, follow the remedy under [Capabilities](reference/capabilities.md). It can involve installing a tool, granting access to its executable, or setting its path or command. If **Attention** reports *«CAS» is not licensed on this machine*, choose **Open** to see the capability. Check the installation's license. Mathematica retries requested calls and clears the warning when a kernel runs successfully. Maple refuses calls while its recorded license failure stands.

**You should see** the repaired check under **Ready** when readiness refreshes, or the warning disappear if that check is only shown on failure. The status-bar warning clears when no blocking check remains.

![The VS Code status bar showing an OpenPhysics readiness warning on its warning background](img/status-bar-warning_v1.0.0.png)

## OpenPhysics runs through translation and is slow

**Symptom.** The OpenPhysics side panel reports that its Python is an Intel build running through Rosetta on an Apple Silicon Mac, or an x64 build running through emulation on an ARM64 PC.

**Likely cause.** OpenPhysics was installed by a VS Code that was itself running under translation, so the Python it downloaded matched that translated view of the machine rather than the machine.

**What to do.** Press **Reinstall** on the warning row to install a build for your processor. If the installed engine was running, the extension restarts it on that build.

**You should see** the warning row disappear. After a successful restart of the installed engine, the notification reads *OpenPhysics engine restarted on the installed version.*

## Codex will not run OpenPhysics' hooks

**Symptom (Codex only).** Agent activity is not attributed, and readiness shows an **Attribution hook approval** check. When you set up a Codex project, the wizard's hook box says the hooks must be approved manually in Codex's own settings.

**Likely cause.** Codex does not run a registered hook until you approve it, and only Codex can record that approval. The approval applies to the registered hooks on this machine.

**What to do.** Open Codex's settings from its sidebar and approve the OpenPhysics hooks under **Hooks**. Then choose **Check hooks now** in the wizard or **Recheck** on the Dashboard item. If registration changes, check whether Codex needs approval again. If approval is unavailable, the wizard offers **Use sequential mode** to run one subagent at a time. See [Codex](reference/providers/codex.md).

**You should see** *Hooks approved.* in the wizard once **Check hooks now** confirms approval. The **Attribution hook approval** warning clears on refresh.

## An agent's tools or instructions are out of date

**Symptom.** You enabled or disabled a capability, or changed the staffing, but a running agent still cannot see the new tools, offers ones you turned off, or follows its old instructions. Readiness shows **MCP tool list out of date**, or Attention shows a tier-3 *«role» thread is running an outdated persona*.

**Likely cause.** A capability toggle can change the list of tools your provider loaded when the session started. Changing the staffing or main-agent roles can also change the instructions that a running thread loaded.

**What to do.** Start a fresh provider session for the current tool list, or a new main-agent thread for the current role instructions. See [Capabilities](reference/capabilities.md).

**You should see** the new session use the current tools. Close the outdated thread to clear its Attention item.

## Setting up a project stops with a skill-composition error

**Symptom.** The wizard reports *Skill composition failed* and gives the cause.

**Likely cause.** The project exists, but OpenPhysics could not finish building the instruction files your provider reads. The message names the part that failed.

**What to do.** Correct the cause named in the message and retry the wizard step. You can also run **OpenPhysics: Compose Skills** to rebuild the instructions. If OpenPhysics's installed files need repair, use **OpenPhysics: Install or Update**.

**You should see** setup advance when you resubmit the step successfully.

## The side panel does not appear, or the project database misbehaves

**Symptom.** The OpenPhysics side panel is empty or absent, the extension does not run in this folder, or the graph behaves as though the project database is corrupted.

**Likely cause.** VS Code has not been told to trust the folder, or the project sits in a folder synced by OneDrive or Dropbox, whose sync client fights the project database and can corrupt it.

**What to do.** If this is a folder you trust, grant workspace trust in VS Code. For a project in a synced folder, stop the engine and make sure no agents are writing before moving the folder somewhere local. See [Move, back up, or remove a project](how-to/move-back-up-or-remove.md) and [Set up your first project](getting-started/02-first-project.md).

**You should see** the **OpenPhysics** side panel appear after granting trust. If the local copy still has database errors, restore a known-good backup.

## A target is blocked, incomplete, or stuck in flight

**Symptom.** A target comes back **blocked** with *Target blocked* in **Attention**, its card reads **incomplete report**, or it sits **queued** or **inflight** with no result yet.

**Likely cause.** At the round limit a product still lacks a passing *Critic* verdict, or a report named an obstruction. The **incomplete report** pill means the closing report left some items unchecked and there is no agent working on the target. An incomplete report in the middle of a loop can be taken up in the next round. A reviewed target can also be blocked if the *Critic* finds that the combined work falls short of its deliverables. With **Max critic rounds** at `0`, *Critic* review is off.

**What to do.** For a target that stays queued or inflight, check its latest brief and report in **Communications** to see whether work is assigned or already reported. For a blocked target, open **Why?** on the card and read the blocking report. If the plan still holds, resolve the blocker and choose **Resume…**. You can also revise the goal or choose **Accept blocked…** if the result is sufficient. For an incomplete report, ask the *Assistant* about the unchecked items and decide whether to accept the result or continue. See [Handle a blocked target](how-to/handle-a-blocked-target.md).

**You should see** the card leave **blocked** — **ready** after a resume or revision, **completed** after you accept — as that page describes.

## A dependency cycle, or a flagged dependency

**Symptom.** **Attention** shows *Dependency cycle: A → B → C*, and the nodes on it will not lay out or promote in the [Graph Viewer](reference/graph-viewer.md). Or a target card shows a **⚠** badge; hover it — the tooltip reads *N dependencies not yet complete* or *flagged suggested node: …*, which are two different things.

**Likely cause.** A cycle means the results' declared dependencies form a loop, so no order puts every result after the ones it rests on. A *dependencies not yet complete* badge just means a prerequisite target is not finished — not a fault. A *flagged suggested node* badge means a result the target is meant to build on carries a flag, its own or one it inherits.

**What to do.** For a cycle, use **Rests On** in the [Node Inspector](reference/node-inspector.md) to find the incorrect dependency. Ask the *Assistant* to propose corrected dependencies, or the *Curator* to repair them. For a flagged suggested node, open its chip in the target editor. It can show *⚑ flagged*, *⚑ inherited from*, or both. Follow the inherited source link to investigate that concern. Clear a resolved own flag from **Flag Resolution**. See [Correct a verified node](how-to/correct-a-verified-node.md) and [The graph](understanding/the-graph.md).

**You should see** the *Dependency cycle* item clear once the edges no longer loop, and the **⚠** badge clear once the flag is resolved or the prerequisite target completes.

## Subagent work cannot be told apart

**Symptom.** **Attention** shows a tier-1 *Subagent work can't be told apart* with an **Open** action, or an attribution-hook item with a **Recheck** action. Changes in the [Activity Log](reference/activity-log.md) stay marked not-yet-attributed (`…`) and do not sharpen.

**Likely cause.** Two agents ran at once without per-agent identification, or recent subagent work reached OpenPhysics without the expected IDs. On Codex, check **Attribution hook approval** for a missing approval. **Attribution hook firing** reports whether recent work actually carried IDs.

**What to do.** Open the **OpenPhysics Subagent Attribution** panel — from the *Subagent work can't be told apart* item's **Open**, or by running **OpenPhysics: Resolve Subagent Attribution** from the Command Palette. It offers three fixes: repair the attribution hook; if your setup truly runs one subagent at a time, turn on **Dispatch subagents one at a time** under **Serial dispatch**; or release a crashed subagent's leftover task claim. To re-register a hook that is not firing, run your provider's setup action from **OpenPhysics: Run Provider Setup Action** — **Configure MCP** on Claude Code, **Configure OpenCode for this project** on OpenCode. On Codex the hooks are approved in Codex's own sidebar settings under **Hooks** (see *Codex will not run OpenPhysics' hooks* above). **Recheck** reads the check again once you have done so.

**You should see** the item clear, and later changes attribute to the right agent in the Activity Log.

## Commits use the placeholder git identity

**Symptom.** **Attention** shows a tier-4 *Set a git identity for this project*. Commits in the project are attributed to `OpenPhysics <openphysics@localhost>`.

**Likely cause.** No git author is set for this project, so OpenPhysics commits under its placeholder identity.

**What to do.** Under **Settings → Capabilities → Git**, either leave **Use global git identity** on to commit as the name and email configured on your machine, or turn it off and fill **Committer name** and **Committer email** for a project-specific identity. When the project is a linked git worktree that shares one configuration with its siblings, the identity is set in the main worktree rather than here. The project folder and its git repository are [Where things are](reference/where-things-are.md).

**You should see** the tier-4 item clear as soon as a real identity is set.

## After an update, flags read differently

**Symptom.** When you first open an older project, some results that previously appeared clear now show inherited flags, or some formerly flagged results are clear. If inheritance changed, the **Activity Log** records *updated inherited flags on N nodes during schema migration*.

**Likely cause.** On the first open of an older project, the engine recalculates inherited flags from the current dependencies. A result inherits from the nearest dependency with an own flag, however many steps away it is. A cleared result can therefore inherit again. An own flag raised by a past edit or deletion stays. A reviewed result held back only by a stale inherited flag can become verified.

**What to do.** Open the result in the [Node Inspector](reference/node-inspector.md). Where it reads *Inherited from «…»*, resolve the flag at that result; where it has its own flag, clear it there if it no longer stands. [Resolve a flag](how-to/resolve-a-flag.md) has the steps.

**You should see** the source of each inherited flag in the Node Inspector. In the Graph Viewer a dashed ring marks inheritance, including on results that also have their own flag.

## An update was postponed, or something is off after one

**Symptom.** An update is postponed with a warning that names files you changed. Or, after an update, your provider works from project files the new version no longer matches.

**Likely cause.** An update can be postponed if it would replace locally edited skill files or their schemas in the installed runtime. Stale project files after an update mean the project's generated integration files were not regenerated for the new version.

**What to do.** The postponed-update notice offers **Upgrade anyway**, which first copies your edited files to `<install home>/authoring-backup/<version>-<timestamp>/` and then updates. To undo a completed update instead, run **OpenPhysics: Roll Back Last Update**, which restores the previous runtime kept beside the current one. If your project database has already migrated, open it with a compatible runtime or restore a project backup from before the migration. To refresh a project's integration files after an update, run `openphysics upgrade` from the project folder. Where the runtime and its previous copy live is [Where things are](reference/where-things-are.md).

**You should see** the update proceed after **Upgrade anyway**, the previous runtime return after a roll back, or the project's integration files match the new version after `openphysics upgrade`.

For changes to OpenPhysics itself, use a source checkout as described in [CONTRIBUTING.md](https://github.com/openphysics-research/openphysics/blob/main/CONTRIBUTING.md).

---

[Front page](README.md) · **Previous:** [Where things are](reference/where-things-are.md)

**See also:** the [Dashboard](reference/dashboard.md) · [Settings](reference/settings.md) · [Capabilities](reference/capabilities.md) · [Handle a blocked target](how-to/handle-a-blocked-target.md) · the [headless command line](reference/headless-cli.md)

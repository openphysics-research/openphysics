# Set up your first project

Use the setup wizard to connect a research folder to your AI provider and start your first chat. Start here after you [install OpenPhysics](01-install.md).

## Open a project folder

1. Create an empty local folder outside any cloud-synced directory. Open it in VS Code with **File → Open Folder…**.
2. If VS Code asks whether you trust the folder you created, choose **Yes, I trust the authors**.
3. Click the $\mathcal O \vec P$ icon in the activity bar to open the **OpenPhysics** side panel. Click **Set Up OpenPhysics** when the panel says the workspace is not an OpenPhysics project yet.

You can also open the wizard from the **Command Palette** with **OpenPhysics: Initialize Project** (`Ctrl+Shift+P`, or `Cmd+Shift+P` on macOS).

![The OpenPhysics side panel on a folder that is not a project yet, showing Set Up OpenPhysics](../img/set-up-openphysics_v1.0.0.png)

## Step 1 of 2 — choose how to work

In **Setup**, choose the **Provider** you signed in to: **Claude Code**, **Codex**, or **OpenCode**. You can [switch provider](../how-to/switch-provider.md) later.

Under **Assistant / Orchestrator**, the default joint option gives you one chat for both discussing physics and carrying out work. Choose the split option for two threads, one with the *Assistant* to discuss the physics and one with the *Orchestrator* to coordinate the agents doing the work. See [The agents](../understanding/the-agents.md).

Under **Integration consent**, choose what OpenPhysics may do with your provider. **Read provider transcripts** lets it follow the agents' work. **Auto-approve OpenPhysics tools** skips per-tool approval prompts for those tools. Both start on. **Don't ask again for new projects** starts off. Select it to reuse your choices on later projects. You can change them under **Settings → Integration**.

Click **Initialize Project**. The wizard shows progress while the engine creates the project database and configuration in `.openphysics/`, sets up the provider connection, and prepares the agents' instructions.

## Step 2 of 2 — describe the work

- **Research question** sets out what you want to establish.
- **Bring your work** is optional. Choose **+ Add files…** or **+ Add folders…** to copy existing material into the project. For a ChatGPT or Claude share link, paste it and choose **+ Add link**. Each file, folder, or transcript you add gets one draft target. A folder and its contents count as one item. The **Build upon** switch on an item lets the agents cite the material directly. Leave it off if you want them to rederive its claims. See [Import a chat or document](../how-to/import-a-chat-or-document.md).
- **Targets** are concrete goals sized for one agent to carry out within a single context window. Choose **+ Add target** to enter one now, or follow [First results](03-first-results.md) to add your first target on the Dashboard.
- **Conventions** records choices such as metric signature and units, one per line.
- **Project guidance** holds standing instructions for the agents. Choose **+ Add entry** to write one.
- **Capabilities** lets you choose which tools the agents may use. A tool the engine finds unavailable on this machine has a disabled checkbox.

![Step 2 of the setup wizard: the research question, Bring your work, Targets, Conventions, Project guidance, and Capabilities](../img/wizard-step-2_v1.0.0.png)

### Talk through the form in chat

A *skill* is a command you type into your provider's chat to put it into an OpenPhysics role or start a task. To talk through the form, start a fresh chat in this project and type `/openphysics-wizard` in Claude Code or OpenCode 1 (where it should be followed by a space or picked from `/skills`), `$openphysics-wizard` in Codex, and `@openphysics-wizard` in OpenCode 2. Use your provider's prefix for the other skills on this page as well. The *Assistant* can help phrase your question, suggest conventions, and refine targets. If it proposes changing a project setting you already set, review the proposal on the Dashboard and choose whether to accept or reject it.

### Approve the hooks if you chose Codex

Hooks tell OpenPhysics about the work happening in your provider. Codex asks you to approve the hooks in its own settings once per machine. The hook status is at the top of Step 2.

1. If the wizard offers **Register hooks**, click it.
2. Open Codex's settings from its sidebar and approve the OpenPhysics hooks under **Hooks**. Return to the wizard and click **Check hooks now**.
3. Once the approvals are recorded, **Finish Setup** becomes available. If you will run one agent at a time, you can choose **Use sequential mode** and confirm to finish setup before approval.

## Finish setup and start a chat

Click **Finish Setup**. To return to an interrupted Step 2, run **OpenPhysics: Finish Project Setup** from the Command Palette.

You should now see the **Dashboard**. In **Attention**, the *Next steps* item gives the skills for your provider. In joint mode, include `/openphysics-assistant` in your first message. In split mode, use `/openphysics-assistant` to discuss the project and `/openphysics-orchestrator` in the work thread. For a guided tour, start with `/openphysics-new-user`.

If you prefer the command line, `openphysics init .` initializes the current folder using Claude Code by default. [Work headless](../how-to/work-headless.md) shows how to select a provider and finish setup.

---

[Front page](../README.md) · **Previous:** [Install OpenPhysics](01-install.md) · **Next:** [First results](03-first-results.md)

**See also:** [The agents](../understanding/the-agents.md) · [What OpenPhysics is](../understanding/what-openphysics-is.md) · [glossary](../understanding/glossary.md) · [settings](../reference/settings.md) · the [skills you can type](../reference/skills.md) · your provider: [Claude Code](../reference/providers/claude-code.md), [Codex](../reference/providers/codex.md), or [OpenCode](../reference/providers/opencode.md)

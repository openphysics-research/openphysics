# Share a project

This page shows how to share a project with a collaborator, and how to carry one project between your own machines. Both go through an origin folder; what origins and checkpoints are is explained in [Sharing](../understanding/sharing.md), and every control named here is in the [Sharing panel](../reference/sharing.md).

## Before you start

You need a folder that the other person, or your other machine, can also reach — a folder your synced-folder software or your network share keeps in step. OpenPhysics writes the checkpoints into it; your folder-sharing software carries them across. Keep the project folder itself out of synced folders ([Move, back up, or remove a project](move-back-up-or-remove.md)); only the origin folder is shared.

Every checkpoint carries the project’s research, including the graph with each node's **Notes** and annotations, your targets and their plans, the project guidance, the research question and conventions, the agents' briefs and reports, and the project's research files — calculations, code, records, and manuscripts under `write-up/`. Before your first Push to a collaborators origin, review those notes, files, and reports for material you want to keep private. What stays behind unless the origin's scope includes it is listed in [Sharing](../understanding/sharing.md#scope-and-audience).

Make sure no agents are running while you apply a Pull, a Move Base, or a restore.

## Share a project with a collaborator

1. **Create the origin.** Open the Sharing panel (the side panel's **Sharing**) and press **Add share folder…**. Pick the empty shared folder, type a label for the origin, and choose **collaborators**. A collaborators origin carries the research state and none of the optional material: your preferences, `user-notes/`, and the rest stay with you.
2. **Push.** With the origin selected, type your **Collaborator name** — the name your checkpoints will carry — and, if you like, a **Label** and a **Message**. Press **Prepare Push**, which captures the workspace as it stands; read what it will push, then press **Push…** and confirm with **Push**. Work you do after **Prepare Push** goes into a later checkpoint.
3. **Your collaborator attaches the folder.** Once the folder has reached their machine, they open their own project's Sharing panel, press **Add share folder…**, and pick the folder. OpenPhysics attaches it as it is.
4. **Your collaborator pulls.** On your checkpoint's row, once it reads **complete**, they press **Pull**. The preview lists the choices the Pull needs; on a project of their own that already holds work, the choices are where your versions and theirs meet. They review the selected answers and resolve any unanswered choices. The preview updates as they answer. Once every choice is settled they press **Apply Pull**.
5. **Work goes back and forth.** Each of you pushes your own work and pulls the other's. When a new checkpoint arrives in the folder, **Attention** on the Dashboard says *«collaborator» has created a new checkpoint in «origin»*; opening it shows the new checkpoint marked in the Sharing panel.

You should now see your collaborator's checkpoints listed under **Checkpoints**, and the work you pulled in your graph.

To start your work afresh from a collaborator's checkpoint, carrying what you did since, press **Move Base** on its row instead of **Pull**, and **Apply Move Base** once its choices are answered.

## Work on one project across your machines

1. **Create a personal origin.** On the first machine, press **Add share folder…**, pick a shared folder, type a label, and choose **personal**. A personal origin can carry your preferences, your notes, and the rest of your optional material beside the graph; the boxes under **Scope** choose which optional material you push and which you take in on a Pull.
2. **Push** from the first machine, as above.
3. **Restore on the other machine.** There, set up a new project folder as in [Set up your first project](../getting-started/02-first-project.md). Leave the research question and conventions blank, and add no targets or other work: a restore fills only a workspace with no research in it and no other origin attached, and it replaces the question and conventions with the checkpoint's. In its Sharing panel, press **Add share folder…** and pick the shared folder, then press **Restore workspace…** on the checkpoint's row and confirm.
4. From then on, **Push** on the machine you worked on, and **Pull** on the other before you start.

You should now see the same graph, targets, and guidance on both machines.

## From the command line

The same steps run headless; [Headless CLI](../reference/headless-cli.md#sharing) lists every `openphysics share` command. A Push, a Pull, and a Move Base each start with a preview, which these commands keep in the engine, so start a long-lived engine on each machine first and leave it running (`openphysics daemon --project-root <dir>` in its own terminal).

Run these commands from the project folder. Replace the quoted placeholders with your shared folder’s path and the IDs printed by the preceding commands.

```bash
openphysics share create --folder '<shared folder>' --label "Beta function" --audience collaborators
openphysics share push-preview '<origin>' --collaborator-name Ada --label "One-loop result"
openphysics share push '<origin>' '<attempt>'
```

`share create` prints the origin's id, and `push-preview` prints the `share push` command to run, with its attempt id. Your collaborator attaches the folder and pulls, naming the checkpoint by its full id — the one `share checkpoints` lists, or **Copy full ID** on its row in the Sharing panel:

```bash
openphysics share attach --folder '<shared folder>'
openphysics share checkpoints '<origin>'
openphysics share pull-preview '<origin>' '<checkpoint>'
openphysics share pull '<origin>' '<preview>'
```

If the preview lists an unanswered choice, pass its choice ID and one of the answers shown to `share pull`. For example, `workspace` keeps your version. If you already tried to apply without answering, the command prints a refreshed preview and leaves the project as it was. Use the latest preview ID.

```bash
openphysics share pull '<origin>' '<preview>' --choice '<choice id>' workspace
```

On a fresh project, `openphysics share restore --folder '<shared folder>' --checkpoint '<checkpoint>'` restores from a personal origin.

---

[Front page](../README.md) · **Previous:** [Move, back up, or remove a project](move-back-up-or-remove.md) · **Next:** [The Dashboard](../reference/dashboard.md)

**See also:** [Sharing](../understanding/sharing.md) · [Sharing panel](../reference/sharing.md) · [Headless CLI](../reference/headless-cli.md#sharing) · [Move, back up, or remove a project](move-back-up-or-remove.md)

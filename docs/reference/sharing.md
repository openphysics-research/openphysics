# Sharing

The **Sharing** panel attaches origins, shows their checkpoints, and runs Push, Pull, Move Base, and Diff. Open it from the side panel's **Sharing**, from **Sharing** in the Dashboard's top strip, or with **OpenPhysics: Open Sharing** from the Command Palette. What origins and checkpoints are is explained in [Sharing](../understanding/sharing.md); the steps for sharing a project are in [Share a project](../how-to/share-a-project.md).

## The toolbar

- **Add share folder…** asks for a folder. A folder that already holds an origin is attached, and the panel says *Attached "«label»".* For a folder that holds none, OpenPhysics asks for a label and an audience, **personal** or **collaborators**, and creates the origin there.
- **Refresh** reads the origins again.

## Origins

One row per attached origin: its label, its audience, whether its folder is **available**, the folder, and when the engine last read it. Selecting a row shows that origin's draft, Push, and checkpoints below.

- **Locate folder…**, on an origin whose folder is unavailable, binds the origin to the folder where it now is.
- **Detach…** removes the origin from this workspace, with its draft. The folder and its checkpoints stay as they are.

## Draft

The selected origin's record of your next checkpoint:

- **Base** — the checkpoint your work in this origin started from, or *none*.
- **Scope** — a box for each kind of optional material the origin's audience allows; the ticked ones travel with the next Push, and are what a Pull or Move Base from this origin takes in. A collaborators origin allows none, so its scope reads *none*.
- **Pending sources** — what your work since the base draws on: each checkpoint you have pulled, and after a Move Base the old base for the results your carried work rests on. Each shows its scope, when it was considered, and what you kept of it. A source pulled with **Revisit** says so.

## Push

Type your **Collaborator name**, the name the checkpoint will carry, and optionally a **Label** and a **Message** for its note, then press **Prepare Push**. It captures the workspace as it stands into a candidate checkpoint, on disk, and shows it: the checkpoint by its first characters, its parents, and what it holds. Later work goes into a later checkpoint. **Push…** asks *Push checkpoint «checkpoint» to "«origin»"?* and writes it on **Push**. A Push you confirmed that was cut short stays listed as an **Unfinished Push** with **Retry Push**, which pushes the same checkpoint; a candidate never confirmed is dropped when the engine restarts.

## Checkpoints

The selected origin's checkpoints, one row each: its arrival state (**complete**, **arriving**, **invalid**, or **unsupported**), the first 12 characters of its id, the collaborator name, when it was pushed, its parents, its scope, and its note. A row whose database appears to have been changed outside OpenPhysics also reads **changed outside OpenPhysics**. A row the Dashboard sent you to is marked.

A complete checkpoint offers:

- **Pull** — prepares a Pull of it.
- **Move Base** — prepares a Move Base to it.
- **Diff** — compares your workspace with it.
- **Browse contents** — opens what it holds in the inspection view.
- **Restore workspace…** — on a personal origin, fills a fresh workspace from it. The workspace must have no research state or other attached origin, and its research question and conventions must be blank.

Every row offers **Copy full ID**, which copies the checkpoint's whole id for the command line, and **Edit note…**, which edits the checkpoint's label and message under your collaborator name; a field changed after the Push says who changed it. Expanding a complete row shows its provenance: what it took from which checkpoint.

## Preview

A Pull or Move Base shows its preview, titled *Pull of «checkpoint»* or *Move Base of «checkpoint»*, and changes nothing until you press **Apply Pull** or **Apply Move Base**, which is open once every choice is answered. **Discard** drops it.

- The preview warns *Make sure no agents are running while this Pull is applied.* Where a target is being worked or a main session is in a turn, it says so and names them.
- **Choices** lists each decision the operation needs, with the number still unanswered. A choice names what it is about — a result, a file, a paper — and offers its answers to tick: `workspace` keeps yours, a side named *«collaborator» · «checkpoint»* takes theirs, `keep_both` keeps both under two names where that is possible, and a removal offers `kept_flagged` or `deleted`. Under a file for which keeping both is not possible, a line says *keep_both is not offered for this file: OpenPhysics does not share a copy under the name it would take. Only one of the versions is kept.* Clicking a name opens the two versions side by side in the inspection view.
- Each answer updates the preview to show what the answers now do; if that update fails, **Update preview** tries again. Answers that conflict are listed, and none of them applies until you answer them again.
- **Summary**, folded below the choices, lists what the operation would write, rename, and remove. It holds the **trust policy** — **Higher trust**, **Lower trust**, **Prefer a source**, or **Review individually** — with **Prepare again** to prepare the preview under another one, and **Revisit**.
- A Pull of a checkpoint you already pulled under the same scope reads *Nothing to pull: this checkpoint is already covered.*, with **Revisit** to offer its material again. After you tick more of **Scope**, the same Pull takes in what the wider scope adds.
- A checkpoint changed outside OpenPhysics is named in the preview, and applying it then asks before it loads it; **Load anyway** goes on.

A Pull or Move Base preview lives in the engine's memory: when the engine restarts, the panel says the preview is gone, and you prepare it again.

## Diff

**Diff** on a checkpoint shows what differs between your workspace and it, or *No differences.*

## The inspection view

Browsing a checkpoint, or clicking a name in a choice, opens **Inspect «name»** beside the panel. It shows a record or a file as the checkpoint holds it, beside your workspace's version where there is one; the fields that agree fold away. **Find a record** searches a checkpoint's contents by label, family, or identity.

## From the Dashboard

**Sharing** in the Dashboard's top strip opens this panel. When someone pushes to an origin you attached, **Attention** shows *«collaborator» has created a new checkpoint in «origin»*, or *…has created N new checkpoints…*; opening it shows that origin with the new checkpoints marked.

---

[Front page](../README.md) · **Previous:** [Cluster Graph](cluster-graph.md) · **Next:** [Project](project.md)

**See also:** [Sharing](../understanding/sharing.md) · [Share a project](../how-to/share-a-project.md) · [Headless CLI](headless-cli.md#sharing) · [the Dashboard](dashboard.md) · [Project](project.md)

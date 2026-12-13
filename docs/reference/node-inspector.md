# The Node Inspector

The **Node Inspector** shows one result in full — its statement, what it depends on, where it came from, its review status, and the actions you can take on it. It has no entry in the side panel — you reach it from a node. Open it by clicking a node in the Graph Viewer and choosing **inspector ↗** in its reader, from a node link in the Activity Log or the Attention inbox, or with **OpenPhysics: Open Node Inspector** from the Command Palette. It opens beside the Graph Viewer; opening a node also rings it in the graph. The **Open by label** control at the top loads a node by its raw label or a `draft:` handle. Skills are written here with a leading `/`: type `/openphysics-resolve-flag` in Claude Code or OpenCode 1 (where it should be followed by a space or picked from `/skills`), `$openphysics-resolve-flag` in Codex, and `@openphysics-resolve-flag` in OpenCode 2.

Editing follows one rule throughout: the **Description**, **Statement**, **Notes**, and annotation fields are edit-in-place — click to edit, and the text renders (TeX included) when you click away.

## What it shows

- **Header** — the node's name, its raw label (click to copy), and status chips: its lifecycle status, its review state, a **⚑ flagged** chip for the node's own flag and a **⚑ inherited** chip for one it inherits — both where it has both — and a draft-handle chip for a prenode.
- **Description** — a short, editable summary of the node.
- **Statement** — the result itself, as TeX. Editing a verified node's statement demotes it to provisional and clears the review pass of its direct dependents; the field says so.
- **Scope & Tags** — the node's **tags**, and the variables it introduces and uses, its assumptions, and its paper references. On a node in the graph, locked ones included, each tag chip carries a **×** that removes it, and the **Add a tag…** box below adds one: type a tag, or several separated by commas, and press Enter; the box offers the tags the project already uses. A draft's tags are shown as plain chips.
- **Upstream Scope** — the variables and assumptions in force from upstream, each linking back to the node that introduced it, with a warning when a node re-introduces a name already in scope.
- **Trust** — the review state, whether the node is locally reviewed but waiting on upstream trust, and when it was created. A provisional node also shows a **demoted** row naming what took its verified status away: a substantive edit to the node, an upstream whose content changed, or an upstream that is no longer verified. The row is absent when the demotion recorded no reason.
- **Rests On** and **Supports** — the node's dependencies and its dependents, as click-through rows and chips.
- **Provenance**, **Attribution**, and **Change History** — the computation records behind the node, who created and last changed it (with the agent session and model when known), and the log of every change to it.

Open a draft by its handle to read its **Description**, **Resolution** note, and the nodes it **Produced**. A draft with a recorded origin also shows its editable **Statement**. Once a *Critic*'s round on the draft has closed, a **Critic Verdict** section shows its latest verdict: **Approved** or **Not approved**, the verdict's words, the *Critic*, the round, and the date, with **Feedback** and, where the *Critic* suggested one, **Suggested diff** as folds. When the draft has changed since that verdict, the section reads *⧗ Latest verdict, no longer applies* and names what changed. The *Critic*'s round report, read in [Communications](communications.md), gives the round in full.

## Notes vs. annotations

Two fields hold text you write, and they differ in who reads them:

- **Notes** is a scratchpad of your own. Agents never see this field. It is part of the node, so it travels in every checkpoint you share, and a collaborator who pulls your work can read it ([Sharing](../understanding/sharing.md#scope-and-audience)).
- **Annotations** are comments the agents read alongside the node. **Add Annotation** publishes one; each carries its author and time and a **Delete**.

## Actions

The **Actions** row offers different verbs depending on the node's status:

- **provisional** — **Judge…** records a review verdict; whether it passes or flags the node is derived from the review threshold.
- **verified**, unflagged — **Lock** freezes the node so agents cannot edit it.
- **locked** — **Unlock** removes the lock; the node's usual edit permissions then apply.
- any node except a prenode — a flag button that asks a reason and gives the node its own flag, which every node downstream inherits. Its label follows the node: **Flag** on an unflagged node, **Update Flag** on one that already carries its own flag, which replaces it, and **Flag (upgrade to tip)** on one that only inherits a flag, which gives it its own beside the inherited one. (A flag's **tip** is the node with the flag as its own, as opposed to a node that inherits it.)
- **provisional** or **verified** — **Delete…** removes the node from the graph. A confirmation first names the nodes that depend on it and what the deletion does to them; the deletion cannot be undone. A node that a locked node depends on cannot be deleted.
- a prenode subject — **Resolve Draft…** records the draft as resolved or abandoned. An abandonment is refused while the draft's Stage lists a result that still exists, and the refusal names those results.

Locking and flagging are yours, and how they fit the trust model is explained in [The graph](../understanding/the-graph.md).

### Resolving a flag

A flagged node shows a **Flag Resolution** card. Its lines say which flags the node carries: **⚑ flagged** with **Source flag (a tip)** and, where results below inherit it, *N flagged nodes downstream*, for its own flag; **⚑ inherited** with *Inherited from «…»*, a link to the nearest node above with its own flag, for an inherited one; both where it has both. Then the own flag's **Reason**, and any review judgment behind it; a newer passing review of the same concern shows as a green suggestion, *A passing review addresses this own flag. Consider Clear Flag below.*

A node that only inherits gets no more than those lines and *Open the source node to resolve its own flag.* A node with its own flag also gets a handoff line — *Discuss with the Assistant — mention node …* and the resolve-flag skill, written with your provider's prefix — and two ways forward. **(a) Salvage** edits the node in place and asks for a new review. The card explains, *A substantive edit keeps its own flag and sends the node back to provisional.* With **(b) Discard**, an *Analyst* diagnoses the failure and the replacement work comes back as draft targets.

**Clear Flag** clears the node’s own flag. For example, clearing `ROOT` can report *Cleared own flag on ROOT. Released 1 descendant from inheritance, leaving 1 of them unflagged and reopening 1 for review.* The first count includes descendants that stopped inheriting a flag. Of those, the second count gives the number now unflagged, and the third gives the number that need a fresh review. If the cleared node still inherits a flag, the message also names its source. If the own flag was replaced after the card was drawn, the clear is refused: *The flag on «…» has changed. Review it before clearing.* Three switches on the card govern how much of a repair the agents may do:

- **Flag repair mode** — on, an agent may edit a flagged verified node while repairing it. The first substantive edit demotes it to provisional; any own flag stays, and inheritance follows the current dependencies.
- **Allow agent node edits** — on, agents may edit nodes directly rather than only propose edits, verified nodes without a flag included. Each substantive edit demotes the node to provisional for review. Agents may also delete verified nodes and repair-delete nodes with dependents; a repair delete removes the dependency from each dependent and gives an own flag to each graph result that depended on it directly and lacks one. This is the same setting as **Allow agent node edits** under **Settings → Automation → Autonomy**; when **Full auto** is granting it and you have not set it yourself, the row adds *Full auto is granting this now; the checkbox flips the underlying setting.*
- **Allow agent flag-clearing** — off, only you can clear a node's own flag; on, agents may clear own flags too. Turning it on asks first, then clears each own flag whose current concern has a passing review. This is the same setting as **Allow agent flag-clearing** under **Settings → Automation → Autonomy**.

A node's flag history is in its **Change History**. A flag or a clear of the node's own flag shows as its own row. A change to what the node inherits is recorded once per cascade, a `flag_cascade` or `unflag_cascade` row over every node it reached, and on the node it reads *flag inherited*, *inherited flag cleared*, or *flag re-pointed* when its nearest source changed. An inherited flag can be cleared, or move to another source, while the node's own flag stands.

For a worked repair, see [Correct a verified node](../how-to/correct-a-verified-node.md).

![The Node Inspector on a flagged provisional result: the header chips and the Flag Resolution card with its three switches and Clear Flag](../img/node-inspector-flag_v1.0.0.png)

## Review Node-Edit Proposals

The *Assistant* can **propose** an edit for your approval: the change is staged for you to review as a diff, and the node is written only when you accept. A proposal writes nothing to its subject on its own — no flag, no edit permission — so the *Assistant* may propose freely, and your accept is the authorization.

A pending proposal shows in four places: the node gains a yellow mark in the Graph Viewer, the inspector grows a **Proposed Edits** card (naming who proposed each and the first line of why, with the reminder that **nothing is written until you accept** and a link to the review panel), the Graph Viewer's reader shows the same box, and the Dashboard's **Attention** section carries a tier-2 card (titled by the node and the reason, with **Review diff**). Open the review panel directly with **OpenPhysics: Review Node-Edit Proposals** from the Command Palette.

Each proposal is a card showing the **subject**, a chip for its kind (**node** or **prenode**), the proposer and time, the rationale, and a **diff** per field — the subject's live text against the proposed text, line by line. A proposal on a node in the graph may touch its content, description, dependencies, variables, and assumptions; a prenode's may touch only its content and description.

Choose how to settle the proposal:

- **Accept** applies the edit as your own — through the ordinary edit path, so a locked node refuses and the usual downstream trust cascade fires. The node is written only now.
- **Accept and clear own flag**, when the card identifies the specific own flag you are looking at, applies the edit and clears that flag together; its message says the own flag is cleared and names the node it still inherits a flag from, where it does. An older card that identifies no specific flag offers **Accept** as its only way to apply the edit. If the flag changed after the card was drawn, the engine refuses both parts of the action.
- **Reject…** discards the proposal, with an optional reason recorded.

If the subject changed after the proposal was written, the proposal goes **stale**: a banner says so and **Accept** is disabled — ask the *Assistant* for a fresh proposal against the current text. Accepting or rejecting clears the proposal from the queue; the record of it lives in the Activity Log.

![The Review Node-Edit Proposals panel with one proposal: its subject and kind, its rationale, and a content diff with removed and added lines](../img/node-edit-proposals_v1.0.0.png)

---

[Front page](../README.md) · **Previous:** [Graph Viewer](graph-viewer.md) · **Next:** [Cluster Graph](cluster-graph.md)

**See also:** [The graph](../understanding/the-graph.md) · the [Graph Viewer](graph-viewer.md) · [Correct a verified node](../how-to/correct-a-verified-node.md) · [Resolve a flag](../how-to/resolve-a-flag.md) · [glossary](../understanding/glossary.md)

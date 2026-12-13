# The Dashboard

The Dashboard is your overview and control window: what needs your decision, what has been happening, and the targets you are working on. Open it from the side panel's **Dashboard** (under **Observe**), or run **OpenPhysics: Open Dashboard** from the Command Palette. It opens as a tab in the editor area, not in the side panel.

Skills are shown with a leading `/`: type `/openphysics-orchestrator` in Claude Code or OpenCode 1 (where it should be followed by a space or picked from `/skills`), `$openphysics-orchestrator` in Codex, and `@openphysics-orchestrator` in OpenCode 2.

## The top strip

A thin strip runs across the top:

- An **engine** indicator on the left, showing whether the engine behind this project is running and reachable.
- An **agent** indicator, which lights up while an agent is working and names its role once the agent checks in; it reads *agent: —* when nothing is running.
- **Sharing**, which opens the [Sharing](sharing.md) panel.
- A **? Help** button on the right. It brings back the first-run *Next steps* note in the Attention section — the same note that told you how to start when the project was new.

Below the strip are three sections: **Attention**, **Activity**, and **Targets**.

## Attention

**Attention** collects the things that need a decision from you. Each item sits in one of four tiers, shown by an accent and an icon:

- **Tier 1 — needs attention** (⛔): something is broken and blocks work.
- **Tier 2 — needs review** (✋): a decision to accept or reject.
- **Tier 3 — flagged** (⚑): a judgment to settle.
- **Tier 4 — FYI** (ℹ): a notice to acknowledge.

Actionable tiers (1–3) sort oldest first; tier 4 sorts newest first. The section header carries a count badge, and reads *Nothing needs you right now* when the list is empty.

Each item shows an icon for its kind, a title, and — for most — one action; some also carry an expandable body with more detail. An item is settled in one of two ways. A **dismissable** item is settled by your acknowledgment: the **✕** on the row, or **Confirm ✓** on a completed target. The rest **clear when the situation is fixed**, and ignore a dismiss.

### The items you will see

Tier 1:

- *Target blocked: «label»* — a target's last run stopped on a blocker.
- *Dependency cycle: A → B → C* — nodes on a cycle in the graph.
- A provider-configuration blocker, such as a hook that is registered but not firing, or MCP routing that points at another project. Its title comes from the check itself.
- *«CAS» is not licensed on this machine* — the title names the computer-algebra system (Mathematica or Maple) the project computes with that cannot be licensed.
- *Subagent work can't be told apart* — two agents ran at once with no way to tell whose work is whose.
- *The OpenPhysics engine isn't responding* — the engine behind the project has stopped answering. (This one is raised by the extension, not the engine.)
- *Allow a change to the review loop on «label»?* — an agent asked to send a target's current revision to a different task agent than the one working its review loop, and was refused; **Allow** lets that task go ahead.

Tier 2:

- *Draft target: «label»* — a target awaiting your acceptance.
- *Proposed edit to target: «label»* — an agent proposes changes to a target.
- *«node» — «why»* (**✎**) — an agent proposes an edit to a node; the body names who proposed it. The row shows the subject’s own flag, inherited flag, or both, and links to the inherited source when known. **Review diff** opens the change.
- *Proposed setting change: «path» → «value»* — an agent proposes a settings change, the staged value written on one line (a list as its items). The row itself carries **Accept** and **Reject**, which settle that one setting; a proposed roster change is one row. **Review** opens the setting where it lives. **Accept** applies the change shown: where an agent staged it again in the meantime, the accept is refused and the row is read again.
- *Completed — confirm done: «label»* — a completed target awaiting your sign-off. **Dismissable**: its **Confirm ✓** action signs it off and moves the card to the board's Done section.
- *The OpenPhysics engine is out of date…* (or *…is newer than this extension…*) — the engine and the extension disagree on version; the action is **Upgrade** or **Downgrade**. (Also raised by the extension.)

Tier 3:

- *Flagged «label»: reason* — one item per node with its own flag, with *+N downstream* for the nodes that inherit it and, where the node also inherits a flag, *Inherited from «…»*, which opens that source. It reads *Repair ready for sign-off «label»* when a repaired node has been reviewed again and waits on your clear. Resolves when the own flag is cleared.
- *«role» thread is running an outdated persona* — a live agent thread on since-changed instructions. Resolves when the thread restarts.

Tier 4 (dismissable):

- A **lesson** an agent recorded, awaiting your approval — titled by the lesson, or *Harvested lesson*.
- *Next steps — start a thread with `/openphysics-assistant` or `/openphysics-orchestrator`* — the first-run note. Clears the moment work begins; bring it back with **? Help**.
- *Set a git identity for this project* — commits are using the OpenPhysics placeholder identity, or no identity is set yet before setup is finished.
- *Review re-opened: «label»* — an approval a completed or blocked target held has lapsed; **Open** opens the target.
- *An agent changed N settings* — a digest of settings an agent applied outright.
- *OpenPhysics «version» is installed. See what's new.* — a new version has landed; **Read** opens its release notes.
- *«collaborator» has created a new checkpoint in «origin»* (or *…N new checkpoints…*) — someone pushed to an origin you attached; opening it shows the [Sharing](sharing.md) panel on that origin, the new checkpoints marked.

Each item's action verb names what it does:

- **Confirm ✓** signs off a completed target.
- **Review** opens the target card, Settings or the Project page — on a draft target, a proposed target edit, a proposed or agent-applied setting change.
- **Resolve** opens the thing to fix — a blocked target, a flagged node, a provider-configuration blocker.
- **Integrate** opens a lesson; **Recheck** re-reads a provider check; **Upgrade** / **Downgrade** reconciles the engine and the extension.
- **Review diff** opens a proposed node edit as a diff; **Read** opens a new version's release notes.
- **Open** is the plain look for a notice you cannot fix from the row: the tier-1 CAS licence, dependency cycle, and subagent-identification items, and the tier-4 git-identity note and the review-re-opened note.
- Some items carry no button, because the fix is elsewhere: the engine-not-responding notice, the first-run note, and the outdated-role-file warning (which you fix in the agent chat).

When something is broken and you do not know why, the per-item body and the [troubleshooting guide](../troubleshooting.md) are the next stop.

![The Dashboard's Attention section with completed targets to confirm, a flagged result to resolve, and notices](../img/dashboard-attention_v1.0.0.png)

## Activity

**Activity** is a live feed of recent changes in the project — one line per change, newest first. The judgments one agent's task recorded read as one line — *judged 12 nodes: 10 NOISSUE, 2 WARNING (2 flagged)*, for instance — whose expand control lists each thing judged. Each line shows the time, the actor (**user**, **agent**, or **system**), a confidence cue while attribution is still settling, and a one-line summary of what changed. A change to a node deep-links to the Node Inspector. A change that reached the nodes below reads as one line, such as *«node» flagged → N downstream affected* or *«node» flag cleared → N downstream affected*. A proposed node edit appears here as *proposed an edit to «label»*.

A row of category chips sits below the header — **Nodes**, **Flags**, **Judgments**, **Targets**, **Annotations**, **Literature**, **System** — and each toggles its whole category on a click; a right-click shows only that one. Two more controls sit in the header:

- **filter ▾** opens a panel of finer event types within those categories, to turn individual ones off.
- **see all →** opens the full **Activity Log**.

When nothing has happened the feed reads *No activity yet — changes show here as you and your agents work*; when your filters hide everything it reads *Recent activity is hidden by your filters*.

## Targets

**Targets** holds one card per research goal, in an order you can drag. The header carries an **active only** filter, the dispatch reminder, and **+ Add target**, which creates a new **draft** card. With no targets at all the board reads *No targets yet. Click “+ Add target”, or let the Assistant propose targets.*.

The dispatch reminder reads *N active · dispatch with `/openphysics-orchestrator`* with a copy button when targets are active, and *No active targets — toggle a target active to dispatch it* otherwise.

Targets with no unmet dependency float above those still waiting on one, so the work you can start sits at the top; your drag order decides the order within each group.

### A target card

Collapsed, a card shows a drag grip, the **Active** checkbox, the label, a **type** pill (essential or stretch), a **status** pill, and a **⚠** badge when a dependency is not yet complete, or a suggested node is flagged. In the editor, flagged entries under **Suggested nodes**, including entries saved with an earlier version, carry *⚑ flagged* for its own flag and *⚑ inherited from «…»* for an inherited one. Expanding it (the toggle, or a click on the row) reveals the editor fields — **Label**, **Type**, **Deliverables**, **Suggested stages**, **One-off instructions**, and, behind **More fields**, **Suggested nodes**, **Dependencies**, **Suggested artifacts**, and **Make a plan if the target has none** — and an actions row. The target's fields and its statuses are covered in [Targets](../understanding/targets.md).

The controls a card offers depend on its status:

- **draft** — **Mark ready** (also on the collapsed row) accepts the draft, makes it available to work on, and marks it **Active** in the same press; a draft with no deliverables is refused.
- **ready** — **Demote to draft** returns it to a draft.
- **queued** or **inflight** — the *Orchestrator* has this target in hand, so the card offers no lifecycle button of its own. Where the loop's closing report left items unchecked and no agent is working the target, the status pill reads **incomplete report** in place of **inflight**; **Mark completed…** accepts it as it stands. A plan edit is refused while the target is **inflight**, or **queued** with a task already handed out; a queued target with no open brief takes edits like a ready one (see [Targets](../understanding/targets.md)).
- **blocked** — **Why?** opens the reports behind the blocker in Communications; **Resume…** continues on the same revision; **Accept blocked…** completes the target as it stands.
- **completed** — **Resume…** continues on the same revision. The collapsed row carries **✓?** until you sign the target off, which files it under **Done**.

Every non-completed card also offers **Mark completed…** — a hand-completion that marks the target done and skips the review the loop would otherwise run — and every expanded card offers **Delete…**. Signed-off completed targets collapse into a **Done (N)** section at the foot of the board.

The **Active** checkbox marks a target as one you are focusing on; active targets are the ones the *Orchestrator* works on, and no agent checks or unchecks the box under the default settings. Start the *Orchestrator* on your active targets by typing `/openphysics-orchestrator` in your AI provider's chat — the whole loop from a target to a result is walked through in [First results](../getting-started/03-first-results.md).

![The Targets section with a ready target's card expanded: the Active checkbox, the type and status pills, the editor fields, and the actions row](../img/targets-expanded_v1.0.0.png)

---

[Front page](../README.md) · **Previous:** [Share a project](../how-to/share-a-project.md) · **Next:** [Communications](communications.md)

**See also:** [First results](../getting-started/03-first-results.md) · [Targets](../understanding/targets.md) · the [Activity Log](activity-log.md) · [glossary](../understanding/glossary.md)

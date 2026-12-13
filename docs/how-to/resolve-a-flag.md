# Resolve a flag

Find the source of a flagged result, decide whether the physics needs repair, and check what a clear releases for review.

Skills are written here with a leading `/`: type `/openphysics-resolve-flag` in Claude Code or OpenCode 1 (where it should be followed by a space or picked from `/skills`), `$openphysics-resolve-flag` in Codex, and `@openphysics-resolve-flag` in OpenCode 2.

## Find the source

In the **Graph Viewer**, a solid red ring and ⚑ mark a result’s own flag. A thin dashed ring marks an inherited flag. A result with both has a heavier dashed ring and ⚑. Press `f` to move to the next flagged result. Click a result and choose **inspector ↗** in the reader to open the **Node Inspector**, or run **OpenPhysics: Open Node Inspector**.

On the **Dashboard**, **Attention** shows one *Flagged «…»* item per result with its own flag. Open it to inspect the result. The item gives the reason and, when there are affected results below it, a downstream count. If the result also inherits a flag, the item links to that source. A repaired result whose flag is all that holds up verification reads *Repair ready for sign-off «…»*.

Read the **Flag Resolution** card:

- **⚑ flagged** and **Source flag (a tip)** mean the concern was raised on this result. Read **Reason**. You can raise a flag yourself. An agent’s verdict at or above the project’s **Review threshold** can also raise one. **Review judgment** gives the verdict, who cast it, and when. A passing review of the current concern can leave a suggestion to clear.
- **⚑ inherited** and **Inherited from** point to the nearest result above with an own flag. Click its name to read the original concern. Inheritance follows the current dependencies. If the card shows both lines, the two concerns can be resolved separately.

To discuss a flag in your AI provider’s chat, copy the node label from **Discuss with the Assistant** and type `/openphysics-resolve-flag`. The *Assistant* reads the flag sources and their surroundings.

## Decide what to do

- **If the result stands**, choose **Clear Flag** on its own card or **Clear ⚑** in the Graph Viewer’s reader. If the result only inherits a flag, open its source and make the decision there.
- **For a local correction**, discuss **(a) Salvage** in chat. The *Curator* can repair a provisional node. To open a flagged verified node for agent edits, turn on **Flag repair mode**. A substantive edit keeps its own flag and sends the result back through review. See [Correct a verified node](correct-a-verified-node.md).
- **If the result must be replaced**, discuss **(b) Discard**. An *Analyst* can investigate the failure and the replacement work is proposed as draft targets. Agents need **Allow agent node edits** to delete a verified result or repair-delete a dependency. Each directly dependent graph result loses the deleted dependency and takes an own flag if it had none, with the reason *upstream deleted: «label»*. A locked result, or one with a locked direct dependent, requires unlocking before deletion.

## Sign off and read the outcome

By default, you clear the flag. **Settings → Automation → Autonomy → Allow agent flag-clearing** delegates that decision. The same switch is on the Flag Resolution card. Choose **Enable and sweep** to clear every own flag in the project with a passing review of its current concern. A subsequent passing review can also clear a flag. **Full auto** grants the same permission.

The clear message counts results released from inheritance, those left unflagged, and those reopened for review. If the cleared result still inherits from above, the message names the source and its dashed ring stays. A result with a passing review can become verified as soon as it and its dependencies are unflagged and each dependency is verified or locked. A result reopened for review still needs its own pass.

If the engine says the flag has changed, read the current concern before trying again. A new or updated own flag needs its own decision.

---

[Front page](../README.md) · **Previous:** [Correct a verified node](correct-a-verified-node.md) · **Next:** [Handle a blocked target](handle-a-blocked-target.md)

**See also:** [The graph](../understanding/the-graph.md) · the [Graph Viewer](../reference/graph-viewer.md) · [Control and autonomy](../understanding/control-and-autonomy.md) · the [Node Inspector](../reference/node-inspector.md) · [Correct a verified node](correct-a-verified-node.md) · the [skills you can type](../reference/skills.md)

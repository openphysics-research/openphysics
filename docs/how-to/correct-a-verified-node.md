# Correct a verified node

Use an edit proposal for a specific correction, or ask the agents to repair and review a verified result whose physics is in doubt.

Skills are written here with a leading `/`: type `/openphysics-raise-flag` in Claude Code or OpenCode 1 (where it should be followed by a space or picked from `/skills`), `$openphysics-raise-flag` in Codex, and `@openphysics-raise-flag` in OpenCode 2.

## Propose a specific edit

1. Ask the *Assistant* in your AI provider’s chat to propose the change. A proposal leaves the result and its review intact until you accept. In the **Graph Viewer**, a yellow ring marks a pending proposal. A flagged result keeps its red border and shows the proposal in yellow around it.
2. Run **OpenPhysics: Review Node-Edit Proposals** and compare the current and proposed values. **Accept** applies the edit as yours. **Reject…** discards the proposal. If the result has its own flag and the correction resolves it, **Accept and clear own flag** applies both changes together.
3. If **Accept** is disabled because the result changed, ask for a fresh proposal against the current result. An accepted substantive edit returns the result to **provisional** for review. Its edit is recorded in the **Activity Log**.

## Repair a defect

1. Open the **Node Inspector**. Click the result in the Graph Viewer and choose **inspector ↗** in the reader, or run **OpenPhysics: Open Node Inspector**. Choose **Flag** and name the defect and what depends on it. To discuss the concern first, use `/openphysics-raise-flag` in your provider’s chat. On a result that already inherits a flag, choose **Flag (upgrade to tip)**, which gives it its own flag beside the inherited one. Each result downstream inherits the concern.
2. On the **Flag Resolution** card, turn on **Flag repair mode**. You can also run **OpenPhysics: Toggle Flag Repair Mode**. This project setting lets agents edit flagged verified nodes. **Allow agent node edits** opens unflagged verified nodes too. A locked result must be unlocked before its physics can be changed.
3. Discuss the repair in chat using `/openphysics-resolve-flag`. The card describes two options. With **(a) Salvage**, the *Curator* corrects the result and the *Reviewer* checks it. With **(b) Discard**, the broken result is removed and replacement work is proposed as draft targets. Agents need **Allow agent node edits** to delete a verified result or to remove a result that others depend on.
4. A substantive edit clears the result’s review pass and sends it back to provisional. Direct dependents lose their review pass too. The result keeps its own flag and reason. If the edit changes dependencies, inherited flags follow the revised graph.
5. By default, you sign off after the repair with **Clear Flag** on the card or **Clear ⚑** in the Graph Viewer’s reader. With **Allow agent flag-clearing** enabled, a passing review can clear the own flag. If the result only inherits a flag, follow **Inherited from** to the source.

After clearing, read the message to see which results lost inheritance and which are ready for review. A result becomes verified when it has passed review, is free of flags, and all its dependencies are verified or locked and unflagged. See [Resolve a flag](resolve-a-flag.md).

---

[Front page](../README.md) · **Previous:** [Import a chat or document](import-a-chat-or-document.md) · **Next:** [Resolve a flag](resolve-a-flag.md)

**See also:** [Resolve a flag](resolve-a-flag.md) · [The graph](../understanding/the-graph.md) · [Control and autonomy](../understanding/control-and-autonomy.md) · the [Node Inspector](../reference/node-inspector.md) · [Settings](../reference/settings.md) · the [skills you can type](../reference/skills.md)

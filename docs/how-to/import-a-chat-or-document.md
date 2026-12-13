# Import a chat or document

Bring existing notes, folders, or a shared conversation into your project and decide whether the agents may use them as evidence.

Skills are shown with a leading `/`: type `/openphysics-wizard` in Claude Code or OpenCode 1 (where it should be followed by a space or picked from `/skills`), `$openphysics-wizard` in Codex, and `@openphysics-wizard` in OpenCode 2.

## Bring your material in

During setup, use **Bring your work** on the wizard’s second step. In an existing project, open **Literature** under **Observe** in the side panel, or run **OpenPhysics: Open Literature**. To register a published paper by identifier instead, see [Build the literature](build-the-literature.md).

In the Literature panel:

1. For a document or folder, choose **Import documents…**, then **Add files…** or **Add folders…**. The panel stages each selection.
2. For a conversation, choose **Add share link…**. Paste the link from ChatGPT’s or Claude’s **Share → Copy link** action and press **Add**. Wait for the transcript to finish loading.
3. Set **Build upon** for each item. It starts off, so the agents must independently derive any result they take from the material. Turn it on to let them use the material as a source.
4. Choose **Import**. The panel shows progress as it copies the material into the project. Each imported file or folder you selected seeds one draft target named *Integrate onboarded material: …*. A new conversation seeds *Review transcript: …*. Your originals stay in place.
5. Open the **Dashboard** to review the drafts. Each has a deliverable. Choose **Mark ready** to activate one, or ask the *Assistant* in your AI provider’s chat to refine the targets with `/openphysics-wizard`.

The **Imported material** list shows documents by path and conversations by title. You can change their build-upon stance there. Choose the row’s **✕** (**Remove from project…**) to remove the project’s copy. An untouched seed draft goes with it. A target you have worked on stays and loses its link to the removed material.

If a private conversation URL is refused, copy its public share link. For another chat service, save the conversation to a file and import the file.

---

[Front page](../README.md) · **Previous:** [Get a plan](get-a-plan.md) · **Next:** [Correct a verified node](correct-a-verified-node.md)

**See also:** the [Literature panel](../reference/literature-panel.md) · [Set up your first project](../getting-started/02-first-project.md) · [Literature](../understanding/literature.md) · [Targets](../understanding/targets.md)

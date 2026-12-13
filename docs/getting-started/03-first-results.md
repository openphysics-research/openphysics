# First results

Take a warm-up calculation from a draft target to a result you can inspect and sign off in the graph. Begin with [a project you have set up](02-first-project.md) and your AI provider connected.

Skills are shown with a leading `/`: type `/openphysics-orchestrator` in Claude Code or OpenCode 1 (where it should be followed by a space or picked from `/skills`), `$openphysics-orchestrator` in Codex, and `@openphysics-orchestrator` in OpenCode 2.

## Set a target

A target is a concrete goal sized for one agent to carry out within a single context window. For this example, ask for the one-loop beta function of a single real scalar field in four dimensions, with interaction potential $V(\phi)=\lambda\phi^4/4!$.

1. Open the **Dashboard**. In **Targets**, click **+ Add target**. A **draft** card opens.
2. In **Label**, enter *Warm-up: the one-loop beta function of φ⁴ theory*. In **Deliverables (one per line)**, enter *Derive the one-loop beta function β(λ) for the stated potential*.
3. In **Suggested stages**, use the blank row to add *Compute the one-loop four-point function*. In **One-off instructions (one per line)**, specify the field, dimension, and potential above so the agent knows your conventions.
4. Leave **Type** at **essential**. You can use **stretch** for a goal beyond the project's core scope.
5. Click **Mark ready**. The card needs a unique, nonempty label and at least one deliverable. Its status becomes **ready**, and its **Active** checkbox is selected.

To create the target in chat instead, ask the *Assistant* to draft it for you:

```text
Propose a warm-up target: derive the one-loop beta function for V(φ) = λφ⁴/4! in four dimensions for a single real scalar.
```

Read the draft on the Dashboard, edit it if needed, and click **Mark ready**. If you leave the stages empty, the agents can propose a plan. With the default settings, the target then comes back to you as a revised draft to review.

![The Dashboard's Targets section with a ready target, its type, and its Active checkbox](../img/targets-ready_v1.0.0.png)

## Start the work

In your provider's chat, use `/openphysics-orchestrator` and ask it to work on the active target. You can copy the skill with the right prefix directly from **Targets**, beside the active count. A ready target with its **Active** checkbox cleared stays on the board for later. In split mode, use the *Orchestrator* thread.

For this calculation the *Orchestrator* sends a *Calculator* to derive the result and a *Calculator-Critic* to check the work. With the default [**Knowledge-source strictness**](../understanding/control-and-autonomy.md), the agents may use the graph and registered papers that you allow them to build on. Each new round gets a fresh agent. **Max critic rounds** defaults to 4. If the work still fails review at the limit, the target blocks and the decision comes back to you.

## Watch the work

- **Targets** shows **queued** when the *Orchestrator* has picked up the target, then **inflight** while the work is under way. In the normal review loop, **completed** means the products and the target's deliverables passed review.
- If the target reads **blocked**, open its **Why?** button to read the reports behind the blocker. An inflight card can also read **incomplete report** when the closing report leaves items unchecked and no agent is working on the target. See [Handle a blocked target](../how-to/handle-a-blocked-target.md).
- **Attention** groups its items under **Needs attention**, **Needs review**, **Flagged**, and **FYI**. Look here for draft targets to accept, blockers to resolve, and flags to investigate. When **Completed — confirm done** appears for your target, choose **Confirm ✓** to file it under **Done**.
- **Activity** shows recent changes. Choose **see all →** to open the full **Activity Log**. The **agent** indicator at the top of the Dashboard lights up while an agent is working.
- To read the assignment and the reports from the calculation and review, open **Communications** in the OpenPhysics side panel. See the [Communications reference](../reference/communications.md).

## Read the result in the graph

Open **Graph Viewer** from the OpenPhysics side panel, or run **OpenPhysics: Open Graph Viewer**. The *Calculator* records draft results called *prenodes*. They wait for the *Curator*, the agent that brings drafts into the graph. Until then, read them with the toolbar's **Uncurated** button, which shows their count.

After the target completes, the *Curator* can turn each approved prenode into one or more **provisional** nodes on the canvas. Dependencies run upward from an input to a result that uses it. Provisional nodes are amber. A node turns green when the *Reviewer*, the agent that checks each node against its dependencies, has passed its local check and its dependencies are verified or locked and unflagged. See [The graph](../understanding/the-graph.md) for the review rules.

Click the warm-up result to open it in the **reader**, the pane beside the graph. Choose **inspector ↗** in the reader to open **OpenPhysics Node Inspector**. Read the statement, dependencies, and provenance to check how the result follows. If you also want a PDF, follow [Write up](../how-to/write-up.md).

![A provisional result above a verified result in the Graph Viewer](../img/graph-provisional-verified_v1.0.0.png)

## Flag a concern or sign off

If you find a possible defect, choose **Flag** in the **Node Inspector** and enter the reason. A review verdict can also raise a flag. On the graph, a solid red ring and ⚑ mark a node's own flag. A result that depends on a flagged node inherits the flag and gets a thin dashed red ring. A result with both has a heavier dashed ring and ⚑. Clearing one node's own flag releases results that inherited it only from that source. See [Resolve a flag](../how-to/resolve-a-flag.md).

To label a result for later, type a tag in **Add a tag…** and press Enter. When you are satisfied with an unflagged **verified** result, choose **Lock** in the inspector to sign off on its mathematical content. You can reopen it with **Unlock**.

You should now see the warm-up result in the graph. Once you lock it, its green node has a heavier border and a lock symbol.

---

[Front page](../README.md) · **Previous:** [Set up your first project](02-first-project.md) · **Next:** [What OpenPhysics is](../understanding/what-openphysics-is.md)

**See also:** [Targets](../understanding/targets.md) · [The graph](../understanding/the-graph.md) · the [Dashboard](../reference/dashboard.md) · the [Node Inspector](../reference/node-inspector.md) · [glossary](../understanding/glossary.md)

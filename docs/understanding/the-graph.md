# The graph

Your dependency graph shows how each result was established, which results it rests on, and where a change or an unresolved concern affects later work.

## What the graph holds

The graph holds mathematical content only: equations, derivations, parameter definitions, assumptions, and theorems, together with the dependencies between them. Each such result is a **node**. Because the dependencies are explicit, you can always see what is established, what is still under review, and what downstream results are affected when an upstream result changes.

Conventions live on the **Project** page, standing instructions and lessons in [Project Guidance](../reference/project-guidance.md), and personal notes in `user-notes/`. A target sets a goal for work that can produce graph nodes.

## How a result decomposes

OpenPhysics decomposes work along four levels: a **Goal** (one target), the **Form** its result must take (an analytic expression, say, or a numerical table), the **Stages** the Goal breaks into, and the **Steps** within a Stage. A single node records one Step, so a Stage's worth of work becomes several connected nodes.

## The four statuses

A result moves through four statuses:

- **prenode** — a draft, produced by an agent, not yet promoted into the graph.
- **provisional** — promoted into the graph, with its dependencies declared, but not yet fully verified.
- **verified** — reviewed, and promoted when every dependency was verified or locked and none of them, nor the result itself, carried a flag.
- **locked** — a verified result you have sealed after checking it yourself.

## The review loop

By default an author produces work and a *Critic* checks it for errors. One author-and-review cycle is a **round**. The author can revise the work and send it back for another round.

Under **Settings → Workflow**, **Max critic rounds** caps the number of rounds for a target's loop and defaults to 4. Each round the *Critic* records verdicts on the work. The five severities are FATAL, SERIOUS, WARNING, MINOR, and NOISSUE. **Verdict threshold** defaults to WARNING. At that setting WARNING, SERIOUS, and FATAL block approval, while MINOR and NOISSUE pass. To require NOISSUE for approval, choose MINOR as the threshold. An approval from a closed round continues to count while the work matches the reviewed version. When the draft changes, the **Node Inspector** marks the earlier verdict as no longer applicable.

The *Critic* also judges whether the work as a whole meets the target's deliverables. To complete automatically, a reviewed target needs a passing judgment on each product and on the deliverables as a whole. If the last round leaves either unresolved, the target comes back blocked for your decision.

Setting **Max critic rounds** to 0 switches *Critic* review off. An author who normally works with a *Critic* can finish a run and leave the target for you to mark completed. After completion, a draft from the current revision can be curated without a *Critic* verdict. If a failing verdict still applies to that draft, the author needs to address it first.

## From a draft into the graph

A target can produce a draft well before you see a node on the graph:

1. An author records draft mathematical results as **prenodes**. When *Critic* review is on, the *Critic* judges each draft.
2. Once the target is **completed**, the *Curator* can promote eligible drafts into the graph as **provisional** nodes. A draft covering several Steps can become several nodes, each with its own dependencies.
3. The *Reviewer* records a review pass on a provisional node.
4. A provisional node becomes **verified** automatically once three conditions hold: it has passed the *Reviewer*'s review; every result it depends on is itself verified or locked and unflagged; and it carries no flag, of its own or inherited. When an upstream result is verified, or a flag above is cleared, the results waiting on it are re-checked and promoted in turn.

You can **Lock** an unflagged verified result in the Node Inspector after checking it yourself. Unlocking it reapplies the verification conditions. If they still hold, the result is verified again and the usual permissions for editing a verified result apply.

## Reading the graph viewer

In the **Graph Viewer**, dependencies flow upward from the results they rest on. Trust is shown in two strata on the canvas: a calm green for **verified** and **locked** results, and a warmer amber for **provisional** ones still under review. A locked result carries a heavier border and a 🔒.

Use **Uncurated (N)** to inspect drafts awaiting curation. Their results appear on the canvas when the *Curator* promotes them.

## What a flag means

A **flag** records a possible defect and its reason. A verified result can acquire a flag and remain verified. The flag warns the agents to investigate before building further work on that result.

A result's **own flag** records a concern raised on that result. You can raise one yourself. An agent's verdict at or above the **Review threshold** can raise one too. If a repair deletes a dependency, each graph result that depended on it directly and lacks an own flag gets one naming the deleted result.

A node **inherits** a flag when a result it depends on, directly or indirectly, has an own flag. The **Node Inspector** and **Graph Viewer** name the nearest such source. Changing a dependency can change which flag the node inherits. In the viewer, an own flag has a solid red ring and ⚑. Inheritance alone has a thin dashed ring. Both together have a heavier dashed ring and ⚑.

Clear a resolved concern at its source. Nodes that another own flag still reaches remain flagged. A substantive edit preserves an own flag and resets review on the edited node and on the graph results that depend on it directly. Deeper dependents keep their local review passes. See [Resolve a flag](../how-to/resolve-a-flag.md).

To mark a result for later reference, give it a tag or add your own **Notes** in the Node Inspector.

A prenode neither inherits nor passes on flags. The *Critic* records new concerns about a draft as verdicts. If you encounter an own flag on an older draft, you can clear it in the Node Inspector.

## Verify or escalate

The rule under all of this is that agents verify or escalate — they do not assert a result they cannot check. What that rule means for you, and how much of the review you hand to the agents, is the subject of [Control and autonomy](control-and-autonomy.md).

---

[Front page](../README.md) · **Previous:** [Targets](targets.md) · **Next:** [Literature](literature.md)

**See also:** [Targets](targets.md) · [Control and autonomy](control-and-autonomy.md) · the [Graph Viewer](../reference/graph-viewer.md) · the [Node Inspector](../reference/node-inspector.md) · [Correct a verified node](../how-to/correct-a-verified-node.md) · [glossary](glossary.md)

# The Graph Viewer

The **Graph Viewer** draws your dependency graph — your results and what each one rests on — as the main place to read and act on them. Open it from the side panel's **Graph Viewer** (under **Observe**), or run **OpenPhysics: Open Graph Viewer** from the Command Palette. What the graph and its statuses mean is explained in [The graph](../understanding/the-graph.md); this page is the picture and the controls.

## What the picture means

Each result is a rounded box. Position and colour carry meaning; nothing is decorative.

- **Up is downstream.** Foundations sit low, and every edge runs upward from what a result rests on to the result that rests on it. Edges carry no arrowheads — the upward direction is the arrow.
- **Boxes are the plan.** Each Goal is drawn as a box holding its Stages, and each Stage as a box holding its results.
- **Colour and border are trust.** Two strata: a calm green for **verified** and **locked** results, a warmer amber for **provisional** ones still under review. A locked result carries a heavier border and a 🔒.
- **Red is flags, and only flags.** A result with its own flag wears a solid red ring and a ⚑; a result that inherits a flag from a dependency wears a thinner dashed ring; a result with both wears a heavy dashed ring and the ⚑.
- **A yellow ring is a pending node-edit proposal** waiting for your review. On a flagged node, a yellow tint marks the proposal and the red border shows the flag.

Unresolved drafts are not on the canvas. The toolbar's **Uncurated (N)** lists every open **prenode**, grouped by Goal; opening one shows it in the reader. A draft's results reach the canvas only when the *Curator* promotes them.

When a Goal's or a Stage's title scrolls out of view, the title follows the part of the box still on screen; titles that do not fit are listed under **More names in view (N)**.

## Moving around

- **Wheel or trackpad** zooms toward the cursor; **click-drag** anywhere pans, including from a node or a box's title. Nodes are not moved by hand — the layout is OpenPhysics's, and **Recompute layout** is the one way to reorganise it.
- **Fit** (the toolbar button, or the `0` key) frames the whole graph.
- The **minimap** at the bottom-left shows the whole graph with the current viewport; click it to jump the camera. The **Map** chip shows or hides it, and the choice survives a reload.
- **Controls** opens a reference card for every gesture and key.

## Selecting and inspecting

- **Hover** a node to follow its dependencies in teal. The direct connections are brightest. The **Dependencies** button names the direction the highlight walks; click it to switch to **Dependents**, a view of everything a node feeds.
- **Click** a node to select it and open it in the **reader** (below); its connections light in blue, and a double-click does the same. Hovering another node while one is selected lights that one's in teal for comparison.
- **Click** a Goal or Stage box to open it in the reader.
- **Shift-click** adds or removes a node from the selection, and **shift-drag** draws a box of nodes into it; neither changes the reader. **Ctrl-click** (or **⌘-click**) another node lights every dependency route between it and the selection.
- **Ctrl+C** (**⌘+C**) copies the selected labels; paste them into an agent chat or onto a target card's suggested nodes.
- A click on empty canvas, or the toolbar's **Clear selection**, clears the selection and leaves the reader open.

### Find and Outline

Press `/` (or click the **Find in graph** box) and type to find nodes, Stages, Goals, and open prenodes by label, description, or tag. The arrow keys, or hovering a result, outline it on the canvas with a dashed ring without moving the camera; **Enter** or a click opens it in the reader. **Outline** browses the Goals, their Stages, and their nodes in the order they sit on the canvas. Find and Outline identify a flagged result as *Own flag*, *Inherited flag*, or *Inherited flag from «source»*. A result can carry both kinds.

### Keyboard

- `/` — Find
- `n` — jump to the next **frontier** node: a provisional node, not yet reviewed and unflagged, whose dependencies are all trusted, so it is next in line for review
- `f` — jump to the next flagged node
- `0` — fit the graph
- **Ctrl/⌘+C** — copy the selected labels
- **Esc** — close Find or the Outline; otherwise clear the route comparison, then the selection

## Lenses

The lens menu chooses what the picture emphasises. A lens dims what is off-topic and keeps every node visible. Six lenses are available by default.

- **Structure** — shows all nodes at full emphasis.
- **Review** — keeps the frontier, the pending, and the provisional nodes lit, so you see what is still under review.
- **Flags** — keeps the flagged nodes lit, own or inherited, and tints the edges between flagged nodes.
- **Goals** — fades everything but the nodes belonging to a target.
- **Tags** — opens a tag filter and fades nodes matching no chosen tag.
- **Uncurated** — dims all but the nodes an open prenode rests on.

Projects with cartography enabled also have a **Regions** lens. It shades the nodes in each cluster and dims non-members. In those projects, zooming out in **Structure** also shows the clusters.

## The reader

Clicking a node opens the **reader** beside the graph, without losing your place. For a node it shows the label and status, its own flag's reason, and *⚑ inherited from «…»* with a link to the source where it inherits a flag, **Description**, **Statement**, **Scope**, **Depends on** — every dependency's statement as a click-through card — and **Supports**, the results that rest on it, as chips. A Goal shows its request, deliverables, and Stages; a Stage shows its description, statement, and products. Stage dependency and product rows show their own and inherited flags, with a link to the inherited source when available. Hovering a click-through link rings that node in the graph; clicking it opens that node in the reader and selects it. A reference inside the text outlines its subject on the canvas and keeps your passage.

**Back** and **Forward** return to the passages you read, with your reading position and the camera. The **Auto** / **Right** / **Bottom** choice docks the reader on the right or at the bottom; **Auto** picks by the shape of the panel. Drag the reader's edge to resize it.

When a node-edit proposal is pending, the reader also shows a box reading *✎ N proposed edit(s) — nothing is written until you accept*, with a link to the diff (the [Node Inspector](node-inspector.md) covers proposals in full).

The reader's actions mirror the Node Inspector's, shown by status: **🔒 Lock** on a verified, unflagged node; **🔓 Unlock** on a locked one; **⚑ Flag** on a node without its own flag (**⚑ Flag (upgrade to tip)** where it only inherits one); on a node with its own flag, **Update Flag**, **Clear ⚑**, which clears that flag alone, and the repair switches. **Clear ⚑** answers in the toolbar's status line as the Node Inspector's **Clear Flag** does, with the number of descendants released from inheritance, how many of those are now unflagged, and how many reopened for review. If the engine refuses an action after you have opened another node, the status line shows the original node’s label followed by the engine’s reason, as in *ROOT: The flag on ROOT has changed. Review it before clearing.* Turning on agent flag clearing here asks *Allow agents to clear flags?* Choose **Enable and sweep** to clear every own flag in the project whose current concern has a passing review. **inspector ↗** pops out to the full Node Inspector and closes the reader.

## What persists

Your layout is remembered from session to session. The layout is OpenPhysics's, not yours to arrange by hand; **Recompute layout** asks for a fresh arrangement — the current view stays while it runs, and results may move. The minimap's shown-or-hidden choice and the reader's docking also survive a reload.

![The Graph Viewer with its toolbar and minimap, verified, provisional, and flagged results, and the reader open on one result](../img/graph-viewer_v1.0.0.png)

---

[Front page](../README.md) · **Previous:** [Activity Log](activity-log.md) · **Next:** [Node Inspector](node-inspector.md)

**See also:** [The graph](../understanding/the-graph.md) · the [Node Inspector](node-inspector.md) · the [Cluster Graph](cluster-graph.md) · [glossary](../understanding/glossary.md)

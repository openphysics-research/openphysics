# The Cluster Graph

The **Cluster Graph** groups nodes into named regions for a graph too large to read whole. Cartography is off by default. In a project with cartography enabled, open **Observe → Cluster Graph** in the side panel or run **OpenPhysics: Open Cluster Graph** from the Command Palette.

The regions are built by the *Cartographer*, one of the agents. The *Cartographer* assigns the members. Open the panel to read the map it produced. Until the *Cartographer* has run, the panel reads *No clusters yet*.

## What it shows

The panel has four parts:

- **Cluster Graph** — the map itself, drawn as circles for the clusters, each labelled and carrying its member count, with directed edges between clusters where results in one depend on results in another. An edge's thickness follows how many dependencies cross it, and its label shows the crossing counts. A cluster with a quality warning is drawn dashed.
- **Membership** — each cluster's name, summary, member nodes, and any quality warnings. Warnings are advisory — a disconnected membership, an overlap, a membership gone stale after graph edits, or a missing summary — computed as the panel reads, and never block anything.
- **Tag filter (base graph)** — type a cluster's **slug** (its short name) and press **Filter by cluster:&lt;tag&gt;** to list the nodes in the graph tagged to that cluster.
- **SSE channel** — the panel's live-update line, naming the last cluster-graph event it received. The panel re-renders on its own when the *Cartographer* publishes new cluster data, and this line is where you can see that it did.

In the Graph Viewer, the **Regions** lens shades each cluster's members. The **Structure** lens shows the same clusters when you zoom out. [Graph Viewer](graph-viewer.md)

## When clustering is suggested

Cartography is off by default; [Capabilities](capabilities.md#cartography) says how it is turned on. While it is on, OpenPhysics counts how many nodes in the graph have no cluster yet. When that count passes a threshold — **50** by default — it prompts the *Orchestrator* to propose a *Cartographer* pass at the end of its next run. The *Orchestrator* can also be asked to run the *Cartographer* at any time. Who the *Cartographer* is, and where it sits among the agents, is covered in [The agents](../understanding/the-agents.md).

<!-- screenshot: the Cluster Graph panel with a few clusters drawn as labelled circles and weighted directed edges between them, and the Membership section listing each cluster's summary and member nodes -->

---

[Front page](../README.md) · **Previous:** [Node Inspector](node-inspector.md) · **Next:** [Sharing](sharing.md)

**See also:** the [Graph Viewer](graph-viewer.md) · [The agents](../understanding/the-agents.md) · [glossary](../understanding/glossary.md)
